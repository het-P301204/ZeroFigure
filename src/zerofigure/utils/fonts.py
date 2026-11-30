"""Find system font files on Windows, macOS and Linux (no fontconfig dependency)."""
from __future__ import annotations

import functools
import os
import sys
from pathlib import Path

# Latin sans-serif first; then broad-coverage fonts for other scripts (watermark fallback).
SANS = ["arial.ttf", "Arial.ttf", "segoeui.ttf", "Helvetica.ttc", "DejaVuSans.ttf", "LiberationSans-Regular.ttf",
        "NotoSans-Regular.ttf", "Ubuntu-R.ttf", "Cantarell-Regular.otf", "FreeSans.ttf"]
WIDE_COVERAGE = ["tahoma.ttf", "Arial Unicode.ttf", "msyh.ttc", "msyh.ttf", "simsun.ttc", "msgothic.ttc",
                 "malgun.ttf", "nirmala.ttf", "ebrima.ttf", "seguisym.ttf", "PingFang.ttc", "Hiragino Sans GB.ttc",
                 "AppleSDGothicNeo.ttc", "NotoSansCJK-Regular.ttc", "NotoSansCJKsc-Regular.otf", "DroidSansFallbackFull.ttf",
                 "wqy-microhei.ttc", "NotoSansDevanagari-Regular.ttf", "NotoSansArabic-Regular.ttf", "DejaVuSans.ttf",
                 "NotoSansSymbols2-Regular.ttf"]


def font_dirs() -> list[Path]:
    if os.name == "nt":
        dirs = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"]
        local = os.environ.get("LOCALAPPDATA")
        if local:
            dirs.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
        return dirs
    home = Path.home()
    if sys.platform == "darwin":
        return [Path("/System/Library/Fonts"), Path("/System/Library/Fonts/Supplemental"), Path("/Library/Fonts"),
                home / "Library" / "Fonts"]
    return [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), home / ".local" / "share" / "fonts",
            home / ".fonts"]


@functools.lru_cache(maxsize=1)
def _index() -> dict[str, str]:
    """lower-case file name -> path, for every font file in the standard folders."""
    out: dict[str, str] = {}
    for d in font_dirs():
        try:
            if not d.is_dir():
                continue
            it = d.rglob("*") if os.name != "nt" else d.iterdir()
            for n, p in enumerate(it):
                if n > 20000:
                    break
                if p.suffix.lower() in (".ttf", ".otf", ".ttc") and p.name.lower() not in out:
                    out[p.name.lower()] = str(p)
        except OSError:
            continue
    return out


def find_font(names: list[str] | None = None) -> str | None:
    idx = _index()
    for n in names or SANS:
        p = idx.get(n.lower())
        if p:
            return p
    return None


def candidates(names: list[str]) -> list[str]:
    idx = _index()
    return [idx[n.lower()] for n in names if n.lower() in idx]


def pil_font(size: int):
    """A scalable PIL font of ``size`` px: a system sans-serif, or Pillow's built-in scalable font."""
    from PIL import ImageFont
    path = find_font()
    if path:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size=size)      # Pillow >= 10.1 ships a scalable default font
    except TypeError:
        return ImageFont.load_default()
