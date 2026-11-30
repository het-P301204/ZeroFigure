"""Prepare build/bundle: minimal Tesseract runtime, licence set and Windows version resource."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

BUNDLE = ROOT / "build" / "bundle"
TESS_SRC = Path(r"C:\Program Files\Tesseract-OCR")
CONFIGS = ["tsv", "txt", "pdf", "hocr", "quiet", "alto", "page"]


def tesseract() -> None:
    dst = BUNDLE / "tesseract"
    if dst.exists():
        shutil.rmtree(dst)
    if not (TESS_SRC / "tesseract.exe").exists():
        print("Tesseract not found — OCR will be unavailable in this build", file=sys.stderr)
        return
    from tesseract_deps import closure
    (dst / "tessdata" / "configs").mkdir(parents=True)
    shutil.copy2(TESS_SRC / "tesseract.exe", dst / "tesseract.exe")
    for dll in closure(TESS_SRC):
        shutil.copy2(TESS_SRC / dll, dst / dll)
    for lang in ("eng", "osd"):
        shutil.copy2(TESS_SRC / "tessdata" / f"{lang}.traineddata", dst / "tessdata" / f"{lang}.traineddata")
    for c in CONFIGS:
        src = TESS_SRC / "tessdata" / "configs" / c
        if src.exists():
            shutil.copy2(src, dst / "tessdata" / "configs" / c)
    if (TESS_SRC / "tessdata" / "pdf.ttf").exists():
        shutil.copy2(TESS_SRC / "tessdata" / "pdf.ttf", dst / "tessdata" / "pdf.ttf")
    shutil.copy2(TESS_SRC / "doc" / "LICENSE", dst / "LICENSE-tesseract.txt")
    (dst / "README.txt").write_text(
        "Tesseract OCR 5 (UB Mannheim Windows build), Apache-2.0. Only tesseract.exe, the DLLs it links against "
        "and the English + orientation language data are included. Bundled DLL licences: see licenses folder.\n",
        encoding="utf-8")
    size = sum(f.stat().st_size for f in dst.rglob("*") if f.is_file())
    print(f"tesseract runtime: {size / 1048576:.1f} MB")


def version_file() -> None:
    _write_version("version_info.txt", "ZeroFigure", "ZeroFigure.exe", None)
    _write_version("setup_version_info.txt", "ZeroFigure Setup", "ZeroFigure_Setup.exe", "ZeroFigure Setup")


def _write_version(filename: str, internal: str, original: str, description: str | None) -> None:
    from zerofigure import TAGLINE, __version__
    parts = (__version__.split(".") + ["0", "0", "0"])[:4]
    tup = ", ".join(str(int(p)) for p in parts)
    desc = description or f"ZeroFigure — {TAGLINE}"
    text = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(filevers=({tup}), prodvers=({tup}), mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
                    subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'ZeroFigure'),
      StringStruct('FileDescription', '{desc}'),
      StringStruct('FileVersion', '{__version__}'),
      StringStruct('InternalName', '{internal}'),
      StringStruct('LegalCopyright', 'ZeroFigure contributors. AGPL-3.0-or-later.'),
      StringStruct('OriginalFilename', '{original}'),
      StringStruct('ProductName', 'ZeroFigure'),
      StringStruct('ProductVersion', '{__version__}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    (ROOT / "build").mkdir(exist_ok=True)
    (ROOT / "build" / filename).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    BUNDLE.mkdir(parents=True, exist_ok=True)
    tesseract()
    version_file()
    print("bundle prepared")
