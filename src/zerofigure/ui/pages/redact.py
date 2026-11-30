"""Permanent redaction: mark areas on the page, search terms and patterns, review, then apply."""
from __future__ import annotations

import os
import uuid

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import (QHBoxLayout, QListWidget, QListWidgetItem, QScrollArea, QStackedWidget, QVBoxLayout,
                               QWidget)

from zerofigure.app.context import ctx
from zerofigure.components.cards import Card
from zerofigure.components.controls import Badge, Button, CheckBox, Text, Toggle
from zerofigure.components.feedback import InlineAlert, ask_password, confirm
from zerofigure.components.files import PDF_EXT, DropZone
from zerofigure.components.inputs import ComboBox, Field, LineEdit
from zerofigure.components.viewer import DocumentViewer
from zerofigure.motion.engine import fade_in
from zerofigure.themes.theme import qcolor, theme, with_alpha
from zerofigure.themes.tokens import Motion
from zerofigure.ui.pages.base import OutputFolderPicker, Page, SectionCard
from zerofigure.ui.processing import ProcessingView, ResultView
from zerofigure.workers.jobs import Task

PATTERNS = [("email", "Email addresses"), ("phone", "Phone numbers"), ("ssn", "US Social Security numbers"),
            ("credit_card", "Credit card numbers (Luhn-checked)"), ("iban", "IBAN bank accounts (checksum)"),
            ("ip", "IP addresses"), ("date", "Dates")]


