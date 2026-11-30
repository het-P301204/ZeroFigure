"""The "Made by Het" signature with a heart.

The heart is drawn as a vector shape instead of an emoji, so it looks the same on Windows, macOS
and Linux (many Linux desktops have no colour-emoji font). Hovering gives a small heartbeat when
animations are allowed.
"""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QHBoxLayout, QWidget

from zerofigure import MADE_BY
from zerofigure.components.controls import Text
from zerofigure.motion.engine import motion
from zerofigure.themes.theme import theme

HEART_LIGHT = "#E5484D"
HEART_DARK = "#FF6369"


def heart_path(rect: QRectF) -> QPainterPath:
    """A heart on a 24-unit grid, scaled into ``rect``."""
    s = min(rect.width(), rect.height()) / 24.0
    ox = rect.x() + (rect.width() - 24 * s) / 2
    oy = rect.y() + (rect.height() - 24 * s) / 2

    def P(x, y):
        return ox + x * s, oy + y * s
    p = QPainterPath()
    p.moveTo(*P(12, 21.2))
    p.cubicTo(*P(12, 21.2), *P(2.6, 15.0), *P(2.6, 8.6))
    p.cubicTo(*P(2.6, 5.4), *P(5.1, 3.0), *P(8.2, 3.0))
    p.cubicTo(*P(9.9, 3.0), *P(11.3, 3.9), *P(12, 5.2))
    p.cubicTo(*P(12.7, 3.9), *P(14.1, 3.0), *P(15.8, 3.0))
    p.cubicTo(*P(18.9, 3.0), *P(21.4, 5.4), *P(21.4, 8.6))
    p.cubicTo(*P(21.4, 15.0), *P(12, 21.2), *P(12, 21.2))
    p.closeSubpath()
    return p


def heart_color() -> QColor:
    return QColor(HEART_DARK if theme().is_dark else HEART_LIGHT)


def paint_heart(p: QPainter, rect: QRectF, color: QColor | str | None = None, scale: float = 1.0) -> None:
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    if scale != 1.0:
        c = rect.center()
        rect = QRectF(c.x() - rect.width() * scale / 2, c.y() - rect.height() * scale / 2,
                      rect.width() * scale, rect.height() * scale)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color) if color is not None else heart_color())
    p.drawPath(heart_path(rect))
    p.restore()


def paint_made_by(p: QPainter, rect: QRectF, color: QColor, font) -> None:
    """Centred "Made by Het" + heart, for custom-painted surfaces (intro, installer)."""
    from PySide6.QtGui import QFontMetricsF
    p.save()
    p.setFont(font)
    fm = QFontMetricsF(font)
    tw = fm.horizontalAdvance(MADE_BY)
    hs = fm.height() * 0.78
    gap = fm.height() * 0.28
    x = rect.center().x() - (tw + gap + hs) / 2
    p.setPen(color)
    p.drawText(QRectF(x, rect.y(), tw + 2, rect.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
               MADE_BY)
    paint_heart(p, QRectF(x + tw + gap, rect.center().y() - hs / 2, hs, hs))
    p.restore()


class _Heart(QWidget):
    def __init__(self, size: int, parent: QWidget | None = None):
        super().__init__(parent)
        self._size = size
        self._scale = 1.0
        self.setFixedSize(QSize(size + 4, size + 4))
        self.setAccessibleName("heart")
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(760)
        self._anim.setStartValue(1.0)
        # lub-dub
        for t, v in ((0.14, 1.28), (0.28, 0.96), (0.42, 1.18), (0.62, 1.0)):
            self._anim.setKeyValueAt(t, v)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.Linear)
        self._anim.valueChanged.connect(self._set_scale)
        theme().changed.connect(self.update)

    def _set_scale(self, v) -> None:
        self._scale = float(v)
        self.update()

    def beat(self) -> None:
        if motion().allows_movement and self._anim.state() != QVariantAnimation.State.Running:
            self._anim.start()

    def paintEvent(self, _):
        p = QPainter(self)
        r = QRectF(2, 2, self._size, self._size)
        paint_heart(p, r, scale=self._scale)


class MadeBy(QWidget):
    """``Made by Het`` followed by a red heart; beats once on hover."""

    def __init__(self, role: str = "body_medium", tone: str = "accent_fg", parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        self.label = Text(MADE_BY, role, tone, self)
        lay.addWidget(self.label, 0, Qt.AlignmentFlag.AlignVCenter)
        size = max(10, int(self.label.fontMetrics().height() * 0.74))
        self.heart = _Heart(size, self)
        lay.addWidget(self.heart, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addStretch(1)
        self.setAccessibleName("Made by Het with love")
        self.setToolTip("Made by Het, with love")

    def enterEvent(self, e):
        self.heart.beat()
        super().enterEvent(e)
