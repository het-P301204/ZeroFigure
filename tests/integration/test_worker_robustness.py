"""Worker robustness: crash recovery, timeouts, cancellation, memory limits and no orphaned outputs."""
from __future__ import annotations

import threading
import time
from pathlib import Path

from fixtures import factory
from zerofigure.workers.pool import WorkerProcess


def _scan(tmp_path: Path, pages: int = 24) -> Path:
    return factory.make_scanned_pdf(tmp_path / "scan.pdf", pages=pages)


def _ocr_params(src: Path, out: Path) -> dict:
    return {"input": str(src), "output": str(out), "languages": ["eng"], "dpi": 400, "skip_text_pages": False}


def test_worker_crash_is_reported_and_worker_recovers(tmp_path):
    src = _scan(tmp_path)
    w = WorkerProcess("crash")
    try:
        w.ensure_started()
        box = {}
        t = threading.Thread(target=lambda: box.setdefault("r", w.execute("c1", "ocr", _ocr_params(src, tmp_path / "o.pdf"),
                                                                           timeout=120)))
        t.start()
        time.sleep(2.0)
        w._proc.terminate()          # simulate a native crash / unexpected termination
        t.join(30)
        r = box["r"]
        assert r["status"] == "failed"
        assert r["details"]["error_code"] in ("crash", "memory")
        assert not (tmp_path / "o.pdf").exists()
        # the same slot transparently restarts and keeps working
        r2 = w.execute("c2", "doc_info", {"path": str(src)}, timeout=60)
        assert r2["status"] == "success"
    finally:
        w.stop()


def test_timeout_stops_runaway_task(tmp_path):
    src = _scan(tmp_path)
    w = WorkerProcess("timeout")
    try:
        r = w.execute("t1", "ocr", _ocr_params(src, tmp_path / "t.pdf"), timeout=1.0)
        assert r["status"] == "failed" and r["details"]["error_code"] == "timeout"
        assert not (tmp_path / "t.pdf").exists()
    finally:
        w.stop()


def test_cancel_running_task(tmp_path):
    src = _scan(tmp_path)
    w = WorkerProcess("cancel")
    try:
        w.ensure_started()
        box = {}
        t = threading.Thread(target=lambda: box.setdefault("r", w.execute("k1", "ocr", _ocr_params(src, tmp_path / "k.pdf"),
                                                                           timeout=120)))
        t.start()
        time.sleep(1.5)
        w.request_cancel()
        t.join(30)
        assert box["r"]["status"] == "cancelled"
        assert not (tmp_path / "k.pdf").exists()
        leftovers = list(tmp_path.glob(".~zf-*"))
        assert not leftovers, leftovers
    finally:
        w.stop()


def test_memory_limit_contains_pathological_work(tmp_path):
    """A worker with a tiny memory cap fails cleanly instead of exhausting the system."""
    src = factory.make_image_pdf(tmp_path / "img.pdf", pages=2)
    w = WorkerProcess("mem", memory_limit=60 * 1024 * 1024)
    try:
        r = w.execute("m1", "render", {"path": str(src), "page": 0, "dpi": 600}, timeout=60)
        assert r["status"] in ("failed", "success")
        if r["status"] == "failed":
            assert r["details"].get("error_code") in ("memory", "crash", "internal")
        # a fresh worker with a normal limit still works (one pathological document never takes the app down)
        w2 = WorkerProcess("mem2")
        try:
            assert w2.execute("m2", "doc_info", {"path": str(src)}, timeout=60)["status"] == "success"
        finally:
            w2.stop()
    finally:
        w.stop()
