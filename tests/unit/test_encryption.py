"""Tests for protect / unlock / password utilities."""
from __future__ import annotations

import hashlib
import json
import re
import string
from pathlib import Path

import pikepdf
import pymupdf
import pytest

from zerofigure.encryption import passwords
from zerofigure.encryption.passwords import generate_password, password_strength, redact_secrets
from zerofigure.encryption.protect import PERMISSIONS_NOTICE, apply_protection
from zerofigure.workers.pool import run_inline
from zerofigure.workers.types import OperationError

USER = "Corr3ct-Horse-Battery!"
OWNER = "0wner-Only-Secret#42"


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def statuses(result: dict) -> dict[str, str]:
    return {c["name"]: c["status"] for c in result["checks"]}


# ----------------------------------------------------------------------------------- protect
def test_protect_roundtrip_aes256(text_pdf, out_dir):
    before = sha(text_pdf)
    out = out_dir / "protected.pdf"
    r = run_inline("protect", {"input": str(text_pdf), "output": str(out), "user_password": USER,
                               "owner_password": OWNER,
                               "permissions": {"print": False, "copy": False, "modify": False,
                                               "annotate": True, "forms": True, "assemble": False}})
    assert r["status"] == "success", r["message"]
    assert sha(text_pdf) == before  # original untouched
    assert all(c["status"] == "pass" for c in r["checks"]), r["checks"]

    # cannot be opened without / with a wrong password
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(out)
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(out, password="not-the-password")
    # opens with the user password, AES-256 R6/V5, permissions recorded
    with pikepdf.open(out, password=USER) as pdf:
        assert pdf.is_encrypted and pdf.user_password_matched and not pdf.owner_password_matched
        enc = pdf.encryption
        assert (enc.R, enc.V, enc.bits) == (6, 5, 256)
        assert enc.stream_method == pikepdf.models.EncryptionMethod.aesv3
        assert enc.string_method == pikepdf.models.EncryptionMethod.aesv3
        assert pdf.allow.print_lowres is False and pdf.allow.print_highres is False
        assert pdf.allow.extract is False and pdf.allow.modify_other is False
        assert pdf.allow.modify_annotation is True and pdf.allow.modify_form is True
        assert pdf.allow.modify_assembly is False
        assert len(pdf.pages) == 3
    with pikepdf.open(out, password=OWNER) as pdf:
        assert pdf.owner_password_matched
    # second engine
    doc = pymupdf.open(out)
    assert doc.needs_pass and doc.authenticate(USER)
    assert "Page 1 heading" in doc[0].get_text()
    doc.close()

    d = r["details"]
    assert d["algorithm"] == "AES-256" and d["revision"] == 6 and d["user_password_set"] is True
    assert d["owner_password_generated"] is False
    assert d["permissions"] == {"print": False, "print_high": False, "copy": False, "modify": False,
                                "annotate": True, "forms": True, "assemble": False, "accessibility": True}
    assert d["notice"] == PERMISSIONS_NOTICE and "not strong access control" in d["notice"]
    assert USER not in json.dumps(r) and OWNER not in json.dumps(r)


def test_protect_owner_only(text_pdf, out_dir):
    out = out_dir / "owner_only.pdf"
    r = run_inline("protect", {"input": str(text_pdf), "output": str(out), "user_password": "",
                               "owner_password": OWNER, "permissions": {"print": False, "copy": False}})
    assert r["status"] == "success", r["message"]
    assert any("No open password" in w for w in r["warnings"])
    with pikepdf.open(out) as pdf:  # opens without a password ...
        assert pdf.is_encrypted  # ... but is encrypted with restrictions
        assert pdf.encryption.R == 6
        assert pdf.allow.extract is False and pdf.allow.print_lowres is False
    with pikepdf.open(out, password=OWNER) as pdf:
        assert pdf.owner_password_matched
    assert statuses(r)["Opens without a password (permissions only)"] == "pass"


def test_protect_generates_random_owner_password(text_pdf, out_dir):
    out = out_dir / "rand_owner.pdf"
    r = run_inline("protect", {"input": str(text_pdf), "output": str(out), "user_password": USER,
                               "owner_password": "", "permissions": {"copy": False}})
    assert r["status"] == "success"
    assert r["details"]["owner_password_generated"] is True
    with pikepdf.open(out, password=USER) as pdf:
        assert pdf.user_password_matched and not pdf.owner_password_matched  # owner != user
        assert pdf.allow.extract is False


def test_protect_accessibility_cannot_be_restricted(text_pdf, out_dir):
    r = run_inline("protect", {"input": str(text_pdf), "output": str(out_dir / "a.pdf"), "user_password": USER,
                               "permissions": {"accessibility": False}})
    assert r["status"] == "success"
    assert r["details"]["permissions"]["accessibility"] is True
    assert any("accessibility" in w for w in r["warnings"])


def test_protect_no_password_no_restrictions_warns(text_pdf, out_dir):
    r = run_inline("protect", {"input": str(text_pdf), "output": str(out_dir / "n.pdf")})
    assert r["status"] == "warning"
    assert any("practically no effect" in w for w in r["warnings"])


