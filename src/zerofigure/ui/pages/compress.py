"""Compress PDF workspace: input & analysis · settings · output & estimate."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from zerofigure.app.context import ctx
from zerofigure.components.cards import Card, ExpandablePanel
from zerofigure.components.controls import Badge, ElidedText, Skeleton, Text, Toggle
from zerofigure.components.feedback import confirm
from zerofigure.components.files import Thumb
from zerofigure.motion.engine import AnimatedFloat, fade_in
from zerofigure.themes.tokens import Motion
from zerofigure.ui.pages.base import ToolPage, reserve_outputs
from zerofigure.ui.pages.common import CompressionOptions, ProtectOptions
from zerofigure.utils.fmt import human_size, percent_saved


class AnalysisCard(Card):
    """Preview + real document analysis (from the analyze_compression backend op)."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, padding=16)
        self.lay.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(14)
        self.thumb = Thumb(self, width=92, height=120, radius=8)
        row.addWidget(self.thumb, 0, Qt.AlignmentFlag.AlignTop)
        right = QVBoxLayout()
        right.setSpacing(4)
        self.name = ElidedText("", "body_medium", "text", mode=Qt.TextElideMode.ElideMiddle)
        right.addWidget(self.name)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(14)
        self.grid.setVerticalSpacing(3)
        self.grid.setColumnStretch(1, 1)
        right.addLayout(self.grid)
        self.skel = [Skeleton(self, height=12) for _ in range(3)]
        for s in self.skel:
            right.addWidget(s)
        right.addStretch(1)
        row.addLayout(right, 1)
        self.lay.addLayout(row)
        # the recommendation spans the whole card (under the preview), so it never squeezes into a thin column
        self.reco = Text("", "caption", "text_2", wrap=True)
        self.lay.addWidget(self.reco)
        self.setVisible(False)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        # on very narrow layouts (high display scaling) the facts matter more than the preview
        self.thumb.setVisible(self.width() >= 330)

    def show_file(self, path: str) -> None:
        self.setVisible(True)
        self.name.setText(os.path.basename(path))
        self.name.setToolTip(path)
        self.thumb.load(path, 0)
        self._clear_grid()
        for s in self.skel:
            s.setVisible(True)
        self.reco.setText("")

    def _clear_grid(self) -> None:
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            if w:
                w.deleteLater()

    def set_analysis(self, d: dict | None, error: str = "") -> None:
        for s in self.skel:
            s.setVisible(False)
        self._clear_grid()
        if not d:
            self.reco.setText(error or "Analysis unavailable for this document.")
            return
        imgs = d.get("images") or {}
        fonts = d.get("fonts") or {}
        rows = [("Size", human_size(d.get("size"))), ("Pages", str(d.get("pages", "-"))),
                ("Images", f"{imgs.get('count', 0)} · {human_size(imgs.get('total_bytes', 0))}")]
        if imgs.get("max_dpi"):
            rows.append(("Image resolution", f"up to {int(imgs['max_dpi'])} dpi"))
        if fonts.get("count") is not None:
            rows.append(("Fonts", f"{fonts.get('count', 0)} · {human_size(fonts.get('embedded_bytes', 0))}"))
        for i, (k, v) in enumerate(rows):
            self.grid.addWidget(Text(k, "caption", "text_3"), i, 0)
            self.grid.addWidget(ElidedText(v, "caption", "text"), i, 1)
        reasons = d.get("reasons") or []
        self.reco.setText(reasons[0] if reasons else "")


