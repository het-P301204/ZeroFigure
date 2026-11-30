"""Filesystem locations used by ZeroFigure.

Data is stored per-user under %LOCALAPPDATA%\\ZeroFigure on Windows and
~/Library/Application Support/ZeroFigure on macOS.  When a ``portable.flag``
file sits next to the executable (portable distribution) all data is kept in a
``data`` folder beside the executable instead, so nothing is written elsewhere.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from zerofigure import APP_NAME


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def install_dir() -> Path:
    """Directory containing the executable (frozen) or the project root (source)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


def resource_root() -> Path:
    """Root for bundled read-only resources (assets, tesseract, licences)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", install_dir()))
    return install_dir()


def asset_path(*parts: str) -> Path:
    return resource_root().joinpath("assets", *parts)


def is_portable() -> bool:
    return is_frozen() and (install_dir() / "portable.flag").exists()


def data_dir() -> Path:
    override = os.environ.get("ZEROFIGURE_DATA_DIR")
    if override:
        base = Path(override)
    elif is_portable():
        base = install_dir() / "data"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    elif os.name != "nt":
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / APP_NAME
    else:
        root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        base = Path(root) / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def db_path() -> Path:
    return data_dir() / "zerofigure.db"


def log_dir() -> Path:
    p = data_dir() / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def default_temp_root() -> Path:
    p = data_dir() / "temp"
    p.mkdir(parents=True, exist_ok=True)
    return p


def user_tessdata_dir() -> Path:
    p = data_dir() / "tessdata"
    p.mkdir(parents=True, exist_ok=True)
    return p


def bundled_tesseract_dir() -> Path | None:
    """Tesseract shipped with the application, if present."""
    cand = resource_root() / "tesseract"
    if (cand / "tesseract.exe").exists() or (cand / "tesseract").is_file():
        return cand
    return None
