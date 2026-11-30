"""Brief, skippable startup brand animation drawn over the already-live workspace.

It never delays start-up: the main window is fully built and usable underneath; the overlay
forms the logo (≈0.6 s) and fades away. Any click or key press skips it immediately.
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtWidgets import QWidget

from zerofigure import TAGLINE
from zerofigure.components.base import painter
from zerofigure.components.brand import paint_mark
from zerofigure.motion.engine import AnimatedFloat, ease_out_cubic, motion
from zerofigure.themes.theme import qcolor, theme
from zerofigure.themes.tokens import Font


class IntroOverlay(QWidget):
    def __init__(self, root: QWidget):
        super().__init__(root)
        self.root = root
        self.t = AnimatedFloat(self, 0.0, 1150, easing="linear", on_change=self._tick)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.hide()

    def play(self) -> None:
        if motion().level == "minimal":
            self.deleteLater()
            return
        self.root.installEventFilter(self)       # follow the window: maximise, restore, DPI change
        self.setGeometry(self.root.rect())
        self.show()
        self.raise_()
        self.setFocus()
        self.t.to(1.0)

    def eventFilter(self, obj, e):
        from PySide6.QtCore import QEvent
        if obj is self.root and e.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.setGeometry(self.root.rect())
            self.raise_()
        return False

    def _tick(self) -> None:
        if self.t.value >= 1.0:
            self.root.removeEventFilter(self)
            self.hide()
            self.deleteLater()
        else:
            if self.size() != self.root.size():
                self.setGeometry(self.root.rect())
            self.update()

    def mousePressEvent(self, e):
        self.t.set(1.0)

    def keyPressEvent(self, e):
        self.t.set(1.0)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        t = self.t.value
        fade = 1.0 if t < 0.72 else max(0.0, 1 - (t - 0.72) / 0.28)
        p.setOpacity(fade)
        p.fillRect(self.rect(), qcolor(pal.bg))
        draw = ease_out_cubic(min(1.0, t / 0.45))
        chev = ease_out_cubic(max(0.0, min(1.0, (t - 0.18) / 0.35)))
        size = 84
        c = self.rect().center()
        lift = 8 * (1 - ease_out_cubic(min(1.0, t / 0.5))) if motion().allows_movement else 0
        paint_mark(p, QRectF(c.x() - size / 2, c.y() - size / 2 - 30 + lift, size, size), tile=False, mark=pal.accent,
                   draw=draw, chevrons=chev)
        word = ease_out_cubic(max(0.0, min(1.0, (t - 0.25) / 0.35)))
        p.setOpacity(fade * word)
        p.setPen(qcolor(pal.text))
        p.setFont(theme().font(26, Font.SEMIBOLD, display=True))
        p.drawText(QRectF(0, c.y() + 26, self.width(), 34), Qt.AlignmentFlag.AlignCenter, "ZeroFigure")
        p.setPen(qcolor(pal.text_2))
        p.setFont(theme().font(Font.BODY))
        p.drawText(QRectF(0, c.y() + 60, self.width(), 22), Qt.AlignmentFlag.AlignCenter, TAGLINE)
        from zerofigure.components.madeby import paint_made_by
        paint_made_by(p, QRectF(0, c.y() + 86, self.width(), 18), qcolor(pal.text_3),
                      theme().font(Font.CAPTION, Font.MEDIUM))
