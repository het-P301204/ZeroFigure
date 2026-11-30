"""Typed application settings persisted in SQLite.

No passwords are ever stored here.  The only optional secret (a remembered certificate
password, off by default) is encrypted with Windows DPAPI via :mod:`zerofigure.security.secrets`.
"""
from __future__ import annotations

import json
import os
from typing import Any, Callable

from zerofigure.storage.db import Database

_CPU = os.cpu_count() or 4

DEFAULTS: dict[str, Any] = {
    "theme": "system",              # dark | light | system
    "motion": "system",             # full | reduced | minimal | system
    "default_mode": "balanced",
    "default_target_bytes": 10 * 1024 * 1024,
    "verify_level": "standard",     # quick | standard | thorough
    "save_mode": "original",        # original (next to the input) | folder (output_dir) | ask (Save As each run)
    "output_dir": "",               # used when save_mode == "folder"
    "naming_pattern": "{name}{suffix}",
    "suffixes": {
        "compress": "_compressed", "protect": "_protected", "unlock": "_unlocked",
        "redact": "_redacted", "optimize": "_optimized", "repair": "_repaired",
        "merge": "_merged", "organize": "_organized", "ocr": "_ocr", "watermark": "_watermarked",
        "metadata_clean": "_clean", "sign": "_signed", "pdfa": "_pdfa", "convert": "",
    },
    "parallel_workers": max(1, min(4, _CPU // 2)),
    "cpu_priority": "below_normal",
    "worker_memory_limit_mb": 4096,
    "task_timeout_min": 60,
    "temp_dir": "",
    "history_enabled": True,
    "history_store_paths": True,
    "ocr_languages": ["eng"],
    "notifications": True,
    "sidebar_collapsed": False,
    "open_folder_after": False,
    "confirm_maximum_mode": True,
    "show_splash": True,
    "lite_mode": None,              # None = decide once from the hardware; True/False = the user's choice
    "lite_mode_notice_shown": False,
    "window_geometry": "",
    "remember_cert_path": "",
}


class Settings:
    def __init__(self, db: Database):
        self.db = db
        self._cache: dict[str, Any] = {}
        self._listeners: list[Callable[[str, Any], None]] = []
        for row in db.query("SELECT key, value FROM settings"):
            try:
                self._cache[row["key"]] = json.loads(row["value"])
            except (ValueError, TypeError):
                continue

    def get(self, key: str, default: Any = None) -> Any:
        if key in self._cache:
            return self._cache[key]
        if key in DEFAULTS:
            v = DEFAULTS[key]
            return json.loads(json.dumps(v))  # defensive copy
        return default

    def set(self, key: str, value: Any) -> None:
        if self._cache.get(key, object()) == value:
            return
        self._cache[key] = value
        self.db.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))
        for cb in list(self._listeners):
            try:
                cb(key, value)
            except Exception:
                pass

    def suffix(self, op: str) -> str:
        sfx = self.get("suffixes") or {}
        return sfx.get(op, DEFAULTS["suffixes"].get(op, "_" + op))

    def on_change(self, cb: Callable[[str, Any], None]) -> None:
        self._listeners.append(cb)

    def reset(self) -> None:
        self.db.execute("DELETE FROM settings")
        self._cache.clear()
        for cb in list(self._listeners):
            try:
                cb("*", None)
            except Exception:
                pass
