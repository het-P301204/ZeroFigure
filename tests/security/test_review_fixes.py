"""Regression tests for the independent security review findings."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from fixtures import factory
from zerofigure.security import executables as X
from zerofigure.security.paths import AtomicOutput, is_reserved_name, safe_filename
from zerofigure.workers.pool import WorkerProcess


# -- planted helper programs ------------------------------------------------------------------

def test_program_in_current_folder_is_never_trusted(tmp_path, monkeypatch):
    planted = tmp_path / ("tesseract.bat" if os.name == "nt" else "tesseract")
    planted.write_text("@echo pwned\n" if os.name == "nt" else "#!/bin/sh\necho pwned\n")
    planted.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    found = X.trusted_which("tesseract")
    assert found is None or Path(found).resolve().parent != tmp_path.resolve()
    assert not X.is_trusted(str(planted))


def test_drive_root_folders_are_not_trusted():
    if os.name != "nt":
        pytest.skip("Windows drive-root layout")
    assert not X.is_trusted(r"C:\veraPDF\verapdf.bat")


def test_verapdf_lookup_ignores_planted_script(tmp_path, monkeypatch):
    from zerofigure.pdf_tools.pdfa import find_verapdf
    (tmp_path / "verapdf.bat").write_text("@echo pwned\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ZEROFIGURE_VERAPDF", raising=False)
    found = find_verapdf()
    assert found is None or Path(found).resolve().parent != tmp_path.resolve()


def test_office_formats_exclude_web_documents():
    from zerofigure.pdf_tools.convert import OFFICE_EXTS
    assert not {".htm", ".html", ".xml"} & OFFICE_EXTS


def test_office_profile_blocks_network_and_macros(tmp_path):
    from zerofigure.pdf_tools.convert import _seed_office_profile
    _seed_office_profile(tmp_path)
    xcu = (tmp_path / "user" / "registrymodifications.xcu").read_text(encoding="utf-8")
    assert "BlockUntrustedRefererLinks" in xcu and "DisableMacrosExecution" in xcu
    assert "ooInetHTTPProxyName" in xcu and "127.0.0.1" in xcu


# -- file names ---------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["CON .pdf", "com\u00b9.pdf", "LPT\u00b2.pdf", "nul", "COM0.txt"])
def test_reserved_device_names(name):
    assert is_reserved_name(name)
    assert not is_reserved_name(safe_filename(name))


def test_all_bidi_and_zero_width_controls_stripped():
    s = safe_filename("invoice\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f\u200bfdp.exe")
    assert s == "invoicefdp.exe"


def test_commit_never_overwrites_a_file_created_meanwhile(tmp_path):
    final = tmp_path / "report_compressed.pdf"
    with AtomicOutput(final) as ao:
        Path(ao.tmp_str).write_bytes(b"%PDF-1.7 new")
        final.write_bytes(b"%PDF-1.7 someone else")     # appears between the check and the move
        got = ao.commit()
    assert final.read_bytes() == b"%PDF-1.7 someone else"
    assert got != final and got.read_bytes() == b"%PDF-1.7 new"


# -- worker clean-up ----------------------------------------------------------------------------

def _slow_params(tmp_path: Path) -> tuple[dict, Path]:
    src = factory.make_scanned_pdf(tmp_path / "scan.pdf", pages=24)
    out = tmp_path / "out" / "o.pdf"
    out.parent.mkdir()
    return {"input": str(src), "output": str(out), "languages": ["eng"], "dpi": 400,
            "skip_text_pages": False}, out


def test_timeout_leaves_no_temp_copies_or_partial_outputs(tmp_path):
    root = tmp_path / "temp"
    root.mkdir()
    params, out = _slow_params(tmp_path)
    w = WorkerProcess("sweep", temp_root=str(root))
    try:
        r = w.execute("sweep1", "ocr", params, timeout=2.5)
        assert r["status"] == "failed"
        assert not list(root.iterdir()), list(root.iterdir())
        assert not [p for p in out.parent.iterdir()], list(out.parent.iterdir())
    finally:
        w.stop()


def test_cancel_while_worker_is_starting_is_not_lost(tmp_path):
    params, out = _slow_params(tmp_path)
    w = WorkerProcess("cstart")
    try:
        box = {}
        t = threading.Thread(target=lambda: box.setdefault("r", w.execute("c1", "ocr", params, timeout=120)))
        t.start()
        time.sleep(0.05)          # the worker process is still being spawned
        w.request_cancel()
        t.join(60)
        assert box["r"]["status"] == "cancelled"
        assert not out.exists()
        # the flag does not leak into the next task
        good = factory.make_text_pdf(tmp_path / "ok.pdf")
        assert w.execute("c2", "doc_info", {"path": str(good)}, timeout=60)["status"] == "success"
    finally:
        w.stop()


# -- IPC -----------------------------------------------------------------------------------------

def test_ipc_pipe_name_contains_a_private_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROFIGURE_DATA_DIR", str(tmp_path))
    from zerofigure.app import main as M
    assert M._server_name() == ""                       # no key yet: never guess a name
    name = M._server_name(create=True)
    tok = (tmp_path / "ipc.key").read_text().strip()
    assert len(tok) == 32 and name.endswith(tok)
    assert M._server_name() == name


# -- passwords in memory ------------------------------------------------------------------------

def test_finished_task_forgets_passwords():
    from zerofigure.workers.jobs import _forget_secrets
    p = {"input": "x.pdf", "user_password": "a", "owner_password": "b", "passwords": {"x.pdf": "c"},
         "inputs": [{"path": "y.pdf", "password": "d"}]}
    _forget_secrets(p)
    assert p["user_password"] is None and p["owner_password"] is None and p["passwords"] is None
    assert p["inputs"][0]["password"] is None and p["input"] == "x.pdf"


# -- messages keep file names only -------------------------------------------------------------

def test_result_messages_drop_folders_on_every_platform():
    from zerofigure.workers.pool import scrub_result_text
    r = {"message": "could not open '/home/jane/Clients/Acme Ltd/tax return.pdf' (C:\\Users\\jane\\x\\y.pdf)",
         "warnings": ["temp /tmp/zf-123/work/page 1.png missing"], "details": {}}
    out = scrub_result_text(r, {})
    assert "jane" not in out["message"] and "Acme" not in out["message"]
    assert "tax return.pdf" in out["message"] and "y.pdf" in out["message"]
    assert "zf-123" not in out["warnings"][0]


def test_helper_programs_get_the_system_library_path(monkeypatch):
    """A frozen app must not hand its bundled library folder to Tesseract/LibreOffice."""
    import sys as _sys
    monkeypatch.setattr(_sys, "frozen", True, raising=False)
    env = X.child_env({"LD_LIBRARY_PATH": "/opt/zerofigure/_internal", "LD_LIBRARY_PATH_ORIG": "/usr/local/lib",
                       "DYLD_LIBRARY_PATH": "/Applications/ZeroFigure.app/Contents/Frameworks",
                       "PYTHONHOME": "/opt/zerofigure/_internal", "PATH": "/usr/bin"})
    assert env["LD_LIBRARY_PATH"] == "/usr/local/lib"
    assert "DYLD_LIBRARY_PATH" not in env and "PYTHONHOME" not in env and env["PATH"] == "/usr/bin"
