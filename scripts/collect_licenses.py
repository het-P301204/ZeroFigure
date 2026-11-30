"""Collect licence files of every bundled Python distribution into build/bundle/licenses.

Run by the build script so the shipped licence set always matches the frozen dependencies.
"""
from __future__ import annotations

import shutil
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "bundle" / "licenses"
RUNTIME = ["PySide6_Essentials", "shiboken6", "pymupdf", "pikepdf", "pyHanko", "pyhanko-certvalidator", "cryptography",
           "cffi", "pycparser", "asn1crypto", "oscrypto", "numpy", "pillow", "lxml", "tzlocal", "tzdata", "uritools",
           "certifi", "psutil", "pyinstaller"]


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    for f in (ROOT / "licenses").glob("*.txt"):
        shutil.copy2(f, OUT / f.name)
    shutil.copy2(ROOT / "LICENSE", OUT / "ZeroFigure-LICENSE.txt")
    lines = []
    for name in RUNTIME:
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            print(f"missing: {name}", file=sys.stderr)
            continue
        target = OUT / "python" / f"{dist.metadata['Name']}-{dist.version}"
        target.mkdir(parents=True, exist_ok=True)
        n = 0
        for f in dist.files or []:
            fn = str(f).replace("\\", "/")
            base = fn.rsplit("/", 1)[-1].upper()
            if ".dist-info/" in fn and any(k in base for k in ("LICEN", "COPYING", "NOTICE", "AUTHORS")):
                src = Path(dist.locate_file(f))
                if src.is_file():
                    rel = fn.split(".dist-info/", 1)[1].replace("/", "_")
                    shutil.copy2(src, target / rel)
                    n += 1
        lic = dist.metadata.get("License-Expression") or dist.metadata.get("License") or ""
        lines.append(f"{dist.metadata['Name']} {dist.version}: {lic.splitlines()[0] if lic else 'see files'} ({n} file(s))")
    (OUT / "python" / "INDEX.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
