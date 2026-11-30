"""Charts painted with QPainter: storage donut, daily-savings bars and before/after size bars.

Rules followed (see docs): categorical colours in fixed order from the validated theme palette,
2 px surface gaps between filled segments, thin rounded marks anchored to the baseline,
legend for multi-series data, text in text tokens (never series colours), per-mark hover
tooltips, and animated entrance only on first data load.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from zerofigure.components.base import painter
from zerofigure.motion.engine import AnimatedFloat
from zerofigure.themes.theme import mix, qcolor, theme, with_alpha
from zerofigure.themes.tokens import Font
from zerofigure.utils.fmt import human_size


class DonutChart(QWidget):
    """Part-to-whole donut with a legend (label, value, share). Hover shows a tooltip."""

    def __init__(self, parent: QWidget | None = None, *, value_fmt=human_size, center_label: str = "Total"):
        super().__init__(parent)
        self.items: list[tuple[str, float]] = []
        self.value_fmt = value_fmt
        self.center_label = center_label
        self.sweep = AnimatedFloat(self, 0.0, 800, easing="quint", on_change=self.update)
        self._hover = -1
        self._shown_once = False
        self.setMouseTracking(True)
        self.setMinimumHeight(170)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        theme().changed.connect(self.update)
        self.setAccessibleName("Storage distribution chart")

    def set_data(self, items: list[tuple[str, float]]) -> None:
        self.items = [(k, max(0.0, float(v))) for k, v in items if v and v > 0]
        self.setAccessibleDescription(", ".join(f"{k}: {self.value_fmt(v)}" for k, v in self.items))
        if not self._shown_once:
            self._shown_once = True
            self.sweep.set(0.0)
            self.sweep.to(1.0)
        else:
            self.sweep.set(1.0)
        self.update()

    def _geometry(self) -> tuple[QRectF, QRectF]:
        size = min(self.height() - 10, 150)
        ring = QRectF(6, (self.height() - size) / 2, size, size)
        legend = QRectF(ring.right() + 26, 8, self.width() - ring.right() - 30, self.height() - 16)
        return ring, legend

    def _angles(self) -> list[tuple[float, float]]:
        total = sum(v for _, v in self.items) or 1.0
        out, a = [], 90.0
        for _, v in self.items:
            span = 360.0 * v / total
            out.append((a, span))
            a -= span
        return out

    def mouseMoveEvent(self, e):
        ring, legend = self._geometry()
        pos = e.position()
        idx = -1
        c = ring.center()
        dx, dy = pos.x() - c.x(), c.y() - pos.y()
        dist = math.hypot(dx, dy)
        r = ring.width() / 2
        if r * 0.55 <= dist <= r + 4:
            ang = math.degrees(math.atan2(dy, dx))
            for i, (start, span) in enumerate(self._angles()):
                a = ang
                while a > start:
                    a -= 360
                while a < start - 360:
                    a += 360
                if start - span <= a <= start:
                    idx = i
                    break
        else:
            row_h = 26
            if legend.contains(pos):
                j = int((pos.y() - legend.top()) // row_h)
                if 0 <= j < len(self.items):
                    idx = j
        if idx != self._hover:
            self._hover = idx
            self.update()
        if idx >= 0:
            total = sum(v for _, v in self.items) or 1
            k, v = self.items[idx]
            QToolTip.showText(e.globalPosition().toPoint(), f"{k}: {self.value_fmt(v)} ({v / total * 100:.1f}%)", self)
        else:
            QToolTip.hideText()

    def leaveEvent(self, e):
        self._hover = -1
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        ring, legend = self._geometry()
        colors = [qcolor(c) for c in pal.chart]
        if not self.items:
            p.setPen(QPen(qcolor(pal.border), 14))
            p.drawEllipse(ring.adjusted(8, 8, -8, -8))
            return
        width = 16.0
        rr = ring.adjusted(width / 2, width / 2, -width / 2, -width / 2)
        sweep = self.sweep.value
        gap_deg = 2.0 / max(1.0, (rr.width() / 2)) * 180 / math.pi  # 2px surface gap
        for i, (start, span) in enumerate(self._angles()):
            vis_span = span * sweep
            if vis_span <= 0.2:
                continue
            col = colors[i % (len(colors) - 1)] if i < len(colors) - 1 else colors[-1]
            if self._hover >= 0 and self._hover != i:
                col = with_alpha(col, 0.35)
            pen = QPen(col, width + (3 if i == self._hover else 0), Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap)
            p.setPen(pen)
            g = gap_deg if len(self.items) > 1 else 0
            p.drawArc(rr, int((start - g / 2) * 16), int(-(max(0.5, vis_span - g)) * 16))
        total = sum(v for _, v in self.items)
        p.setPen(qcolor(pal.text))
        p.setFont(theme().font(Font.SECTION, Font.SEMIBOLD, tabular=True))
        p.drawText(QRectF(ring.left(), ring.center().y() - 16, ring.width(), 20), Qt.AlignmentFlag.AlignCenter,
                   self.value_fmt(total))
        p.setPen(qcolor(pal.text_3))
        p.setFont(theme().font(Font.CAPTION))
        p.drawText(QRectF(ring.left(), ring.center().y() + 3, ring.width(), 18), Qt.AlignmentFlag.AlignCenter,
                   self.center_label)
        # legend (identity is never colour-alone: label + value + share)
        row_h = 26
        for i, (k, v) in enumerate(self.items):
            y = legend.top() + i * row_h
            if y + row_h > legend.bottom() + 4:
                break
            col = colors[i % (len(colors) - 1)] if i < len(colors) - 1 else colors[-1]
            if i == self._hover:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(with_alpha(pal.text, 0.04))
                p.drawRoundedRect(QRectF(legend.left() - 6, y, legend.width() + 6, row_h - 2), 7, 7)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(legend.left(), y + row_h / 2 - 5, 10, 10), 3, 3)
            p.setPen(qcolor(pal.text))
            p.setFont(theme().font(Font.BODY_SMALL, Font.MEDIUM))
            p.drawText(QRectF(legend.left() + 18, y, legend.width() * 0.5, row_h - 2), Qt.AlignmentFlag.AlignVCenter, k)
            p.setPen(qcolor(pal.text_2))
            p.setFont(theme().font(Font.BODY_SMALL, tabular=True))
            share = v / total * 100 if total else 0
            p.drawText(QRectF(legend.left(), y, legend.width() - 4, row_h - 2),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                       f"{self.value_fmt(v)}   {share:4.1f}%")


class BarChart(QWidget):
    """Single-series vertical bars (e.g. storage saved per day). No legend; the card title names it."""

    def __init__(self, parent: QWidget | None = None, *, value_fmt=human_size):
        super().__init__(parent)
        self.data: list[tuple[str, float]] = []
        self.value_fmt = value_fmt
        self.grow = AnimatedFloat(self, 0.0, 700, easing="quint", on_change=self.update)
        self._hover = -1
        self._shown = False
        self.setMouseTracking(True)
        self.setMinimumHeight(150)
        theme().changed.connect(self.update)

    def set_data(self, data: list[tuple[str, float]]) -> None:
        self.data = data
        self.setAccessibleDescription(", ".join(f"{k}: {self.value_fmt(v)}" for k, v in data))
        if not self._shown:
            self._shown = True
            self.grow.set(0.0)
            self.grow.to(1.0)
        self.update()

    def _plot(self) -> QRectF:
        return QRectF(4, 8, self.width() - 8, self.height() - 30)

    def _bar_rects(self) -> list[QRectF]:
        plot = self._plot()
        n = max(1, len(self.data))
        slot = plot.width() / n
        bw = max(4.0, min(26.0, slot * 0.56))
        mx = max([v for _, v in self.data] + [1.0])
        out = []
        for i, (_, v) in enumerate(self.data):
            h = plot.height() * (v / mx) * self.grow.value
            x = plot.left() + slot * i + (slot - bw) / 2
            out.append(QRectF(x, plot.bottom() - h, bw, h))
        return out

    def mouseMoveEvent(self, e):
        idx = -1
        plot = self._plot()
        n = max(1, len(self.data))
        slot = plot.width() / n
        x = e.position().x() - plot.left()
        if self.data and 0 <= x <= plot.width():
            idx = min(n - 1, int(x // slot))
        if idx != self._hover:
            self._hover = idx
            self.update()
        if idx >= 0:
            k, v = self.data[idx]
            QToolTip.showText(e.globalPosition().toPoint(), f"{k}\n{self.value_fmt(v)} saved", self)

    def leaveEvent(self, e):
        self._hover = -1
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        plot = self._plot()
        # recessive baseline + gridlines
        p.setPen(QPen(qcolor(pal.divider), 1))
        for k in range(1, 4):
            y = plot.top() + plot.height() * k / 4
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
        p.setPen(QPen(qcolor(pal.border), 1))
        p.drawLine(QPointF(plot.left(), plot.bottom()), QPointF(plot.right(), plot.bottom()))
        base = qcolor(pal.chart[0])
        for i, r in enumerate(self._bar_rects()):
            col = base if self._hover in (-1, i) else with_alpha(base, 0.45)
            path = QPainterPath()
            rad = min(4.0, r.width() / 2, r.height())
            # rounded data end (top), square at baseline
            path.moveTo(r.left(), r.bottom())
            path.lineTo(r.left(), r.top() + rad)
            path.quadTo(r.left(), r.top(), r.left() + rad, r.top())
            path.lineTo(r.right() - rad, r.top())
            path.quadTo(r.right(), r.top(), r.right(), r.top() + rad)
            path.lineTo(r.right(), r.bottom())
            path.closeSubpath()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            if r.height() > 0.5:
                p.drawPath(path)
        p.setPen(qcolor(pal.text_3))
        p.setFont(theme().font(Font.CAPTION, tabular=True))
        n = len(self.data)
        if n:
            step = max(1, n // 7)
            slot = plot.width() / n
            for i in range(0, n, step):
                label = self.data[i][0][5:] if len(self.data[i][0]) >= 10 else self.data[i][0]
                p.drawText(QRectF(plot.left() + slot * i - 10, plot.bottom() + 4, slot + 20, 18),
                           Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, label)


class SizeBars(QWidget):
    """Before/after file size comparison with animated rounded bars and direct labels."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.before = 0
        self.after = 0
        self.grow = AnimatedFloat(self, 0.0, 900, easing="quint", on_change=self.update)
        self.setMinimumHeight(96)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme().changed.connect(self.update)

    def set_sizes(self, before: int, after: int, animate: bool = True) -> None:
        self.before, self.after = int(before), int(after)
        self.setAccessibleDescription(f"Original {human_size(before)}, result {human_size(after)}")
        if animate:
            self.grow.set(0.0)
            self.grow.to(1.0)
        else:
            self.grow.set(1.0)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        mx = max(self.before, self.after, 1)
        label_w = 96
        rows = (("Original", self.before, qcolor(pal.text_3)), ("Result", self.after, qcolor(pal.accent)))
        for i, (label, val, col) in enumerate(rows):
            y = 10 + i * 42
            p.setPen(qcolor(pal.text_2))
            p.setFont(theme().font(Font.BODY_SMALL, Font.MEDIUM))
            p.drawText(QRectF(0, y, label_w, 22), Qt.AlignmentFlag.AlignVCenter, label)
            track = QRectF(label_w, y + 4, self.width() - label_w - 96, 14)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor(pal.surface_3))
            p.drawRoundedRect(track, 7, 7)
            t = self.grow.value if i == 1 else min(1.0, self.grow.value * 1.6)
            w = track.width() * (val / mx) * t
            if w > 1:
                p.setBrush(col)
                p.drawRoundedRect(QRectF(track.left(), track.top(), max(w, 14), track.height()), 7, 7)
            p.setPen(qcolor(pal.text))
            p.setFont(theme().font(Font.BODY_SMALL, Font.SEMIBOLD, tabular=True))
            p.drawText(QRectF(track.right() + 10, y, 86, 22), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                       human_size(val * (t if i == 1 else 1)))


mix  # noqa
