"""Create dist/ZeroFigure_Portable.zip from the one-folder build.

The portable edition contains ``portable.flag`` next to the executable, which makes ZeroFigure
keep settings, history, logs and temporary files in a ``data`` folder beside it.
"""
from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "dist" / "ZeroFigure"
OUT = ROOT / "dist" / "ZeroFigure_Portable.zip"


def main() -> int:
    if not (SRC / "ZeroFigure.exe").exists():
        print("dist/ZeroFigure not found - build the one-folder version first", file=sys.stderr)
        return 1
    if OUT.exists():
        OUT.unlink()
    extras = {
        "portable.flag": "ZeroFigure portable edition: data is stored in the 'data' folder next to ZeroFigure.exe.\n",
        "README-PORTABLE.txt": ("ZeroFigure portable\n===================\n\nRun ZeroFigure.exe. No installation or "
                                "administrator rights needed.\nSettings, history and temporary files are kept in "
                                "the 'data' folder next to the executable.\nDelete the folder to remove everything.\n"),
    }
    with zipfile.ZipFile(OUT, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted(SRC.rglob("*")):
            if f.is_file():
                z.write(f, Path("ZeroFigure") / f.relative_to(SRC))
        for name, text in extras.items():
            z.writestr(f"ZeroFigure/{name}", text)
        for doc in ("LICENSE", "THIRD_PARTY_NOTICES.md", "USER_GUIDE.md", "PRIVACY_POLICY.md", "TERMS_OF_USE.md"):
            z.write(ROOT / doc, f"ZeroFigure/{doc if doc != 'LICENSE' else 'LICENSE.txt'}")
    print(f"{OUT} {OUT.stat().st_size / 1048576:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
