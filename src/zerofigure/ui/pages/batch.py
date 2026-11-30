"""Batch compression: folders, per-file settings, parallel workers, live table, portal workflow."""
from __future__ import annotations

import csv
import os
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QScrollArea,
                               QStyledItemDelegate, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from zerofigure.app.context import ctx
from zerofigure.components.cards import Card, IconTile, SettingRow
from zerofigure.components.controls import (Badge, Button, ProgressBar, STATUS_KIND, STATUS_TEXT, Text, Toggle,
                                            _KIND_TOKENS)
from zerofigure.components.feedback import EmptyState, InlineAlert, confirm
from zerofigure.components.files import PDF_EXT, DropZone, collect_files
from zerofigure.components.inputs import ComboBox, Field, SizeInput, SpinBox
from zerofigure.motion.engine import fade_in
from zerofigure.motion.graphics import MotionGraphic
from zerofigure.security.paths import derive_output_path
from zerofigure.themes.theme import qcolor, theme, with_alpha
from zerofigure.themes.tokens import Font
from zerofigure.ui.pages.base import OutputFolderPicker, Page, reserve_outputs
from zerofigure.ui.pages.common import CompressionOptions
from zerofigure.utils.fmt import human_duration, human_size, percent_saved
from zerofigure.utils.winshell import reveal
from zerofigure.workers.jobs import Task

COLS = ["File", "Size", "Settings", "Status", "Result", "Saved", "Limit"]


class StatusDelegate(QStyledItemDelegate):
    """Paints a status pill and, while running, a slim live progress bar."""

    def paint(self, p: QPainter, opt, idx):
        data = idx.data(Qt.ItemDataRole.UserRole) or {}
        status = data.get("status", "queued")
        prog = data.get("progress")
        stage = data.get("stage", "")
        pal = theme().p
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(opt.rect).adjusted(6, 0, -6, 0)
        kind = STATUS_KIND.get(status, "neutral")
        fg_t, bg_t = _KIND_TOKENS.get(kind, _KIND_TOKENS["neutral"])
        text = STATUS_TEXT.get(status, status)
        if status == "running" and stage:
            text = stage
        f = theme().font(Font.CAPTION, Font.SEMIBOLD)
        p.setFont(f)
        from zerofigure.components.controls import text_width
        tw = min(r.width() - 4, text_width(f, text) + 18)
        pill = QRectF(r.left(), r.center().y() - 11 - (4 if status == "running" else 0), tw, 22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(getattr(pal, bg_t)))
        p.drawRoundedRect(pill, 7, 7)
        p.setPen(qcolor(getattr(pal, fg_t)))
        p.drawText(pill.adjusted(9, 0, -6, 0), Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(pill.width() - 14)))
        if status == "running":
            bar = QRectF(r.left(), pill.bottom() + 5, r.width() - 6, 3)
            p.setBrush(qcolor(pal.border))
            p.drawRoundedRect(bar, 1.5, 1.5)
            if prog is not None:
                p.setBrush(qcolor(pal.accent))
                p.drawRoundedRect(QRectF(bar.left(), bar.top(), max(3.0, bar.width() * prog), 3), 1.5, 1.5)
        p.restore()

    def sizeHint(self, opt, idx):
        return QSize(150, 44)


