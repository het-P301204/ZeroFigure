"""Shell helpers: open a file with its default app, reveal it in Explorer.

No shell command strings are built from file names: files are opened through Qt's desktop
services, and folders/selection through ``SHOpenFolderAndSelectItems`` (ctypes).
"""
from __future__ import annotations

import os
import subprocess
import sys


def open_path(path: str) -> bool:
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    if not path or not os.path.exists(path):
        return False
    return QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(path)))


def reveal(path: str) -> bool:
    path = os.path.abspath(path)
    if os.name == "nt" and os.path.exists(path):
        try:
            import ctypes
            from ctypes import wintypes
            shell32 = ctypes.windll.shell32
            ole32 = ctypes.windll.ole32
            ole32.CoInitialize(None)
            shell32.ILCreateFromPathW.restype = ctypes.c_void_p
            shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
            pidl = shell32.ILCreateFromPathW(path)
            if pidl:
                shell32.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.DWORD]
                hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
                shell32.ILFree.argtypes = [ctypes.c_void_p]
                shell32.ILFree(pidl)
                if hr == 0:
                    return True
        except Exception:
            pass
    if sys.platform == "darwin" and os.path.exists(path):
        try:   # Finder: reveal and select. Argument list, never a shell string.
            subprocess.Popen(["/usr/bin/open", "-R", path], stdin=subprocess.DEVNULL,  # noqa: S603
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            pass
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    return open_path(folder)
