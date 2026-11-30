"""Processing and results experiences shared by all tools.

Everything shown here comes from real backend data: job progress events, task results and
verification checks.  When progress cannot be measured the UI shows an indeterminate state
rather than inventing percentages; ETA appears only once it is statistically meaningful.
"""
from __future__ import annotations

import os
import time

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from zerofigure.components.base import painter
from zerofigure.components.cards import Card
from zerofigure.components.charts import SizeBars
from zerofigure.components.controls import (Badge, Button, ElidedText, IconButton, ProgressBar, STATUS_KIND,
                                            STATUS_TEXT, Text)
from zerofigure.components.feedback import InlineAlert, announce
from zerofigure.components.icons import paint_icon
from zerofigure.motion.engine import AnimatedFloat, fade_in, stagger_fade
from zerofigure.motion.graphics import MotionGraphic
from zerofigure.themes.theme import qcolor, theme
from zerofigure.themes.tokens import Font, Motion
from zerofigure.utils.fmt import human_duration, human_size, percent_saved
from zerofigure.utils.winshell import open_path, reveal


class ProcessingView(QWidget):
    cancelRequested = Signal()

    def __init__(self, kind: str = "compress", parent: QWidget | None = None):
        super().__init__(parent)
        self.job = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 10, 0, 0)
        lay.setSpacing(0)
        lay.addStretch(1)
        center = QWidget(self)
        center.setMaximumWidth(620)
        cl = QVBoxLayout(center)
        cl.setSpacing(14)
        self.graphic = MotionGraphic(kind, center, size=230)
        cl.addWidget(self.graphic, 0, Qt.AlignmentFlag.AlignHCenter)
        self.title = Text("Working…", "title", "text")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cl.addWidget(self.title)
        self.stage = Text("Preparing", "body", "text_2")
        self.stage.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cl.addWidget(self.stage)
        cl.addSpacing(6)
        self.bar = ProgressBar(center, height=8)
        cl.addWidget(self.bar)
        stats = QHBoxLayout()
        self.percent = Text("", "small", "text", tabular=True)
        self.counts = Text("", "small", "text_2", tabular=True)
        self.timing = Text("", "small", "text_2", tabular=True)
        stats.addWidget(self.percent)
        stats.addStretch(1)
        stats.addWidget(self.counts)
        stats.addSpacing(16)
        stats.addWidget(self.timing)
        cl.addLayout(stats)
        cl.addSpacing(8)
        btns = QHBoxLayout()
        btns.addStretch(1)
        self.pause_btn = Button("Pause", "pause", "secondary")
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.cancel_btn = Button("Cancel", "close", "secondary")
        self.cancel_btn.clicked.connect(self._cancel)
        btns.addWidget(self.pause_btn)
        btns.addWidget(self.cancel_btn)
        btns.addStretch(1)
        cl.addLayout(btns)
        self.note = Text("Your originals are never modified. Results are verified before they are saved.",
                         "caption", "text_3")
        self.note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cl.addWidget(self.note)
        lay.addWidget(center, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(2)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)

    def set_kind(self, kind: str) -> None:
        self.graphic.kind = kind if kind in MotionGraphic.KINDS else "generic"

    def bind(self, job, title: str) -> None:
        if self.job is not None:
            try:
                self.job.changed.disconnect(self.refresh)
            except Exception:
                pass
        self.job = job
        self.title.setText(title)
        self.graphic.reset()
        self.graphic.running(None)
        self.bar.set_value(None)
        self.pause_btn.setVisible(job.total > 1)
        self.pause_btn.setText("Pause")
        self.pause_btn.set_icon("pause")
        self.cancel_btn.setEnabled(True)
        job.changed.connect(self.refresh)
        self._timer.start()
        self.refresh()

    def refresh(self) -> None:
        job = self.job
        if job is None:
            return
        frac = job.progress
        self.bar.set_value(frac)
        self.graphic.running(frac)
        self.percent.setText(f"{int(frac * 100)}%" if frac is not None else "Measuring…")
        running = [t for t in job.tasks if t.status == "running"]
        if job.paused:
            self.stage.setText("Paused - running steps finish their current page, then wait")
        elif running:
            t = running[0]
            name = t.label or (os.path.basename(t.input_path) if t.input_path else "")
            stage = t.stage or "Processing"
            self.stage.setText(f"{stage} · {name}" if job.total > 1 and name else stage + (f" - {t.detail}" if t.detail else ""))
        if job.total > 1:
            self.counts.setText(f"{job.completed} of {job.total} done · {job.total - job.completed} remaining")
        else:
            self.counts.setText("")
        el = job.elapsed
        eta = job.eta()
        self.timing.setText(f"Elapsed {human_duration(el)}" + (f" · about {human_duration(eta)} left" if eta else ""))
        if job.is_finished:
            self._timer.stop()

    def _toggle_pause(self) -> None:
        if self.job is None:
            return
        if self.job.paused:
            self.job.resume()
            self.pause_btn.setText("Pause")
            self.pause_btn.set_icon("pause")
        else:
            self.job.pause()
            self.pause_btn.setText("Resume")
            self.pause_btn.set_icon("play")
        self.refresh()

    def _cancel(self) -> None:
        if self.job is not None:
            self.cancel_btn.setEnabled(False)
            self.stage.setText("Cancelling…")
            self.job.cancel()
            self.cancelRequested.emit()