class BatchPage(Page):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, "Batch Compression", "Compress many PDFs or entire folders in parallel - every output "
                         "is verified individually.", "batch")
        self.rows: dict[str, int] = {}          # path -> row
        self.roots: dict[str, str] = {}         # path -> dropped root folder (for structure preservation)
        self.overrides: dict[str, dict] = {}    # path -> {"mode":..., "target_bytes":...}
        self.job = None
        self.task_by_path: dict[str, Task] = {}
        cols = QHBoxLayout()
        cols.setSpacing(18)
        left = QVBoxLayout()
        left.setSpacing(12)
        # portal workflow banner
        self.portal = Card(padding=14)
        pr = QHBoxLayout()
        pr.setSpacing(12)
        pr.addWidget(IconTile("target", self.portal, 36), 0, Qt.AlignmentFlag.AlignTop)
        tl = QVBoxLayout()
        tl.setSpacing(1)
        tl.addWidget(Text("Submission portal workflow", "body_medium", "text"))
        tl.addWidget(Text("Make every PDF fit an upload limit. Each output is checked against the limit.", "caption",
                          "text_2", wrap=True))
        # controls on their own row: the card stays readable at any window width and scaling
        ctl = QHBoxLayout()
        ctl.setSpacing(10)
        self.portal_limit = SizeInput(10 * 1024 * 1024)
        self.portal_limit.setFixedWidth(190)
        ctl.addWidget(self.portal_limit)
        pb = Button("Compress all under limit", "bolt", "subtle")
        pb.clicked.connect(self._portal)
        ctl.addWidget(pb)
        ctl.addStretch(1)
        tl.addSpacing(8)
        tl.addLayout(ctl)
        pr.addLayout(tl, 1)
        self.portal.lay.addLayout(pr)
        left.addWidget(self.portal)
        self.table_card = Card(padding=14)
        self.drop = DropZone(self.table_card, exts=PDF_EXT, multiple=True, folders=True,
                             title="Drop PDFs or folders", subtitle="Subfolders are searched automatically")
        self.drop.files_dropped.connect(self.accept_files)
        self.drop.full_min_height = 170           # fits the shortest windows (high display scaling)
        self.drop.set_compact(self.drop.compact)
        self.table_card.lay.addWidget(self.drop, 1)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setItemDelegateForColumn(3, StatusDelegate(self.table))
        hh = self.table.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for i in (1, 4, 5, 6):
            self.table.horizontalHeaderItem(i).setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for i in range(1, len(COLS)):
            hh.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        hh.setMinimumSectionSize(70)
        self.table.verticalHeader().setDefaultSectionSize(46)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.setVisible(False)
        self.table_card.lay.addWidget(self.table, 1)
        tb = QHBoxLayout()
        self.summary = Text("", "small", "text_2", tabular=True)
        tb.addWidget(self.summary)
        tb.addStretch(1)
        self.remove_btn = Button("Remove selected", "trash", "ghost", small=True)
        self.remove_btn.clicked.connect(self._remove_selected)
        self.clear_btn = Button("Clear", "close", "ghost", small=True)
        self.clear_btn.clicked.connect(self.clear)
        self.add_btn = Button("Add files", "plus", "ghost", small=True)
        self.add_btn.clicked.connect(self.drop.browse)
        for b in (self.add_btn, self.remove_btn, self.clear_btn):
            tb.addWidget(b)
        self.table_card.lay.addLayout(tb)
        left.addWidget(self.table_card, 1)
        cols.addLayout(left, 6)
        # right: settings
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setMinimumWidth(360)
        inner = QWidget()
        rl = QVBoxLayout(inner)
        rl.setContentsMargins(0, 0, 8, 0)
        rl.setSpacing(14)
        rl.addWidget(Text("Shared settings", "section", "text"))
        self.opts = CompressionOptions()
        rl.addWidget(self.opts)
        self.indiv = Card(padding=16)
        self.indiv.lay.addWidget(Text("Individual settings", "card", "text"))
        self.indiv_hint = Text("Select a file in the table to override its mode or size limit.", "caption", "text_2", wrap=True)
        self.indiv.lay.addWidget(self.indiv_hint)
        self.indiv_on = Toggle(False)
        self.indiv_row = SettingRow("Override for selected file(s)", "", self.indiv_on)
        self.indiv.lay.addWidget(self.indiv_row)
        self.indiv_mode = ComboBox(["Strict lossless", "Visually lossless", "Balanced", "Maximum", "Target size"],
                                   data=["lossless", "visually_lossless", "balanced", "maximum", "target"])
        self.indiv_target = SizeInput(5 * 1024 * 1024)
        self.indiv.lay.addWidget(Field("Mode", self.indiv_mode))
        self.indiv.lay.addWidget(Field("Size limit (target mode)", self.indiv_target))
        for w in (self.indiv_on, ):
            w.toggled.connect(self._apply_override)
        self.indiv_mode.currentIndexChanged.connect(lambda _i: self._apply_override())
        self.indiv_target.changed.connect(lambda _b: self._apply_override())
        rl.addWidget(self.indiv)
        perf = Card(padding=16)
        perf.lay.addWidget(Text("Processing", "card", "text"))
        self.workers = SpinBox(1, max(1, os.cpu_count() or 4), int(ctx().settings.get("parallel_workers", 2)))
        perf.lay.addWidget(Field("Parallel workers", self.workers, f"This PC has {os.cpu_count()} logical processors."))
        self.preserve = Toggle(True)
        perf.lay.addWidget(SettingRow("Preserve folder structure", "When saving to another folder, recreate "
                                      "the dropped folders' subdirectories.", self.preserve))
        self.out_picker = OutputFolderPicker()
        perf.lay.addWidget(self.out_picker)
        rl.addWidget(perf)
        rl.addStretch(1)
        sa.setWidget(inner)
        cols.addWidget(sa, 4)
        self.body_layout.addLayout(cols, 1)
        # bottom bar: progress + actions
        bar = Card(padding=12)
        bl = QHBoxLayout()
        bl.setSpacing(12)
        self.graphic = MotionGraphic("compress", bar, size=70)
        self.graphic.setVisible(False)
        bl.addWidget(self.graphic)
        mid = QVBoxLayout()
        mid.setSpacing(6)
        mid.addStretch(1)
        self.bar_title = Text("Add PDFs to begin", "body_medium", "text")
        mid.addWidget(self.bar_title)
        self.progress = ProgressBar(bar, height=6)
        self.progress.setVisible(False)
        mid.addWidget(self.progress)
        self.bar_sub = Text("", "caption", "text_2", tabular=True)
        mid.addWidget(self.bar_sub)
        mid.addStretch(1)
        bl.addLayout(mid, 1)
        self.export_btn = Button("Export results", "download", "ghost")
        self.export_btn.clicked.connect(self._export)
        self.open_btn = Button("Open folder", "folder", "ghost")
        self.open_btn.clicked.connect(self._open_folder)
        self.retry_btn = Button("Retry failed", "retry", "secondary")
        self.retry_btn.clicked.connect(self._retry)
        self.pause_btn = Button("Pause", "pause", "secondary")
        self.pause_btn.clicked.connect(self._pause)
        self.cancel_btn = Button("Cancel", "stop", "ghost")
        self.cancel_btn.clicked.connect(lambda: self.job and self.job.cancel())
        self.run_btn = Button("Compress all", "compress", "primary", icon_right=True)
        self.run_btn.clicked.connect(self.run)
        for b in (self.export_btn, self.open_btn, self.retry_btn, self.pause_btn, self.cancel_btn, self.run_btn):
            bl.addWidget(b)
        bar.lay.addLayout(bl)
        self.body_layout.addWidget(bar)
        self._sync_buttons()

    # ------------------------------------------------------------------ files
    def browse(self) -> None:
        self.drop.browse()

    def accept_files(self, paths: list[str]) -> None:
        if self.job is not None and not self.job.is_finished:
            ctx().toast("A batch is running", "Wait for it to finish before adding files.", "info")
            return
        if self.job is not None and self.job.is_finished:
            self.job = None
        added = 0
        for raw in paths:
            files = collect_files([raw], PDF_EXT, recursive=True)
            root = raw if os.path.isdir(raw) else None
            for f in files:
                if f in self.rows:
                    continue
                self._add_row(f)
                if root:
                    self.roots[f] = os.path.abspath(root)
                added += 1
        if not added and paths:
            self.drop.show_error("No new PDF files found.")
        self._layout_state()

    def _add_row(self, path: str) -> None:
        r = self.table.rowCount()
        self.table.insertRow(r)
        name = QTableWidgetItem(os.path.basename(path))
        name.setToolTip(path)
        name.setData(Qt.ItemDataRole.UserRole + 1, path)
        self.table.setItem(r, 0, name)
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        it = QTableWidgetItem(human_size(size))
        it.setData(Qt.ItemDataRole.UserRole, size)
        it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.table.setItem(r, 1, it)
        self.table.setItem(r, 2, QTableWidgetItem("Shared"))
        st = QTableWidgetItem("")
        st.setData(Qt.ItemDataRole.UserRole, {"status": "queued"})
        self.table.setItem(r, 3, st)
        for c in (4, 5, 6):
            item = QTableWidgetItem("")
            item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(r, c, item)
        self.rows[path] = r

    def _paths(self) -> list[str]:
        out = []
        for r in range(self.table.rowCount()):
            out.append(self.table.item(r, 0).data(Qt.ItemDataRole.UserRole + 1))
        return out

    def _reindex(self) -> None:
        self.rows = {p: i for i, p in enumerate(self._paths())}

    def _remove_selected(self) -> None:
        if self.job is not None and not self.job.is_finished:
            return
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            p = self.table.item(r, 0).data(Qt.ItemDataRole.UserRole + 1)
            self.overrides.pop(p, None)
            self.roots.pop(p, None)
            self.table.removeRow(r)
        self._reindex()
        self._layout_state()

    def clear(self) -> None:
        if self.job is not None and not self.job.is_finished:
            return
        self.table.setRowCount(0)
        self.rows.clear()
        self.roots.clear()
        self.overrides.clear()
        self.job = None
        self._layout_state()

    def _layout_state(self) -> None:
        has = self.table.rowCount() > 0
        self.drop.set_compact(has)
        self.table_card.lay.setStretchFactor(self.drop, 0 if has else 1)
        self.table.setVisible(has)
        total = sum(int(self.table.item(r, 1).data(Qt.ItemDataRole.UserRole) or 0) for r in range(self.table.rowCount()))
        self.summary.setText(f"{self.table.rowCount()} files · {human_size(total)}" if has else "")
        if not self.job:
            self.bar_title.setText(f"Ready to compress {self.table.rowCount()} file(s)" if has else "Add PDFs to begin")
            self.bar_sub.setText(self.opts.describe() if has else "")
        self._sync_buttons()

    # ------------------------------------------------------------------ per-file overrides
    def _selected_paths(self) -> list[str]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self.table.item(r, 0).data(Qt.ItemDataRole.UserRole + 1) for r in rows]

    def _selection_changed(self) -> None:
        sel = self._selected_paths()
        self.indiv_hint.setText(f"{len(sel)} file(s) selected." if sel else
                                "Select a file in the table to override its mode or size limit.")
        self.indiv_on.blockSignals(True)
        o = self.overrides.get(sel[0]) if sel else None
        self.indiv_on.setChecked(bool(o))
        if o:
            self.indiv_mode.set_by_data(o["mode"])
            if o.get("target_bytes"):
                self.indiv_target.set_bytes(o["target_bytes"])
        self.indiv_on.blockSignals(False)
        self.indiv_on.setEnabled(bool(sel))

    def _apply_override(self, *_):
        sel = self._selected_paths()
        for p in sel:
            r = self.rows.get(p)
            if self.indiv_on.isChecked():
                o = {"mode": self.indiv_mode.currentData()}
                if o["mode"] == "target":
                    o["target_bytes"] = self.indiv_target.bytes()
                self.overrides[p] = o
                label = self.indiv_mode.currentText() + (f" < {human_size(o['target_bytes'])}" if o.get("target_bytes") else "")
            else:
                self.overrides.pop(p, None)
                label = "Shared"
            if r is not None:
                self.table.item(r, 2).setText(label)

    # ------------------------------------------------------------------ run
    def _portal(self) -> None:
        if not self.table.rowCount():
            self.drop.show_error("Add PDFs first.")
            return
        limit = self.portal_limit.bytes()
        self.opts.set_mode("target")
        from zerofigure.ui.pages.common import TARGET_PRESETS
        idx = next((i for i, (_, b) in enumerate(TARGET_PRESETS) if b == limit), len(TARGET_PRESETS) - 1)
        self.opts.target_seg.set_current(idx, emit=True)
        if TARGET_PRESETS[idx][1] == 0:
            self.opts.target_custom.set_bytes(limit)
        self.opts.allow_lossy.control.setChecked(True)
        self.run()

    def _output_for(self, path: str) -> str:
        folder = self.out_picker.effective_folder()
        if folder and self.preserve.isChecked() and path in self.roots:
            rel = os.path.relpath(os.path.dirname(path), self.roots[path])
            root_name = os.path.basename(self.roots[path].rstrip("\\/"))
            target_dir = os.path.normpath(os.path.join(folder, root_name, rel))
        else:
            target_dir = folder or os.path.dirname(os.path.abspath(path))
        return str(derive_output_path(path, ctx().settings.suffix("compress"), out_dir=target_dir,
                                      pattern=ctx().settings.get("naming_pattern") or "{name}{suffix}"))

    def run(self) -> None:
        paths = self._paths()
        if not paths:
            self.drop.show_error("Add PDFs first.")
            return
        if self.job is not None and not self.job.is_finished:
            return
        if self.opts.mode == "maximum" and ctx().settings.get("confirm_maximum_mode", True):
            confirm(self.window(), "Use maximum compression for all files?",
                    "Visible quality loss is likely. Originals are not modified.", confirm_text="Compress all",
                    on_result=lambda ok: ok and self._start(paths))
            return
        self._start(paths)

    def _start(self, paths: list[str]) -> None:
        if not self.out_picker.prepare(paths, kind="folder", op="compress"):
            return
        base = self.opts.params()
        outs = reserve_outputs([(p, self._output_for(p)) for p in paths])
        tasks = []
        self.task_by_path = {}
        for p, out in zip(paths, outs):
            params = dict(base, input=p, output=out)
            o = self.overrides.get(p)
            if o:
                params["mode"] = o["mode"]
                if o["mode"] == "target":
                    params.update(target_bytes=o["target_bytes"], allow_lossy=True, min_quality=base.get("min_quality", 40),
                                  min_dpi=base.get("min_dpi", 72))
            pw = ctx().password_for(p)
            if pw:
                params["password"] = pw
            t = Task(op="compress", params=params, label=os.path.basename(p), input_path=p)
            t.meta["limit"] = params.get("target_bytes") if params["mode"] == "target" else None
            tasks.append(t)
            self.task_by_path[p] = t
            r = self.rows[p]
            self.table.item(r, 3).setData(Qt.ItemDataRole.UserRole, {"status": "queued"})
            for c in (4, 5, 6):
                self.table.item(r, c).setText("")
        ctx().settings.set("parallel_workers", self.workers.value())
        self.job = ctx().jobs.submit(f"Batch compression - {len(tasks)} files", "batch", tasks,
                                     parallel=self.workers.value())
        self.job.taskChanged.connect(self._task_changed)
        self.job.changed.connect(self._job_changed)
        self.job.finished.connect(self._job_finished)
        self.graphic.setVisible(True)
        self.graphic.running(None)
        self.progress.setVisible(True)
        self._job_changed()
        self._sync_buttons()

    def _task_changed(self, t: Task) -> None:
        r = self.rows.get(t.input_path or "")
        if r is None:
            return
        res = t.result or {}
        status = t.status if not t.is_final else res.get("status", t.status)
        self.table.item(r, 3).setData(Qt.ItemDataRole.UserRole, {"status": status, "progress": t.progress,
                                                                  "stage": t.stage if status == "running" else ""})
        self.table.item(r, 3).setToolTip(res.get("message", "") if t.is_final else t.stage)
        if t.is_final:
            insize = int(res.get("input_size") or 0)
            outsize = int(res.get("output_size") or 0)
            if outsize:
                self.table.item(r, 4).setText(human_size(outsize))
                self.table.item(r, 5).setText(f"{percent_saved(insize, outsize):.1f}%" if insize else "")
            elif status == "kept_original":
                self.table.item(r, 4).setText("Original kept")
            limit = t.meta.get("limit")
            lim_item = self.table.item(r, 6)
            if limit:
                size_for_check = outsize or insize
                ok = size_for_check <= limit and status in ("success", "warning", "kept_original")
                lim_item.setText(("✓ " if ok else "✗ ") + human_size(limit))
                lim_item.setForeground(qcolor(theme().p.success if ok else theme().p.error))
                lim_item.setToolTip("Output is within the limit" if ok else
                                    ((res.get("details") or {}).get("target") or {}).get("reason") or "Limit not met")
        self.table.viewport().update()

    def _job_changed(self) -> None:
        job = self.job
        if job is None:
            return
        frac = job.progress
        self.progress.set_value(frac)
        self.graphic.running(frac)
        self.bar_title.setText(("Paused - " if job.paused else "") + f"Compressing {job.total} files")
        eta = job.eta()
        ok = job.count("success", "warning")
        self.bar_sub.setText(f"{job.completed}/{job.total} done · {ok} succeeded · {job.count('failed')} failed · "
                             f"{job.running} running · elapsed {human_duration(job.elapsed)}"
                             + (f" · about {human_duration(eta)} left" if eta else ""))
        self._sync_buttons()

    def _job_finished(self) -> None:
        job = self.job
        results = [t.result or {} for t in job.tasks]
        ok = [r for r in results if r.get("status") in ("success", "warning")]
        insz = sum(int(r.get("input_size") or 0) for r in ok)
        outsz = sum(int(r.get("output_size") or 0) for r in ok)
        if ok or job.count("kept_original"):
            self.graphic.succeed()
        else:
            self.graphic.fail()
        self.progress.set_value(1.0)
        self.bar_title.setText(f"Batch finished - {len(ok)} of {job.total} compressed")
        saved = f" · saved {human_size(insz - outsz)} ({percent_saved(insz, outsz):.1f}%)" if insz else ""
        self.bar_sub.setText(f"{job.count('kept_original')} already optimal · {job.count('failed')} failed · "
                             f"{job.count('cancelled')} cancelled · {human_duration(job.elapsed)}{saved}")
        self._sync_buttons()
        ctx().toast("Batch compression finished", f"{len(ok)} of {job.total} files compressed{saved}.",
                    "success" if not job.count("failed") else "warning")

    def _pause(self) -> None:
        if self.job is None:
            return
        if self.job.paused:
            self.job.resume()
        else:
            self.job.pause()
        self._job_changed()

    def _retry(self) -> None:
        if self.job is not None and self.job.retry_failed():
            self.graphic.running(None)
            self.job.finished.connect(self._job_finished)
            self._sync_buttons()

    def _sync_buttons(self) -> None:
        running = self.job is not None and not self.job.is_finished
        finished = self.job is not None and self.job.is_finished
        self.run_btn.setVisible(not running)
        self.run_btn.setEnabled(self.table.rowCount() > 0)
        self.run_btn.setText("Compress again" if finished else "Compress all")
        self.pause_btn.setVisible(running)
        if running:
            self.pause_btn.setText("Resume" if self.job.paused else "Pause")
            self.pause_btn.set_icon("play" if self.job.paused else "pause")
        self.cancel_btn.setVisible(running)
        self.retry_btn.setVisible(finished and bool(self.job.count("failed", "cancelled")))
        self.export_btn.setVisible(finished)
        self.open_btn.setVisible(finished and bool(self.job.count("success", "warning")))
        for b in (self.add_btn, self.remove_btn, self.clear_btn):
            b.setEnabled(not running)

    def _export(self) -> None:
        if self.job is None:
            return
        path, _ = QFileDialog.getSaveFileName(self.window(), "Export results", os.path.expanduser("~/zerofigure_batch.csv"),
                                              "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["input", "status", "message", "input_bytes", "output_bytes", "saved_percent", "output",
                        "mode", "target_bytes", "target_met", "duration_s"])
            for t in self.job.tasks:
                r = t.result or {}
                d = r.get("details") or {}
                outs = r.get("outputs") or []
                ins, outs_b = int(r.get("input_size") or 0), int(r.get("output_size") or 0)
                tgt = d.get("target") or {}
                w.writerow([t.input_path, r.get("status", t.status), r.get("message", ""), ins, outs_b,
                            f"{percent_saved(ins, outs_b):.2f}" if ins and outs_b else "", outs[0]["path"] if outs else "",
                            d.get("mode", ""), tgt.get("requested", ""), tgt.get("met", ""), r.get("duration", "")])
        ctx().toast("Results exported", os.path.basename(path), "success", ("Show", lambda: reveal(path)))

    def _open_folder(self) -> None:
        if self.job is None:
            return
        for r in self.job.results():
            for o in r.get("outputs") or []:
                reveal(o["path"])
                return

    def on_enter(self, **kwargs) -> None:
        super().on_enter(**kwargs)


QColor, Badge, EmptyState, InlineAlert, fade_in, with_alpha, Path  # noqa
