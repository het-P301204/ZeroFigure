"""Compare PDFs: synchronised side-by-side, swipe with difference overlay, text differences."""
from __future__ import annotations

import os
import shutil
import uuid

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (QHBoxLayout, QListWidget, QListWidgetItem, QStackedWidget, QTextBrowser, QVBoxLayout,
                               QWidget)

from zerofigure.app.context import ctx
from zerofigure.components.cards import Card, IconTile
from zerofigure.components.controls import Badge, Button, IconButton, Text, Toggle
from zerofigure.components.feedback import InlineAlert
from zerofigure.components.files import PDF_EXT, DropZone, Thumb
from zerofigure.components.tabs import Tabs
from zerofigure.components.viewer import CompareViewer, SwipeView
from zerofigure.motion.engine import fade_in
from zerofigure.themes.theme import css, theme
from zerofigure.themes.tokens import Motion
from zerofigure.ui.pages.base import Page
from zerofigure.utils.fmt import human_size
from zerofigure.workers.jobs import Task


class _Slot(Card):
    def __init__(self, label: str, page: "ComparePage"):
        super().__init__(padding=12)
        from PySide6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.page = page
        self.path: str | None = None
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(Badge(label, "accent"), 0, Qt.AlignmentFlag.AlignTop)
        self.thumb = Thumb(self, width=34, height=44, radius=5)
        self.thumb.setVisible(False)
        head.addWidget(self.thumb)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        self.name = Text(f"Document {label}", "body_medium", "text")
        self.meta = Text("No document selected", "caption", "text_2")
        texts.addWidget(self.name)
        texts.addWidget(self.meta)
        head.addLayout(texts, 1)
        self.lay.addLayout(head)
        self.drop = DropZone(self, exts=PDF_EXT, multiple=False, folders=False, compact=True)
        self.drop.compact_title = f"Choose document {label}"
        self.drop.files_dropped.connect(lambda f: self.set_path(f[0]))
        self.lay.addWidget(self.drop)

    def set_path(self, p: str) -> None:
        self.path = p
        self.name.setText(os.path.basename(p))
        self.name.setToolTip(p)
        self.thumb.setVisible(True)
        self.thumb.load(p, 0)
        self.drop.compact_title = "Choose a different document"
        self.drop.update()
        from zerofigure.utils.fmt import human_size

        def got(info: dict):
            try:
                pages = info.get("pages")
                self.meta.setText(f"{human_size(info.get('size'))} · {pages} page{'s' if pages != 1 else ''}"
                                  if pages else (info.get("error") or "Password required"))
            except RuntimeError:
                pass
        ctx().renderer.doc_info(p, got, ctx().password_for(p))
        self.page._update()


