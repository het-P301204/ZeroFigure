"""Dashboard - real statistics from local history, quick drop area, recent activity, privacy."""
from __future__ import annotations

import datetime as dt
import os

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QPen
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from zerofigure.app.context import ctx
from zerofigure.components.base import Interactive, focus_ring, painter
from zerofigure.components.cards import Card, StatCard
from zerofigure.components.charts import BarChart
from zerofigure.components.controls import Badge, Button, ElidedText, STATUS_KIND, STATUS_TEXT, Text
from zerofigure.components.feedback import EmptyState, confirm
from zerofigure.components.files import DropZone, PDF_EXT
from zerofigure.components.icons import paint_icon
from zerofigure.motion.engine import stagger_fade
from zerofigure.themes.theme import mix, qcolor, theme, with_alpha
from zerofigure.themes.tokens import Font, Radius
from zerofigure.ui.nav import ALL
from zerofigure.ui.pages.base import Page
from zerofigure.utils.fmt import human_size
from zerofigure.utils.winshell import reveal

DEFAULT_TOOLS = ["compress", "batch", "merge", "protect", "ocr", "redact"]


def ago(ts: float) -> str:
    d = dt.datetime.now() - dt.datetime.fromtimestamp(ts)
    s = d.total_seconds()
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    if s < 86400 * 7:
        return f"{int(s // 86400)} d ago"
    return dt.datetime.fromtimestamp(ts).strftime("%d %b %Y")


class ToolTile(Interactive):
    clicked = Signal(str)

    def __init__(self, key: str, parent: QWidget | None = None, uses: int = 0):
        super().__init__(parent)
        self.key = key
        self.item = ALL[key]
        self.uses = uses
        self.setMinimumHeight(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(self.item.label)
        self.setToolTip(self.item.description)

    def activate(self) -> None:
        self.clicked.emit(self.key)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        h = self.hover.value
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(mix(pal.border, pal.border_strong, h), 1))
        p.setBrush(mix(qcolor(pal.surface), qcolor(pal.surface_2), h * 0.8))
        p.drawRoundedRect(r, 14, 14)
        focus_ring(p, r, 14, self.focus_amt.value)
        ir = QRectF(r.left() + 12, r.center().y() - 17, 34, 34)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(mix(qcolor(pal.accent_soft), with_alpha(pal.accent, 0.2), h))
        p.drawRoundedRect(ir, 10, 10)
        paint_icon(p, self.item.icon, ir.adjusted(8, 8, -8, -8), qcolor(pal.accent_fg), 1.8)
        from PySide6.QtGui import QFontMetrics
        p.setPen(qcolor(pal.text))
        f1 = theme().font(Font.BODY, Font.SEMIBOLD)
        p.setFont(f1)
        x = ir.right() + 12
        avail = int(r.width() - x - 30)
        p.drawText(QRectF(x, r.top() + 12, avail, 20), Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(f1).elidedText(self.item.label, Qt.TextElideMode.ElideRight, avail))
        p.setPen(qcolor(pal.text_3))
        f2 = theme().font(Font.CAPTION)
        p.setFont(f2)
        sub = f"Used {self.uses}×" if self.uses else self.item.description
        p.drawText(QRectF(x, r.top() + 32, avail, 18), Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(f2).elidedText(sub, Qt.TextElideMode.ElideRight, avail))
        p.save()
        p.translate(4 * h, 0)
        paint_icon(p, "arrow-right", QRectF(r.right() - 26, r.center().y() - 7, 14, 14), mix(pal.text_3, pal.accent_fg, h), 2)
        p.restore()


class ActivityRow(QWidget):
    def __init__(self, row: dict, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 6, 4, 6)
        lay.setSpacing(10)
        item = ALL.get(row.get("tool") or "", None)
        from zerofigure.components.cards import IconTile
        lay.addWidget(IconTile(item.icon if item else "file", self, 30,
                               "error" if row["status"] == "failed" else "accent"))
        texts = QVBoxLayout()
        texts.setSpacing(1)
        name = ElidedText(row.get("input_name") or "-", "small", "text", mode=Qt.TextElideMode.ElideMiddle)
        name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        texts.addWidget(name)
        sub = f"{item.label if item else row.get('tool')} · {ago(row['ts'])}"
        texts.addWidget(Text(sub, "caption", "text_3"))
        lay.addLayout(texts, 1)
        saved = ""
        if row.get("op") == "compress" and row.get("output_size") and row["output_size"] < row.get("input_size", 0):
            pct = (1 - row["output_size"] / row["input_size"]) * 100
            saved = f"−{pct:.0f}%"
        if saved:
            lay.addWidget(Text(saved, "small", "accent_fg", tabular=True))
        lay.addWidget(Badge(STATUS_TEXT.get(row["status"], row["status"]), STATUS_KIND.get(row["status"], "neutral")))
        out = row.get("output_path")
        if out and os.path.exists(out):
            from zerofigure.components.controls import IconButton
            b = IconButton("folder", "Show in folder", self, size=28, icon_size=15)
            b.clicked.connect(lambda: reveal(out))
            lay.addWidget(b)