class OutputPanel(Card):
    def __init__(self, page: "CompressPage"):
        super().__init__(None, padding=18)
        self.page = page
        self.lay.setSpacing(12)
        self.lay.addWidget(Text("Output", "section", "text"))
        self.est_title = Text("Estimated result", "small", "text_2")
        self.lay.addWidget(self.est_title)
        self.est_value = Text("-", "metric", "text", tabular=True)
        self.lay.addWidget(self.est_value)
        self.est_sub = Text("Add a PDF to see an estimate", "caption", "text_3", wrap=True)
        self.lay.addWidget(self.est_sub)
        self.conf = Badge("Estimate", "neutral")
        self.lay.addWidget(self.conf)
        self.lay.addSpacing(4)
        self.mode_line = Text("", "small", "text", wrap=True)
        self.lay.addWidget(self.mode_line)
        self.name_preview = Text("", "caption", "text_2", wrap=True)
        self.lay.addWidget(self.name_preview)
        self.lay.addStretch(1)
        self.anim = AnimatedFloat(self, 0.0, Motion.COUNTER, easing="expo", on_change=self._render)
        self._est_bytes = 0

    def _render(self) -> None:
        self.est_value.setText(human_size(self.anim.value) if self._est_bytes else "-")

    def set_estimate(self, est: int | None, original: int, confidence: str | None, note: str) -> None:
        if est:
            self._est_bytes = est
            self.anim.to(float(est))
            pct = percent_saved(original, est) if original else 0
            self.est_sub.setText(f"from {human_size(original)} · about {pct:.0f}% smaller. Actual results are measured "
                                 f"after processing." if pct > 0 else
                                 "No meaningful reduction expected in this mode; the original would be kept.")
            self.conf.set(f"Estimate · {confidence or 'low'} confidence", "neutral")
            self.conf.setVisible(True)
        else:
            self._est_bytes = 0
            self.anim.set(0.0)
            self._render()
            self.est_sub.setText(note)
            self.conf.setVisible(False)


