"""Tabs with a spring-animated underline and a breadcrumb trail."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtWidgets import QSizePolicy, QStackedWidget, QVBoxLayout, QWidget

from zerofigure.components.base import Interactive, focus_ring, painter
from zerofigure.components.controls import text_width
from zerofigure.components.icons import paint_icon
from zerofigure.motion.engine import Spring, fade_in
from zerofigure.themes.theme import mix, qcolor, theme
from zerofigure.themes.tokens import Font, Motion


class TabBar(Interactive):
    changed = Signal(int)

    def __init__(self, labels: list[str], parent: QWidget | None = None):
        super().__init__(parent)
        self.labels = labels
        self._current = 0
        self._hover = -1
        self._x = Spring(self, 0.0, Motion.SPRING_STIFFNESS, Motion.SPRING_DAMPING)
        self._w = Spring(self, 0.0, Motion.SPRING_STIFFNESS, Motion.SPRING_DAMPING)
        self._x.valueChanged.connect(lambda _v: self.update())
        self._w.valueChanged.connect(lambda _v: self.update())
        self.setFixedHeight(40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._init = False

    def _rects(self) -> list[QRectF]:
        f = theme().font(Font.BODY, Font.MEDIUM)
        x = 0.0
        out = []
        for l in self.labels:
            w = text_width(f, l) + 4
            out.append(QRectF(x, 0, w, self.height()))
            x += w + 26
        return out

    def set_current(self, i: int, emit: bool = False) -> None:
        self._current = i
        r = self._rects()[i]
        self._x.to(r.x(), immediate=not self._init)
        self._w.to(r.width(), immediate=not self._init)
        self.update()
        if emit:
            self.changed.emit(i)

    def current(self) -> int:
        return self._current

    def resizeEvent(self, e):
        self._init = False
        self.set_current(self._current)
        self._init = True
        super().resizeEvent(e)

    def mouseMoveEvent(self, e):
        h = next((i for i, r in enumerate(self._rects()) if r.contains(e.position())), -1)
        if h != self._hover:
            self._hover = h
            self.update()
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        for i, r in enumerate(self._rects()):
            if r.contains(e.position()):
                self.set_current(i, emit=True)
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Right:
            self.set_current(min(len(self.labels) - 1, self._current + 1), emit=True)
        elif e.key() == Qt.Key.Key_Left:
            self.set_current(max(0, self._current - 1), emit=True)
        else:
            super().keyPressEvent(e)

    def leaveEvent(self, e):
        self._hover = -1
        super().leaveEvent(e)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        p.fillRect(QRectF(0, self.height() - 1, self.width(), 1), qcolor(pal.divider))
        p.setFont(theme().font(Font.BODY, Font.MEDIUM))
        for i, r in enumerate(self._rects()):
            c = pal.text if i == self._current else (mix(pal.text_2, pal.text, 0.6) if i == self._hover else qcolor(pal.text_2))
            p.setPen(qcolor(c) if isinstance(c, str) else c)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.labels[i])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(pal.accent))
        p.drawRoundedRect(QRectF(self._x.x, self.height() - 2.5, max(6.0, self._w.x), 2.5), 1.25, 1.25)
        if self.focus_amt.value > 0.01 and self.labels:
            focus_ring(p, self._rects()[self._current].adjusted(-4, 6, 4, -6), 6, self.focus_amt.value)


class Tabs(QWidget):
    changed = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        self.bar = TabBar([], self)
        lay.addWidget(self.bar)
        self.stack = QStackedWidget(self)
        lay.addWidget(self.stack, 1)
        self.bar.changed.connect(self._switch)

    def add(self, label: str, widget: QWidget) -> None:
        self.bar.labels.append(label)
        self.stack.addWidget(widget)
        self.bar.update()

    def _switch(self, i: int) -> None:
        self.stack.setCurrentIndex(i)
        fade_in(self.stack.currentWidget(), Motion.STATE + 40)
        self.changed.emit(i)

    def set_current(self, i: int) -> None:
        self.bar.set_current(i)
        self.stack.setCurrentIndex(i)


class Breadcrumb(QWidget):
    navigate = Signal(int)

    def __init__(self, parts: list[str], parent: QWidget | None = None):
        super().__init__(parent)
        self.parts = parts
        self.setFixedHeight(20)
        self.setMouseTracking(True)
        self._hover = -1
        theme().changed.connect(self.update)

    def set_parts(self, parts: list[str]) -> None:
        self.parts = parts
        self.update()

    def _rects(self) -> list[QRectF]:
        f = theme().font(Font.CAPTION, Font.MEDIUM)
        x, out = 0.0, []
        for part in self.parts:
            w = text_width(f, part)
            out.append(QRectF(x, 0, w, self.height()))
            x += w + 22
        return out

    def mouseMoveEvent(self, e):
        h = next((i for i, r in enumerate(self._rects()) if r.contains(e.position()) and i < len(self.parts) - 1), -1)
        if h != self._hover:
            self._hover = h
            self.setCursor(Qt.CursorShape.PointingHandCursor if h >= 0 else Qt.CursorShape.ArrowCursor)
            self.update()

    def mouseReleaseEvent(self, e):
        if self._hover >= 0:
            self.navigate.emit(self._hover)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        p.setFont(theme().font(Font.CAPTION, Font.MEDIUM))
        rects = self._rects()
        for i, (part, r) in enumerate(zip(self.parts, rects)):
            last = i == len(self.parts) - 1
            p.setPen(qcolor(pal.text_2 if last else (pal.text if i == self._hover else pal.text_3)))
            p.drawText(r, Qt.AlignmentFlag.AlignVCenter, part)
            if not last:
                paint_icon(p, "chevron-right", QRectF(r.right() + 5, r.center().y() - 6, 12, 12), qcolor(pal.text_3), 2.0)