class ComparePage(Page):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, "Compare PDFs", "Visual similarity and exact text equivalence, reported separately.",
                         "compare")
        self.diff_dir = None
        top = QHBoxLayout()
        top.setSpacing(14)
        self.a = _Slot("A", self)
        self.b = _Slot("B", self)
        top.addWidget(self.a, 1)
        top.addWidget(self.b, 1)
        self.body_layout.addLayout(top)
        actions = QHBoxLayout()
        actions.addStretch(1)
        self.swap = Button("Swap A and B", "reverse", "ghost")
        self.swap.clicked.connect(self._swap)
        self.run_btn = Button("Compare", "compare", "primary")
        self.run_btn.clicked.connect(self.run)
        actions.addWidget(self.swap)
        actions.addWidget(self.run_btn)
        self.body_layout.addLayout(actions)
        from zerofigure.components.feedback import EmptyState
        self.placeholder = EmptyState("Choose two documents", "Drop a PDF into A and B - for example an original and "
                                      "its compressed copy - then press Compare.", "search")
        self.body_layout.addWidget(self.placeholder, 1)
        self.summary = Card(padding=16)
        sl = QHBoxLayout()
        self.verdict_icon = IconTile("compare", self.summary, 40)
        sl.addWidget(self.verdict_icon)
        vt = QVBoxLayout()
        vt.setSpacing(2)
        self.verdict = Text("", "section", "text", wrap=True)
        self.verdict_sub = Text("", "small", "text_2", wrap=True, tabular=True)
        vt.addWidget(self.verdict)
        vt.addWidget(self.verdict_sub)
        sl.addLayout(vt, 1)
        self.badges = QHBoxLayout()
        sl.addLayout(self.badges)
        self.summary.lay.addLayout(sl)
        self.summary.setVisible(False)
        self.body_layout.addWidget(self.summary)
        self.tabs = Tabs()
        self.side = CompareViewer(left_title="A", right_title="B")
        self.tabs.add("Side by side", self.side)
        swipe_w = QWidget()
        sw = QVBoxLayout(swipe_w)
        sw.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.prev = IconButton("chevron-left", "Previous page", size=30, icon_size=15)
        self.page_lbl = Text("", "small", "text_2", tabular=True)
        self.next = IconButton("chevron-right", "Next page", size=30, icon_size=15)
        self.diff_toggle = Toggle(True)
        bar.addWidget(self.prev)
        bar.addWidget(self.page_lbl)
        bar.addWidget(self.next)
        bar.addStretch(1)
        bar.addWidget(Text("Highlight differences", "small", "text"))
        bar.addWidget(self.diff_toggle)
        sw.addLayout(bar)
        self.swipe = SwipeView()
        sw.addWidget(self.swipe, 1)
        sw.addWidget(Text("Drag the divider: A on the left, B on the right. Highlighting shows pixels that differ.",
                          "caption", "text_3"))
        self.tabs.add("Swipe", swipe_w)
        self.pages_list = QListWidget()
        self.text_view = QTextBrowser()
        self.text_view.setOpenLinks(False)
        tw = QWidget()
        tl = QHBoxLayout(tw)
        tl.setContentsMargins(0, 0, 0, 0)
        self.pages_list.setFixedWidth(230)
        tl.addWidget(self.pages_list)
        tl.addWidget(self.text_view, 1)
        self.tabs.add("Text differences", tw)
        self.tabs.setVisible(False)
        self.body_layout.addWidget(self.tabs, 1)
        self.body_layout.addStretch(0)
        self.prev.clicked.connect(lambda: self._swipe_page(-1))
        self.next.clicked.connect(lambda: self._swipe_page(1))
        self.diff_toggle.toggled.connect(self._diff_toggled)
        self.pages_list.currentRowChanged.connect(self._show_text_page)
        self.result: dict = {}
        self.swipe_index = 0
        self._update()

    def on_enter(self, **kwargs) -> None:
        if kwargs.get("a") and kwargs.get("b"):
            self.a.set_path(kwargs["a"])
            self.b.set_path(kwargs["b"])
            self.run()
        elif kwargs.get("files"):
            self.accept_files(kwargs["files"])

    def browse(self) -> None:
        (self.a if not self.a.path else self.b).drop.browse()

    def accept_files(self, paths: list[str]) -> None:
        pdfs = [p for p in paths if p.lower().endswith(".pdf")]
        if len(pdfs) >= 2:
            self.a.set_path(pdfs[0])
            self.b.set_path(pdfs[1])
        elif pdfs:
            (self.a if not self.a.path else self.b).set_path(pdfs[0])

    def _swap(self) -> None:
        a, b = self.a.path, self.b.path
        if a and b:
            self.a.set_path(b)
            self.b.set_path(a)

    def _update(self) -> None:
        self.run_btn.setEnabled(bool(self.a.path and self.b.path))

    def run(self) -> None:
        if not (self.a.path and self.b.path):
            return
        if self.diff_dir and os.path.isdir(self.diff_dir):
            shutil.rmtree(self.diff_dir, ignore_errors=True)
        # page-difference images show document content: keep them in the configured temp folder
        # and delete them when the app quits
        root = getattr(ctx().jobs, "temp_root", None)
        if not root:
            from zerofigure.app.paths import default_temp_root
            root = str(default_temp_root())
        self.diff_dir = os.path.join(root, f"zf-compare-{uuid.uuid4().hex[:8]}")
        os.makedirs(self.diff_dir, exist_ok=True)
        if not getattr(self, "_cleanup_hooked", False):
            from PySide6.QtWidgets import QApplication
            app = QApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(lambda: self.diff_dir and shutil.rmtree(self.diff_dir, ignore_errors=True))
                self._cleanup_hooked = True
        params = {"a": self.a.path, "b": self.b.path, "dpi": 72, "max_pages": 50, "diff_dir": self.diff_dir}
        for k, p in (("password_a", self.a.path), ("password_b", self.b.path)):
            pw = ctx().password_for(p)
            if pw:
                params[k] = pw
        self.run_btn.set_loading(True, "Comparing…")
        job = ctx().jobs.submit("Compare PDFs", "compare", [Task("compare", params, "A ↔ B", input_path=self.a.path)],
                                record_history=False)
        job.finished.connect(lambda: self._done(job))
        self.side.load(self.a.path, self.b.path, ctx().password_for(self.a.path), ctx().password_for(self.b.path))
        self.placeholder.setVisible(False)
        self.tabs.setVisible(True)

    def _done(self, job) -> None:
        self.run_btn.set_loading(False, "Compare")
        r = job.tasks[0].result or {}
        if r.get("status") not in ("success", "warning"):
            ctx().toast("Comparison failed", r.get("message", ""), "error")
            return
        d = r.get("details") or {}
        self.result = d
        text = d.get("text") or {}
        vis = (d.get("visual") or {}).get("pages") or []
        ssims = [p.get("ssim") for p in vis if p.get("ssim") is not None]
        pages = d.get("pages") or [0, 0]
        sizes = d.get("sizes") or [0, 0]
        identical = bool(text.get("identical")) and pages[0] == pages[1]
        min_ssim = min(ssims) if ssims else None
        self.verdict.setText(d.get("verdict") or ("Text content is identical" if identical else "Documents differ"))
        sub = [f"Pages {pages[0]} vs {pages[1]}", f"Size {human_size(sizes[0])} vs {human_size(sizes[1])}"]
        if min_ssim is not None:
            sub.append(f"Lowest page similarity (SSIM) {min_ssim:.4f}")
        self.verdict_sub.setText(" · ".join(sub))
        while self.badges.count():
            w = self.badges.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.badges.addWidget(Badge("Text identical" if text.get("identical") else "Text differs",
                                    "success" if text.get("identical") else "warning"))
        if min_ssim is not None:
            self.badges.addWidget(Badge("Visually similar" if min_ssim >= 0.97 else "Visual differences",
                                        "success" if min_ssim >= 0.97 else "warning"))
        self.verdict_icon.set_icon("success" if identical else "compare", "accent" if identical else "warning")
        self.summary.setVisible(True)
        fade_in(self.summary, Motion.STATE)
        self.pages_list.clear()
        for pg in text.get("pages") or []:
            ratio = pg.get("ratio")
            it = QListWidgetItem(f"Page {pg.get('page', 0) + 1}  ·  {ratio * 100:.1f}% same" if ratio is not None else
                                 f"Page {pg.get('page', 0) + 1}")
            it.setData(Qt.ItemDataRole.UserRole, pg)
            self.pages_list.addItem(it)
        if self.pages_list.count():
            self.pages_list.setCurrentRow(0)
        else:
            self.text_view.setHtml("<p>No text differences.</p>")
        self.swipe_index = 0
        self._load_swipe()

    def _show_text_page(self, row: int) -> None:
        it = self.pages_list.item(row)
        if it is None:
            return
        pg = it.data(Qt.ItemDataRole.UserRole) or {}
        pal = theme().p
        import html
        parts = []
        for op, txt in pg.get("diff") or []:
            t = html.escape(str(txt))
            if op in ("-", "delete", -1, "removed"):
                parts.append(f'<span style="background:{css(pal.error_soft)};color:{css(pal.error)};text-decoration:line-through">{t}</span>')
            elif op in ("+", "insert", 1, "added"):
                parts.append(f'<span style="background:{css(pal.success_soft)};color:{css(pal.success)}">{t}</span>')
            else:
                parts.append(f'<span style="color:{css(pal.text_2)}">{t}</span>')
        body = "".join(parts) or "<i>Text on this page is identical.</i>"
        self.text_view.setHtml(f'<div style="font-size:13px;line-height:1.5;white-space:pre-wrap">{body}</div>')

    def _swipe_page(self, d: int) -> None:
        vis = (self.result.get("visual") or {}).get("pages") or []
        n = max(len(vis), 1)
        self.swipe_index = max(0, min(n - 1, self.swipe_index + d))
        self._load_swipe()

    def _diff_toggled(self, on: bool) -> None:
        self.swipe.show_diff = on
        self.swipe.update()

    def _load_swipe(self) -> None:
        vis = (self.result.get("visual") or {}).get("pages") or []
        i = self.swipe_index
        info = vis[i] if i < len(vis) else {}
        ssim = info.get("ssim")
        self.page_lbl.setText(f"Page {i + 1}" + (f" of {len(vis)}" if vis else "") +
                              (f" · SSIM {ssim:.4f}" if ssim is not None else ""))
        params = {"a": self.a.path, "b": self.b.path, "page": i, "width_px": 1000}
        for k, p in (("password_a", self.a.path), ("password_b", self.b.path)):
            pw = ctx().password_for(p)
            if pw:
                params[k] = pw

        def done(res: dict, i=i, diff=info.get("diff_png")):
            try:
                if i != self.swipe_index:
                    return
                det = res.get("details") or {}
                imgs = []
                for k in ("a", "b"):
                    q = QImage()
                    if det.get(k):
                        q.loadFromData(det[k], "PNG")
                    imgs.append(q if not q.isNull() else None)
                dimg = QImage(diff) if diff and os.path.exists(diff) else None
                self.swipe.show_diff = self.diff_toggle.isChecked()
                self.swipe.set_images(imgs[0], imgs[1], dimg if dimg is not None and not dimg.isNull() else None)
            except RuntimeError:
                pass
        ctx().renderer.call("render_pair", params, done)


Thumb, InlineAlert, QStackedWidget  # noqa
