"""Human-readable formatting helpers."""
from __future__ import annotations

import math


def human_size(n: int | float | None, precision: int = 1) -> str:
    if n is None:
        return "-"
    n = float(n)
    sign = "-" if n < 0 else ""
    n = abs(n)
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    while n >= 1024 and i < len(units) - 1:
        n /= 1024.0
        i += 1
    if i == 0:
        return f"{sign}{int(n)} B"
    return f"{sign}{n:.{precision}f} {units[i]}"


def parse_size(text: str) -> int | None:
    """Parse '500 KB', '1.5MB', '2 mb', '750000' into bytes (binary units)."""
    t = (text or "").strip().upper().replace(" ", "")
    if not t:
        return None
    mult = 1
    for suf, m in (("TB", 1024 ** 4), ("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024), ("B", 1)):
        if t.endswith(suf):
            mult = m
            t = t[: -len(suf)]
            break
    try:
        v = float(t)
    except ValueError:
        return None
    if v <= 0 or math.isnan(v) or math.isinf(v):
        return None
    return int(v * mult)


def human_duration(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    if seconds < 1:
        return f"{seconds * 1000:.0f} ms"
    if seconds < 60:
        return f"{seconds:.1f} s"
    m, s = divmod(int(round(seconds)), 60)
    if m < 60:
        return f"{m} min {s:02d} s"
    h, m = divmod(m, 60)
    return f"{h} h {m:02d} min"


def percent_saved(original: int, new: int) -> float:
    if not original:
        return 0.0
    return (1.0 - (new / original)) * 100.0


def fmt_percent(v: float | None, digits: int = 1) -> str:
    if v is None:
        return "-"
    return f"{v:.{digits}f}%"
