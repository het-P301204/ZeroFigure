"""Optional, reversible Windows Explorer integration (per-user, no administrator rights).

* Context menu on .pdf files: "Compress with ZeroFigure", "Protect with ZeroFigure",
  "Open with ZeroFigure" (HKCU\\Software\\Classes\\SystemFileAssociations\\.pdf\\shell).
* "Open with" registration: a ZeroFigure.PDF ProgID listed under .pdf\\OpenWithProgids.
  This makes ZeroFigure *available* for PDFs; it never changes the default PDF application.
  Changing the default is left to the user through Windows Settings → Default apps.
All keys live under HKCU and are removed by :func:`unregister_all` (also run by the uninstaller).
"""
from __future__ import annotations

import os
import sys

PROGID = "ZeroFigure.PDF"
MENU_KEYS = {
    "ZeroFigure.Compress": ("Compress with ZeroFigure", "--compress"),
    "ZeroFigure.Protect": ("Protect with ZeroFigure", "--protect"),
    "ZeroFigure.Open": ("Open with ZeroFigure", "--open"),
}
BASE = r"Software\Classes"


def executable() -> str:
    if getattr(sys, "frozen", False):
        return sys.executable
    # -P: never put the current folder (the PDF's folder, for Explorer verbs) on the import path
    return f'{sys.executable}" "-P" "-m" "zerofigure'


def _cmd(flag: str) -> str:
    exe = executable()
    return f'"{exe}" {flag} "%1"'


def _icon() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}",0'
    from zerofigure.app.paths import asset_path
    return str(asset_path("branding", "zerofigure.ico"))


def _set(root, path: str, name: str | None, value: str) -> None:
    import winreg
    with winreg.CreateKeyEx(root, path, 0, winreg.KEY_WRITE) as k:
        winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)


def _delete_tree(root, path: str) -> None:
    import winreg
    try:
        with winreg.OpenKey(root, path, 0, winreg.KEY_READ | winreg.KEY_WRITE) as k:
            while True:
                try:
                    sub = winreg.EnumKey(k, 0)
                except OSError:
                    break
                _delete_tree(root, path + "\\" + sub)
        winreg.DeleteKey(root, path)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def _notify_shell() -> None:
    try:
        import ctypes
        SHCNE_ASSOCCHANGED, SHCNF_IDLIST = 0x08000000, 0
        ctypes.windll.shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, None, None)
    except Exception:
        pass


def register_context_menu() -> bool:
    if os.name != "nt":
        return False
    import winreg
    root = winreg.HKEY_CURRENT_USER
    for key, (label, flag) in MENU_KEYS.items():
        path = rf"{BASE}\SystemFileAssociations\.pdf\shell\{key}"
        _set(root, path, None, label)
        _set(root, path, "Icon", _icon())
        _set(root, path + r"\command", None, _cmd(flag))
    _notify_shell()
    return True


def unregister_context_menu() -> None:
    if os.name != "nt":
        return
    import winreg
    for key in MENU_KEYS:
        _delete_tree(winreg.HKEY_CURRENT_USER, rf"{BASE}\SystemFileAssociations\.pdf\shell\{key}")
    _notify_shell()


def context_menu_registered() -> bool:
    if os.name != "nt":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{BASE}\SystemFileAssociations\.pdf\shell\ZeroFigure.Compress"):
            return True
    except OSError:
        return False


def register_open_with() -> bool:
    """Make ZeroFigure available in 'Open with' for PDFs without changing the default app."""
    if os.name != "nt":
        return False
    import winreg
    root = winreg.HKEY_CURRENT_USER
    _set(root, rf"{BASE}\{PROGID}", None, "PDF Document (ZeroFigure)")
    _set(root, rf"{BASE}\{PROGID}\DefaultIcon", None, _icon())
    _set(root, rf"{BASE}\{PROGID}\shell\open\command", None, _cmd("--open"))
    with winreg.CreateKeyEx(root, rf"{BASE}\.pdf\OpenWithProgids", 0, winreg.KEY_WRITE) as k:
        winreg.SetValueEx(k, PROGID, 0, winreg.REG_NONE, b"")
    _notify_shell()
    return True


def unregister_open_with() -> None:
    if os.name != "nt":
        return
    import winreg
    root = winreg.HKEY_CURRENT_USER
    try:
        with winreg.OpenKey(root, rf"{BASE}\.pdf\OpenWithProgids", 0, winreg.KEY_WRITE) as k:
            winreg.DeleteValue(k, PROGID)
    except OSError:
        pass
    _delete_tree(root, rf"{BASE}\{PROGID}")
    _notify_shell()


def open_with_registered() -> bool:
    if os.name != "nt":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{BASE}\{PROGID}"):
            return True
    except OSError:
        return False


def open_default_apps_settings() -> None:
    """Let the user choose the default PDF app themselves (we never change it)."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    QDesktopServices.openUrl(QUrl("ms-settings:defaultapps"))


def unregister_all() -> None:
    unregister_context_menu()
    unregister_open_with()
