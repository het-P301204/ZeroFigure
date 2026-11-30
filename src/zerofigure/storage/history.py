"""Local processing history and the dashboard statistics derived from it.

Only non-sensitive information is recorded: tool, status, file names/paths (paths can be
disabled in Settings), sizes, durations and the compression mode.  Operation parameters are
never stored, so passwords cannot end up in the history database.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any

from zerofigure.storage.db import Database

SUCCESS_STATES = ("success", "warning")
COMPRESSION_OPS = ("compress",)
_EXTRA_KEYS = ("lossy", "original_kept", "target_met", "pages", "outputs", "verification")


@dataclass
class Stats:
    total_processed: int
    storage_saved: int
    average_compression: float | None
    successful: int
    failed: int
    compressions: int


class History:
    def __init__(self, db: Database, settings=None):
        self.db = db
        self.settings = settings

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("history_enabled", True)) if self.settings else True

    def record(self, *, op: str, tool: str, status: str, input_path: str | None, output_path: str | None,
               input_size: int = 0, output_size: int = 0, duration: float = 0.0, mode: str | None = None,
               message: str = "", extra: dict[str, Any] | None = None) -> None:
        if not self.enabled or status == "cancelled":
            return
        store_paths = bool(self.settings.get("history_store_paths", True)) if self.settings else True
        name = os.path.basename(input_path) if input_path else None
        safe_extra = {k: v for k, v in (extra or {}).items() if k in _EXTRA_KEYS}
        self.db.execute(
            "INSERT INTO operations(ts, op, tool, status, input_name, input_path, output_path, input_size, "
            "output_size, duration, mode, message, extra) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (time.time(), op, tool, status, name, input_path if store_paths else None,
             output_path if store_paths else (os.path.basename(output_path) if output_path else None),
             int(input_size or 0), int(output_size or 0), float(duration or 0), mode, (message or "")[:300],
             json.dumps(safe_extra)))

    def recent(self, limit: int = 50, offset: int = 0, search: str = "", tool: str = "") -> list[dict]:
        sql = "SELECT * FROM operations"
        where, args = [], []
        if search:
            where.append("(input_name LIKE ? OR output_path LIKE ? OR message LIKE ?)")
            like = f"%{search}%"
            args += [like, like, like]
        if tool:
            where.append("tool = ?")
            args.append(tool)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY ts DESC LIMIT ? OFFSET ?"
        args += [limit, offset]
        return [dict(r) for r in self.db.query(sql, tuple(args))]

    def recent_documents(self, limit: int = 6) -> list[dict]:
        rows = self.db.query(
            "SELECT input_name, input_path, MAX(ts) AS ts, COUNT(*) AS uses FROM operations "
            "WHERE input_name IS NOT NULL GROUP BY COALESCE(input_path, input_name) ORDER BY ts DESC LIMIT ?",
            (limit,))
        return [dict(r) for r in rows]

    def tool_usage(self, limit: int = 6) -> list[tuple[str, int]]:
        rows = self.db.query("SELECT tool, COUNT(*) AS n FROM operations GROUP BY tool ORDER BY n DESC LIMIT ?",
                             (limit,))
        return [(r["tool"], r["n"]) for r in rows]

    def daily_savings(self, days: int = 14) -> list[tuple[str, int]]:
        since = time.time() - days * 86400
        rows = self.db.query(
            "SELECT date(ts, 'unixepoch', 'localtime') AS d, SUM(input_size - output_size) AS saved FROM operations "
            "WHERE op IN ('compress') AND status IN ('success','warning') AND output_size > 0 AND output_size < input_size "
            "AND ts >= ? GROUP BY d ORDER BY d", (since,))
        return [(r["d"], int(r["saved"] or 0)) for r in rows]

    def stats(self) -> Stats:
        q = self.db.scalar
        total = q("SELECT COUNT(*) FROM operations WHERE status IN ('success','warning','kept_original')") or 0
        ok = q("SELECT COUNT(*) FROM operations WHERE status IN ('success','warning')") or 0
        failed = q("SELECT COUNT(*) FROM operations WHERE status = 'failed'") or 0
        saved = q("SELECT SUM(input_size - output_size) FROM operations WHERE op = 'compress' AND status IN "
                  "('success','warning') AND output_size > 0 AND output_size < input_size") or 0
        avg = q("SELECT AVG(1.0 - CAST(output_size AS REAL) / input_size) FROM operations WHERE op = 'compress' "
                "AND status IN ('success','warning') AND input_size > 0 AND output_size > 0")
        comps = q("SELECT COUNT(*) FROM operations WHERE op = 'compress' AND status IN ('success','warning')") or 0
        return Stats(int(total), int(saved), (float(avg) * 100.0) if avg is not None else None, int(ok), int(failed),
                     int(comps))

    def clear(self) -> None:
        self.db.execute("DELETE FROM operations")
        self.db.vacuum()

    def delete(self, row_id: int) -> None:
        self.db.execute("DELETE FROM operations WHERE id = ?", (row_id,))
        try:
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
