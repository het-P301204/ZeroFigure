"""Temporary file management.

Each task gets its own ``zf-<id>-*`` directory under the temp root which is removed when the
task finishes.  On start-up, directories older than a few hours (left behind by crashes or
forced termination) are cleaned up.  Note: deleting files on SSDs does not guarantee forensic
erasure; ZeroFigure does not claim secure deletion.
"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path


def cleanup_stale(temp_root: str | os.PathLike, max_age_hours: float = 6.0) -> int:
    root = Path(temp_root)
    if not root.exists():
        return 0
    removed = 0
    cutoff = time.time() - max_age_hours * 3600
    for entry in root.iterdir():
        try:
            if not entry.name.startswith(("zf-", ".~zf-")):
                continue
            if entry.stat().st_mtime > cutoff:
                continue
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    return removed


def cleanup_orphan_outputs(folder: str | os.PathLike, max_age_hours: float = 6.0) -> int:
    """Remove half-written ``.~zf-*.tmp`` atomic-output files in an output folder."""
    removed = 0
    cutoff = time.time() - max_age_hours * 3600
    try:
        for entry in Path(folder).glob(".~zf-*.tmp"):
            try:
                if entry.stat().st_mtime < cutoff:
                    entry.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                pass
    except OSError:
        pass
    return removed
