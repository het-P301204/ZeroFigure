"""PDF Inspector: structure, fonts, images, active content, storage breakdown and recommendations."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QGridLayout, QHBoxLayout, QHeaderView, QScrollArea, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from zerofigure.app.context import ctx
from zerofigure.components.cards import Card, IconTile, StatCard
from zerofigure.components.charts import DonutChart
from zerofigure.components.controls import Badge, Button, Skeleton, Text
from zerofigure.components.feedback import InlineAlert, ask_password
from zerofigure.components.files import PDF_EXT, DropZone
from zerofigure.components.tabs import Tabs
from zerofigure.motion.engine import fade_in, stagger_fade
from zerofigure.themes.tokens import Motion
from zerofigure.ui.pages.base import Page
from zerofigure.utils.fmt import human_size
from zerofigure.workers.jobs import Task


def table(headers: list[str], rows: list[list], max_rows: int = 500, stretch: int = 0) -> QTableWidget:
    t = QTableWidget(min(len(rows), max_rows), len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setShowGrid(False)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.verticalHeader().setDefaultSectionSize(34)
    hh = t.horizontalHeader()
    for i in range(len(headers)):
        hh.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch if i == stretch else QHeaderView.ResizeMode.ResizeToContents)
    hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    for c in range(len(headers)):
        if rows and isinstance(rows[0][c], (int, float)):
            t.horizontalHeaderItem(c).setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    for r, row in enumerate(rows[:max_rows]):
        for c, v in enumerate(row):
            it = QTableWidgetItem("-" if v is None or v == "" else str(v))
            if isinstance(v, (int, float)):
                it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            t.setItem(r, c, it)
    t.setMinimumHeight(min(420, 44 + 34 * min(len(rows), 10)))
    return t


class InspectorPage(Page):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, "PDF Inspector", "Understand what's inside a document and how to optimise it.",
                         "inspector")
        self.path: str | None = None
        self.states = QStackedWidget()
        self.body_layout.addWidget(self.states, 1)
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.setContentsMargins(0, 0, 0, 0)
        self.drop = DropZone(empty, exts=PDF_EXT, multiple=False, folders=False)
        self.drop.files_dropped.connect(self.accept_files)
        el.addWidget(self.drop)
        self.states.addWidget(empty)
        loading = QWidget()
        ll = QVBoxLayout(loading)
        for h in (120, 220, 260):
            ll.addWidget(Skeleton(height=h, radius=16))
        ll.addStretch(1)
        self.states.addWidget(loading)
        self.report_area = QScrollArea()
        self.report_area.setWidgetResizable(True)
        self.states.addWidget(self.report_area)
        self.another = Button("Inspect another", "file", "ghost")
        self.another.clicked.connect(lambda: self.states.setCurrentIndex(0))
        self.header_actions.addWidget(self.another)
        self.another.setVisible(False)

    def browse(self) -> None:
        self.drop.browse()

    def accept_files(self, paths: list[str]) -> None:
        pdfs = [p for p in paths if p.lower().endswith(".pdf")]
        if pdfs:
            self.inspect(pdfs[0])

    def inspect(self, path: str, password: str | None = None) -> None:
        self.path = path
        self.states.setCurrentIndex(1)
        params = {"input": path}
        pw = password or ctx().password_for(path)
        if pw:
            params["password"] = pw
        job = ctx().jobs.submit("Inspect PDF", "inspector", [Task("inspect", params, os.path.basename(path), input_path=path)],
                                record_history=False)
        job.finished.connect(lambda: self._show(job, path))

    def _show(self, job, path: str) -> None:
        r = job.tasks[0].result or {}
        if r.get("status") not in ("success", "warning"):
            code = (r.get("details") or {}).get("error_code")
            if code == "needs_password":
                ask_password(self.window(), "Password required", f"“{os.path.basename(path)}” is encrypted.",
                             lambda pw: (ctx().remember_password(path, pw), self.inspect(path, pw)) if pw else
                             self.states.setCurrentIndex(0))
                return
            self.states.setCurrentIndex(0)
            self.drop.show_error(r.get("message") or "Inspection failed.")
            return
        d = r.get("details") or {}
        self.report_area.setWidget(self._report(d, path))
        self.states.setCurrentIndex(2)
        self.another.setVisible(True)
        fade_in(self.report_area, Motion.SCREEN)

    def _report(self, d: dict, path: str) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 8, 12)
        lay.setSpacing(16)
        f = d.get("file") or {}
        head = Card(padding=16)
        hl = QHBoxLayout()
        hl.addWidget(IconTile("file", head, 40))
        tl = QVBoxLayout()
        tl.setSpacing(2)
        tl.addWidget(Text(os.path.basename(path), "section", "text"))
        tl.addWidget(Text(path, "caption", "text_3", selectable=True))
        hl.addLayout(tl, 1)
        for label, cond, kind in (("Encrypted", f.get("encrypted"), "warning"), ("Signed", f.get("signatures"), "info"),
                                  ("Tagged", f.get("tagged"), "success"), ("Linearized", f.get("linearized"), "neutral")):
            if cond:
                hl.addWidget(Badge(label, kind))
        comp = Button("Compress this PDF", "compress", "primary")
        comp.clicked.connect(lambda: ctx().navigate("compress", files=[path]))
        hl.addWidget(comp)
        head.lay.addLayout(hl)
        lay.addWidget(head)
        stats = QHBoxLayout()
        stats.setSpacing(14)
        tiles = []
        for title, icon, val, fmt in (("File size", "drive", f.get("size") or 0, human_size),
                                      ("Pages", "file", f.get("pages") or 0, lambda v: f"{int(v):,}"),
                                      ("Images", "image", len(d.get("images") or []), lambda v: f"{int(v):,}"),
                                      ("Fonts", "text", len(d.get("fonts") or []), lambda v: f"{int(v):,}")):
            sc = StatCard(title, icon, formatter=fmt)
            sc.setMinimumHeight(110)
            sc.set_value(val, {"File size": f"PDF {f.get('version', '?')}", "Pages": "", "Images": "",
                               "Fonts": ""}.get(title, ""))
            stats.addWidget(sc)
            tiles.append(sc)
        lay.addLayout(stats)
        mid = QHBoxLayout()
        mid.setSpacing(16)
        st = Card(padding=18)
        st.lay.addWidget(Text("Estimated storage distribution", "card", "text"))
        donut = DonutChart(st)
        storage = d.get("storage") or {}
        items = [("Images", storage.get("images", 0)), ("Fonts", storage.get("fonts", 0)),
                 ("Page content", storage.get("content", 0)), ("Attachments", storage.get("attachments", 0)),
                 ("Other objects", storage.get("other", 0)), ("Structure overhead", storage.get("overhead", 0))]
        donut.set_data([(k, v) for k, v in items if v])
        st.lay.addWidget(donut)
        st.lay.addWidget(Text("Approximate: based on stored (compressed) stream sizes.", "caption", "text_3"))
        mid.addWidget(st, 3)
        rc = Card(padding=18)
        rc.lay.addWidget(Text("Recommendations", "card", "text"))
        recs = d.get("recommendations") or []
        if not recs:
            rc.lay.addWidget(Text("No specific recommendations - the document looks well optimised.", "body", "text_2", wrap=True))
        for rtext in recs[:8]:
            rc.lay.addWidget(InlineAlert(rtext, "", "info"))
        rc.lay.addStretch(1)
        mid.addWidget(rc, 2)
        lay.addLayout(mid)
        tabs = Tabs()
        imgs = d.get("images") or []
        tabs.add(f"Images ({len(imgs)})", table(["Page", "Size (px)", "Resolution", "Colour", "Encoding", "Stored"], [
            [i.get("page"), f"{i.get('width')}×{i.get('height')}",
             f"{int(i.get('dpi_x') or 0)}×{int(i.get('dpi_y') or 0)} dpi" if i.get("dpi_x") else "-",
             i.get("colorspace"), i.get("filter"), human_size(i.get("bytes") or 0)] for i in imgs], stretch=4))
        fonts = d.get("fonts") or []
        tabs.add(f"Fonts ({len(fonts)})", table(["Name", "Type", "Embedded", "Subset", "Encoding"], [
            [ft.get("name"), ft.get("type"), "Yes" if ft.get("embedded") else "No", "Yes" if ft.get("subset") else "No",
             ft.get("encoding")] for ft in fonts]))
        ann = d.get("annotations") or {}
        forms = d.get("forms") or {}
        att = d.get("attachments") or []
        links = d.get("external_links") or []
        act_rows = [["Annotations", ann.get("total", 0), ", ".join(f"{k}: {v}" for k, v in (ann.get("by_type") or {}).items())],
                    ["Form fields", forms.get("fields", 0), ", ".join(f"{k}: {v}" for k, v in (forms.get("by_type") or {}).items())],
                    ["Embedded files", len(att), ", ".join(f"{a.get('name')} ({human_size(a.get('size') or 0)})" for a in att[:6])],
                    ["JavaScript actions", d.get("javascript", 0), "Never executed by ZeroFigure"],
                    ["External links", len(links), ", ".join(links[:5])]]
        tabs.add("Content & actions", table(["Item", "Count", "Details"], act_rows))
        meta = d.get("metadata") or {}
        tabs.add("Metadata", table(["Property", "Value"], [[k, v] for k, v in meta.items() if v] +
                                   [["XMP packet", "Present" if d.get("xmp") else "None"],
                                    ["Producer", f.get("producer")], ["Creator", f.get("creator")],
                                    ["Encryption", f.get("encryption_method") or "None"]]))
        ps = d.get("page_sizes") or []
        tabs.add("Page sizes", table(["Size (pt)", "Pages"], [[f"{p.get('w')} × {p.get('h')}", p.get("count")] for p in ps]))
        tabs.setMinimumHeight(420)
        lay.addWidget(tabs)
        lay.addStretch(1)
        stagger_fade(tiles, step=40)
        return w


QGridLayout  # noqa
