"""Cross-cutting security properties of the encryption / redaction / metadata / signature ops."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import time
from pathlib import Path

import pikepdf
import pytest

from zerofigure.app.logsetup import RedactingFilter, redact
from zerofigure.encryption.passwords import generate_password, password_strength
from zerofigure.security.paths import confine, is_within
from zerofigure.signatures.certs import create_self_signed_p12
from zerofigure.workers.pool import run_inline
from zerofigure.workers.types import OperationError

USER_PW = "Us3r-Open-Pa55!"
OWNER_PW = "0wn3r-Perm-Pa55!"
P12_PW = "Cert-Key-Pa55!"
DOC_PW = "secret123"      # encrypted_pdf fixture: user password
DOC_OWNER = "owner456"    # encrypted_pdf fixture: owner password
WRONG_PW = "Wr0ng-Guess-77!"
ALL_SECRETS = (USER_PW, OWNER_PW, P12_PW, DOC_PW, DOC_OWNER, WRONG_PW)


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def p12(tmp_path_factory) -> Path:
    info = create_self_signed_p12(tmp_path_factory.mktemp("c") / "k.p12", "Security Test", P12_PW, key_size=2048)
    return Path(info["path"])


def all_ops(text_pdf: Path, encrypted_pdf: Path, out_dir: Path, p12: Path) -> list[tuple[str, dict]]:
    o = lambda n: str(out_dir / n)  # noqa: E731
    return [
        ("protect", {"input": str(text_pdf), "output": o("p.pdf"), "user_password": USER_PW,
                     "owner_password": OWNER_PW, "permissions": {"copy": False}}),
        ("protect", {"input": str(encrypted_pdf), "output": o("p2.pdf"), "password": DOC_PW,
                     "user_password": USER_PW}),
        ("unlock", {"input": str(encrypted_pdf), "output": o("u.pdf"), "password": DOC_OWNER}),
        ("redact_scan", {"input": str(encrypted_pdf), "password": DOC_PW, "terms": [{"text": "Confidential"}]}),
        ("redact", {"input": str(encrypted_pdf), "output": o("r.pdf"), "password": DOC_PW,
                    "terms": [{"text": "Confidential"}]}),
        ("metadata_inspect", {"input": str(encrypted_pdf), "password": DOC_PW}),
        ("metadata_clean", {"input": str(encrypted_pdf), "output": o("m.pdf"), "password": DOC_PW,
                            "remove": {"info": True}}),
        ("sign", {"input": str(encrypted_pdf), "output": o("s.pdf"), "password": DOC_PW, "p12_path": str(p12),
                  "p12_password": P12_PW, "appearance": {"visible": True, "page": 0, "rect": [72, 600, 260, 680]}}),
        ("verify_signatures", {"input": str(out_dir / "s.pdf"), "password": DOC_PW}),
    ]


def test_no_plaintext_password_in_results(text_pdf, encrypted_pdf, out_dir, p12):
    for op, params in all_ops(text_pdf, encrypted_pdf, out_dir, p12):
        r = run_inline(op, params)
        assert r["status"] in ("success", "warning"), (op, r["message"])
        blob = json.dumps(r)
        for s in ALL_SECRETS:
            assert s not in blob, (op, "leaked a password")


def test_no_password_in_failure_results(text_pdf, encrypted_pdf, out_dir, p12):
    failing = [
        ("unlock", {"input": str(encrypted_pdf), "output": str(out_dir / "a.pdf"), "password": WRONG_PW}),
        ("protect", {"input": str(encrypted_pdf), "output": str(out_dir / "b.pdf"), "password": WRONG_PW,
                     "user_password": USER_PW}),
        ("redact", {"input": str(encrypted_pdf), "output": str(out_dir / "c.pdf"), "password": WRONG_PW,
                    "terms": [{"text": "x"}]}),
        ("metadata_clean", {"input": str(encrypted_pdf), "output": str(out_dir / "d.pdf"), "password": WRONG_PW,
                            "remove": {"info": True}}),
        ("sign", {"input": str(text_pdf), "output": str(out_dir / "e.pdf"), "p12_path": str(p12),
                  "p12_password": WRONG_PW}),
        ("sign", {"input": str(encrypted_pdf), "output": str(out_dir / "f.pdf"), "p12_path": str(p12),
                  "p12_password": P12_PW, "password": WRONG_PW}),
        ("protect", {"input": str(text_pdf), "output": str(out_dir / "g.pdf"), "user_password": USER_PW * 20}),
    ]
    for op, params in failing:
        r = run_inline(op, params)
        assert r["status"] == "failed", op
        blob = json.dumps(r)
        for s in ALL_SECRETS:
            assert s not in blob, (op, r["message"])
    assert not list(out_dir.iterdir())  # nothing half-written left behind


def test_unexpected_exception_text_is_scrubbed(text_pdf, out_dir, monkeypatch):
    """Even if a library echoes a parameter in an exception, the password must not surface."""
    real_save = pikepdf.Pdf.save

    def exploding_save(self, *a, **k):
        raise RuntimeError(f"qpdf failure while writing with password {USER_PW} / {OWNER_PW}")
    monkeypatch.setattr(pikepdf.Pdf, "save", exploding_save)
    r = run_inline("protect", {"input": str(text_pdf), "output": str(out_dir / "x.pdf"),
                               "user_password": USER_PW, "owner_password": OWNER_PW})
    monkeypatch.setattr(pikepdf.Pdf, "save", real_save)
    assert r["status"] == "failed" and r["details"]["error_code"] == "internal"
    assert USER_PW not in json.dumps(r) and OWNER_PW not in json.dumps(r)
    assert "***" in r["message"]


def test_logs_never_contain_passwords(text_pdf, encrypted_pdf, out_dir, p12, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    for op, params in all_ops(text_pdf, encrypted_pdf, out_dir, p12):
        run_inline(op, params)
    run_inline("unlock", {"input": str(encrypted_pdf), "output": str(out_dir / "w.pdf"), "password": WRONG_PW})

    def boom(self, *a, **k):
        raise RuntimeError(f"echo {USER_PW}")
    monkeypatch.setattr(pikepdf.Pdf, "save", boom)
    run_inline("protect", {"input": str(text_pdf), "output": str(out_dir / "z.pdf"), "user_password": USER_PW})
    text = caplog.text
    assert "Unexpected RuntimeError" in text  # the failure *was* logged ...
    for s in ALL_SECRETS:
        assert s not in text  # ... without any password


def test_log_redaction_filter():
    assert "hunter2" not in redact("params={'user_password': 'hunter2', 'input': 'a.pdf'}")
    assert "hunter2" not in redact('{"owner_password": "hunter2"}')
    assert "hunter2" not in redact("p12_password=hunter2 other=1")
    assert "a.pdf" in redact("params={'user_password': 'hunter2', 'input': 'a.pdf'}")
    stream = io.StringIO()
    logger = logging.getLogger("zerofigure.test.redaction")
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactingFilter())
    logger.addHandler(handler)
    logger.propagate = False
    try:
        logger.warning("task params %s", {"input": "x.pdf", "password": "S3cr3t!!", "p12_password": "K3y!"})
    finally:
        logger.removeHandler(handler)
    out = stream.getvalue()
    assert "S3cr3t!!" not in out and "K3y!" not in out and "x.pdf" in out


@pytest.mark.parametrize("name", ["..\\..\\evil", "../../evil", "..", "C:\\Windows\\evil.pdf",
                                  "\\\\server\\share\\evil", "sub/../../evil", "CON", "a\x00b"])
def test_path_traversal_confined(out_dir, name):
    p = confine(out_dir, name)
    assert is_within(p, out_dir) and p.parent == out_dir.resolve()


def test_output_never_overwrites_input(text_pdf):
    before = sha(text_pdf)
    for op, extra in (("protect", {"user_password": USER_PW}), ("redact", {"patterns": ["email"]}),
                      ("metadata_clean", {"remove": {"info": True}})):
        r = run_inline(op, {"input": str(text_pdf), "output": str(text_pdf), **extra})
        assert r["status"] == "failed" and r["details"]["error_code"] == "would_overwrite"
    assert sha(text_pdf) == before


def test_originals_unchanged_by_every_op(text_pdf, encrypted_pdf, out_dir, p12):
    hashes = {p: sha(p) for p in (text_pdf, encrypted_pdf, p12)}
    for op, params in all_ops(text_pdf, encrypted_pdf, out_dir, p12):
        run_inline(op, params)
    assert {p: sha(p) for p in hashes} == hashes


def test_unlock_only_tries_the_supplied_password(encrypted_pdf, out_dir, monkeypatch):
    """No guessing / brute force: QPDF is only ever given the empty probe and the user's password."""
    tried: list[str] = []
    real_open = pikepdf.open

    def spy(*a, **k):
        tried.append(k.get("password", ""))
        return real_open(*a, **k)
    monkeypatch.setattr(pikepdf, "open", spy)
    t0 = time.perf_counter()
    r = run_inline("unlock", {"input": str(encrypted_pdf), "output": str(out_dir / "u.pdf"), "password": WRONG_PW})
    assert r["status"] == "failed" and r["details"]["error_code"] == "bad_password"
    assert set(tried) <= {"", WRONG_PW} and tried.count(WRONG_PW) == 1
    assert time.perf_counter() - t0 < 5


def test_password_strength_is_fast_enough_for_keystrokes():
    samples = ["a", "Password1!", generate_password(20), generate_password(64), generate_password(256)]
    t0 = time.perf_counter()
    for _ in range(20):
        for s in samples:
            password_strength(s)
    per_call_ms = (time.perf_counter() - t0) / (20 * len(samples)) * 1000
    assert per_call_ms < 5


def test_custom_regex_cannot_hang(text_pdf):
    t0 = time.perf_counter()
    r = run_inline("redact_scan", {"input": str(text_pdf), "patterns": ["custom:(x+x+)+y"]})
    assert r["status"] == "failed" and r["details"]["error_code"] == "bad_pattern"
    assert time.perf_counter() - t0 < 5


def test_apply_protection_errors_are_operation_errors(text_pdf, tmp_path):
    from zerofigure.encryption.protect import apply_protection
    with pytest.raises(OperationError) as ei:
        apply_protection(str(text_pdf), str(tmp_path / "x.pdf"), USER_PW, "", {"bogus": True})
    assert USER_PW not in str(ei.value)
