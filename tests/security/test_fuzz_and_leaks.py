"""Hostile-input fuzzing and information-leak checks.

* Every file tool gets a corpus of malformed PDFs inside a real isolated worker. Each must end in a
  clean result (no hang, no unhandled crash), leave no output behind on failure and no temp files.
* Outputs must not carry secrets: passwords never appear in plaintext, cleaned metadata is gone,
  logs hold no document names, and cleared history is not recoverable from the database file.
"""
from __future__ import annotations

import random
import re
from pathlib import Path

import pytest

from fixtures import factory
from zerofigure.workers.pool import WorkerProcess, run_inline

from zerofigure.security.metadata import CATEGORIES

ALL_META = {k: True for k in CATEGORIES}
OK_STATES = {"success", "warning", "failed", "kept_original"}


# -- malformed corpus ---------------------------------------------------------------------------

def _corpus(tmp: Path) -> dict[str, Path]:
    good = factory.make_mixed_pdf(tmp / "good.pdf").read_bytes()
    rnd = random.Random(1337)
    out: dict[str, bytes] = {
        "truncated_half": good[: len(good) // 2],
        "truncated_tail": good[:-200],
        "header_only": b"%PDF-1.7\n",
        "garbage_with_header": b"%PDF-1.4\n" + bytes(rnd.getrandbits(8) for _ in range(4096)),
        "broken_xref": re.sub(rb"startxref\s+\d+", b"startxref\n999999999", good),
        "deep_nesting": b"%PDF-1.4\n1 0 obj\n" + b"[" * 20000 + b"]" * 20000 + b"\nendobj\ntrailer<</Root 1 0 R>>\n%%EOF",
        "page_tree_loop": (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
                           b"2 0 obj<</Type/Pages/Kids[2 0 R]/Count 1>>endobj\n"
                           b"trailer<</Root 1 0 R/Size 3>>\n%%EOF"),
        "huge_length": (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
                        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
                        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R>>endobj\n"
                        b"4 0 obj<</Length 99999999999>>stream\nBT ET\nendstream endobj\n"
                        b"trailer<</Root 1 0 R/Size 5>>\n%%EOF"),
        "absurd_mediabox": (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
                            b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
                            b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 9e30 9e30]>>endobj\n"
                            b"trailer<</Root 1 0 R/Size 4>>\n%%EOF"),
    }
    flipped = bytearray(good)
    for _ in range(64):
        i = rnd.randrange(200, len(flipped))
        flipped[i] = rnd.getrandbits(8)
    out["random_byte_flips"] = bytes(flipped)
    paths = {}
    for name, data in out.items():
        p = tmp / f"{name}.pdf"
        p.write_bytes(data)
        paths[name] = p
    return paths


def _ops(src: Path, out: Path) -> list[tuple[str, dict]]:
    o = str(out)
    s = str(src)
    return [
        ("compress", {"input": s, "output": o + "_c.pdf", "mode": "balanced"}),
        ("analyze_compression", {"input": s}),
        ("repair", {"input": s, "output": o + "_r.pdf"}),
        ("pdfa", {"input": s, "output": o + "_a.pdf", "level": "2b"}),
        ("inspect", {"input": s}),
        ("protect", {"input": s, "output": o + "_p.pdf", "user_password": "Fuzz-pass-123"}),
        ("unlock", {"input": s, "output": o + "_u.pdf", "password": "x"}),
        ("metadata_inspect", {"input": s}),
        ("metadata_clean", {"input": s, "output": o + "_m.pdf", "remove": ALL_META}),
        ("redact_scan", {"input": s, "terms": ["secret"]}),
        ("redact", {"input": s, "output": o + "_x.pdf", "terms": ["secret"]}),
        ("watermark", {"input": s, "output": o + "_w.pdf", "text": {"text": "DRAFT", "size": 40}}),
        ("organize", {"input": s, "output": o + "_o.pdf", "pages": [{"index": 0}]}),
        ("split", {"input": s, "out_dir": o + "_split", "method": "every_n", "n": 1}),
        ("merge", {"inputs": [{"path": s}, {"path": s}], "output": o + "_g.pdf"}),
        ("pdf_to_text", {"input": s, "output": o + "_t.txt"}),
        ("pdf_to_images", {"input": s, "out_dir": o + "_img", "format": "png", "dpi": 30}),
        ("extract_images", {"input": s, "out_dir": o + "_ex"}),
        ("verify_signatures", {"input": s}),
        ("doc_info", {"path": s}),
        ("render", {"path": s, "page": 0, "dpi": 30}),
    ]