def test_protect_weak_password_warns(text_pdf, out_dir):
    r = run_inline("protect", {"input": str(text_pdf), "output": str(out_dir / "w.pdf"),
                               "user_password": "password1"})
    assert r["status"] == "success"
    assert any("weak" in w for w in r["warnings"])
    assert "password1" not in json.dumps(r)


def test_protect_encrypted_input(encrypted_pdf, out_dir):
    out = out_dir / "re.pdf"
    r = run_inline("protect", {"input": str(encrypted_pdf), "output": str(out), "user_password": USER})
    assert r["status"] == "failed" and r["details"]["error_code"] == "needs_password"
    r = run_inline("protect", {"input": str(encrypted_pdf), "output": str(out), "user_password": USER,
                               "password": "wrong-one"})
    assert r["status"] == "failed" and r["details"]["error_code"] == "bad_password"
    assert "wrong-one" not in json.dumps(r)
    r = run_inline("protect", {"input": str(encrypted_pdf), "output": str(out), "user_password": USER,
                               "password": "secret123"})
    assert r["status"] == "success"
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(out, password="secret123")  # the old password no longer works
    with pikepdf.open(out, password=USER) as pdf:
        assert pdf.encryption.R == 6


def test_protect_refuses_to_overwrite_input(text_pdf):
    before = sha(text_pdf)
    r = run_inline("protect", {"input": str(text_pdf), "output": str(text_pdf), "user_password": USER})
    assert r["status"] == "failed" and r["details"]["error_code"] == "would_overwrite"
    assert sha(text_pdf) == before


def test_protect_invalid_permission_key(text_pdf, out_dir):
    r = run_inline("protect", {"input": str(text_pdf), "output": str(out_dir / "x.pdf"),
                               "permissions": {"teleport": False}})
    assert r["status"] == "failed" and r["details"]["error_code"] == "invalid_params"


def test_protect_with_compression(mixed_pdf, out_dir):
    try:
        from zerofigure.compression.engine import compress_file  # noqa: F401
    except ImportError:
        pytest.skip("zerofigure.compression.engine.compress_file is not available yet")
    out = out_dir / "cp.pdf"
    r = run_inline("protect", {"input": str(mixed_pdf), "output": str(out), "user_password": USER,
                               "compress": {"mode": "balanced"}})
    assert r["status"] in ("success", "warning"), r["message"]
    with pikepdf.open(out, password=USER) as pdf:
        assert pdf.encryption.R == 6 and len(pdf.pages) == 4
    assert "compression" in r["details"]


def test_apply_protection_api(text_pdf, tmp_path):
    dst = tmp_path / "api.pdf"
    assert apply_protection(str(text_pdf), str(dst), USER, "", {"print": False}) is None
    with pikepdf.open(dst, password=USER) as pdf:
        assert pdf.encryption.R == 6 and pdf.allow.print_lowres is False
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(dst)


def test_apply_protection_rejects_overlong_password(text_pdf, tmp_path):
    dst = tmp_path / "long.pdf"
    with pytest.raises(OperationError) as ei:
        apply_protection(str(text_pdf), str(dst), "x" * 200, "", {})
    assert ei.value.code == "invalid_params"
    assert "x" * 200 not in ei.value.message
    assert not dst.exists()


# ----------------------------------------------------------------------------------- unlock
def test_unlock_with_user_password(encrypted_pdf, out_dir):
    before = sha(encrypted_pdf)
    out = out_dir / "unlocked.pdf"
    r = run_inline("unlock", {"input": str(encrypted_pdf), "output": str(out), "password": "secret123"})
    assert r["status"] == "success", r["message"]
    assert r["details"]["password_type"] == "user"
    assert r["details"]["removed_encryption"].startswith("AES-256")
    assert all(c["status"] == "pass" for c in r["checks"])
    with pikepdf.open(out) as pdf:
        assert not pdf.is_encrypted
    doc = pymupdf.open(out)
    assert not doc.needs_pass and "Confidential content" in doc[0].get_text()
    doc.close()
    assert sha(encrypted_pdf) == before
    assert "secret123" not in json.dumps(r)


def test_unlock_with_owner_password(encrypted_pdf, out_dir):
    out = out_dir / "unlocked_owner.pdf"
    r = run_inline("unlock", {"input": str(encrypted_pdf), "output": str(out), "password": "owner456"})
    assert r["status"] == "success"
    assert r["details"]["password_type"] == "owner"
    with pikepdf.open(out) as pdf:
        assert not pdf.is_encrypted


def test_unlock_wrong_password(encrypted_pdf, out_dir):
    out = out_dir / "nope.pdf"
    r = run_inline("unlock", {"input": str(encrypted_pdf), "output": str(out), "password": "guess-1234"})
    assert r["status"] == "failed" and r["details"]["error_code"] == "bad_password"
    assert "guess-1234" not in json.dumps(r)
    assert not out.exists() and not list(out_dir.iterdir())


