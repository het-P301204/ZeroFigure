"""Compute the minimal set of DLLs tesseract.exe needs (recursive PE import walk), used by the build
to bundle OCR without the training tools' dependencies."""
from __future__ import annotations

import sys
from pathlib import Path

import pefile


def closure(folder: Path, exe: str = "tesseract.exe") -> list[str]:
    local = {p.name.lower(): p for p in folder.glob("*.dll")}
    todo, seen = [folder / exe], set()
    while todo:
        f = todo.pop()
        if f.name.lower() in seen:
            continue
        seen.add(f.name.lower())
        pe = pefile.PE(str(f), fast_load=True)
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                                               pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"]])
        for attr in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT"):
            for entry in getattr(pe, attr, []):
                name = entry.dll.decode("ascii", "ignore").lower()
                if name in local and name not in seen:
                    todo.append(local[name])
        pe.close()
    return sorted(n for n in seen if n.endswith(".dll"))


if __name__ == "__main__":
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else r"C:\Program Files\Tesseract-OCR")
    dlls = closure(folder)
    size = sum((folder / d).stat().st_size for d in dlls)
    print(f"{len(dlls)} DLLs, {size / 1048576:.1f} MB")
    print("\n".join(dlls))
