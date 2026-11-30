"""Lite mode: ZeroFigure on older and low-power PCs.

Lite mode keeps every tool and every safety check, and changes only how much the app does at once:

* no animations, startup intro or theme cross-fades (motion level "minimal");
* one document at a time (a single worker process, so only one PDF engine is in memory);
* no background pre-loading of workers at start-up (they start when first needed);
* lighter previews and thumbnails (rendered at 1x instead of the screen's HiDPI scale);
* OCR uses one Tesseract thread and worker memory caps are kept within physical memory.

``lite_mode`` in the settings is ``None`` until the user chooses; then the PC is checked once and Lite
mode is switched on automatically on low-end hardware (under 6 GB of memory or 2 or fewer processors).
"""
from __future__ import annotations

import os

LOW_RAM_BYTES = 6 * 1024 ** 3
LOW_CPU_COUNT = 2

_state = {"lite": False}


def hardware() -> dict:
    ram = None
    try:
        import psutil
        ram = int(psutil.virtual_memory().total)
    except Exception:
        pass
    return {"ram": ram, "cpus": os.cpu_count() or 1}


def is_low_end(hw: dict | None = None) -> bool:
    hw = hw or hardware()
    if hw.get("ram") is not None and hw["ram"] < LOW_RAM_BYTES:
        return True
    return int(hw.get("cpus") or 1) <= LOW_CPU_COUNT


def lite_from_settings(settings) -> bool:
    v = settings.get("lite_mode", None) if settings is not None else None
    if v is None:
        return is_low_end()
    return bool(v)


def is_lite() -> bool:
    return _state["lite"]


def apply(on: bool, jobs=None) -> None:
    """Switch Lite mode for the running app (motion immediately, workers for the next task)."""
    _state["lite"] = bool(on)
    try:
        from zerofigure.motion.engine import motion
        motion().set_lite(on)
    except Exception:
        pass
    if jobs is not None:
        try:
            jobs.apply_lite()
        except Exception:
            pass


def worker_env() -> dict:
    """Environment for newly started worker processes."""
    if not _state["lite"]:
        return {"ZEROFIGURE_LITE": "0"}
    # one OCR / BLAS thread; Tesseract honours OMP_THREAD_LIMIT
    return {"ZEROFIGURE_LITE": "1", "OMP_THREAD_LIMIT": "1", "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}


def in_lite_worker() -> bool:
    return os.environ.get("ZEROFIGURE_LITE") == "1"


def memory_cap(configured: int | None) -> int | None:
    """In Lite mode a worker may use at most half of the physical memory."""
    if not _state["lite"] or configured is None:
        return configured
    ram = hardware().get("ram")
    if not ram:
        return configured
    return max(768 * 1024 * 1024, min(configured, ram // 2))


def render_dpr(widget) -> float:
    """Device pixel ratio for page previews: the screen's HiDPI scale, or 1x in Lite mode."""
    if _state["lite"]:
        return 1.0
    try:
        return float(widget.devicePixelRatioF() or 1.0)
    except Exception:
        return 1.0


def describe() -> str:
    hw = hardware()
    ram = f"{hw['ram'] / 1024 ** 3:.0f} GB memory" if hw.get("ram") else "unknown memory"
    return f"This PC: {ram}, {hw['cpus']} processor threads."