class DashboardPage(Page):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, "Dashboard", "Private, offline PDF workspace - nothing leaves this computer.",
                         "dashboard", scroll=True)
        c = ctx()
        stats = QGridLayout()
        stats.setSpacing(16)
        self.s_processed = StatCard("PDFs processed", "file")
        self.s_saved = StatCard("Storage saved", "drive", formatter=lambda v: human_size(v))
        self.s_avg = StatCard("Average compression", "percent", formatter=lambda v: f"{v:.1f}%")
        self.s_ok = StatCard("Successful operations", "success")
        for i, w in enumerate((self.s_processed, self.s_saved, self.s_avg, self.s_ok)):
            stats.addWidget(w, 0, i)
        self.body_layout.addLayout(stats)
        self.stats_grid = stats
        self._narrow: bool | None = None
        mid = QHBoxLayout()
        self.mid_row = mid
        mid.setSpacing(16)
        drop_card = Card(padding=14)
        self.drop = DropZone(drop_card, exts=PDF_EXT, title="Drop PDFs to compress",
                             subtitle="One file opens Compress · several files or folders open Batch")
        self.drop.setMinimumHeight(230)
        self.drop.files_dropped.connect(lambda files: c.window.open_files(files))
        drop_card.lay.addWidget(self.drop)
        mid.addWidget(drop_card, 3)
        tools_card = Card(padding=18)
        tools_card.lay.addWidget(Text("Quick access", "card", "text"))
        self.tools_grid = QGridLayout()
        self.tools_grid.setSpacing(10)
        tools_card.lay.addLayout(self.tools_grid)
        tools_card.lay.addStretch(1)
        mid.addWidget(tools_card, 2)
        self.body_layout.addLayout(mid)
        low = QHBoxLayout()
        self.low_row = low
        low.setSpacing(16)
        self.chart_card = Card(padding=18)
        hh = QHBoxLayout()
        hh.addWidget(Text("Storage saved · last 14 days", "card", "text"))
        hh.addStretch(1)
        self.chart_total = Text("", "small", "text_2", tabular=True)
        hh.addWidget(self.chart_total)
        self.chart_card.lay.addLayout(hh)
        self.chart = BarChart(self.chart_card)
        self.chart_empty = EmptyState("No compression yet", "Savings appear here after your first compression.",
                                      "documents", compact=True)
        self.chart_card.lay.addWidget(self.chart, 1)
        self.chart_card.lay.addWidget(self.chart_empty, 1)
        low.addWidget(self.chart_card, 3)
        self.activity_card = Card(padding=18)
        ah = QHBoxLayout()
        ah.addWidget(Text("Recent activity", "card", "text"))
        ah.addStretch(1)
        all_btn = Button("View all", "arrow-right", "ghost", small=True, icon_right=True)
        all_btn.clicked.connect(lambda: c.navigate("history"))
        ah.addWidget(all_btn)
        self.activity_card.lay.addLayout(ah)
        self.activity_list = QVBoxLayout()
        self.activity_list.setSpacing(0)
        self.activity_card.lay.addLayout(self.activity_list)
        self.activity_card.lay.addStretch(1)
        low.addWidget(self.activity_card, 2)
        self.body_layout.addLayout(low)
        privacy = Card(padding=18)
        pl = QHBoxLayout()
        pl.setSpacing(28)
        for icon, title, sub in (("shield-check", "Local processing", "Every operation runs on this PC"),
                                 ("cpu", "Isolated workers", "Documents are parsed in sandboxed processes"),
                                 ("eye-off", "No telemetry", "No accounts, analytics or network access")):
            col = QHBoxLayout()
            col.setSpacing(10)
            from zerofigure.components.cards import IconTile
            col.addWidget(IconTile(icon, privacy, 34))
            tl = QVBoxLayout()
            tl.setSpacing(1)
            tl.addWidget(Text(title, "body_medium", "text"))
            sub_lbl = Text(sub, "caption", "text_2", wrap=True)   # wraps instead of widening the page
            sub_lbl.setMinimumWidth(120)
            tl.addWidget(sub_lbl)
            tl.addStretch(1)
            col.addLayout(tl, 1)
            pl.addLayout(col, 1)
        self.history_state = Text("", "caption", "text_3")
        pl.addWidget(self.history_state)
        clear_btn = Button("Clear history", "trash", "ghost", small=True)
        clear_btn.clicked.connect(self._clear_history)
        pl.addWidget(clear_btn)
        privacy.lay.addLayout(pl)
        self.privacy_row = pl
        self.body_layout.addWidget(privacy)
        self.body_layout.addStretch(1)
        self._entered = False
        c.jobs.taskFinished.connect(lambda *_: self.refresh(animate=True) if self.isVisible() else None)

    # ------------------------------------------------------------------ responsive layout
    NARROW_BELOW = 900      # page width (logical px) under which cards stack instead of sitting side by side

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._reflow()

    def _reflow(self) -> None:
        from PySide6.QtWidgets import QBoxLayout
        narrow = self.width() < self.NARROW_BELOW
        if narrow == self._narrow:
            return
        self._narrow = narrow
        cards = (self.s_processed, self.s_saved, self.s_avg, self.s_ok)
        for w in cards:
            self.stats_grid.removeWidget(w)
        for i, w in enumerate(cards):
            self.stats_grid.addWidget(w, *((i // 2, i % 2) if narrow else (0, i)))
        d = QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
        for row in (self.mid_row, self.low_row, self.privacy_row):
            row.setDirection(d)

    def on_enter(self, **kwargs) -> None:
        first = not self._entered
        self.refresh(animate=first)
        if first:
            self._entered = True
            stagger_fade([self.s_processed, self.s_saved, self.s_avg, self.s_ok], step=50)

    def refresh(self, animate: bool = False) -> None:
        h = ctx().history
        s = h.stats()
        has = s.total_processed > 0
        self.s_processed.set_value(s.total_processed if has else None,
                                   f"{s.compressions} compressions" if has else "No documents processed yet", animate)
        self.s_saved.set_value(s.storage_saved if s.compressions else None,
                               "Across all compressions" if s.compressions else "Compress a PDF to start", animate)
        self.s_avg.set_value(s.average_compression if s.average_compression is not None else None,
                             "Mean size reduction" if s.average_compression is not None else "-", animate)
        self.s_ok.set_value(s.successful if has else None, f"{s.failed} failed" if s.failed else
                            ("No failures" if has else "-"), animate)
        # quick access: frequently used tools (real usage), padded with defaults
        while self.tools_grid.count():
            w = self.tools_grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        usage = [(t, n) for t, n in h.tool_usage(6) if t in ALL and t not in ("dashboard", "history", "settings")]
        keys = [t for t, _ in usage]
        for d in DEFAULT_TOOLS:
            if len(keys) >= 6:
                break
            if d not in keys:
                keys.append(d)
        counts = dict(usage)
        for i, k in enumerate(keys[:6]):
            tile = ToolTile(k, uses=counts.get(k, 0))
            tile.clicked.connect(ctx().navigate)
            self.tools_grid.addWidget(tile, i // 2, i % 2)
        # chart
        days = h.daily_savings(14)
        today = dt.date.today()
        by = dict(days)
        series = [((today - dt.timedelta(days=13 - i)).isoformat(), float(by.get((today - dt.timedelta(days=13 - i)).isoformat(), 0)))
                  for i in range(14)]
        total = sum(v for _, v in series)
        self.chart.setVisible(total > 0)
        self.chart_empty.setVisible(total <= 0)
        self.chart_total.setText(human_size(total) if total > 0 else "")
        if total > 0:
            self.chart.set_data(series)
        # activity
        while self.activity_list.count():
            w = self.activity_list.takeAt(0).widget()
            if w:
                w.deleteLater()
        rows = h.recent(6)
        if not rows:
            self.activity_list.addWidget(EmptyState("No activity yet", "Your recent operations will appear here.",
                                                    "history", compact=True))
        for r in rows:
            self.activity_list.addWidget(ActivityRow(r))
        enabled = ctx().settings.get("history_enabled", True)
        self.history_state.setText("History is on" if enabled else "History is off")

    def _clear_history(self) -> None:
        def go(ok: bool):
            if ok:
                ctx().history.clear()
                self.refresh(animate=False)
                ctx().toast("History cleared", "Dashboard statistics were reset.", "success")
        confirm(self.window(), "Clear processing history?",
                "This removes the local activity log and resets dashboard statistics. Your files are not affected.",
                confirm_text="Clear history", danger=True, icon="trash", on_result=go)


Radius  # noqa
