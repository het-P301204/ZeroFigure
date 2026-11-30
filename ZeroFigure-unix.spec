# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build definition for macOS (ZeroFigure.app) and Linux (one-folder ZeroFigure/).

Run through scripts/build_macos.sh or scripts/build_linux.sh (or the GitHub Actions workflows),
which prepare build/bundle (licences) and, on macOS, build/ZeroFigure.icns first.
"""
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH)
BUNDLE_DIR = ROOT / "build" / "bundle"   # not "BUNDLE": that name is PyInstaller's .app builder
sys.path.insert(0, str(ROOT / "src"))
from zerofigure import __version__  # noqa: E402

datas = [
    (str(ROOT / "assets"), "assets"),
    (str(ROOT / "LICENSE"), "."),
    (str(ROOT / "THIRD_PARTY_NOTICES.md"), "."),
    (str(ROOT / "USER_GUIDE.md"), "."),
    (str(ROOT / "README.md"), "."),
    (str(ROOT / "PRIVACY_POLICY.md"), "."),
    (str(ROOT / "TERMS_OF_USE.md"), "."),
    (str(ROOT / "SECURITY.md"), "."),
]
if (BUNDLE_DIR / "licenses").is_dir():
    datas.append((str(BUNDLE_DIR / "licenses"), "licenses"))


def _package_modules(pkg_dir: Path, prefix: str) -> list:
    """Task modules are imported by name from the registry at runtime; list them all explicitly."""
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
pyz = PYZ(a.pure)

exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ZeroFigure", debug=False,
          bootloader_ignore_signals=False, strip=False, upx=False, console=False,
          argv_emulation=False, target_arch=None, codesign_identity=None, entitlements_file=None)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="ZeroFigure")

# Linux: the one-folder build above is the product. macOS: wrap it in ZeroFigure.app.
if sys.platform == "darwin":

    icns = ROOT / "build" / "ZeroFigure.icns"
    app = BUNDLE(
        coll,
        name="ZeroFigure.app",
        icon=str(icns) if icns.exists() else None,
        bundle_identifier="com.hetpatel.zerofigure",
        version=__version__,
        info_plist={
            "CFBundleName": "ZeroFigure",
            "CFBundleDisplayName": "ZeroFigure",
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            "NSHumanReadableCopyright": "(c) 2026 Het Patel. Free software under the GNU AGPL-3.0.",
            "LSMinimumSystemVersion": "12.0",
            "LSApplicationCategoryType": "public.app-category.productivity",
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,   # follow light/dark mode
            # Appear in Finder's "Open With" for PDFs without taking over the default PDF app.
            "CFBundleDocumentTypes": [{
                "CFBundleTypeName": "PDF document",
                "CFBundleTypeRole": "Editor",
                "LSHandlerRank": "Alternate",
                "LSItemContentTypes": ["com.adobe.pdf"],
            }],
        },
    )
