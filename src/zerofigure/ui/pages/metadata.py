"""Metadata cleaner & sanitiser: inspect first, then remove only what the user selects."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from zerofigure.app.context import ctx
from zerofigure.components.cards import Card
from zerofigure.components.controls import Badge, Button, CheckBox, Skeleton, Text
from zerofigure.components.feedback import InlineAlert
from zerofigure.ui.pages.base import SectionCard, ToolPage, reserve_outputs

OPTIONS = [
    ("info", "Document properties", "Author, title, subject, keywords, creator, dates", True, False),
    ("xmp", "XMP metadata", "Extended metadata packet (editing history, tool names)", True, False),
    ("thumbnails", "Embedded page thumbnails", "Can reveal earlier page contents", True, False),
    ("piece_info", "Application private data", "PieceInfo left by editing software", True, False),
    ("comments", "Comments & markup", "Notes, highlights, reviewer names", False, True),
    ("hidden_layers", "Hidden layers", "Optional content that is switched off", False, True),
    ("embedded_files", "Embedded files", "Attachments inside the PDF", False, True),
    ("javascript", "JavaScript", "Scripts that run in some readers", False, True),
    ("external_actions", "External actions", "Launch, submit, remote-go-to and link-out actions", False, True),
    ("form_data", "Form field values", "Entered values in interactive forms", False, True),
]


class MetadataPage(ToolPage):
    key = "metadata"
    op_kind = "metadata"
    run_label = "Clean"
    run_icon = "broom"
    headline_ok = "Document cleaned"

    def build_options(self) -> None:
        self.found = SectionCard("Detected in document", "Inspected locally before anything is removed.", icon="inspector")
        self.found_grid = QGridLayout()
        self.found_grid.setHorizontalSpacing(14)
        self.found_grid.setVerticalSpacing(6)
        self.found.add(layout=self.found_grid)
        self.found_hint = Text("Add a PDF to inspect its hidden information.", "caption", "text_3", wrap=True)
        self.found.add(self.found_hint)
        self.skel = [Skeleton(height=14) for _ in range(4)]
        for s in self.skel:
            s.setVisible(False)
            self.found.add(s)
        self.opts.addWidget(self.found)
        c = SectionCard("Remove", "Items that can affect how the document works are off by default.", icon="broom")
        row = QHBoxLayout()
        b1 = Button("Privacy defaults", None, "ghost", small=True)
        b1.clicked.connect(lambda: self._preset(False))
        b2 = Button("Full sanitisation", "shield-check", "subtle", small=True)
        b2.clicked.connect(lambda: self._preset(True))
        row.addWidget(b1)
        row.addWidget(b2)
        row.addStretch(1)
        c.add(layout=row)
        self.checks: dict[str, CheckBox] = {}
        for key, label, desc, default, functional in OPTIONS:
            item = QVBoxLayout()            # checkbox + its description, tightly grouped and indented
            item.setSpacing(1)
            cb = CheckBox(label, default)
            cb.setToolTip(desc + (" — may change how the document behaves." if functional else ""))
            self.checks[key] = cb
            item.addWidget(cb)
            d = Text(desc + (" · may change how the document works" if functional else ""), "caption",
                     "warning" if functional else "text_3", wrap=True)
            d.setContentsMargins(28, 0, 0, 0)
            item.addWidget(d)
            c.add(layout=item)
        c.add(InlineAlert("Previous revisions are always discarded",
                          "The cleaned copy is fully rewritten, so incremental-save history is not carried over. "
                          "Note: deleting files on SSDs cannot guarantee forensic erasure of the original.", "info"))
        self.opts.addWidget(c)

    def _preset(self, full: bool) -> None:
        for key, _l, _d, default, functional in OPTIONS:
            self.checks[key].setChecked(True if full else default, emit=False)

    def on_files_changed(self) -> None:
        files = self.files()
        if not files:
            self._clear_found()
            self.found_hint.setText("Add a PDF to inspect its hidden information.")
            return
        self._inspect(files[0])

    def on_info(self, card, info: dict) -> None:
        if card.path == (self.files() or [None])[0] and not info.get("needs_password"):
            self._inspect(card.path)

    def _clear_found(self) -> None:
        while self.found_grid.count():
            w = self.found_grid.takeAt(0).widget()
            if w:
                w.deleteLater()

    def _inspect(self, path: str) -> None:
        if self.info_for(path).get("needs_password") and not ctx().password_for(path):
            return
        self._clear_found()
        for s in self.skel:
            s.setVisible(True)
        self.found_hint.setText(f"Inspecting {os.path.basename(path)}…")
        params = {"input": path}
        pw = ctx().password_for(path)
        if pw:
            params["password"] = pw
        job = ctx().jobs.run_one("Inspect metadata", "metadata", "metadata_inspect", params, record_history=False,
                                 input_path=path)
        job.finished.connect(lambda: self._show(job, path))

    def _show(self, job, path: str) -> None:
        for s in self.skel:
            s.setVisible(False)
        r = job.tasks[0].result or {}
        if r.get("status") != "success":
            self.found_hint.setText(r.get("message") or "Inspection failed.")
            return
        d = r.get("details") or {}
        rows: list[tuple[str, str, str]] = []
        for k, v in (d.get("info") or {}).items():
            if v:
                rows.append((k.capitalize(), str(v)[:120], "warning"))
        xmp = d.get("xmp") or {}
        if xmp.get("present"):
            rows.append(("XMP metadata", f"{xmp.get('size', 0)} bytes", "warning"))
        def add(label, n, kind="warning"):
            if n:
                rows.append((label, str(n), kind))
        add("Thumbnails", d.get("thumbnails"))
        ann = d.get("annotations") or {}
        add("Comments", ann.get("comments"))
        add("Hidden layers", ", ".join(d.get("hidden_layers") or []))
        ef = d.get("embedded_files") or []
        add("Embedded files", ", ".join(f.get("name", "?") for f in ef[:5]) + (f" (+{len(ef) - 5})" if len(ef) > 5 else ""))
        add("JavaScript", d.get("javascript"), "error")
        acts = d.get("external_actions") or []
        add("External actions", ", ".join(f"{a.get('type')}" for a in acts[:6]), "error")
        add("Revisions", (d.get("revisions") or 0) if (d.get("revisions") or 0) > 1 else 0, "info")
        add("Form fields", d.get("form_fields"), "info")
        if d.get("piece_info"):
            rows.append(("Application data", "PieceInfo present", "warning"))
        if not rows:
            self.found_hint.setText("No hidden metadata or active content was detected.")
            return
        self.found_hint.setText(f"{len(rows)} item(s) found in {os.path.basename(path)}")
        for i, (k, v, kind) in enumerate(rows):
            self.found_grid.addWidget(Badge(k, kind), i, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            t = Text(v, "caption", "text", wrap=True, selectable=True)
            self.found_grid.addWidget(t, i, 1)
        self.found_grid.setColumnStretch(1, 1)

    def validate(self) -> str | None:
        if not any(cb.isChecked() for cb in self.checks.values()):
            return "Select at least one item to remove."
        return None

    def make_tasks(self):
        files = self.files()
        remove = {k: cb.isChecked() for k, cb in self.checks.items()}
        outs = reserve_outputs([(f, ctx().output_path(f, "metadata_clean", out_dir=self.out_picker.resolve(f))) for f in files])
        return [self.task("metadata_clean", {"input": f, "output": o, "remove": remove, **self.common_params(f)}, f)
                for f, o in zip(files, outs)]


Card, QVBoxLayout, QWidget  # noqa
