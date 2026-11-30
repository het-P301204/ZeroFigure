"""Interactive page organiser: drag to reorder, rotate, delete, duplicate, insert, reverse, undo/redo."""
from __future__ import annotations

from zerofigure.app.performance import render_dpr

import copy
import itertools
import os

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QImage, QKeySequence, QPainter, QPen, QShortcut, QTransform
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget

from zerofigure.app.context import ctx
from zerofigure.components.base import painter
from zerofigure.components.cards import Card
from zerofigure.components.controls import Button, IconButton, Slider, Text
from zerofigure.components.feedback import Modal, ask_password
from zerofigure.components.files import PDF_EXT, DropZone
from zerofigure.components.icons import paint_icon
from zerofigure.motion.engine import fade_in
from zerofigure.themes.theme import mix, qcolor, theme, with_alpha
from zerofigure.themes.tokens import Font, Motion
from zerofigure.ui.pages.base import OutputFolderPicker, Page
from zerofigure.ui.processing import ProcessingView, ResultView
from zerofigure.workers.jobs import Task

_uid = itertools.count(1)


def new_ref(src: str, index: int, w: float = 595, h: float = 842, rotate: int = 0, blank: bool = False) -> dict:
    return {"uid": next(_uid), "src": src, "index": index, "rotate": rotate, "blank": blank, "w": w, "h": h}


