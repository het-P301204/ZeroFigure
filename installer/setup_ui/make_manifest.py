"""Write build/installer_core/manifest.json: the real file count and size the setup UI uses for progress."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))


def main() -> int:
    from zerofigure import __version__
    app = ROOT / "dist" / "ZeroFigure"
    files = [f for f in app.rglob("*") if f.is_file()]
    extras = [ROOT / n for n in ("LICENSE", "THIRD_PARTY_NOTICES.md", "USER_GUIDE.md", "PRIVACY_POLICY.md", "TERMS_OF_USE.md")]
    size = sum(f.stat().st_size for f in files + extras)
    out = ROOT / "build" / "installer_core"
    out.mkdir(parents=True, exist_ok=True)
    data = {"version": __version__, "files": len(files) + len(extras), "size": size}
    (out / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
    print(data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