@pytest.fixture(scope="module")
def worker(tmp_path_factory):
    tmp_root = tmp_path_factory.mktemp("worker-temp")
    w = WorkerProcess("fuzz", temp_root=str(tmp_root))
    w._zf_temp_root = tmp_root  # type: ignore[attr-defined]
    yield w
    w.stop()


def test_malformed_inputs_never_hang_crash_or_leave_files(tmp_path, worker):
    corpus = _corpus(tmp_path)
    problems = []
    for name, src in corpus.items():
        before = src.read_bytes()
        out_dir = tmp_path / f"out_{name}"
        out_dir.mkdir()
        for op, params in _ops(src, out_dir / "r"):
            r = worker.execute(f"{name}-{op}", op, params, timeout=90)
            code = r.get("details", {}).get("error_code")
            if r.get("status") not in OK_STATES or (r.get("status") == "failed" and not r.get("message")):
                problems.append((name, op, "bad result", r.get("status")))
            if code in ("timeout", "crash"):
                problems.append((name, op, code))
            if r.get("status") == "failed":
                made = [p.name for p in out_dir.rglob("*") if p.is_file()]
                if made:
                    problems.append((name, op, "output left after failure", made))
            for p in out_dir.rglob("*"):
                if p.name.startswith(".~zf-"):
                    problems.append((name, op, "temp file left", p.name))
            # wipe successful outputs so the next op starts from an empty folder
            for p in sorted(out_dir.rglob("*"), reverse=True):
                p.unlink() if p.is_file() else p.rmdir()
        assert src.read_bytes() == before, f"{name}: input was modified"
    assert not problems, "\n".join(map(repr, problems))
    leftovers = [p for p in worker._zf_temp_root.rglob("*") if p.is_file()]
    assert not leftovers, f"worker temp not cleaned: {leftovers[:5]}"
    # the worker survives the whole corpus
    good = factory.make_text_pdf(tmp_path / "after.pdf")
    assert worker.execute("after", "doc_info", {"path": str(good)}, timeout=60)["status"] == "success"


def test_unexpected_errors_are_reported_without_internal_tracebacks(tmp_path, worker):
    """Malformed files must map to a plain-language error, never a Python traceback in the message."""
    corpus = _corpus(tmp_path)
    for name, src in corpus.items():
        for op, params in _ops(src, tmp_path / f"m_{name}"):
            r = worker.execute(f"msg-{name}-{op}", op, params, timeout=90)
            assert "Traceback" not in r["message"], (name, op, r["message"])
            assert str(tmp_path) not in r["message"].replace("/", "\\"), (name, op, r["message"])
            assert all(str(tmp_path) not in w for w in r.get("warnings") or []), (name, op)


# -- leaks ----------------------------------------------------------------------------------------

def test_password_never_stored_in_plaintext(tmp_path):
    src = factory.make_text_pdf(tmp_path / "doc.pdf")
    out = tmp_path / "locked.pdf"
    secret = "Corr3ct-Horse-Battery"
    r = run_inline("protect", {"input": str(src), "output": str(out), "user_password": secret,
                               "owner_password": secret + "-owner"})
    assert r["status"] in ("success", "warning"), r["message"]
    data = out.read_bytes()
    assert secret.encode() not in data and secret.encode("utf-16-be") not in data
    assert secret not in repr(r)


