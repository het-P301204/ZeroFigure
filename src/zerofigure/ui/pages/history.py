"""Processing history: searchable local log, export, delete and privacy controls."""
from __future__ import annotations

import csv
import datetime as dt
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QStackedWidget, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from zerofigure.app.context import ctx
from zerofigure.components.cards import Card, SettingRow
from zerofigure.components.controls import Button, STATUS_TEXT, Text, Toggle
from zerofigure.components.feedback import EmptyState, confirm
from zerofigure.components.inputs import ComboBox, SearchField
from zerofigure.themes.theme import qcolor, theme
from zerofigure.ui.nav import ALL
from zerofigure.ui.pages.base import Page
from zerofigure.utils.fmt import human_duration, human_size, percent_saved
from zerofigure.utils.winshell import open_path, reveal

COLS = ["When", "Tool", "File", "Status", "Original", "Result", "Saved", "Duration"]


class HistoryPage(Page):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, "Processing History", "A local log of what you processed. Passwords and document "
                         "contents are never recorded.", "history")
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.search = SearchField("Search file names and messages")
        self.search.textChanged.connect(lambda _t: self.refresh())
        bar.addWidget(self.search, 2)
        self.tool = ComboBox(["All tools"] + [it.label for k, it in ALL.items() if k not in ("dashboard", "history",
                                                                                           "settings", "about")],
                             data=[""] + [k for k in ALL if k not in ("dashboard", "history", "settings", "about")])
        self.tool.currentIndexChanged.connect(lambda _i: self.refresh())
        bar.addWidget(self.tool, 1)
        bar.addStretch(1)
        self.export_btn = Button("Export CSV", "download", "ghost")
        self.export_btn.clicked.connect(self.export)
        self.clear_btn = Button("Clear history", "trash", "danger")
        self.clear_btn.clicked.connect(self.clear)
        bar.addWidget(self.export_btn)
        bar.addWidget(self.clear_btn)
        self.body_layout.addLayout(bar)
        self.stack = QStackedWidget()
        card = Card(padding=10)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setDefaultSectionSize(38)
        hh = self.table.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for i in range(4, len(COLS)):   # numeric columns are right-aligned, so are their headers
            self.table.horizontalHeaderItem(i).setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        for i in range(len(COLS)):
            hh.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.doubleClicked.connect(self._open_row)
        card.lay.addWidget(self.table)
        row = QHBoxLayout()
        self.count = Text("", "caption", "text_3")
        row.addWidget(self.count)
        row.addStretch(1)
        self.show_btn = Button("Show in folder", "folder", "ghost", small=True)
        self.show_btn.clicked.connect(self._reveal)
        self.del_btn = Button("Delete entry", "trash", "ghost", small=True)
        self.del_btn.clicked.connect(self._delete)
        row.addWidget(self.show_btn)
        row.addWidget(self.del_btn)
        card.lay.addLayout(row)
        self.stack.addWidget(card)
        self.empty = EmptyState("No history yet", "Operations you run will be listed here. History stays on this computer.",
                                "history")
        self.stack.addWidget(self.empty)
        self.body_layout.addWidget(self.stack, 1)
        privacy = Card(padding=14)
        self.enabled = Toggle(bool(ctx().settings.get("history_enabled", True)))
        self.enabled.toggled.connect(lambda v: (ctx().settings.set("history_enabled", v), self.refresh()))
        privacy.lay.addWidget(SettingRow("Keep processing history", "Turn off to stop recording new operations. "
                                         "Dashboard statistics are derived from this history.", self.enabled))
        self.paths = Toggle(bool(ctx().settings.get("history_store_paths", True)))
        self.paths.toggled.connect(lambda v: ctx().settings.set("history_store_paths", v))
        privacy.lay.addWidget(SettingRow("Remember full file paths", "When off, only file names are stored.", self.paths))
        self.body_layout.addWidget(privacy)
        self.rows: list[dict] = []
        ctx().jobs.taskFinished.connect(lambda *_: self.isVisible() and self.refresh())

    def on_enter(self, **kwargs) -> None:
        self.enabled.setChecked(bool(ctx().settings.get("history_enabled", True)))
        self.refresh()

    def refresh(self) -> None:
        self.rows = ctx().history.recent(1000, search=self.search.text().strip(), tool=self.tool.currentData() or "")
        self.table.setRowCount(len(self.rows))
        pal = theme().p
        for r, row in enumerate(self.rows):
            when = dt.datetime.fromtimestamp(row["ts"]).strftime("%d %b %Y %H:%M")
            tool = ALL.get(row["tool"]).label if row["tool"] in ALL else row["tool"]
            insz, outsz = row.get("input_size") or 0, row.get("output_size") or 0
            saved = f"{percent_saved(insz, outsz):.1f}%" if row["op"] == "compress" and insz and outsz else ""
            vals = [when, tool, row.get("input_name") or "—", STATUS_TEXT.get(row["status"], row["status"]),
                    human_size(insz) if insz else "", human_size(outsz) if outsz else "", saved,
                    human_duration(row.get("duration") or 0)]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 3:
                    it.setForeground(qcolor({"success": pal.success, "warning": pal.warning, "failed": pal.error}.get(
                        row["status"], pal.text_2)))
                    it.setToolTip(row.get("message") or "")
                if c == 2:
                    it.setToolTip(row.get("input_path") or row.get("input_name") or "")
                if c >= 4:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(r, c, it)
        self.count.setText(f"{len(self.rows)} entr{'y' if len(self.rows) == 1 else 'ies'}"
                           + ("" if ctx().settings.get("history_enabled", True) else " · recording is off"))
        self.stack.setCurrentIndex(0 if self.rows else 1)

    def _current(self) -> dict | None:
        r = self.table.currentRow()
        return self.rows[r] if 0 <= r < len(self.rows) else None

    def _open_row(self, *_):
        row = self._current()
        if row and row.get("output_path") and os.path.exists(row["output_path"]):
            open_path(row["output_path"])

    def _reveal(self) -> None:
        row = self._current()
        if not row:
            return
        p = row.get("output_path") or row.get("input_path")
        if p and os.path.exists(p):
            reveal(p)
        else:
            ctx().toast("File not found", "It may have been moved or deleted.", "info")

    def _delete(self) -> None:
        row = self._current()
        if row:
            ctx().history.delete(row["id"])
            self.refresh()

    def clear(self) -> None:
        def go(ok):
            if ok:
                ctx().history.clear()
                self.refresh()
                ctx().toast("History cleared", "", "success")
        confirm(self.window(), "Clear all history?", "This deletes the local processing log and resets dashboard "
                "statistics. Files are not affected.", confirm_text="Clear history", danger=True, icon="trash",
                on_result=go)

    def export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self.window(), "Export history", os.path.expanduser("~/zerofigure_history.csv"),
                                              "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["timestamp", "tool", "operation", "status", "input", "output", "input_bytes", "output_bytes",
                        "duration_s", "mode", "message"])
            for row in ctx().history.recent(100000):
                w.writerow([dt.datetime.fromtimestamp(row["ts"]).isoformat(timespec="seconds"), row["tool"], row["op"],
                            row["status"], row.get("input_path") or row.get("input_name"), row.get("output_path"),
                            row.get("input_size"), row.get("output_size"), row.get("duration"), row.get("mode"),
                            row.get("message")])
        ctx().toast("History exported", os.path.basename(path), "success", ("Show", lambda: reveal(path)))


QVBoxLayout  # noqa
