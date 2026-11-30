"""Document viewer and comparison views.

* :class:`DocumentViewer` - continuous scrolling, progressive (lazy) page rendering through the
  isolated render service, smooth zoom, fit-width / fit-page, page navigation, keyboard and
  Ctrl+wheel zoom, optional overlay painting and region selection hooks (used by Redact).
* :class:`CompareViewer` - two viewers with synchronised scrolling and zoom.
* :class:`SwipeView` - one page of A and B superimposed with a draggable divider, plus an
  optional difference-highlight overlay produced by the compare backend.
"""
from __future__ import annotations

from zerofigure.app.performance import render_dpr

import math
import os
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from zerofigure.components.base import painter
from zerofigure.components.controls import IconButton, Text
from zerofigure.motion.engine import AnimatedFloat
from zerofigure.themes.theme import qcolor, theme, with_alpha
from zerofigure.themes.tokens import Font, Radius

GAP = 18
MARGIN = 24
ZOOM_STEPS = (0.25, 0.33, 0.5, 0.67, 0.75, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0)


class _Canvas(QWidget):
    def __init__(self, viewer: "DocumentViewer"):
        super().__init__()
        self.v = viewer
        self.setMouseTracking(True)

    def paintEvent(self, ev):
        v = self.v
        p = painter(self)
        pal = theme().p
        clip = ev.rect()
        for i, r in enumerate(v._page_rects):
            if not r.intersects(QRectF(clip)):
                continue
            # page shadow + paper
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(with_alpha("#000000", 0.18 if theme().is_dark else 0.07))
            p.drawRoundedRect(r.adjusted(-1, 1, 1, 3), 4, 4)
            p.setBrush(qcolor("#FFFFFF"))
            p.drawRoundedRect(r, 3, 3)
            img = v._image_for(i, r)
            if img is not None:
                p.drawImage(r, img)
            else:
                p.setPen(qcolor("#9AA1AB"))
                p.setFont(theme().font(Font.CAPTION))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, f"Rendering page {i + 1}…")
            if v.overlay is not None:
                p.save()
                try:
                    v.overlay(i, p, r, v.zoom)
                finally:
                    p.restore()
        if v._drag_rect is not None:
            p.setPen(QPen(qcolor(pal.accent), 1.5, Qt.PenStyle.DashLine))
            p.setBrush(with_alpha(pal.accent, 0.12))
            p.drawRect(v._drag_rect)

    def mousePressEvent(self, e):
        self.v._mouse_press(e)

    def mouseMoveEvent(self, e):
        self.v._mouse_move(e)

    def mouseReleaseEvent(self, e):
        self.v._mouse_release(e)


