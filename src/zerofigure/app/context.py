"""Application context: the shared services every screen uses.

UI code reaches services through :func:`ctx` instead of passing them through every
constructor.  Business logic never imports this module (it stays UI-independent).
"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:  # pragma: no cover
    from zerofigure.storage.history import History
    from zerofigure.storage.settings import Settings
    from zerofigure.themes.theme import ThemeManager
    from zerofigure.workers.jobs import JobManager
    from zerofigure.workers.render_service import RenderService


class AppContext:
    _instance: "AppContext | None" = None

    def __init__(self, settings: "Settings", history: "History", jobs: "JobManager", renderer: "RenderService",
                 theme: "ThemeManager"):
        self.settings = settings
        self.history = history
        self.jobs = jobs
        self.renderer = renderer
        self.theme = theme
        self.window = None
        self.passwords: dict[str, str] = {}  # session-only, in-memory document passwords (never persisted)
        AppContext._instance = self

    # convenience -------------------------------------------------------------------------
    def toast(self, title: str, message: str = "", severity: str = "info",
              action: tuple[str, Callable[[], None]] | None = None) -> None:
        if self.window is not None:
            self.window.toasts.show_toast(title, message, severity, action)

    def navigate(self, key: str, **kwargs) -> None:
        if self.window is not None:
            self.window.navigate(key, **kwargs)

    def password_for(self, path: str) -> str | None:
        return self.passwords.get(os.path.normcase(os.path.abspath(path)))

    def remember_password(self, path: str, pw: str | None) -> None:
        key = os.path.normcase(os.path.abspath(path))
        if pw:
            self.passwords[key] = pw
        else:
            self.passwords.pop(key, None)

    def output_dir_for(self, input_path: str) -> str:
        d = self.settings.get("output_dir") or ""
        mode = self.settings.get("save_mode", "") or ("folder" if d else "original")
        if mode == "folder" and d and os.path.isdir(d):
            return d
        return os.path.dirname(os.path.abspath(input_path))

    def output_path(self, input_path: str, op: str, ext: str = ".pdf", out_dir: str | None = None) -> str:
        from zerofigure.security.paths import derive_output_path
        return str(derive_output_path(input_path, self.settings.suffix(op), out_dir=out_dir or self.output_dir_for(input_path),
                                      ext=ext, pattern=self.settings.get("naming_pattern") or "{name}{suffix}"))


def ctx() -> AppContext:
    if AppContext._instance is None:
        raise RuntimeError("Application context not initialised")
    return AppContext._instance
