"""Painting helpers and interaction-state plumbing shared by all custom components."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from zerofigure.motion.engine import AnimatedFloat
from zerofigure.themes.theme import mix, qcolor, theme, with_alpha
from zerofigure.themes.tokens import Motion


def rounded(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    r = min(radius, rect.width() / 2, rect.height() / 2)
    path.addRoundedRect(rect, r, r)
    return path


def soft_shadow(p: QPainter, rect: QRectF, radius: float, blur: float, dy: float, color: QColor | str,
                strength: float = 1.0) -> None:
    """Cheap layered soft shadow (no QGraphicsEffect, no offscreen blur)."""
    base = qcolor(color) if isinstance(color, str) else QColor(color)
    alpha = base.alphaF() * strength
    if alpha <= 0.002 or blur <= 0:
        return
    layers = 7
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(layers):
        t = (i + 1) / layers
        grow = blur * t * 0.6
        c = QColor(base)
        c.setAlphaF(alpha * (1 - t) ** 1.6 * 0.42)
        p.setBrush(c)
        r = QRectF(rect).adjusted(-grow, -grow + dy * t, grow, grow + dy * t)
        p.drawRoundedRect(r, radius + grow, radius + grow)
    p.restore()


def focus_ring(p: QPainter, rect: QRectF, radius: float, amount: float) -> None:
    if amount <= 0.01:
        return
    pal = theme().p
    pen = QPen(with_alpha(pal.focus, 0.85 * amount), 2)
    p.save()
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(pen)
    r = QRectF(rect).adjusted(-2.5, -2.5, 2.5, 2.5)
    p.drawRoundedRect(r, radius + 2.5, radius + 2.5)
    p.restore()


def painter(widget: QWidget) -> QPainter:
    p = QPainter(widget)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    return p


class Interactive(QWidget):
    """Base for custom-painted controls: animated hover / press / focus / checked states."""

    def __init__(self, parent: QWidget | None = None, *, focusable: bool = True):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if focusable:
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        else:
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hover = AnimatedFloat(self, 0.0, Motion.HOVER, on_change=self.update)
        self.press = AnimatedFloat(self, 0.0, Motion.PRESS, on_change=self.update)
        self.focus_amt = AnimatedFloat(self, 0.0, Motion.STATE, on_change=self.update, essential=True)
        self._pressed = False
        self._keyboard_focus = False
        theme().changed.connect(self.update)

    # state transitions -------------------------------------------------------------------
    def enterEvent(self, e):
        if self.isEnabled():
            self.hover.to(1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.hover.to(0.0)
        if self._pressed:
            self._pressed = False
            self.press.to(0.0)
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._pressed = True
            self.press.to(1.0)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._pressed:
            self._pressed = False
            self.press.to(0.0)
            if self.rect().contains(e.position().toPoint()) and self.isEnabled():
                self.activate()
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.isEnabled():
            self.press.to(1.0)
            self.press.to(0.0, Motion.PRESS * 2)
            self.activate()
            e.accept()
            return
        super().keyPressEvent(e)

    def focusInEvent(self, e):
        reason = e.reason()
        self._keyboard_focus = reason in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                                          Qt.FocusReason.ShortcutFocusReason)
        if self._keyboard_focus:
            self.focus_amt.to(1.0)
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self._keyboard_focus = False
        self.focus_amt.to(0.0)
        super().focusOutEvent(e)

    def changeEvent(self, e):
        if e.type() == QEvent.Type.EnabledChange:
            if not self.isEnabled():
                self.hover.set(0.0)
                self.press.set(0.0)
            self.update()
        super().changeEvent(e)

    def activate(self) -> None:  # override
        pass


def hline(parent: QWidget | None = None) -> QWidget:
    w = _Divider(parent)
    return w


class _Divider(QWidget):
    def __init__(self, parent=None, vertical: bool = False):
        super().__init__(parent)
        self.vertical = vertical
        if vertical:
            self.setFixedWidth(1)
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        else:
            self.setFixedHeight(1)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme().changed.connect(self.update)

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), theme().c("divider"))


def vline(parent: QWidget | None = None) -> QWidget:
    return _Divider(parent, vertical=True)


QPointF, mix  # re-exports