def test_unlock_missing_password(encrypted_pdf, out_dir):
    r = run_inline("unlock", {"input": str(encrypted_pdf), "output": str(out_dir / "x.pdf")})
    assert r["status"] == "failed" and r["details"]["error_code"] == "needs_password"


def test_unlock_not_encrypted(text_pdf, out_dir):
    r = run_inline("unlock", {"input": str(text_pdf), "output": str(out_dir / "x.pdf"), "password": "a"})
    assert r["status"] == "failed" and r["details"]["error_code"] == "not_encrypted"


def test_unlock_owner_only_requires_owner_password(text_pdf, out_dir):
    prot = out_dir / "oo.pdf"
    run_inline("protect", {"input": str(text_pdf), "output": str(prot), "owner_password": OWNER,
                           "permissions": {"copy": False}})
    r = run_inline("unlock", {"input": str(prot), "output": str(out_dir / "u1.pdf")})
    assert r["status"] == "failed" and r["details"]["error_code"] == "needs_password"
    r = run_inline("unlock", {"input": str(prot), "output": str(out_dir / "u2.pdf"), "password": "wrong"})
    assert r["status"] == "failed" and r["details"]["error_code"] == "bad_password"
    r = run_inline("unlock", {"input": str(prot), "output": str(out_dir / "u3.pdf"), "password": OWNER})
    assert r["status"] == "success" and r["details"]["password_type"] == "owner"
    with pikepdf.open(out_dir / "u3.pdf") as pdf:
        assert not pdf.is_encrypted


def test_protect_then_unlock_roundtrip(text_pdf, out_dir):
    prot, plain = out_dir / "p.pdf", out_dir / "plain.pdf"
    assert run_inline("protect", {"input": str(text_pdf), "output": str(prot),
                                  "user_password": USER})["status"] == "success"
    r = run_inline("unlock", {"input": str(prot), "output": str(plain), "password": USER})
    assert r["status"] == "success"
    a, b = pymupdf.open(text_pdf), pymupdf.open(plain)
    assert [p.get_text() for p in a] == [p.get_text() for p in b]


# ----------------------------------------------------------------------------------- passwords
@pytest.mark.parametrize("pw", ["123456", "password", "Password1!", "P@ssw0rd", "qwerty123", "letmein",
                                "iloveyou", "abc123", "aaaaaaaa", "abcdefgh", "11111111", "Summer2024!"])
def test_strength_weak_passwords(pw):
    r = password_strength(pw)
    assert r["score"] <= 1, (pw, r)


@pytest.mark.parametrize("pw", ["hT4#pW9@zR2&kM6!", "y(U2iv;osdH~#]P7UK,v", "correct horse battery staple x9!"])
def test_strength_strong_passwords(pw):
    assert password_strength(pw)["score"] == 4


def test_strength_result_shape_and_no_echo():
    for pw in ["", "a", "Tr0ub4dor&3", "zerofigure2026", "qwertzuiop!!"]:
        r = password_strength(pw)
        assert set(r) == {"score", "label", "entropy_bits", "feedback"}
        assert 0 <= r["score"] <= 4 and isinstance(r["entropy_bits"], float)
        assert r["label"] == passwords.LABELS[r["score"]]
        if len(pw) >= 3:
            assert all(pw not in f for f in r["feedback"])


def test_strength_length_matters():
    assert password_strength("Ab1!" * 1)["score"] < password_strength("Xq7#vR2$kL9@mP4&")["score"]
    assert password_strength("xK9#mQ2")["score"] <= 1  # < 8 characters is capped


def test_generate_password_properties():
    seen = set()
    for _ in range(200):
        pw = generate_password()
        assert len(pw) == 20
        assert any(c in string.ascii_lowercase for c in pw)
        assert any(c in string.ascii_uppercase for c in pw)
        assert any(c in string.digits for c in pw)
        assert any(not c.isalnum() for c in pw)
        assert not set(pw) & set("Il1O0 \"'\\`")
        seen.add(pw)
    assert len(seen) == 200  # no repeats
    for n in (8, 12, 64, 256):
        pw = generate_password(n, symbols=False)
        assert len(pw) == n and pw.isalnum()
        assert re.search(r"[a-z]", pw) and re.search(r"[A-Z]", pw) and re.search(r"\d", pw)
    assert password_strength(generate_password())["score"] == 4
    for bad in (0, 7, 257, "x"):
        with pytest.raises(ValueError):
            generate_password(bad)


def test_generate_password_uses_secrets(monkeypatch):
    calls = []
    real = passwords.secrets.choice

    def spy(seq):
        calls.append(1)
        return real(seq)
    monkeypatch.setattr(passwords.secrets, "choice", spy)
    generate_password(16)
    assert len(calls) >= 16


def test_redact_secrets():
    assert redact_secrets("bad pw hunter2 here", "hunter2") == "bad pw *** here"
    assert redact_secrets("nothing", None, "") == "nothing"
    assert "s3cr3t" not in redact_secrets("b's3cr3t' and s3cr3t", "s3cr3t")