def test_metadata_clean_removes_everything(tmp_path):
    import pymupdf as fitz
    src = tmp_path / "meta.pdf"
    d = fitz.open()
    d.new_page().insert_text((72, 72), "body text")
    d.set_metadata({"author": "Jane Q Private", "title": "Board minutes", "subject": "M&A target",
                    "keywords": "confidential", "creator": "SecretTool", "producer": "SecretTool"})
    d.set_xml_metadata('<?xpacket begin=""?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
                       'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description '
                       'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>Jane Q Private</dc:creator>'
                       '</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>')
    d.save(src)
    d.close()
    out = tmp_path / "clean.pdf"
    r = run_inline("metadata_clean", {"input": str(src), "output": str(out), "remove": ALL_META})
    assert r["status"] in ("success", "warning"), r["message"]
    import pikepdf
    with pikepdf.open(out) as pdf:
        raw = b"".join(bytes(o.read_bytes()) if isinstance(o, pikepdf.Stream) else b"" for o in pdf.objects)
        info = {str(k): str(v) for k, v in pdf.docinfo.items()}
    blob = out.read_bytes() + raw
    for s in (b"Jane Q Private", b"Board minutes", b"M&A target", b"SecretTool"):
        assert s not in blob, s
    assert "Jane" not in " ".join(info.values())


def test_worker_log_has_no_names_or_passwords(tmp_path, monkeypatch):
    import logging
    from zerofigure.app.logsetup import RedactingFilter
    records = []

    class Grab(logging.Handler):
        def emit(self, record):
            records.append(self.format(record))

    h = Grab()
    h.addFilter(RedactingFilter())
    logging.getLogger().addHandler(h)
    try:
        bad = tmp_path / "Quarterly payroll - Jane Doe.pdf"
        bad.write_bytes(b"%PDF-1.4\n" + b"\x00" * 50)
        run_inline("protect", {"input": str(bad), "output": str(tmp_path / "o.pdf"), "user_password": "Pa55-word!"})
        logging.getLogger("zerofigure.worker").error("Task t (protect) failed: cannot open %s with %s",
                                                     str(bad), {"user_password": "Pa55-word!"})
    finally:
        logging.getLogger().removeHandler(h)
    text = "\n".join(records)
    assert "Pa55-word!" not in text
    assert "Jane Doe" not in text and "payroll" not in text


def test_cleared_history_is_not_recoverable(tmp_path):
    from zerofigure.storage.db import Database
    from zerofigure.storage.history import History
    dbp = tmp_path / "zf.db"
    db = Database(dbp)
    h = History(db)
    for i in range(30):
        h.record(op="compress", tool="Compress", status="success",
                 input_path=rf"C:\Clients\Acme Holdings\Due diligence {i}.pdf",
                 output_path=rf"C:\Clients\Acme Holdings\Due diligence {i}_compressed.pdf", input_size=10, output_size=5)
    h.clear()
    db.close()
    blobs = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.name.startswith("zf.db"))
    assert b"Acme Holdings" not in blobs and b"Due diligence" not in blobs


def test_deleted_history_row_is_overwritten(tmp_path):
    from zerofigure.storage.db import Database
    from zerofigure.storage.history import History
    dbp = tmp_path / "zf.db"
    db = Database(dbp)
    h = History(db)
    h.record(op="compress", tool="Compress", status="success", input_path=r"C:\HR\Termination letter.pdf",
             output_path=r"C:\HR\Termination letter_compressed.pdf")
    h.record(op="compress", tool="Compress", status="success", input_path=r"C:\HR\other.pdf", output_path=None)
    row = [r for r in h.recent() if "Termination" in (r.get("input_name") or "")][0]
    h.delete(row["id"])
    db.close()
    blobs = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.name.startswith("zf.db"))
    assert b"Termination letter" not in blobs
