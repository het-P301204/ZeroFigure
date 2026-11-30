"""SQLite connection management (local preferences and processing history)."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS operations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL    NOT NULL,
    op          TEXT    NOT NULL,
    tool        TEXT    NOT NULL,
    status      TEXT    NOT NULL,
    input_name  TEXT,
    input_path  TEXT,
    output_path TEXT,
    input_size  INTEGER DEFAULT 0,
    output_size INTEGER DEFAULT 0,
    duration    REAL    DEFAULT 0,
    mode        TEXT,
    message     TEXT,
    extra       TEXT
);
CREATE INDEX IF NOT EXISTS idx_operations_ts ON operations(ts DESC);
CREATE INDEX IF NOT EXISTS idx_operations_tool ON operations(tool);
"""


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=5)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            # Deleted history rows (file names, folders) are overwritten on disk, not just unlinked.
            self._conn.execute("PRAGMA secure_delete=ON")
            self._conn.executescript(SCHEMA)

    def execute(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, args)

    def query(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, args).fetchall())

    def scalar(self, sql: str, args: tuple = ()):
        with self._lock:
            row = self._conn.execute(sql, args).fetchone()
            return None if row is None else row[0]

    def vacuum(self) -> None:
        with self._lock:
            try:
                self._conn.execute("VACUUM")
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")   # old pages must not linger in the WAL
            except sqlite3.Error:
                pass

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