class CompressPage(ToolPage):
    key = "compress"
    op_kind = "compress"
    run_label = "Compress"
    run_icon = "compress"
    headline_ok = "Compression complete"

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.analysis: dict[str, dict] = {}
        self.analysis_card = AnalysisCard(self.input_card)
        self.input_card.lay.insertWidget(2, self.analysis_card)
        self.file_list.cardClicked.connect(lambda c: self._select(c.path))
        # third column: output & primary action
        self.output = OutputPanel(self)
        self.output.setMinimumWidth(240)
        self.output.setMaximumWidth(320)
        self.action_bar.setVisible(False)
        self.output.lay.addWidget(self.out_picker)
        self.output.lay.addWidget(self.status_text)
        self.run_btn.setParent(self.output)
        self.output.lay.addWidget(self.run_btn, 0, Qt.AlignmentFlag.AlignRight)
        self.cols.addWidget(self.output, 3)
        self.cols.setStretch(0, 4)
        self.cols.setStretch(1, 5)
        self.opts_mode.changed.connect(self._update_estimate)
        self._update_estimate()

    def build_options(self) -> None:
        self.opts_mode = CompressionOptions(self)
        self.opts.addWidget(self.opts_mode)
        self.protect_panel = ExpandablePanel("Also protect with a password",
                                             subtitle="Compression runs first, then AES-256 encryption")
        self.protect_toggle = Toggle(False)
        row = QHBoxLayout()
        row.addWidget(Text("Encrypt the compressed file", "body", "text"))
        row.addStretch(1)
        row.addWidget(self.protect_toggle)
        self.protect_panel.body_lay.addLayout(row)
        self.protect = ProtectOptions(compact=True)
        self.protect.setEnabled(False)
        self.protect_toggle.toggled.connect(self.protect.setEnabled)
        self.protect_panel.body_lay.addWidget(self.protect)
        self.opts.addWidget(self.protect_panel)

    # ------------------------------------------------------------------ analysis & estimates
    def on_files_changed(self) -> None:
        files = self.files()
        if not files:
            self.analysis_card.setVisible(False)
        elif len(files) == 1 or not self.analysis_card.isVisible():
            self._select(files[0])
        for f in files[:20]:
            if os.path.normcase(f) not in self.analysis and not self.info_for(f).get("needs_password"):
                self._analyze(f)
        self._update_estimate()

    def on_info(self, card, info: dict) -> None:
        if not info.get("needs_password") and os.path.normcase(card.path) not in self.analysis:
            self._analyze(card.path)

    def _select(self, path: str) -> None:
        for c in self.file_list.cards:
            c.selected = c.path == path
            c.update()
        self.analysis_card.show_file(path)
        a = self.analysis.get(os.path.normcase(path))
        if a is not None:
            self.analysis_card.set_analysis(a.get("details"), a.get("error", ""))

    def _analyze(self, path: str) -> None:
        key = os.path.normcase(path)
        if self.info_for(path).get("needs_password") and not ctx().password_for(path):
            return
        self.analysis[key] = {"pending": True}
        params = {"input": path}
        pw = ctx().password_for(path)
        if pw:
            params["password"] = pw
        job = ctx().jobs.run_one("Analyse document", "compress", "analyze_compression", params, label=os.path.basename(path),
                                 input_path=path, record_history=False)

        def done(job=job, key=key, path=path):
            r = job.tasks[0].result or {}
            ok = r.get("status") == "success"
            self.analysis[key] = {"details": r.get("details") if ok else None,
                                  "error": "" if ok else (r.get("message") or "Analysis failed")}
            try:
                if self.analysis_card.isVisible() and self.analysis_card.name.toolTip() == path:
                    self.analysis_card.set_analysis(self.analysis[key]["details"], self.analysis[key]["error"])
                self._update_estimate()
            except RuntimeError:
                pass
        job.finished.connect(done)

    def _update_estimate(self) -> None:
        files = self.files()
        mode = self.opts_mode.mode
        self.output.mode_line.setText(self.opts_mode.describe())
        if files:
            first = files[0]
            out = self.out_picker.output_path(first, "compress")
            more = f" (+{len(files) - 1} more)" if len(files) > 1 else ""
            self.output.name_preview.setText(f"→ {os.path.basename(out)}{more}")
        else:
            self.output.name_preview.setText("")
        if not files:
            self.output.set_estimate(None, 0, None, "Add a PDF to see an estimate")
            return
        total_orig, total_est, confs, missing = 0, 0, [], 0
        for f in files:
            a = self.analysis.get(os.path.normcase(f)) or {}
            d = a.get("details")
            if not d:
                missing += 1
                continue
            total_orig += int(d.get("size") or 0)
            est = (d.get("estimates") or {}).get(mode)
            if est and est.get("bytes"):
                total_est += int(est["bytes"])
                confs.append(est.get("confidence") or "low")
            else:
                missing += 1
        if mode == "target":
            tb = self.opts_mode.target_bytes()
            self.output.set_estimate(None, total_orig, None,
                                     f"Each file is checked against the {human_size(tb)} limit after processing. "
                                     "Results report whether the target was met.")
            return
        if mode == "custom":
            self.output.set_estimate(None, total_orig, None, "No reliable estimate for custom settings - the actual "
                                     "size is measured after processing.")
            return
        if missing:
            pending = any((self.analysis.get(os.path.normcase(f)) or {}).get("pending") for f in files)
            self.output.set_estimate(None, total_orig, None, "Analysing document…" if pending else
                                     "No reliable estimate available; the actual size is measured after processing.")
            return
        conf = "low" if "low" in confs else ("medium" if "medium" in confs else "high")
        self.output.set_estimate(total_est, total_orig, conf, "")

    # ------------------------------------------------------------------ run
    def validate(self) -> str | None:
        if self.protect_toggle.isChecked():
            return self.protect.validate(require_user=True)
        if self.opts_mode.mode == "target" and self.opts_mode.target_bytes() < 1024:
            return "Choose a target size of at least 1 KB."
        return None

    def run(self) -> None:
        if self.opts_mode.mode == "maximum" and ctx().settings.get("confirm_maximum_mode", True) and self.files():
            confirm(self.window(), "Use maximum compression?",
                    "Images will be aggressively downsampled and re-encoded, so visible quality loss is likely. "
                    "Your original files are not modified.", confirm_text="Compress anyway", icon="warning",
                    on_result=lambda ok: ok and super(CompressPage, self).run())
            return
        super().run()

    def make_tasks(self):
        files = self.files()
        base = self.opts_mode.params()
        outs = reserve_outputs([(f, self.out_picker.output_path(f, "compress")) for f in files])
        tasks = []
        for f, out in zip(files, outs):
            params = dict(base, input=f, output=out, **self.common_params(f))
            if self.protect_toggle.isChecked():
                params["protect"] = self.protect.params()
            tasks.append(self.task("compress", params, f))
        return tasks

    def processing_title(self) -> str:
        return "Compressing" + (f" {len(self.files())} documents" if len(self.files()) > 1 else "")

    def reset(self) -> None:
        super().reset()
        self.analysis.clear()
        self.analysis_card.setVisible(False)
        self._update_estimate()


fade_in  # noqa
