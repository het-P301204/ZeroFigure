# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build definition for ZeroFigure.

Set ZF_ONEFILE=1 for the single-file ZeroFigure.exe; default is the one-folder build used by the
installer and the portable ZIP.  Run through scripts/build.ps1, which prepares build/bundle first.
"""
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH)
ONEFILE = os.environ.get("ZF_ONEFILE") == "1"
BUNDLE = ROOT / "build" / "bundle"

datas = [
    (str(ROOT / "assets"), "assets"),
    (str(ROOT / "LICENSE"), "."),
    (str(ROOT / "THIRD_PARTY_NOTICES.md"), "."),
    (str(ROOT / "USER_GUIDE.md"), "."),
    (str(ROOT / "README.md"), "."),
    (str(ROOT / "PRIVACY_POLICY.md"), "."),
    (str(ROOT / "TERMS_OF_USE.md"), "."),
    (str(ROOT / "SECURITY.md"), "."),
    (str(BUNDLE / "licenses"), "licenses"),
]
if (BUNDLE / "tesseract" / "tesseract.exe").exists():
    datas.append((str(BUNDLE / "tesseract"), "tesseract"))

def _package_modules(pkg_dir: Path, prefix: str) -> list:
    """Every module of the zerofigure package. Task modules are imported by name from the registry
    at runtime, so static analysis alone cannot see them."""
    mods = []
    for f in pkg_dir.rglob("*.py"):
        rel = f.relative_to(pkg_dir).with_suffix("")
        parts = [p for p in rel.parts if p != "__init__"]
        mods.append(".".join([prefix, *parts]) if parts else prefix)
    return sorted(set(mods))


hiddenimports = (_package_modules(ROOT / "src" / "zerofigure", "zerofigure") + collect_submodules("pyhanko")
                 + collect_submodules("pyhanko_certvalidator") + ["PySide6.QtSvg", "PySide6.QtNetwork"])

excludes = ["onnxruntime", "pymupdf4llm", "pymupdf_layout", "networkx", "tabulate", "pytest", "_pytest",
            "tkinter", "matplotlib", "IPython", "pandas", "scipy", "PyQt5", "PyQt6", "sympy", "flatbuffers",
            "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtQuick", "PySide6.QtQml",
            "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtCharts", "PySide6.QtPdf"]

a = Analysis(
    [str(ROOT / "scripts" / "launch.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)
# Tesseract ships in its own folder (datas). PyInstaller's dependency scan would copy its DLLs a second
# time into the top level; nothing else needs them there. Qt's software OpenGL fallback is unused by a
# raster-painted Widgets UI.
_tess = {p.name.lower() for p in (BUNDLE / "tesseract").glob("*.dll")}


def _keep(entry) -> bool:
    dest, src = entry[0].replace("\\", "/"), str(entry[1]).lower()
    if dest.lower().endswith("opengl32sw.dll"):
        return False
    if "/" not in dest and dest.lower() in _tess and "tesseract" in src:
        return False
    return True


a.binaries = [b for b in a.binaries if _keep(b)]
pyz = PYZ(a.pure)

common = dict(
    name="ZeroFigure",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ROOT / "assets" / "branding" / "zerofigure.ico"),
    version=str(ROOT / "build" / "version_info.txt"),
)

if ONEFILE:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], runtime_tmpdir=None, **common)
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, contents_directory="_internal", **common)
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="ZeroFigure")
