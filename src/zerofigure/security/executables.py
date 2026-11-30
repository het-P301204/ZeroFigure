"""Locating and starting helper programs (Tesseract, LibreOffice, veraPDF) safely.

Windows searches the *current directory* before PATH, and Explorer starts file-association
launches in the document's folder. A downloaded archive could therefore plant ``tesseract.bat``
or ``verapdf.bat`` next to a PDF. To rule that out:

* :func:`harden_process` (called at start-up of the app and of every worker) disables the
  current-directory lookup and moves the working directory to ZeroFigure's own data folder;
* :func:`trusted_which` only accepts programs installed under admin- or user-owned program
  locations, never the document's folder, the drive root or other shared, writable places.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def harden_process() -> None:
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    try:
        from zerofigure.app.paths import data_dir
        os.chdir(str(data_dir()))
    except Exception:
        pass


def child_env(base: dict | None = None) -> dict:
    """Environment for system helper programs (Tesseract, LibreOffice, veraPDF).

    A frozen (PyInstaller) app points LD_LIBRARY_PATH / DYLD_* at its own bundled libraries; a system
    program started with that environment loads the app's copies instead of its own and can fail or
    crash (seen with Tesseract on Kali and Ubuntu). Restore the values the user's session had."""
    env = dict(os.environ if base is None else base)
    for var in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH"):
        orig = env.pop(var + "_ORIG", None)        # PyInstaller saves the pre-launch value here
        if getattr(sys, "frozen", False) or orig is not None:
            if orig:
                env[var] = orig
            else:
                env.pop(var, None)
    for var in ("PYTHONPATH", "PYTHONHOME", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH"):
        env.pop(var, None)
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    return env


def _norm(p: str | os.PathLike) -> str:
    return os.path.normcase(os.path.realpath(str(p)))


def trusted_roots() -> list[str]:
    roots: list[str] = []
    if os.name == "nt":
        for env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "SystemRoot"):
            v = os.environ.get(env)
            if v:
                roots.append(v)
        local = os.environ.get("LOCALAPPDATA")
        if local:
            roots.append(os.path.join(local, "Programs"))
        home = os.environ.get("USERPROFILE")
        if home:   # per-user installs that only this user can write (e.g. %USERPROFILE%\veraPDF)
            roots += [os.path.join(home, "veraPDF"), os.path.join(home, "verapdf")]
    else:
        roots += ["/usr/bin", "/usr/local", "/opt/homebrew", "/opt/local", "/Applications",
                  str(Path.home() / "Applications"), "/usr/lib", "/usr/share", "/snap/bin"]
    try:
        from zerofigure.app.paths import resource_root
        roots.append(str(resource_root()))
    except Exception:
        pass
    return [_norm(r) for r in roots if r]


def is_trusted(path: str | os.PathLike | None) -> bool:
    if not path:
        return False
    p = str(path)
    if not os.path.isabs(p) or not os.path.isfile(p):
        return False
    real = _norm(p)
    for root in trusted_roots():
        if real == root or real.startswith(root.rstrip("\\/") + os.sep):
            return True
    return False


def trusted_which(*names: str) -> str | None:
    """``shutil.which`` restricted to trusted install locations (the current directory never counts)."""
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    for name in names:
        found = shutil.which(name)
        if found and is_trusted(found):
            return found
    return None


def first_trusted(candidates) -> str | None:
    for c in candidates:
        try:
            if is_trusted(c):
                return str(c)
        except OSError:
            continue
    return None


IS_MAC = sys.platform == "darwin"