class PageGrid(QWidget):
    """Thumbnail grid with multi-select and drag-to-reorder (custom painted for performance)."""

    changed = Signal()
    selectionChanged = Signal()
    preview = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.pages: list[dict] = []
        self.sel: set[int] = set()       # uids
        self.anchor: int | None = None
        self.thumb_w = 140
        self.images: dict[tuple, QImage] = {}
        self._drag_from: QPointF | None = None
        self._dragging = False
        self._drop_index: int | None = None
        self._hover = -1
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Pages")
        theme().changed.connect(self.update)

    # geometry ----------------------------------------------------------------------------
    def cell(self) -> QSize:
        return QSize(self.thumb_w + 24, int(self.thumb_w * 1.414) + 44)

    def cols(self) -> int:
        return max(1, (self.width() - 8) // self.cell().width())

    def rect_for(self, i: int) -> QRectF:
        c = self.cell()
        cols = self.cols()
        x0 = (self.width() - cols * c.width()) / 2
        return QRectF(x0 + (i % cols) * c.width(), 8 + (i // cols) * c.height(), c.width(), c.height())

    def relayout(self) -> None:
        rows = (len(self.pages) + self.cols() - 1) // self.cols()
        self.setMinimumHeight(rows * self.cell().height() + 24)
        self.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.relayout()

    def index_at(self, pos: QPointF) -> int:
        for i in range(len(self.pages)):
            if self.rect_for(i).contains(pos):
                return i
        return -1

    def insert_index_at(self, pos: QPointF) -> int:
        best, bd = len(self.pages), 1e9
        for i in range(len(self.pages) + 1):
            r = self.rect_for(min(i, max(0, len(self.pages) - 1)))
            x = r.left() if i < len(self.pages) else r.right()
            if i == len(self.pages) and self.pages:
                r = self.rect_for(len(self.pages) - 1)
                x = r.right()
            d = abs(pos.x() - x) + abs(pos.y() - r.center().y()) * 2
            if d < bd:
                bd, best = d, i
        return best

    # images --------------------------------------------------------------------------------
    def request(self, ref: dict) -> None:
        if ref["blank"]:
            return
        key = (ref["src"], ref["index"])
        if key in self.images:
            return
        self.images[key] = None  # type: ignore[assignment]
        dpr = render_dpr(self)
        w = int(min(512, max(128, self.thumb_w * dpr)) // 64 * 64)
        ctx().renderer.request(ref["src"], ref["index"], w, lambda img, key=key: self._got(key, img),
                               ctx().password_for(ref["src"]))

    def _got(self, key, img) -> None:
        try:
            if img is not None:
                self.images[key] = img
                self.update()
        except RuntimeError:
            pass

    # interaction ---------------------------------------------------------------------------
    def mousePressEvent(self, e):
        self.setFocus()
        i = self.index_at(e.position())
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if i < 0:
            self.sel.clear()
            self.selectionChanged.emit()
            self.update()
            return
        uid = self.pages[i]["uid"]
        mods = e.modifiers()
        if mods & Qt.KeyboardModifier.ShiftModifier and self.anchor is not None:
            a = next((k for k, p in enumerate(self.pages) if p["uid"] == self.anchor), i)
            lo, hi = sorted((a, i))
            self.sel = {p["uid"] for p in self.pages[lo:hi + 1]}
        elif mods & Qt.KeyboardModifier.ControlModifier:
            self.sel ^= {uid}
            self.anchor = uid
        else:
            if uid not in self.sel:
                self.sel = {uid}
            self.anchor = uid
        self._drag_from = e.position()
        self.selectionChanged.emit()
        self.update()

    def mouseMoveEvent(self, e):
        if self._drag_from is not None and e.buttons() & Qt.MouseButton.LeftButton:
            if not self._dragging and (e.position() - self._drag_from).manhattanLength() > 10:
                self._dragging = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if self._dragging:
                self._drop_index = self.insert_index_at(e.position())
                self.update()
        else:
            h = self.index_at(e.position())
            if h != self._hover:
                self._hover = h
                self.update()

    def mouseReleaseEvent(self, e):
        if self._dragging and self._drop_index is not None:
            self.move_selection_to(self._drop_index)
        self._dragging = False
        self._drop_index = None
        self._drag_from = None
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()

    def mouseDoubleClickEvent(self, e):
        i = self.index_at(e.position())
        if i >= 0:
            self.preview.emit(i)

    def leaveEvent(self, e):
        self._hover = -1
        self.update()

    def keyPressEvent(self, e):
        k = e.key()
        if not self.pages:
            return super().keyPressEvent(e)
        cur = next((i for i, p in enumerate(self.pages) if p["uid"] == self.anchor), 0)
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Up: -self.cols(), Qt.Key.Key_Down: self.cols()}.get(k)
        if step is not None:
            n = max(0, min(len(self.pages) - 1, cur + step))
            uid = self.pages[n]["uid"]
            if e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.sel.add(uid)
            else:
                self.sel = {uid}
            self.anchor = uid
            self.selectionChanged.emit()
            self.update()
            return
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Space):
            self.preview.emit(cur)
            return
        super().keyPressEvent(e)

    def move_selection_to(self, idx: int) -> None:
        moving = [p for p in self.pages if p["uid"] in self.sel]
        if not moving:
            return
        before = sum(1 for p in self.pages[:idx] if p["uid"] in self.sel)
        rest = [p for p in self.pages if p["uid"] not in self.sel]
        idx -= before
        new = rest[:idx] + moving + rest[idx:]
        if [p["uid"] for p in new] != [p["uid"] for p in self.pages]:
            self.pages = new
            self.changed.emit()

    # painting -------------------------------------------------------------------------------
    def paintEvent(self, ev):
        p = painter(self)
        pal = theme().p
        for i, ref in enumerate(self.pages):
            cell = self.rect_for(i)
            if not cell.intersects(QRectF(ev.rect())):
                continue
            self.request(ref)
            selected = ref["uid"] in self.sel
            if selected or i == self._hover:
                p.setPen(QPen(qcolor(pal.accent) if selected else qcolor(pal.border), 1.5 if selected else 1))
                p.setBrush(qcolor(pal.accent_soft) if selected else with_alpha(pal.text, 0.03))
                p.drawRoundedRect(cell.adjusted(4, 4, -4, -4), 12, 12)
            area = cell.adjusted(12, 12, -12, -34)
            rot = ref["rotate"] % 360
            pw, ph = (ref["h"], ref["w"]) if rot in (90, 270) else (ref["w"], ref["h"])
            s = min(area.width() / max(1, pw), area.height() / max(1, ph))
            tw, th = pw * s, ph * s
            tr = QRectF(area.center().x() - tw / 2, area.center().y() - th / 2, tw, th)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(with_alpha("#000000", 0.22 if theme().is_dark else 0.08))
            p.drawRoundedRect(tr.adjusted(-1, 1, 1, 3), 3, 3)
            p.setBrush(qcolor("#FFFFFF"))
            p.drawRoundedRect(tr, 3, 3)
            img = self.images.get((ref["src"], ref["index"])) if not ref["blank"] else None
            if img is not None:
                if rot:
                    img = img.transformed(QTransform().rotate(rot), Qt.TransformationMode.SmoothTransformation)
                p.drawImage(tr, img)
            elif ref["blank"]:
                p.setPen(qcolor("#9AA1AB"))
                p.setFont(theme().font(Font.CAPTION))
                p.drawText(tr, Qt.AlignmentFlag.AlignCenter, "Blank")
            p.setPen(qcolor(pal.text if selected else pal.text_2))
            p.setFont(theme().font(Font.CAPTION, Font.SEMIBOLD if selected else Font.MEDIUM, tabular=True))
            label = str(i + 1)
            if ref["src"] != self.parent_main():
                label += " · inserted"
            if rot:
                label += f" · {rot}°"
            p.drawText(QRectF(cell.left(), cell.bottom() - 30, cell.width(), 20), Qt.AlignmentFlag.AlignCenter, label)
        if self._dragging and self._drop_index is not None and self.pages:
            i = min(self._drop_index, len(self.pages) - 1)
            r = self.rect_for(i)
            x = r.left() + 2 if self._drop_index < len(self.pages) else self.rect_for(len(self.pages) - 1).right() - 2
            p.setPen(QPen(qcolor(pal.accent), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(x, r.top() + 10), QPointF(x, r.bottom() - 30))

    def parent_main(self) -> str:
        return getattr(self, "main_src", "")


class OrganizePage(Page):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, "Organize Pages", "Reorder, rotate, delete, duplicate and insert pages. Changes are "
                         "saved to a new file.", "organize")
        self.src: str | None = None
        self.undo_stack: list[list[dict]] = []
        self.redo_stack: list[list[dict]] = []
        self.states = QStackedWidget()
        self.body_layout.addWidget(self.states, 1)
        # empty state
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.setContentsMargins(0, 0, 0, 0)
        self.drop = DropZone(empty, exts=PDF_EXT, multiple=False, folders=False)
        self.drop.files_dropped.connect(self.accept_files)
        el.addWidget(self.drop)
        self.states.addWidget(empty)
        # editor
        editor = QWidget()
        vl = QVBoxLayout(editor)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(12)
        tb_card = Card(padding=8, shadow=False)
        tb = QHBoxLayout()
        tb.setSpacing(4)

        def ib(icon, tip, fn):
            b = IconButton(icon, tip, size=34, icon_size=18)
            b.clicked.connect(fn)
            tb.addWidget(b)
            return b
        self.undo_btn = ib("undo", "Undo (Ctrl+Z)", self.undo)
        self.redo_btn = ib("redo", "Redo (Ctrl+Y)", self.redo)
        tb.addSpacing(10)
        ib("rotate-ccw", "Rotate left (Ctrl+L)", lambda: self.rotate(-90))
        ib("rotate-cw", "Rotate right (Ctrl+R)", lambda: self.rotate(90))
        ib("duplicate", "Duplicate (Ctrl+D)", self.duplicate)
        ib("trash", "Delete (Del)", self.delete)
        ib("page-blank", "Insert blank page after selection", self.insert_blank)
        ib("insert", "Insert pages from another PDF…", self.insert_from)
        ib("reverse", "Reverse page order", self.reverse)
        ib("eye", "Preview selected page (Enter)", lambda: self._preview_selected())
        tb.addSpacing(10)
        self.sel_label = Text("", "small", "text_2", tabular=True)
        tb.addWidget(self.sel_label)
        tb.addStretch(1)
        tb.addWidget(Text("Size", "caption", "text_3"))
        self.zoom = Slider(90, 260, 140, step=10)
        self.zoom.setFixedWidth(140)
        self.zoom.valueChanged.connect(self._zoom)
        tb.addWidget(self.zoom)
        tb_card.lay.addLayout(tb)
        vl.addWidget(tb_card)
        self.grid = PageGrid()
        self.grid.changed.connect(self._grid_changed)
        self.grid.selectionChanged.connect(self._sel_changed)
        self.grid.preview.connect(self._preview)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setWidget(self.grid)
        vl.addWidget(sa, 1)
        bar = QHBoxLayout()
        self.doc_label = Text("", "small", "text_2")
        bar.addWidget(self.doc_label)
        bar.addStretch(1)
        self.out_picker = OutputFolderPicker()
        bar.addWidget(self.out_picker, 1)
        close_btn = Button("Close document", "close", "ghost")
        close_btn.clicked.connect(self.close_doc)
        bar.addWidget(close_btn)
        self.save_btn = Button("Save new PDF", "check", "primary")
        self.save_btn.clicked.connect(self.save)
        bar.addWidget(self.save_btn)
        vl.addLayout(bar)
        self.states.addWidget(editor)
        self.processing = ProcessingView("generic")
        self.states.addWidget(self.processing)
        self.result = ResultView("generic")
        self.result.anotherRequested.connect(self.close_doc)
        self.states.addWidget(self.result)
        for seq, fn in (("Ctrl+Z", self.undo), ("Ctrl+Y", self.redo), ("Ctrl+Shift+Z", self.redo), ("Del", self.delete),
                        ("Ctrl+D", self.duplicate), ("Ctrl+L", lambda: self.rotate(-90)), ("Ctrl+R", lambda: self.rotate(90)),
                        ("Ctrl+A", self.select_all)):
            s = QShortcut(QKeySequence(seq), self)
            s.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            s.activated.connect(fn)
        self._sync()

    # ------------------------------------------------------------------ loading
    def browse(self) -> None:
        self.drop.browse()

    def accept_files(self, paths: list[str]) -> None:
        pdfs = [p for p in paths if p.lower().endswith(".pdf") and os.path.isfile(p)]
        if not pdfs:
            return
        if self.src and self.states.currentIndex() == 1:
            self._insert_pdf(pdfs[0])
            return
        self.load(pdfs[0])

    def load(self, path: str, password: str | None = None) -> None:
        def got(info: dict):
            if info.get("needs_password"):
                ask_password(self.window(), "Password required", f"“{os.path.basename(path)}” is encrypted.",
                             lambda pw: pw and (ctx().remember_password(path, pw), self.load(path, pw)))
                return
            if info.get("error"):
                ctx().toast("Cannot open document", info["error"], "error")
                return
            if info.get("signatures"):
                ctx().toast("Digitally signed document", "Saving a reorganised copy will not carry valid signatures; "
                            "the original stays untouched.", "warning")
            self.src = path
            self.grid.main_src = path
            sizes = info.get("page_sizes") or []
            self.grid.pages = [new_ref(path, i, *(sizes[i] if i < len(sizes) else (595, 842))) for i in range(info["pages"])]
            self.grid.sel.clear()
            self.grid.images.clear()
            self.undo_stack.clear()
            self.redo_stack.clear()
            self.doc_label.setText(f"{os.path.basename(path)} · {info['pages']} pages")
            self.states.setCurrentIndex(1)
            fade_in(self.states.currentWidget(), Motion.SCREEN)
            self.grid.relayout()
            self._sync()
        ctx().renderer.doc_info(path, got, password or ctx().password_for(path))

    def close_doc(self) -> None:
        self.src = None
        self.grid.pages = []
        self.states.setCurrentIndex(0)
        self._sync()

    # ------------------------------------------------------------------ editing
    def _snapshot(self) -> None:
        self.undo_stack.append(copy.deepcopy(self.grid.pages))
        if len(self.undo_stack) > 200:
            self.undo_stack.pop(0)
        self.redo_stack.clear()

    def _grid_changed(self) -> None:
        # called after an in-grid drag reorder; the pre-drag state must be snapshotted
        self.undo_stack.append(self._pre_drag) if hasattr(self, "_pre_drag") else None
        self.redo_stack.clear()
        self._pre_drag = copy.deepcopy(self.grid.pages)
        self._sync()

    def _sel_changed(self) -> None:
        self._pre_drag = copy.deepcopy(self.grid.pages)
        self._sync()

    def selected_indices(self) -> list[int]:
        return [i for i, p in enumerate(self.grid.pages) if p["uid"] in self.grid.sel]

    def _require_selection(self) -> list[int]:
        idx = self.selected_indices()
        if not idx:
            ctx().toast("Select pages first", "Click a page (Ctrl/Shift for multiple).", "info")
        return idx

    def rotate(self, deg: int) -> None:
        idx = self._require_selection()
        if not idx:
            return
        self._snapshot()
        for i in idx:
            self.grid.pages[i]["rotate"] = (self.grid.pages[i]["rotate"] + deg) % 360
        self._after_edit()

    def delete(self) -> None:
        idx = self._require_selection()
        if not idx:
            return
        if len(idx) == len(self.grid.pages):
            ctx().toast("A document needs at least one page", "", "warning")
            return
        self._snapshot()
        self.grid.pages = [p for i, p in enumerate(self.grid.pages) if i not in set(idx)]
        self.grid.sel.clear()
        self._after_edit()

    def duplicate(self) -> None:
        idx = self._require_selection()
        if not idx:
            return
        self._snapshot()
        new_sel = set()
        for off, i in enumerate(idx):
            ref = dict(self.grid.pages[i + off], uid=next(_uid))
            self.grid.pages.insert(i + off + 1, ref)
            new_sel.add(ref["uid"])
        self.grid.sel = new_sel
        self._after_edit()

    def insert_blank(self) -> None:
        if not self.grid.pages:
            return
        idx = self.selected_indices()
        at = (idx[-1] + 1) if idx else len(self.grid.pages)
        ref_src = self.grid.pages[min(at, len(self.grid.pages)) - 1]
        self._snapshot()
        ref = new_ref("", 0, ref_src["w"], ref_src["h"], blank=True)
        self.grid.pages.insert(at, ref)
        self.grid.sel = {ref["uid"]}
        self._after_edit()

    def insert_from(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self.window(), "Insert pages from…", os.path.dirname(self.src or ""),
                                           "PDF documents (*.pdf)")
        if f:
            self._insert_pdf(f)

    def _insert_pdf(self, path: str, password: str | None = None) -> None:
        def got(info: dict):
            if info.get("needs_password"):
                ask_password(self.window(), "Password required", f"“{os.path.basename(path)}” is encrypted.",
                             lambda pw: pw and (ctx().remember_password(path, pw), self._insert_pdf(path, pw)))
                return
            if info.get("error") or not info.get("pages"):
                ctx().toast("Cannot insert pages", info.get("error", "The document has no pages."), "error")
                return
            idx = self.selected_indices()
            at = (idx[-1] + 1) if idx else len(self.grid.pages)
            sizes = info.get("page_sizes") or []
            refs = [new_ref(path, i, *(sizes[i] if i < len(sizes) else (595, 842))) for i in range(info["pages"])]
            self._snapshot()
            self.grid.pages[at:at] = refs
            self.grid.sel = {r["uid"] for r in refs}
            self._after_edit()
            ctx().toast(f"Inserted {len(refs)} page(s)", os.path.basename(path), "success")
        ctx().renderer.doc_info(path, got, password or ctx().password_for(path))

    def reverse(self) -> None:
        if len(self.grid.pages) < 2:
            return
        self._snapshot()
        idx = self.selected_indices()
        if len(idx) > 1:
            sub = [self.grid.pages[i] for i in idx][::-1]
            for k, i in enumerate(idx):
                self.grid.pages[i] = sub[k]
        else:
            self.grid.pages.reverse()
        self._after_edit()

    def select_all(self) -> None:
        self.grid.sel = {p["uid"] for p in self.grid.pages}
        self.grid.update()
        self._sync()

    def undo(self) -> None:
        if self.undo_stack:
            self.redo_stack.append(copy.deepcopy(self.grid.pages))
            self.grid.pages = self.undo_stack.pop()
            self._after_edit(snap=False)

    def redo(self) -> None:
        if self.redo_stack:
            self.undo_stack.append(copy.deepcopy(self.grid.pages))
            self.grid.pages = self.redo_stack.pop()
            self._after_edit(snap=False)

    def _after_edit(self, snap: bool = True) -> None:
        self._pre_drag = copy.deepcopy(self.grid.pages)
        self.grid.relayout()
        self._sync()

    def _zoom(self, v: int) -> None:
        self.grid.thumb_w = v
        self.grid.relayout()

    def _sync(self) -> None:
        n = len(self.grid.pages)
        s = len(self.grid.sel)
        self.sel_label.setText(f"{n} pages" + (f" · {s} selected" if s else ""))
        self.undo_btn.setEnabled(bool(self.undo_stack))
        self.redo_btn.setEnabled(bool(self.redo_stack))
        self.save_btn.setEnabled(n > 0)

    # ------------------------------------------------------------------ preview
    def _preview_selected(self) -> None:
        idx = self.selected_indices()
        if idx:
            self._preview(idx[0])

    def _preview(self, i: int) -> None:
        ref = self.grid.pages[i]
        if ref["blank"]:
            return
        holder = _PreviewImage(ref)
        m = Modal(self.window(), f"Page {i + 1}", holder, buttons=[("Close", "primary", "accept")], width=720)
        m.open()
        ctx().renderer.request(ref["src"], ref["index"], 1300, holder.set_image, ctx().password_for(ref["src"]))

    # ------------------------------------------------------------------ save
    def save(self) -> None:
        if not self.src:
            return
        if not self.out_picker.prepare([self.src], kind="file", op="organize"):
            return
        out = self.out_picker.output_path(self.src, "organize")
        pages = [{"src": "" if p["src"] == self.src else p["src"], "index": p["index"], "rotate": p["rotate"],
                  "blank": p["blank"], "width": p["w"], "height": p["h"]} for p in self.grid.pages]
        params = {"input": self.src, "output": out, "pages": pages, "allow_signature_invalidation": True}
        pws = {p["src"]: ctx().password_for(p["src"]) for p in self.grid.pages if p["src"] and ctx().password_for(p["src"])}
        if ctx().password_for(self.src):
            params["password"] = ctx().password_for(self.src)
        if pws:
            params["passwords"] = pws
        job = ctx().jobs.submit("Organize pages", "organize", [Task("organize", params, os.path.basename(self.src),
                                                                    input_path=self.src)])
        self.processing.bind(job, "Saving organised document…")
        self.states.setCurrentWidget(self.processing)
        job.finished.connect(lambda: (self.result.show_job(job, headline_ok="Pages organised"),
                                      self.states.setCurrentWidget(self.result)))


class _PreviewImage(QWidget):
    def __init__(self, ref: dict):
        super().__init__()
        self.ref = ref
        self.img: QImage | None = None
        self.setMinimumSize(660, 560)

    def set_image(self, img) -> None:
        try:
            self.img = img
            self.update()
        except RuntimeError:
            pass

    def paintEvent(self, _):
        p = painter(self)
        r = QRectF(self.rect())
        if self.img is None:
            p.setPen(theme().c("text_3"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, "Rendering…")
            return
        img = self.img
        if self.ref["rotate"]:
            img = img.transformed(QTransform().rotate(self.ref["rotate"]), Qt.TransformationMode.SmoothTransformation)
        s = min(r.width() / img.width(), r.height() / img.height())
        tw, th = img.width() * s, img.height() * s
        p.drawImage(QRectF(r.center().x() - tw / 2, r.center().y() - th / 2, tw, th), img)


QSizePolicy, mix, paint_icon, QPainter  # noqa
