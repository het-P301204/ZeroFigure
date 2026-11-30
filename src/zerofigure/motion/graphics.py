"""Signature ZeroFigure motion graphics.

Original vector animations that express what each operation does.  They are driven by the
*real* backend state:

* ``running(progress)`` - loops while the job runs; when real progress is known it shapes
  the animation (e.g. the compression stack tightens as progress grows).
* ``succeed()`` - plays the completion sequence. Only called after the backend reported a
  validated success; never before.
* ``fail()`` - restrained shake and error state.

The shared :class:`~zerofigure.motion.engine.Ticker` drives frames only while animating, and
reduced/minimal motion settings remove looping movement while keeping state feedback.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from zerofigure.components.base import painter
from zerofigure.components.icons import paint_icon
from zerofigure.motion.engine import MINIMAL, Ticker, ease_in_out, ease_out_cubic, lerp, motion
from zerofigure.themes.theme import mix, qcolor, theme, with_alpha

IDLE, RUNNING, SUCCESS, ERROR = "idle", "running", "success", "error"


def doc_path(r: QRectF, fold: float | None = None, radius: float = 6.0) -> QPainterPath:
    f = r.width() * 0.26 if fold is None else fold
    p = QPainterPath()
    p.moveTo(r.left() + radius, r.top())
    p.lineTo(r.right() - f, r.top())
    p.lineTo(r.right(), r.top() + f)
    p.lineTo(r.right(), r.bottom() - radius)
    p.quadTo(r.right(), r.bottom(), r.right() - radius, r.bottom())
    p.lineTo(r.left() + radius, r.bottom())
    p.quadTo(r.left(), r.bottom(), r.left(), r.bottom() - radius)
    p.lineTo(r.left(), r.top() + radius)
    p.quadTo(r.left(), r.top(), r.left() + radius, r.top())
    return p


def trim_pen(color: QColor, width: float, path: QPainterPath, amount: float) -> QPen:
    """Pen that draws only the first ``amount`` (0..1) of ``path`` - path-drawing animation."""
    pen = QPen(color, width, Qt.PenStyle.CustomDashLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    total = max(1.0, path.length() / width)
    pen.setDashPattern([max(0.001, total * max(0.0, min(1.0, amount))), total + 10])
    return pen


class MotionGraphic(QWidget):
    KINDS = ("compress", "protect", "merge", "split", "ocr", "redact", "metadata", "signature", "generic")

    def __init__(self, kind: str = "compress", parent: QWidget | None = None, size: int = 200):
        super().__init__(parent)
        self.kind = kind if kind in self.KINDS else "generic"
        self.state = IDLE
        self.progress: float | None = None
        self._shown_progress = 0.0
        self._t = 0.0          # running clock (s)
        self._t0: float | None = None
        self._end_t0: float | None = None
        self._end = 0.0        # completion / error phase 0..1
        self._ticking = False
        self.setFixedSize(size, int(size * 0.82))
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        theme().changed.connect(self.update)
        self.setAccessibleName(f"{kind} animation")

    # ------------------------------------------------------------------ state API
    def reset(self) -> None:
        self.state = IDLE
        self.progress = None
        self._shown_progress = 0.0
        self._end = 0.0
        self._stop()
        self.update()

    def running(self, progress: float | None = None) -> None:
        if self.state != RUNNING:
            self.state = RUNNING
            self._t0 = None
            self._end = 0.0
            self._shown_progress = 0.0
        self.progress = progress
        self._start()

    def succeed(self) -> None:
        self.state = SUCCESS
        self.progress = 1.0
        self._end_t0 = None
        self._end = 0.0
        self._start()

    def fail(self) -> None:
        self.state = ERROR
        self._end_t0 = None
        self._end = 0.0
        self._start()

    # ------------------------------------------------------------------ frame clock
    def _start(self) -> None:
        if motion().level == MINIMAL:
            self._end = 1.0
            self._shown_progress = self.progress or 0.0
            self.update()
            return
        if not self._ticking:
            self._ticking = True
            Ticker.get().subscribe(self)

    def _stop(self) -> None:
        if self._ticking:
            self._ticking = False
            Ticker.get().unsubscribe(self)

    def hideEvent(self, e):
        self._stop()
        super().hideEvent(e)

    def showEvent(self, e):
        if self.state in (RUNNING,) or (self.state in (SUCCESS, ERROR) and self._end < 1):
            self._start()
        super().showEvent(e)

    def on_frame(self, now: float) -> None:
        win = self.window()
        if win is not None and win.isMinimized():
            return
        if self._t0 is None:
            self._t0 = now - self._t
        self._t = now - self._t0
        target = self.progress if self.progress is not None else self._shown_progress
        self._shown_progress += (target - self._shown_progress) * 0.12
        if self.state in (SUCCESS, ERROR):
            if self._end_t0 is None:
                self._end_t0 = now
            dur = 0.72 if self.state == SUCCESS else 0.5
            self._end = min(1.0, (now - self._end_t0) / (dur * (1.0 if motion().full else 0.6)))
            if self._end >= 1.0:
                self._stop()
        self.update()

    # ------------------------------------------------------------------ painting
    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        w, h = self.width(), self.height()
        p.translate(w / 2, h / 2)
        scale = min(w / 200.0, h / 164.0)
        p.scale(scale, scale)
        if self.state == ERROR and motion().allows_movement:
            p.translate(math.sin(self._end * math.pi * 6) * 6 * (1 - self._end), 0)
        # soft ground shadow
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(with_alpha(pal.accent if self.state != ERROR else pal.error, 0.08))
        p.drawEllipse(QRectF(-70, 52, 140, 16))
        getattr(self, f"_paint_{self.kind}", self._paint_generic)(p)
        self._paint_badge(p)

    # helpers ---------------------------------------------------------------------------
    @property
    def loop(self) -> float:
        """0..1 looping phase (0 when movement is reduced)."""
        if not motion().allows_movement or self.state != RUNNING:
            return 0.0
        return (self._t * 0.55) % 1.0

    def _sheet(self, p: QPainter, r: QRectF, *, fill: QColor | None = None, stroke: QColor | None = None,
               opacity: float = 1.0, lines: int = 4, line_amt: float = 1.0) -> None:
        pal = theme().p
        p.save()
        p.setOpacity(opacity)
        p.setPen(QPen(stroke or qcolor(pal.border_strong), 1.6))
        p.setBrush(fill or (qcolor(pal.surface_2) if theme().is_dark else qcolor(pal.surface)))
        p.drawPath(doc_path(r))
        if lines:
            p.setPen(QPen(with_alpha(pal.text_3, 0.75), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            widths = (0.62, 0.7, 0.48, 0.66, 0.4, 0.58)
            for i in range(lines):
                y = r.top() + r.height() * 0.38 + i * r.height() * 0.13
                lw = r.width() * widths[i % len(widths)] * line_amt
                if lw > 1:
                    p.drawLine(QPointF(r.left() + 10, y), QPointF(r.left() + 10 + lw, y))
            p.setPen(QPen(qcolor(pal.accent), 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(r.left() + 10, r.top() + r.height() * 0.2),
                       QPointF(r.left() + 10 + r.width() * 0.28 * line_amt, r.top() + r.height() * 0.2))
        p.restore()

    def _paint_badge(self, p: QPainter) -> None:
        if self.state not in (SUCCESS, ERROR):
            return
        pal = theme().p
        e = ease_out_cubic(self._end)
        col = qcolor(pal.accent if self.state == SUCCESS else pal.error)
        c = QPointF(46, 34)
        r = 15 * (0.6 + 0.4 * e) if motion().allows_movement else 15
        p.setOpacity(min(1.0, e * 1.6))
        p.setPen(QPen(qcolor(pal.bg), 3))
        p.setBrush(col)
        p.drawEllipse(c, r, r)
        p.setOpacity(1.0)
        if self.state == SUCCESS:
            path = QPainterPath()
            path.moveTo(c + QPointF(-6.5, 0.5))
            path.lineTo(c + QPointF(-2, 5))
            path.lineTo(c + QPointF(7, -4.5))
            p.setPen(trim_pen(qcolor(pal.on_accent), 3.0, path, max(0.0, (self._end - 0.25) / 0.6)))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        else:
            p.setOpacity(min(1.0, e * 1.6))
            paint_icon(p, "close", QRectF(c.x() - 8, c.y() - 8, 16, 16), qcolor(pal.on_accent), 3.0)
            p.setOpacity(1.0)

    # A. compression: layered stack converges; redundant fragments dissolve -------------------
    def _paint_compress(self, p: QPainter) -> None:
        pal = theme().p
        prog = self._shown_progress
        if self.state == SUCCESS:
            tight = 1.0
        elif self.state == RUNNING:
            breathe = 0.5 - 0.5 * math.cos(self.loop * 2 * math.pi) if motion().allows_movement else 0.0
            tight = max(prog * 0.85, 0.15 + 0.25 * breathe) if self.progress is not None else 0.2 + 0.45 * breathe
        else:
            tight = 0.0
        layers = 5
        spread = lerp(15.0, 3.2, ease_in_out(tight))
        for i in range(layers):
            k = layers - 1 - i
            dy = -k * spread + (layers - 1) * spread / 2
            dx = k * spread * 0.55 - (layers - 1) * spread * 0.27
            r = QRectF(-34 + dx, -44 + dy, 68, 86)
            front = k == 0
            op = 1.0 if front else lerp(0.28, 0.75, 1 - k / layers)
            stroke = mix(pal.border_strong, pal.accent, 0.35 * tight if not front else 0.0)
            self._sheet(p, r, opacity=op, lines=4 if front else 0, stroke=stroke)
        # redundant fragments dissolving between layers
        if self.state == RUNNING and motion().allows_movement:
            for j in range(7):
                ph = (self.loop + j / 7.0) % 1.0
                x = -52 + (j * 17) % 104
                y = 40 - ph * 70
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(with_alpha(pal.accent, 0.55 * (1 - ph) * (0.4 + 0.6 * (1 - tight))))
                s = 5 * (1 - ph) + 1
                p.drawRoundedRect(QRectF(x, y, s, s), 1.5, 1.5)
        # compact bracket indicator
        if tight > 0.05:
            p.setPen(QPen(with_alpha(pal.accent, tight), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            top, bot = -48 - spread * 2, 46 + spread * 2
            for sx in (-58, 58):
                d = 6 if sx < 0 else -6
                p.drawPolyline([QPointF(sx + d, top), QPointF(sx, top), QPointF(sx, bot), QPointF(sx + d, bot)])

    # B. protection: lock outline drawn, shackle closes, boundary appears --------------------
    def _paint_protect(self, p: QPainter) -> None:
        pal = theme().p
        self._sheet(p, QRectF(-38, -50, 76, 96), lines=4)
        prog = self._shown_progress if self.progress is not None else 0.5 + 0.5 * math.sin(self._t * 2.2)
        draw = 1.0 if self.state == SUCCESS else (max(0.25, prog) if self.state == RUNNING else 0.0)
        body = QPainterPath()
        body.addRoundedRect(QRectF(-20, 2, 40, 32), 7, 7)
        drop = 0.0
        if self.state == SUCCESS:
            drop = ease_out_cubic(min(1.0, self._end * 1.6))
        shackle = QPainterPath()
        sy = 2 - 10 * (1 - drop)
        shackle.moveTo(-12, sy)
        shackle.lineTo(-12, sy - 12)
        shackle.arcTo(QRectF(-12, sy - 24, 24, 24), 180, -180)
        shackle.lineTo(12, sy - (0 if drop >= 0.99 else 6 * (1 - drop)))
        p.setBrush(with_alpha(pal.accent, 0.12 * draw))
        p.setPen(trim_pen(qcolor(pal.accent), 3.2, body, draw))
        p.drawPath(body)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(trim_pen(qcolor(pal.accent), 3.2, shackle, draw))
        p.drawPath(shackle)
        if draw > 0.9:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor(pal.accent))
            p.drawEllipse(QPointF(0, 16), 3.2, 3.2)
            p.drawRoundedRect(QRectF(-1.4, 16, 2.8, 8), 1.4, 1.4)
        if self.state == SUCCESS:
            e = ease_out_cubic(self._end)
            p.setPen(QPen(with_alpha(pal.accent, 0.5 * (1 - e * 0.4)), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            rr = 62 + 8 * e
            p.drawRoundedRect(QRectF(-rr * 0.78, -rr * 0.95, rr * 1.56, rr * 1.75), 26, 26)

    # C. merge: documents converge to the centre and combine ----------------------------------
    def _paint_merge(self, p: QPainter) -> None:
        if self.state == SUCCESS:
            t = 1.0
        elif self.state == RUNNING:
            base = self._shown_progress if self.progress is not None else 0.0
            t = max(base * 0.8, 0.5 - 0.5 * math.cos(self.loop * 2 * math.pi)) if motion().allows_movement else base * 0.8
        else:
            t = 0.0
        e = ease_in_out(t)
        offsets = ((-56, -6, -10), (56, -6, 10), (0, 0, 0))
        for i, (dx, dy, rot) in enumerate(offsets):
            p.save()
            p.translate(lerp(dx, (i - 1) * 4 if i < 2 else 0, e), lerp(dy, -4 + i * 3, e))
            p.rotate(lerp(rot, 0, e))
            op = 1.0 if i == 2 else lerp(0.8, 0.5, e)
            self._sheet(p, QRectF(-30, -40, 60, 78), opacity=op, lines=3 if i == 2 else 2)
            p.restore()

    # D. split: a separation line forms and the stack divides -------------------------------
    def _paint_split(self, p: QPainter) -> None:
        pal = theme().p
        if self.state == SUCCESS:
            t = 1.0
        elif self.state == RUNNING:
            base = self._shown_progress if self.progress is not None else 0.0
            t = max(base * 0.8, 0.5 - 0.5 * math.cos(self.loop * 2 * math.pi)) if motion().allows_movement else base * 0.8
        else:
            t = 0.0
        e = ease_in_out(t)
        line_amt = min(1.0, t * 2.2)
        for side in (-1, 1):
            p.save()
            p.translate(side * 34 * e, 6 * e)
            p.rotate(side * 6 * e)
            r = QRectF(-34 if side < 0 else 0, -44, 34, 88)
            clip = QPainterPath()
            clip.addRect(r.adjusted(-2 if side < 0 else 0, -4, 0 if side < 0 else 2, 4))
            p.setClipPath(clip)
            self._sheet(p, QRectF(-34 - 0 * side, -44, 68, 88), lines=4)
            p.restore()
        if 0 < line_amt and e < 0.95:
            path = QPainterPath()
            path.moveTo(0, -52)
            path.lineTo(0, 52)
            pen = trim_pen(with_alpha(pal.accent, 1 - e), 2.4, path, line_amt)
            p.setPen(pen)
            p.drawPath(path)

    # E. OCR: scanning line reveals recognised text ----------------------------------------
    def _paint_ocr(self, p: QPainter) -> None:
        pal = theme().p
        r = QRectF(-40, -50, 80, 100)
        self._sheet(p, r, lines=0)
        if self.state == SUCCESS:
            scan = 1.0
        elif self.state == RUNNING:
            scan = (self._t * 0.45) % 1.0 if motion().allows_movement else (self._shown_progress or 0.0)
        else:
            scan = 0.0
        y_scan = r.top() + 8 + (r.height() - 16) * scan
        for i in range(6):
            y = r.top() + 22 + i * 12
            lw = r.width() * (0.66, 0.74, 0.5, 0.7, 0.42, 0.6)[i]
            revealed = y < y_scan or self.state == SUCCESS
            p.setPen(QPen(with_alpha(pal.text_3, 0.75), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(r.left() + 10, y), QPointF(r.left() + 10 + lw, y))
            if revealed:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(with_alpha(pal.accent, 0.20))
                p.drawRoundedRect(QRectF(r.left() + 7, y - 4.5, lw + 6, 9), 3, 3)
        if self.state == RUNNING:
            p.setPen(QPen(qcolor(pal.accent), 2.2))
            p.drawLine(QPointF(r.left() - 8, y_scan), QPointF(r.right() + 8, y_scan))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(with_alpha(pal.accent, 0.10))
            p.drawRect(QRectF(r.left() - 8, y_scan - 16, r.width() + 16, 16))
        # corner brackets
        p.setPen(QPen(with_alpha(pal.accent, 0.8), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        b = 10
        for (x, y, dx, dy) in ((r.left() - 12, r.top() - 8, 1, 1), (r.right() + 12, r.top() - 8, -1, 1),
                               (r.left() - 12, r.bottom() + 8, 1, -1), (r.right() + 12, r.bottom() + 8, -1, -1)):
            p.drawPolyline([QPointF(x, y + dy * b), QPointF(x, y), QPointF(x + dx * b, y)])

    # F. redaction: sensitive regions highlight, blocks appear progressively -----------------
    def _paint_redact(self, p: QPainter) -> None:
        pal = theme().p
        r = QRectF(-40, -50, 80, 100)
        self._sheet(p, r, lines=0)
        prog = 1.0 if self.state == SUCCESS else (self._shown_progress if self.progress is not None else
                                                  ((self._t * 0.4) % 1.0 if motion().allows_movement else 0.4))
        targets = (1, 3, 4)
        for i in range(6):
            y = r.top() + 22 + i * 12
            lw = r.width() * (0.66, 0.74, 0.5, 0.7, 0.42, 0.6)[i]
            p.setPen(QPen(with_alpha(pal.text_3, 0.75), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(r.left() + 10, y), QPointF(r.left() + 10 + lw, y))
            if i in targets:
                k = targets.index(i)
                local = max(0.0, min(1.0, prog * 3 - k))
                if local > 0:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(with_alpha(pal.warning, 0.25 * (1 - local)))
                    p.drawRoundedRect(QRectF(r.left() + 7, y - 5, lw + 6, 10), 3, 3)
                    p.setBrush(qcolor("#0B0C0E") if theme().is_dark else qcolor("#16181C"))
                    p.drawRoundedRect(QRectF(r.left() + 7, y - 5, (lw + 6) * ease_out_cubic(local), 10), 2.5, 2.5)

    # G. metadata cleaning: tags around the document dissolve --------------------------------
    def _paint_metadata(self, p: QPainter) -> None:
        pal = theme().p
        self._sheet(p, QRectF(-34, -44, 68, 88), lines=4)
        prog = 1.0 if self.state == SUCCESS else (self._shown_progress if self.progress is not None else
                                                  ((self._t * 0.35) % 1.0 if motion().allows_movement else 0.3))
        tags = ((-64, -30), (60, -38), (-70, 18), (66, 14), (-40, 52), (44, 50))
        for i, (x, y) in enumerate(tags):
            local = max(0.0, min(1.0, prog * len(tags) - i))
            op = 1.0 - local
            if op <= 0.01:
                continue
            p.save()
            drift = local * 10
            p.translate(x + (drift if x > 0 else -drift), y - drift)
            p.setOpacity(op)
            p.setPen(QPen(qcolor(pal.border_strong), 1.4))
            p.setBrush(qcolor(pal.surface_2))
            p.drawRoundedRect(QRectF(-16, -8, 32, 16), 6, 6)
            p.setPen(QPen(qcolor(pal.text_3), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(-9, 0), QPointF(9, 0))
            p.restore()

    # H. signature: a signature path drawn; seal only after verification --------------------
    def _paint_signature(self, p: QPainter) -> None:
        pal = theme().p
        self._sheet(p, QRectF(-44, -50, 88, 100), lines=3)
        path = QPainterPath()
        path.moveTo(-34, 30)
        path.cubicTo(-26, 4, -18, 4, -16, 22)
        path.cubicTo(-14, 36, -6, 12, 0, 18)
        path.cubicTo(6, 26, 10, 8, 16, 20)
        path.cubicTo(20, 28, 26, 22, 34, 20)
        if self.state == SUCCESS:
            amt = 1.0
        elif self.state == RUNNING:
            amt = (self._t * 0.6) % 1.2 if motion().allows_movement else (self._shown_progress or 0.6)
        else:
            amt = 0.0
        p.setPen(QPen(qcolor(pal.border), 1.2))
        p.drawLine(QPointF(-36, 36), QPointF(36, 36))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(trim_pen(qcolor(pal.accent), 2.6, path, min(1.0, amt)))
        p.drawPath(path)

    def _paint_generic(self, p: QPainter) -> None:
        pal = theme().p
        t = self.loop
        for i in range(3):
            k = 2 - i
            dy = -k * 7 + (math.sin((t + i * 0.2) * 2 * math.pi) * 2 if self.state == RUNNING else 0)
            self._sheet(p, QRectF(-34 + k * 5, -44 + dy, 68, 88), opacity=1.0 if k == 0 else 0.45,
                        lines=4 if k == 0 else 0)
        if self.state == RUNNING:
            amt = self._shown_progress if self.progress is not None else None
            arc = QRectF(-52, -60, 104, 120)
            p.setPen(QPen(with_alpha(pal.accent, 0.85), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            if amt is None:
                p.drawArc(arc, int((90 - (self._t * 300 % 360)) * 16), int(-70 * 16))
