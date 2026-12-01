"""Checks on the Windows installer script that are easy to break and hard to notice."""
from pathlib import Path

ISS = Path(__file__).resolve().parents[2] / "installer" / "ZeroFigure.iss"


def _section(text: str, name: str) -> str:
    out, inside = [], False
    for line in text.splitlines():
        if line.startswith("["):
            inside = line.strip() == f"[{name}]"
            continue
        if inside and line.strip() and not line.lstrip().startswith(";"):
            out.append(line)
    return "\n".join(out)


def test_upgrade_clears_the_old_bundled_runtime():
    """An upgrade must not leave files from the previous build behind (an old library would still be reported
    by vulnerability scanners and could be imported)."""
    text = ISS.read_text(encoding="utf-8")
    assert 'Type: filesandordirs; Name: "{app}\\_internal"' in _section(text, "InstallDelete")


def test_install_delete_never_touches_user_data():
    text = ISS.read_text(encoding="utf-8")
    for line in _section(text, "InstallDelete").splitlines():
        assert "{app}\\_internal" in line
        assert "appdata" not in line.lower() and "\\data" not in line.lower()
