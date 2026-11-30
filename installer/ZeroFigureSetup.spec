# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller definition for the animated setup front-end (dist/installer/ZeroFigure_Setup.exe).

It embeds the Inno Setup core package (build/installer_core) as its payload and reuses the ZeroFigure
design system; none of the PDF engines are bundled into the setup itself.
"""
from pathlib import Path

ROOT = Path(SPECPATH).parent
CORE = ROOT / "build" / "installer_core"

a = Analysis(
    [str(ROOT / "installer" / "setup_ui" / "launch_setup.py")],
    pathex=[str(ROOT / "src"), str(ROOT / "installer" / "setup_ui")],
    binaries=[],
    datas=[
        (str(CORE / "ZeroFigure_core_setup.exe"), "payload"),
        (str(CORE / "manifest.json"), "payload"),
        (str(ROOT / "assets" / "branding" / "zerofigure.ico"), "assets/branding"),
        (str(ROOT / "LICENSE"), "."),
    ],
    hiddenimports=["setup_app", "PySide6.QtSvg"],
    hookspath=[],
    runtime_hooks=[],
    excludes=["pymupdf", "fitz", "pikepdf", "numpy", "PIL", "pyhanko", "pyhanko_certvalidator", "cryptography",
              "lxml", "onnxruntime", "pymupdf4llm", "pymupdf_layout", "networkx", "tabulate", "yaml", "pytest",
              "tkinter", "asn1crypto", "oscrypto", "psutil", "PySide6.QtNetwork", "PySide6.QtPdf",
              "PySide6.QtQml", "PySide6.QtQuick"],
    noarchive=False,
    optimize=1,
)
a.binaries = [b for b in a.binaries if not b[0].lower().endswith("opengl32sw.dll")]
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="ZeroFigure_Setup",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,
    icon=str(ROOT / "assets" / "branding" / "zerofigure.ico"),
    version=str(ROOT / "build" / "setup_version_info.txt"),
    uac_admin=False,
)