class CheckRow(QWidget):
    ICONS = {"pass": ("success", "success"), "warn": ("warning", "warning"), "fail": ("error", "error"),
             "skip": ("minus", "text_3"), "info": ("info", "info")}

    def __init__(self, name: str, status: str, detail: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.status = status
        lay = QHBoxLayout(self)
        lay.setContentsMargins(30, 4, 0, 4)
        lay.setSpacing(10)
        t = Text(name, "small", "text")
        t.setMinimumWidth(170)
        lay.addWidget(t, 0, Qt.AlignmentFlag.AlignTop)
        d = Text(detail, "caption", "text_2", wrap=True, selectable=True)
        lay.addWidget(d, 1)
        theme().changed.connect(self.update)

    def paintEvent(self, _):
        p = painter(self)
        icon, tone = self.ICONS.get(self.status, ("info", "info"))
        paint_icon(p, icon, QRectF(4, 6, 16, 16), qcolor(getattr(theme().p, tone)), 1.9)


class ChecksPanel(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(2)
        self.header = Text("", "card", "text")
        self.lay.addWidget(self.header)
        self.rows = QWidget(self)
        self.rows_l = QVBoxLayout(self.rows)
        self.rows_l.setContentsMargins(0, 6, 0, 0)
        self.rows_l.setSpacing(0)
        self.lay.addWidget(self.rows)

    def set_checks(self, checks: list[dict]) -> None:
        while self.rows_l.count():
            w = self.rows_l.takeAt(0).widget()
            if w:
                w.deleteLater()
        if not checks:
            self.setVisible(False)
            return
        self.setVisible(True)
        counts = {k: sum(1 for c in checks if c.get("status") == k) for k in ("pass", "warn", "fail", "skip")}
        parts = [f"{counts['pass']} passed"]
        if counts["warn"]:
            parts.append(f"{counts['warn']} warning{'s' if counts['warn'] > 1 else ''}")
        if counts["fail"]:
            parts.append(f"{counts['fail']} failed")
        if counts["skip"]:
            parts.append(f"{counts['skip']} not applicable")
        self.header.setText("Verification - " + ", ".join(parts))
        order = {"fail": 0, "warn": 1, "pass": 2, "info": 3, "skip": 4}
        for c in sorted(checks, key=lambda c: order.get(c.get("status"), 5)):
            self.rows_l.addWidget(CheckRow(c.get("name", ""), c.get("status", "info"), c.get("detail", "")))


class OutputRow(Card):
    def __init__(self, path: str, size: int, label: str = "", parent: QWidget | None = None):
        super().__init__(parent, padding=10, hoverable=True, shadow=False, radius=12)
        self.lay.setSpacing(0)
        row = QHBoxLayout()
        row.setSpacing(10)
        from zerofigure.components.files import Thumb
        th = Thumb(self, width=30, height=38, radius=5)
        if path.lower().endswith(".pdf") or os.path.splitext(path)[1].lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
            th.load(path)
        row.addWidget(th)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        name = ElidedText(os.path.basename(path), "small", "text", mode=Qt.TextElideMode.ElideMiddle)
        name.setToolTip(path)
        name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        texts.addWidget(name)
        texts.addWidget(Text(" · ".join(x for x in (human_size(size), label) if x), "caption", "text_3", tabular=True))
        row.addLayout(texts, 1)
        ob = IconButton("external", "Open file", size=30, icon_size=16)
        ob.clicked.connect(lambda: open_path(path))
        fb = IconButton("folder", "Show in folder", size=30, icon_size=16)
        fb.clicked.connect(lambda: reveal(path))
        row.addWidget(ob)
        row.addWidget(fb)
        self.lay.addLayout(row)


class ResultView(QWidget):
    anotherRequested = Signal()
    compareRequested = Signal(str, str)
    retryRequested = Signal()

    def __init__(self, kind: str = "compress", parent: QWidget | None = None):
        super().__init__(parent)
        self.kind = kind
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        inner = QWidget()
        scroll.setWidget(inner)
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 8, 8, 16)
        lay.setSpacing(16)
        top = QHBoxLayout()
        top.setSpacing(28)
        self.graphic = MotionGraphic(kind, inner, size=210)
        top.addWidget(self.graphic, 0, Qt.AlignmentFlag.AlignTop)
        head = QVBoxLayout()
        head.setSpacing(6)
        self.badge = Badge("", "success")
        head.addWidget(self.badge)
        self.headline = Text("", "title", "text", wrap=True)
        head.addWidget(self.headline)
        self.metric = Text("", "display", "accent_fg", tabular=True)
        head.addWidget(self.metric)
        self.message = Text("", "body", "text_2", wrap=True, selectable=True)
        head.addWidget(self.message)
        self.meta = Text("", "small", "text_3", tabular=True)
        head.addWidget(self.meta)
        head.addStretch(1)
        top.addLayout(head, 1)
        lay.addLayout(top)
        self.bars_card = Card(inner, padding=18)
        self.bars_card.lay.addWidget(Text("Size comparison", "card", "text"))
        self.bars = SizeBars(self.bars_card)
        self.bars_card.lay.addWidget(self.bars)
        lay.addWidget(self.bars_card)
        self.alerts = QVBoxLayout()
        self.alerts.setSpacing(8)
        lay.addLayout(self.alerts)
        self.outputs_card = Card(inner, padding=18)
        self.outputs_title = Text("Output", "card", "text")
        self.outputs_card.lay.addWidget(self.outputs_title)
        self.outputs_l = QVBoxLayout()
        self.outputs_l.setSpacing(6)
        self.outputs_card.lay.addLayout(self.outputs_l)
        lay.addWidget(self.outputs_card)
        self.checks_card = Card(inner, padding=18)
        self.checks = ChecksPanel(self.checks_card)
        self.checks_card.lay.addWidget(self.checks)
        lay.addWidget(self.checks_card)
        self.details_card = Card(inner, padding=18)
        self.details_l = QGridLayout()
        self.details_l.setHorizontalSpacing(24)
        self.details_l.setVerticalSpacing(6)
        self.details_card.lay.addWidget(Text("Details", "card", "text"))
        self.details_card.lay.addLayout(self.details_l)
        lay.addWidget(self.details_card)
        lay.addStretch(1)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.open_btn = Button("Open PDF", "external", "primary")
        self.folder_btn = Button("Open folder", "folder", "secondary")
        self.compare_btn = Button("Compare", "compare", "secondary")
        self.retry_btn = Button("Retry failed", "retry", "secondary")
        self.another_btn = Button("Process another", "plus", "ghost")
        for b in (self.open_btn, self.folder_btn, self.compare_btn, self.retry_btn):
            actions.addWidget(b)
        actions.addStretch(1)
        actions.addWidget(self.another_btn)
        outer.addSpacing(10)
        outer.addLayout(actions)
        self.another_btn.clicked.connect(self.anotherRequested.emit)
        self.retry_btn.clicked.connect(self.retryRequested.emit)
        self._outputs: list[str] = []
        self._compare: tuple[str, str] | None = None
        self.open_btn.clicked.connect(lambda: self._outputs and open_path(self._outputs[0]))
        self.folder_btn.clicked.connect(lambda: self._outputs and reveal(self._outputs[0]))
        self.compare_btn.clicked.connect(lambda: self._compare and self.compareRequested.emit(*self._compare))
        self.metric_anim = AnimatedFloat(self, 0.0, Motion.COUNTER, easing="expo", on_change=self._render_metric)
        self._metric_fmt = "{:.1f}% smaller"

    def _render_metric(self) -> None:
        self.metric.setText(self._metric_fmt.format(self.metric_anim.value))

    def _clear(self) -> None:
        for lay in (self.alerts, self.outputs_l):
            while lay.count():
                w = lay.takeAt(0).widget()
                if w:
                    w.deleteLater()
        while self.details_l.count():
            w = self.details_l.takeAt(0).widget()
            if w:
                w.deleteLater()

    def show_job(self, job, *, headline_ok: str = "Done", open_label: str = "Open PDF") -> None:
        """Summarise a finished job (one or many tasks)."""
        self._clear()
        results = [t.result or {} for t in job.tasks]
        n = len(results)
        ok = [r for r in results if r.get("status") in ("success", "warning")]
        kept = [r for r in results if r.get("status") == "kept_original"]
        failed = [r for r in results if r.get("status") == "failed"]
        cancelled = [r for r in results if r.get("status") == "cancelled"]
        warn = [r for r in results if r.get("status") == "warning"]
        outputs = [o for r in ok for o in (r.get("outputs") or [])]
        self._outputs = [o["path"] for o in outputs if o.get("path")]
        in_size = sum(int(r.get("input_size") or 0) for r in ok)
        out_size = sum(int(r.get("output_size") or 0) for r in ok)
        # state + graphic (success animation only after validated backend success)
        self.graphic.reset()
        if ok or kept:
            self.graphic.succeed()
        else:
            self.graphic.fail()
        if failed and not ok:
            state, kind_badge = "Failed", "error"
        elif cancelled and not ok:
            state, kind_badge = "Cancelled", "neutral"
        elif failed or warn:
            state, kind_badge = "Completed with warnings", "warning"
        elif kept and not ok:
            state, kind_badge = "Original kept", "info"
        else:
            state, kind_badge = "Verified", "success"
        self.badge.set(state, kind_badge)
        if n == 1:
            r = results[0]
            self.headline.setText(headline_ok if r.get("status") in ("success", "warning") else
                                  ("No smaller result" if r.get("status") == "kept_original" else
                                   ("Operation cancelled" if r.get("status") == "cancelled" else "Operation failed")))
            self.message.setText(r.get("message") or "")
        else:
            self.headline.setText(f"{len(ok)} of {n} completed")
            bits = []
            if kept:
                bits.append(f"{len(kept)} already optimal (originals kept)")
            if failed:
                bits.append(f"{len(failed)} failed")
            if cancelled:
                bits.append(f"{len(cancelled)} cancelled")
            self.message.setText("; ".join(bits))
        is_size_op = self.kind == "compress" and in_size > 0 and out_size > 0
        if is_size_op:
            pct = percent_saved(in_size, out_size)
            self._metric_fmt = "{:.1f}% smaller"
            self.metric.setVisible(True)
            self.metric_anim.set(0.0)
            self.metric_anim.to(pct)
            self.bars_card.setVisible(True)
            self.bars.set_sizes(in_size, out_size)
        else:
            self.metric.setVisible(False)
            self.bars_card.setVisible(False)
        dur = sum(float(r.get("duration") or 0) for r in results)
        meta = [f"Processed in {human_duration(job.elapsed if n > 1 else dur)}"]
        if is_size_op:
            meta.append(f"{human_size(in_size - out_size)} saved")
        self.meta.setText("  ·  ".join(meta))
        # alerts: failures and warnings (real messages)
        for r, t in zip(results, job.tasks):
            label = t.label or (os.path.basename(t.input_path) if t.input_path else "")
            if r.get("status") == "failed":
                hint = (r.get("details") or {}).get("hint") or ""
                self.alerts.addWidget(InlineAlert(f"{label}: {r.get('message', 'Failed')}" if n > 1 else r.get("message", "Failed"),
                                                  hint, "error"))
            for w in (r.get("warnings") or [])[:6]:
                self.alerts.addWidget(InlineAlert(w if n == 1 else f"{label}: {w}", "", "warning"))
            notice = (r.get("details") or {}).get("notice")
            if notice and n == 1:
                self.alerts.addWidget(InlineAlert(notice, "", "info"))
        # outputs
        self.outputs_card.setVisible(bool(outputs))
        self.outputs_title.setText("Output" if len(outputs) == 1 else f"Outputs ({len(outputs)})")
        for o in outputs[:200]:
            self.outputs_l.addWidget(OutputRow(o["path"], int(o.get("size") or 0), o.get("label") or ""))
        if len(outputs) > 200:
            self.outputs_l.addWidget(Text(f"…and {len(outputs) - 200} more in the same folder", "caption", "text_3"))
        # verification
        checks = [c for r in results for c in (r.get("checks") or [])] if n == 1 else []
        self.checks_card.setVisible(bool(checks))
        self.checks.set_checks(checks)
        # details (single task)
        self.details_card.setVisible(False)
        if n == 1:
            rows = self._detail_rows(results[0])
            for i, (k, v) in enumerate(rows):
                self.details_l.addWidget(Text(k, "small", "text_2"), i, 0)
                self.details_l.addWidget(Text(v, "small", "text", selectable=True, wrap=True), i, 1)
            self.details_card.setVisible(bool(rows))
        # actions
        first = self._outputs[0] if self._outputs else ""
        self.open_btn.setVisible(bool(first))
        self.open_btn.setText(open_label if first.lower().endswith(".pdf") else "Open file")
        self.folder_btn.setVisible(bool(first))
        self.retry_btn.setVisible(bool(failed or cancelled) and n > 1)
        self._compare = None
        if n == 1 and first.lower().endswith(".pdf") and job.tasks[0].input_path and \
                str(job.tasks[0].input_path).lower().endswith(".pdf"):
            self._compare = (job.tasks[0].input_path, first)
        self.compare_btn.setVisible(self._compare is not None and self.kind in ("compress", "generic", "redact",
                                                                                 "metadata", "ocr"))
        stagger_fade([self.bars_card, self.outputs_card, self.checks_card, self.details_card], step=60)
        announce(self, f"{state}. {self.headline.text()}. {self.message.text()}")

    @staticmethod
    def _detail_rows(r: dict) -> list[tuple[str, str]]:
        d = r.get("details") or {}
        rows: list[tuple[str, str]] = []
        if r.get("input_size"):
            rows.append(("Original size", human_size(r["input_size"])))
        if r.get("output_size"):
            rows.append(("Result size", human_size(r["output_size"])))
        mode = d.get("mode")
        if mode:
            rows.append(("Mode", str(mode).replace("_", " ").capitalize() + (" (image data modified)" if d.get("lossy") else
                                                                              " (no image data modified)" if d.get("lossy") is False else "")))
        tgt = d.get("target") or {}
        if tgt.get("requested"):
            rows.append(("Target", f"{human_size(tgt['requested'])} - {'met' if tgt.get('met') else 'not met'}"
                         + (f": {tgt['reason']}" if tgt.get("reason") and not tgt.get("met") else "")))
        imgs = d.get("images") or {}
        if isinstance(imgs, dict) and imgs.get("total"):
            rows.append(("Images", f"{imgs.get('total', 0)} total · {imgs.get('recompressed', 0)} recompressed · "
                                   f"{imgs.get('downsampled', 0)} downsampled · {imgs.get('skipped', 0)} kept"))
        if r.get("duration"):
            rows.append(("Duration", human_duration(r["duration"])))
        outs = r.get("outputs") or []
        if outs:
            rows.append(("Location", os.path.dirname(outs[0].get("path", ""))))
        return rows


QSizePolicy, fade_in, STATUS_KIND, STATUS_TEXT, time, Font  # noqa