class DocumentViewer(QWidget):
    zoomChanged = Signal(float)
    scrolled = Signal(float, float)      # vertical fraction, horizontal fraction
    pageChanged = Signal(int)
    loaded = Signal(dict)
    regionSelected = Signal(int, QRectF)  # page index, rect in PDF points (top-left origin)
    pageClicked = Signal(int, QPointF)    # page index, point in PDF points

    def __init__(self, parent: QWidget | None = None, *, toolbar: bool = True, title: str = ""):
        super().__init__(parent)
        self.path: str | None = None
        self.password: str | None = None
        self.page_sizes: list[tuple[float, float]] = []
        self.zoom = 1.0
        self.fit_mode: str | None = "width"
        self._page_rects: list[QRectF] = []
        self._images: dict[int, tuple[int, QImage]] = {}
        self._requested: set[tuple[int, int]] = set()
        self.overlay: Callable | None = None
        self.select_regions = False
        self._drag_start: QPointF | None = None
        self._drag_rect: QRectF | None = None
        self._syncing = False
        self._current_page = 0
        self.zoom_anim = AnimatedFloat(self, 1.0, 180, on_change=self._on_zoom_anim)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.bar = QWidget(self)
        bl = QHBoxLayout(self.bar)
        bl.setContentsMargins(4, 0, 4, 0)
        bl.setSpacing(4)
        self.title = Text(title, "body_medium", "text")
        bl.addWidget(self.title)
        bl.addStretch(1)
        self.prev_btn = IconButton("chevron-up", "Previous page", size=30, icon_size=16)
        self.next_btn = IconButton("chevron-down", "Next page", size=30, icon_size=16)
        self.page_label = Text(" - ", "small", "text_2", tabular=True)
        self.zoom_out_btn = IconButton("zoom-out", "Zoom out (Ctrl+-)", size=30, icon_size=16)
        self.zoom_label = Text("100%", "small", "text_2", tabular=True)
        self.zoom_label.setFixedWidth(44)
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_in_btn = IconButton("zoom-in", "Zoom in (Ctrl++)", size=30, icon_size=16)
        self.fit_w_btn = IconButton("fit-width", "Fit width", size=30, icon_size=16)
        self.fit_p_btn = IconButton("fit-page", "Fit page", size=30, icon_size=16)
        self.full_btn = IconButton("fullscreen", "Full screen (F11)", size=30, icon_size=16)
        for w in (self.prev_btn, self.page_label, self.next_btn, self.zoom_out_btn, self.zoom_label, self.zoom_in_btn,
                  self.fit_w_btn, self.fit_p_btn, self.full_btn):
            bl.addWidget(w)
        self.prev_btn.clicked.connect(lambda: self.go_to(self._current_page - 1))
        self.next_btn.clicked.connect(lambda: self.go_to(self._current_page + 1))
        self.zoom_in_btn.clicked.connect(lambda: self.step_zoom(1))
        self.zoom_out_btn.clicked.connect(lambda: self.step_zoom(-1))
        self.fit_w_btn.clicked.connect(lambda: self.fit("width"))
        self.fit_p_btn.clicked.connect(lambda: self.fit("page"))
        self.full_btn.clicked.connect(self.toggle_fullscreen)
        self.bar.setVisible(toolbar)
        lay.addWidget(self.bar)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(False)
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.canvas = _Canvas(self)
        self.scroll.setWidget(self.canvas)
        self.scroll.viewport().installEventFilter(self)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self.scroll.horizontalScrollBar().valueChanged.connect(self._on_scroll)
        lay.addWidget(self.scroll, 1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        QShortcut(QKeySequence.StandardKey.ZoomIn, self, activated=lambda: self.step_zoom(1),
                  context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence.StandardKey.ZoomOut, self, activated=lambda: self.step_zoom(-1),
                  context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(90)
        self._render_timer.timeout.connect(self._request_visible)
        theme().changed.connect(self.canvas.update)

    # ------------------------------------------------------------------ loading
    def load(self, path: str, password: str | None = None) -> None:
        from zerofigure.app.context import ctx
        self.path = path
        self.password = password or ctx().password_for(path)
        self.page_sizes = []
        self._images.clear()
        self._requested.clear()
        self.title.setText(os.path.basename(path) if not self.title.text() else self.title.text())
        ctx().renderer.doc_info(path, self._on_info, self.password)

    def clear(self) -> None:
        self.path = None
        self.page_sizes = []
        self._images.clear()
        self._relayout()

    def _on_info(self, info: dict) -> None:
        try:
            if info.get("error") or info.get("needs_password"):
                self.page_label.setText("Unavailable")
                self.loaded.emit(info)
                return
            self.page_sizes = [tuple(s) for s in info.get("page_sizes") or []] or [(595.0, 842.0)] * int(info.get("pages", 1))
            self._relayout()
            if self.fit_mode:
                self.fit(self.fit_mode, animate=False)
            self.loaded.emit(info)
        except RuntimeError:
            pass

    @property
    def page_count(self) -> int:
        return len(self.page_sizes)

    # ------------------------------------------------------------------ layout
    def _relayout(self) -> None:
        self._page_rects = []
        y = MARGIN
        maxw = 0.0
        for w, h in self.page_sizes:
            pw, ph = w * self.zoom, h * self.zoom
            maxw = max(maxw, pw)
            self._page_rects.append(QRectF(0, y, pw, ph))
            y += ph + GAP
        total_w = maxw + MARGIN * 2
        vw = self.scroll.viewport().width()
        cw = max(total_w, vw)
        for r in self._page_rects:
            r.moveLeft((cw - r.width()) / 2)
        self.canvas.resize(int(cw), int(y - GAP + MARGIN) if self._page_rects else 10)
        self.canvas.update()
        self.zoom_label.setText(f"{int(round(self.zoom * 100))}%")
        self._update_page_label()
        self._render_timer.start()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.fit_mode and self.page_sizes:
            self.fit(self.fit_mode, animate=False)
        else:
            self._relayout()

    # ------------------------------------------------------------------ zoom
    def fit(self, mode: str, animate: bool = True) -> None:
        if not self.page_sizes:
            self.fit_mode = mode
            return
        self.fit_mode = mode
        # fitting to the width never needs sideways scrolling (avoids a stray scrollbar from rounding)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff if mode == "width"
                                                 else Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        vw = max(100, self.scroll.viewport().width() - MARGIN * 2 - 4)
        vsb = self.scroll.verticalScrollBar()
        if mode == "width" and not vsb.isVisible():
            # fitting to width makes the document taller than the view; reserve the vertical scrollbar
            # that will then appear, or the page ends up a few pixels too wide (sideways scrolling)
            vw = max(100, vw - vsb.sizeHint().width())
        vh = max(100, self.scroll.viewport().height() - MARGIN * 2)
        w, h = self.page_sizes[min(self._current_page, len(self.page_sizes) - 1)]
        z = vw / w if mode == "width" else min(vw / w, vh / h)
        self.set_zoom(z, animate=animate, keep_fit=True)

    def step_zoom(self, direction: int) -> None:
        z = self.zoom_anim.target if self.zoom_anim.target else self.zoom
        if direction > 0:
            nz = next((s for s in ZOOM_STEPS if s > z + 0.01), ZOOM_STEPS[-1])
        else:
            nz = next((s for s in reversed(ZOOM_STEPS) if s < z - 0.01), ZOOM_STEPS[0])
        self.set_zoom(nz)

    def set_zoom(self, z: float, animate: bool = True, keep_fit: bool = False, _from_sync: bool = False) -> None:
        z = max(0.1, min(6.0, z))
        if not keep_fit:
            self.fit_mode = None
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)   # zoomed in: pan
        self._syncing = _from_sync
        if animate:
            self.zoom_anim.set(self.zoom)
            self.zoom_anim.to(z)
        else:
            self.zoom_anim.set(z)
        self._syncing = False

    def _on_zoom_anim(self) -> None:
        vs = self.scroll.verticalScrollBar()
        frac = vs.value() / max(1, vs.maximum()) if vs.maximum() else 0.0
        self.zoom = self.zoom_anim.value
        self._relayout()
        vs.setValue(int(frac * vs.maximum()))
        if not self._syncing:
            self.zoomChanged.emit(self.zoom)

    # ------------------------------------------------------------------ navigation
    def go_to(self, page: int) -> None:
        if not self._page_rects:
            return
        page = max(0, min(len(self._page_rects) - 1, page))
        self.scroll.verticalScrollBar().setValue(int(self._page_rects[page].top() - MARGIN / 2))

    def _on_scroll(self, *_):
        vs, hs = self.scroll.verticalScrollBar(), self.scroll.horizontalScrollBar()
        self._update_page_label()
        self._render_timer.start()
        if not self._syncing:
            self.scrolled.emit(vs.value() / max(1, vs.maximum()) if vs.maximum() else 0.0,
                               hs.value() / max(1, hs.maximum()) if hs.maximum() else 0.0)

    def set_scroll_fraction(self, fv: float, fh: float) -> None:
        self._syncing = True
        vs, hs = self.scroll.verticalScrollBar(), self.scroll.horizontalScrollBar()
        vs.setValue(int(fv * vs.maximum()))
        hs.setValue(int(fh * hs.maximum()))
        self._syncing = False

    def _update_page_label(self) -> None:
        if not self._page_rects:
            self.page_label.setText(" - ")
            return
        top = self.scroll.verticalScrollBar().value() + self.scroll.viewport().height() * 0.35
        cur = 0
        for i, r in enumerate(self._page_rects):
            if r.top() <= top:
                cur = i
        if cur != self._current_page:
            self._current_page = cur
            self.pageChanged.emit(cur)
        self.page_label.setText(f"{cur + 1} / {len(self._page_rects)}")

    def toggle_fullscreen(self) -> None:
        w = self.window()
        if w.isFullScreen():
            w.showNormal()
        else:
            w.showFullScreen()

    # ------------------------------------------------------------------ rendering
    def _target_width(self, r: QRectF) -> int:
        dpr = render_dpr(self)
        w = r.width() * dpr
        return max(64, min(4096, int(math.ceil(w / 64.0) * 64)))

    def _image_for(self, i: int, r: QRectF) -> QImage | None:
        entry = self._images.get(i)
        return entry[1] if entry else None

    def _request_visible(self) -> None:
        if not self.path or not self._page_rects:
            return
        from zerofigure.app.context import ctx
        vs = self.scroll.verticalScrollBar().value()
        vh = self.scroll.viewport().height()
        lo, hi = vs - vh, vs + vh * 2
        for i, r in enumerate(self._page_rects):
            if r.bottom() < lo or r.top() > hi:
                continue
            tw = self._target_width(r)
            cur = self._images.get(i)
            if cur and cur[0] == tw:
                continue
            key = (i, tw)
            if key in self._requested:
                continue
            self._requested.add(key)
            path = self.path
            ctx().renderer.request(path, i, tw, lambda img, i=i, tw=tw, path=path: self._on_page(path, i, tw, img),
                                   self.password)

    def _on_page(self, path: str, i: int, tw: int, img) -> None:
        try:
            self._requested.discard((i, tw))
            if img is None or path != self.path:
                return
            self._images[i] = (tw, img)
            if len(self._images) > 60:  # keep memory bounded on long documents
                vis = self._current_page
                for k in sorted(self._images, key=lambda k: abs(k - vis), reverse=True)[:10]:
                    self._images.pop(k, None)
            self.canvas.update()
        except RuntimeError:
            pass

    # ------------------------------------------------------------------ events
    def eventFilter(self, obj, e):
        from PySide6.QtCore import QEvent
        if obj is self.scroll.viewport() and e.type() == QEvent.Type.Wheel:
            if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.step_zoom(1 if e.angleDelta().y() > 0 else -1)
                return True
        return False

    def _page_at(self, pos: QPointF) -> int:
        for i, r in enumerate(self._page_rects):
            if r.contains(pos):
                return i
        return -1

    def _mouse_press(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        pos = e.position()
        i = self._page_at(pos)
        if i < 0:
            return
        if self.select_regions:
            self._drag_start = pos
            self._drag_rect = QRectF(pos, pos)
        r = self._page_rects[i]
        self.pageClicked.emit(i, QPointF((pos.x() - r.left()) / self.zoom, (pos.y() - r.top()) / self.zoom))

    def _mouse_move(self, e):
        if self._drag_start is not None:
            self._drag_rect = QRectF(self._drag_start, e.position()).normalized()
            self.canvas.update()

    def _mouse_release(self, e):
        if self._drag_start is None:
            return
        rect = self._drag_rect
        self._drag_start = None
        self._drag_rect = None
        self.canvas.update()
        if rect is None or rect.width() < 4 or rect.height() < 4:
            return
        i = self._page_at(rect.center())
        if i < 0:
            return
        r = self._page_rects[i]
        rr = rect.intersected(r)
        pdf = QRectF((rr.left() - r.left()) / self.zoom, (rr.top() - r.top()) / self.zoom,
                     rr.width() / self.zoom, rr.height() / self.zoom)
        self.regionSelected.emit(i, pdf)

    def page_rect(self, i: int) -> QRectF | None:
        return self._page_rects[i] if 0 <= i < len(self._page_rects) else None


class CompareViewer(QWidget):
    """Two document viewers with synchronised scroll and zoom."""

    def __init__(self, parent: QWidget | None = None, left_title: str = "Original", right_title: str = "Result"):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.left = DocumentViewer(self, title=left_title)
        self.right = DocumentViewer(self, title=right_title)
        lay.addWidget(self.left, 1)
        lay.addWidget(self.right, 1)
        self.synced = True
        for a, b in ((self.left, self.right), (self.right, self.left)):
            a.scrolled.connect(lambda fv, fh, b=b: self.synced and b.set_scroll_fraction(fv, fh))
            a.zoomChanged.connect(lambda z, b=b: self.synced and b.set_zoom(z, animate=False, _from_sync=True))

    def load(self, a: str, b: str, pw_a: str | None = None, pw_b: str | None = None) -> None:
        self.left.load(a, pw_a)
        self.right.load(b, pw_b)


class SwipeView(QWidget):
    """Single page of A and B superimposed with a draggable divider and optional diff overlay."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.img_a: QImage | None = None
        self.img_b: QImage | None = None
        self.diff: QImage | None = None
        self.show_diff = False
        self.split = 0.5
        self._drag = False
        self.setMinimumHeight(360)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.SplitHCursor)
        theme().changed.connect(self.update)
        self.setAccessibleName("Comparison divider view")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def set_images(self, a: QImage | None, b: QImage | None, diff: QImage | None = None) -> None:
        self.img_a, self.img_b, self.diff = a, b, diff
        self.update()

    def _target(self) -> QRectF:
        img = self.img_a or self.img_b
        r = QRectF(self.rect()).adjusted(12, 12, -12, -12)
        if img is None:
            return r
        s = min(r.width() / img.width(), r.height() / img.height())
        w, h = img.width() * s, img.height() * s
        return QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h)

    def mousePressEvent(self, e):
        self._drag = True
        self._set_from(e.position().x())

    def mouseMoveEvent(self, e):
        if self._drag:
            self._set_from(e.position().x())

    def mouseReleaseEvent(self, e):
        self._drag = False

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Left:
            self.split = max(0.0, self.split - 0.05)
            self.update()
        elif e.key() == Qt.Key.Key_Right:
            self.split = min(1.0, self.split + 0.05)
            self.update()
        else:
            super().keyPressEvent(e)

    def _set_from(self, x: float) -> None:
        t = self._target()
        self.split = max(0.0, min(1.0, (x - t.left()) / max(1.0, t.width())))
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        bg = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(qcolor(pal.border), 1))
        p.setBrush(qcolor(pal.surface_3))
        p.drawRoundedRect(bg, Radius.CARD, Radius.CARD)
        t = self._target()
        if self.img_a is None and self.img_b is None:
            p.setPen(qcolor(pal.text_3))
            p.drawText(bg, Qt.AlignmentFlag.AlignCenter, "Select two documents to compare")
            return
        x = t.left() + t.width() * self.split
        p.fillRect(t, Qt.GlobalColor.white)
        if self.img_b is not None:
            p.drawImage(t, self.img_b)
        if self.img_a is not None:
            p.save()
            p.setClipRect(QRectF(t.left(), t.top(), x - t.left(), t.height()))
            p.drawImage(t, self.img_a)
            p.restore()
        if self.show_diff and self.diff is not None:
            p.setOpacity(0.85)
            p.drawImage(t, self.diff)
            p.setOpacity(1.0)
        p.setPen(QPen(qcolor(pal.accent), 2))
        p.drawLine(QPointF(x, t.top()), QPointF(x, t.bottom()))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(pal.accent))
        p.drawEllipse(QPointF(x, t.center().y()), 11, 11)
        p.setPen(QPen(qcolor(pal.on_accent), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        c = t.center().y()
        p.drawLine(QPointF(x - 4, c - 4), QPointF(x - 7, c))
        p.drawLine(QPointF(x - 7, c), QPointF(x - 4, c + 4))
        p.drawLine(QPointF(x + 4, c - 4), QPointF(x + 7, c))
        p.drawLine(QPointF(x + 7, c), QPointF(x + 4, c + 4))
        p.setFont(theme().font(Font.CAPTION, Font.SEMIBOLD))
        for label, rx, align in (("A", t.left() + 8, Qt.AlignmentFlag.AlignLeft), ("B", t.right() - 28, Qt.AlignmentFlag.AlignLeft)):
            rr = QRectF(rx, t.top() + 8, 20, 20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(with_alpha("#000000", 0.55))
            p.drawRoundedRect(rr, 6, 6)
            p.setPen(qcolor("#FFFFFF"))
            p.drawText(rr, Qt.AlignmentFlag.AlignCenter, label)