class RedactPage(Page):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, "Redact PDF", "Permanently remove sensitive text, images and areas - not just cover "
                         "them.", "redact")
        self.src: str | None = None
        self.areas: list[dict] = []        # {id, page, rect}
        self.matches: list[dict] = []      # from redact_scan
        self.scanned_pages: list[int] = []
        self.states = QStackedWidget()
        self.body_layout.addWidget(self.states, 1)
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.setContentsMargins(0, 0, 0, 0)
        self.drop = DropZone(empty, exts=PDF_EXT, multiple=False, folders=False)
        self.drop.files_dropped.connect(self.accept_files)
        el.addWidget(self.drop)
        self.states.addWidget(empty)
        # editor
        ed = QWidget()
        hl = QHBoxLayout(ed)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(16)
        vcard = Card(padding=12)
        self.viewer = DocumentViewer(vcard)
        self.viewer.select_regions = True
        self.viewer.overlay = self._paint_overlay
        self.viewer.regionSelected.connect(self._add_area)
        vcard.lay.addWidget(Text("Drag on the page to mark an area for redaction.", "caption", "text_3"))
        vcard.lay.addWidget(self.viewer, 1)
        hl.addWidget(vcard, 3)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setMinimumWidth(360)
        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 8, 0)
        sl.setSpacing(14)
        # search
        s = SectionCard("Find sensitive information", icon="search")
        self.terms = LineEdit("", "Words or phrases, separated by ;")
        s.add(Field("Search terms", self.terms))
        row = QHBoxLayout()
        self.case = CheckBox("Match case", False)
        self.whole = CheckBox("Whole words", True)
        row.addWidget(self.case)
        row.addWidget(self.whole)
        row.addStretch(1)
        s.add(layout=row)
        self.pattern_checks = {}
        for key, label in PATTERNS:
            cb = CheckBox(label, key in ("email", "phone"))
            self.pattern_checks[key] = cb
            s.add(cb)
        self.custom_re = LineEdit("", r"Custom pattern, e.g. EMP-\d{6}")
        s.add(Field("Custom identification pattern (regular expression)", self.custom_re))
        self.scan_btn = Button("Find matches", "search", "secondary")
        self.scan_btn.clicked.connect(self.scan)
        s.add(self.scan_btn)
        sl.addWidget(s)
        # review
        rv = SectionCard("Review", "Uncheck anything that should stay. Click to jump to it.", icon="list")
        self.review_alert = InlineAlert("", "", "warning")
        self.review_alert.setVisible(False)
        rv.add(self.review_alert)
        self.list = QListWidget()
        self.list.setMinimumHeight(200)
        self.list.itemChanged.connect(lambda _i: self.viewer.canvas.update())
        self.list.itemClicked.connect(self._jump)
        rv.add(self.list)
        self.count_label = Text("", "caption", "text_2", tabular=True)
        rv.add(self.count_label)
        clear = Button("Clear marked areas", "close", "ghost", small=True)
        clear.clicked.connect(self._clear_areas)
        rv.add(clear)
        sl.addWidget(rv)
        # options
        op = SectionCard("Redaction options", icon="redact")
        self.images = ComboBox(["Blank the covered part of images", "Remove whole images that overlap", "Leave images"],
                               data=["blank_area", "remove", "none"])
        op.add(Field("Images under redactions", self.images))
        self.graphics = CheckBox("Remove vector graphics under redactions", True)
        op.add(self.graphics)
        self.meta = CheckBox("Remove document metadata", True)
        op.add(self.meta)
        self.label = LineEdit("", "Optional overlay text, e.g. REDACTED")
        op.add(Field("Label on redaction boxes", self.label))
        sl.addWidget(op)
        sl.addStretch(1)
        sa.setWidget(side)
        hl.addWidget(sa, 2)
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.addWidget(ed, 1)
        bar = QHBoxLayout()
        self.doc_label = Text("", "small", "text_2")
        bar.addWidget(self.doc_label)
        bar.addStretch(1)
        self.out_picker = OutputFolderPicker()
        bar.addWidget(self.out_picker, 1)
        close = Button("Close", "close", "ghost")
        close.clicked.connect(self.close_doc)
        bar.addWidget(close)
        self.apply_btn = Button("Apply redaction", "redact", "danger")
        self.apply_btn.clicked.connect(self.apply)
        bar.addWidget(self.apply_btn)
        wl.addLayout(bar)
        self.states.addWidget(wrap)
        self.processing = ProcessingView("redact")
        self.states.addWidget(self.processing)
        self.result = ResultView("redact")
        self.result.anotherRequested.connect(self.close_doc)
        self.result.compareRequested.connect(lambda a, b: ctx().navigate("compare", a=a, b=b))
        self.states.addWidget(self.result)

    # ------------------------------------------------------------------ loading
    def browse(self) -> None:
        self.drop.browse()

    def accept_files(self, paths: list[str]) -> None:
        pdfs = [p for p in paths if p.lower().endswith(".pdf")]
        if pdfs:
            self.load(pdfs[0])

    def load(self, path: str, pw: str | None = None) -> None:
        def got(info: dict):
            if info.get("needs_password"):
                ask_password(self.window(), "Password required", f"“{os.path.basename(path)}” is encrypted.",
                             lambda p: p and (ctx().remember_password(path, p), self.load(path, p)))
                return
            if info.get("error"):
                ctx().toast("Cannot open document", info["error"], "error")
                return
            self.src = path
            self.areas, self.matches, self.scanned_pages = [], [], []
            self._refresh_list()
            self.viewer.title.setText(os.path.basename(path))
            self.viewer.load(path, pw or ctx().password_for(path))
            sig = " · digitally signed (signatures will be invalidated)" if info.get("signatures") else ""
            self.doc_label.setText(f"{os.path.basename(path)} · {info.get('pages')} pages{sig}")
            self.states.setCurrentIndex(1)
            fade_in(self.states.currentWidget(), Motion.SCREEN)
        ctx().renderer.doc_info(path, got, pw or ctx().password_for(path))

    def close_doc(self) -> None:
        self.src = None
        self.viewer.clear()
        self.states.setCurrentIndex(0)

    # ------------------------------------------------------------------ marking
    def _add_area(self, page: int, rect: QRectF) -> None:
        self.areas.append({"id": uuid.uuid4().hex[:8], "page": page,
                           "rect": [rect.left(), rect.top(), rect.right(), rect.bottom()]})
        self._refresh_list()

    def _clear_areas(self) -> None:
        self.areas.clear()
        self._refresh_list()

    def _patterns(self) -> list[str]:
        pats = [k for k, cb in self.pattern_checks.items() if cb.isChecked()]
        if self.custom_re.text().strip():
            pats.append("custom:" + self.custom_re.text().strip())
        return pats

    def _terms(self) -> list[dict]:
        return [{"text": t.strip(), "case_sensitive": self.case.isChecked(), "whole_word": self.whole.isChecked()}
                for t in self.terms.text().split(";") if t.strip()]

    def scan(self) -> None:
        if not self.src:
            return
        params = {"input": self.src, "terms": self._terms(), "patterns": self._patterns()}
        pw = ctx().password_for(self.src)
        if pw:
            params["password"] = pw
        self.scan_btn.set_loading(True, "Searching…")
        job = ctx().jobs.run_one("Find sensitive content", "redact", "redact_scan", params, record_history=False,
                                 input_path=self.src)

        def done():
            self.scan_btn.set_loading(False, "Find matches")
            r = job.tasks[0].result or {}
            if r.get("status") != "success":
                ctx().toast("Search failed", r.get("message", ""), "error")
                return
            d = r.get("details") or {}
            self.matches = [dict(m, checked=True) for m in d.get("matches") or []]
            self.scanned_pages = d.get("scanned_pages") or []
            self._refresh_list()
            ctx().toast(f"{len(self.matches)} match(es) found", "Review them before applying.", "info")
        job.finished.connect(done)

    def _refresh_list(self) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for a in self.areas:
            it = QListWidgetItem(f"Marked area · page {a['page'] + 1}")
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            it.setData(Qt.ItemDataRole.UserRole, ("area", a["id"]))
            self.list.addItem(it)
        for m in self.matches:
            text = (m.get("text") or "")[:60]
            it = QListWidgetItem(f"{m.get('kind', 'match')} · p.{m['page'] + 1} · {text}")
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if m.get("checked", True) else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, ("match", m["id"]))
            self.list.addItem(it)
        self.list.blockSignals(False)
        self.count_label.setText(f"{len(self.areas)} area(s) · {len(self.matches)} match(es)")
        if self.scanned_pages:
            pages = ", ".join(str(p + 1) for p in self.scanned_pages[:12])
            self.review_alert.set("Some pages have no extractable text",
                                  f"Pages {pages}{'…' if len(self.scanned_pages) > 12 else ''} look scanned. Search cannot "
                                  "find text inside images - mark those areas manually or run OCR first.", "warning")
            self.review_alert.setVisible(True)
        else:
            self.review_alert.setVisible(False)
        self.viewer.canvas.update()

    def _checked(self) -> tuple[list[dict], list[dict]]:
        areas, matches = [], []
        ids = {}
        for i in range(self.list.count()):
            it = self.list.item(i)
            kind, key = it.data(Qt.ItemDataRole.UserRole)
            ids[(kind, key)] = it.checkState() == Qt.CheckState.Checked
        for a in self.areas:
            if ids.get(("area", a["id"]), True):
                areas.append(a)
        for m in self.matches:
            if ids.get(("match", m["id"]), True):
                matches.append(m)
        return areas, matches

    def _jump(self, it: QListWidgetItem) -> None:
        kind, key = it.data(Qt.ItemDataRole.UserRole)
        src = self.areas if kind == "area" else self.matches
        for x in src:
            if x["id"] == key:
                self.viewer.go_to(x["page"])

    def _paint_overlay(self, page: int, p, rect: QRectF, zoom: float) -> None:
        areas, matches = self._checked()
        pal = theme().p
        for item, color in [(a, pal.error) for a in areas] + [(m, pal.warning) for m in matches]:
            if item["page"] != page:
                continue
            x0, y0, x1, y1 = item["rect"]
            r = QRectF(rect.left() + x0 * zoom, rect.top() + y0 * zoom, (x1 - x0) * zoom, (y1 - y0) * zoom)
            p.setPen(QPen(qcolor(color), 1.5))
            p.setBrush(with_alpha(color, 0.25))
            p.drawRect(r)

    # ------------------------------------------------------------------ apply
    def apply(self) -> None:
        if not self.src:
            return
        areas, matches = self._checked()
        terms, patterns = self._terms(), self._patterns()
        if not areas and not matches and not terms and not patterns:
            ctx().toast("Nothing to redact", "Mark an area or search for terms first.", "info")
            return
        if self.matches and not matches and not areas:
            ctx().toast("All matches are unchecked", "", "info")
            return
        msg = ("Redaction permanently removes the selected content from a new copy of the document. It cannot be "
               "undone in that copy. Your original file is not modified.")
        confirm(self.window(), "Apply permanent redaction?", msg, confirm_text="Redact permanently", danger=True,
                icon="redact", on_result=lambda ok: ok and self._run(areas, matches))

    def _run(self, areas: list[dict], matches: list[dict]) -> None:
        if not self.out_picker.prepare([self.src], kind="file", op="redact"):
            return
        out = self.out_picker.output_path(self.src, "redact")
        all_areas = [{"page": a["page"], "rect": a["rect"]} for a in areas] + \
                    [{"page": m["page"], "rect": m["rect"]} for m in matches]
        params = {"input": self.src, "output": out, "areas": all_areas,
                  "terms": [] if self.matches else self._terms(),
                  "patterns": [] if self.matches else self._patterns(),
                  "images": self.images.currentData(), "graphics": self.graphics.isChecked(), "fill": "#000000",
                  "label": self.label.text().strip() or None, "remove_metadata": self.meta.isChecked(),
                  "allow_signature_invalidation": True,
                  "scrub_strings": [m.get("text") for m in matches if m.get("text")]}
        pw = ctx().password_for(self.src)
        if pw:
            params["password"] = pw
        job = ctx().jobs.submit("Redact PDF", "redact", [Task("redact", params, os.path.basename(self.src), input_path=self.src)])
        self.processing.bind(job, "Redacting…")
        self.states.setCurrentWidget(self.processing)
        job.finished.connect(lambda: (self.result.show_job(job, headline_ok="Redaction applied"),
                                      self.states.setCurrentWidget(self.result)))


QColor, Badge, Toggle  # noqa
