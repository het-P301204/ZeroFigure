"""Performance checks for the compression engine.

Run with ``-s`` to see the measured numbers, e.g.::

    .venv\\Scripts\\python.exe -m pytest tests/performance/test_compression_perf.py -s -o addopts=""

Limits are deliberately generous (CI machines vary); the printed timings are the real measurement.
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
from pathlib import Path

import pymupdf
import pytest

from fixtures import factory
from zerofigure.workers.pool import run_inline
from zerofigure.workers.types import SUCCESS, WARNING

pytestmark = pytest.mark.slow


def _peak_rss_mb() -> float | None:
    """Peak working set of this process (Windows), in MB."""
    if sys.platform != "win32":
        return None

    class PMC(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

    pmc = PMC()
    pmc.cb = ctypes.sizeof(PMC)
    try:
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(PMC), ctypes.c_ulong]
        ok = k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
    except Exception:
        return None
    return pmc.PeakWorkingSetSize / 2 ** 20 if ok else None


def _run(src: Path, out: Path, mode: str, **kw) -> tuple[dict, float]:
    params = {"input": str(src), "output": str(out), "mode": mode}
    params.update(kw)
    t0 = time.perf_counter()
    r = run_inline("compress", params)
    return r, time.perf_counter() - t0


def _report(label: str, src: Path, r: dict, dt: float) -> None:
    peak = _peak_rss_mb()
    peak_s = f"; process peak RSS so far {peak:.0f} MB" if peak else ""
    print(f"\n[perf] {label}: {src.stat().st_size / 2**20:.2f} MB -> {r['output_size'] / 2**20:.2f} MB "
          f"({r['status']}) in {dt:.2f} s; images {r['details'].get('images')}{peak_s}")


def make_photo_book(path: Path, pages: int = 300) -> Path:
    """Text + one unique photo per page (like a scanned/illustrated book)."""
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page()
        page.insert_text((72, 60), f"Illustrated page {i + 1}", fontsize=14)
        page.insert_textbox(pymupdf.Rect(72, 80, 540, 200), factory.LOREM * 3, fontsize=9)
        img = factory.photo_image(480, 360, seed=i)
        page.insert_image(pymupdf.Rect(72, 220, 72 + 240, 220 + 180),
                          stream=factory.image_bytes(img, "JPEG", quality=92))
    doc.save(str(path))
    doc.close()
    return path


@pytest.mark.parametrize("mode", ["lossless", "balanced"])
def test_300_page_text_document(tmp_path, mode):
    src = factory.make_large_pdf(tmp_path / "large.pdf", pages=300)
    r, dt = _run(src, tmp_path / f"large_{mode}.pdf", mode)
    _report(f"300-page text document, {mode}", src, r, dt)
    assert r["status"] == SUCCESS, r["message"]
    assert r["outputs"][0]["pages"] == 300
    assert dt < 60


def test_300_page_photo_book_balanced(tmp_path):
    src = make_photo_book(tmp_path / "book.pdf", pages=300)
    r, dt = _run(src, tmp_path / "book_bal.pdf", "balanced")
    _report("300-page photo book, balanced", src, r, dt)
    assert r["status"] in (SUCCESS, WARNING), r["message"]
    assert r["details"]["images"]["recompressed"] == 300
    assert dt < 120


@pytest.mark.parametrize("mode", ["lossless", "balanced", "maximum"])
def test_10mb_image_document(tmp_path, mode):
    src = factory.make_image_pdf(tmp_path / "images.pdf")  # ~10 MB of uncompressed photo samples
    assert src.stat().st_size > 10_000_000
    r, dt = _run(src, tmp_path / f"img_{mode}.pdf", mode)
    _report(f"10 MB image document, {mode}", src, r, dt)
    assert r["status"] == SUCCESS, r["message"]
    assert r["output_size"] < src.stat().st_size
    assert dt < 30


def test_10mb_image_document_target_and_thorough_verify(tmp_path):
    src = factory.make_image_pdf(tmp_path / "images.pdf")
    r, dt = _run(src, tmp_path / "img_target.pdf", "target", target_bytes=300_000, verify="thorough")
    _report("10 MB image document, target 300 KB + thorough verification", src, r, dt)
    assert r["status"] == SUCCESS and r["output_size"] <= 300_000
    assert dt < 60


def test_analysis_is_fast(tmp_path):
    src = make_photo_book(tmp_path / "book.pdf", pages=120)
    t0 = time.perf_counter()
    r = run_inline("analyze_compression", {"input": str(src)})
    dt = time.perf_counter() - t0
    print(f"\n[perf] analyze_compression on 120-page photo book ({src.stat().st_size / 2**20:.1f} MB): {dt:.2f} s; "
          f"estimates { {k: v['bytes'] for k, v in r['details']['estimates'].items()} }")
    assert r["status"] == SUCCESS
    assert dt < 30
    os.remove(src)
