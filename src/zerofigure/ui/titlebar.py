"""Custom title bar: brand, animated page title, command search, theme switch, activity and
window controls (Windows-sized hit targets, red close hover, Snap Layouts on maximise)."""
from __future__ import annotations

import os

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QPen
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget

from zerofigure.components.base import Interactive, focus_ring, painter
from zerofigure.components.brand import paint_mark
from zerofigure.components.controls import ProgressRing, text_width
from zerofigure.components.icons import paint_icon
from zerofigure.motion.engine import AnimatedFloat
from zerofigure.themes.theme import mix, qcolor, theme, with_alpha
from zerofigure.themes.tokens import Font, Motion, Size


class WindowButton(Interactive):
    clicked = Signal()

    def __init__(self, icon: str, tooltip: str, parent: QWidget, *, close: bool = False):
        super().__init__(parent, focusable=False)
        self._icon = icon
        self.close_style = close
        self.native_hover = False
        self.setFixedSize(46, Size.TITLEBAR)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def set_icon(self, icon: str) -> None:
        self._icon = icon
        self.update()

    def set_native_hover(self, on: bool) -> None:
        self.native_hover = on
        self.hover.to(1.0 if on else 0.0)

    def activate(self) -> None:
        self.clicked.emit()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        h = self.hover.value
        if self.close_style:
            bg = with_alpha(pal.titlebar_close_hover, h * (1 - 0.15 * self.press.value))
            fg = mix(pal.text_2, "#FFFFFF", h)
        else:
            bg = with_alpha(pal.text, (0.07 if theme().is_dark else 0.06) * h + 0.04 * self.press.value)
            fg = mix(pal.text_2, pal.text, h)
        p.fillRect(self.rect(), bg)
        paint_icon(p, self._icon, QRectF(self.width() / 2 - 8, self.height() / 2 - 8, 16, 16), fg, 1.4)


class CommandButton(Interactive):
    clicked = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setFixedSize(300, 30)
        self.setAccessibleName("Search tools (Ctrl+K)")
        self.setToolTip("Search tools and actions  (Ctrl+K)")

    def activate(self) -> None:
        self.clicked.emit()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(mix(pal.border, pal.border_strong, self.hover.value), 1))
        p.setBrush(mix(qcolor(pal.surface_3), qcolor(pal.surface_2), self.hover.value))
        p.drawRoundedRect(r, 10, 10)
        focus_ring(p, r, 10, self.focus_amt.value)
        paint_icon(p, "search", QRectF(11, r.center().y() - 7, 14, 14), qcolor(pal.text_3), 1.9)
        p.setPen(qcolor(pal.text_3))
        p.setFont(theme().font(Font.BODY_SMALL))
        p.drawText(QRectF(32, 0, r.width() - 80, r.height()), Qt.AlignmentFlag.AlignVCenter, "Search tools…")
        kb = "Ctrl K"
        f = theme().font(Font.CAPTION, Font.SEMIBOLD)
        tw = text_width(f, kb) + 12
        kr = QRectF(r.right() - tw - 6, r.center().y() - 9, tw, 18)
        p.setPen(QPen(qcolor(pal.border), 1))
        p.setBrush(qcolor(pal.surface))
        p.drawRoundedRect(kr, 5, 5)
        p.setPen(qcolor(pal.text_3))
        p.setFont(f)
        p.drawText(kr, Qt.AlignmentFlag.AlignCenter, kb)


class _Brand(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.page_title = ""
        self._old_title = ""
        self.fade = AnimatedFloat(self, 1.0, Motion.SCREEN, on_change=self.update)
        self.setFixedHeight(Size.TITLEBAR)
        self.setMinimumWidth(320)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        theme().changed.connect(self.update)

    def set_title(self, t: str) -> None:
        if t == self.page_title:
            return
        self._old_title = self.page_title
        self.page_title = t
        self.fade.set(0.0)
        self.fade.to(1.0)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        mark = QRectF(16, (self.height() - 22) / 2, 22, 22)
        paint_mark(p, mark, tile=True, mark=pal.accent, tile_color="#121519" if theme().is_dark else "#14171B")
        f = theme().font(Font.BODY, Font.SEMIBOLD, display=True)
        p.setFont(f)
        p.setPen(qcolor(pal.text))
        x = mark.right() + 10
        p.drawText(QRectF(x, 0, 120, self.height()), Qt.AlignmentFlag.AlignVCenter, "ZeroFigure")
        x += text_width(f, "ZeroFigure") + 14
        if self.page_title:
            p.fillRect(QRectF(x, self.height() / 2 - 7, 1, 14), qcolor(pal.border_strong))
            x += 14
            p.setFont(theme().font(Font.BODY_SMALL, Font.MEDIUM))
            t = self.fade.value
            if self._old_title and t < 1:
                p.setOpacity(1 - t)
                p.setPen(qcolor(pal.text_2))
                p.drawText(QRectF(x, -6 * t, 240, self.height()), Qt.AlignmentFlag.AlignVCenter, self._old_title)
            p.setOpacity(t)
            p.setPen(qcolor(pal.text_2))
            p.drawText(QRectF(x, 6 * (1 - t), 240, self.height()), Qt.AlignmentFlag.AlignVCenter, self.page_title)


class ActivityButton(Interactive):
    clicked = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setFixedSize(34, 34)
        self.ring = ProgressRing(self, size=22, width=2.5, show_text=False)
        self.ring.move(6, 6)
        self.ring.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.count = 0
        self.setToolTip("No active jobs")
        self.setAccessibleName("Background activity")
        self.hide()

    def set_activity(self, active: bool, fraction: float | None, count: int) -> None:
        self.count = count
        self.setVisible(active)
        self.ring.set_value(fraction)
        self.setToolTip(f"{count} job{'s' if count != 1 else ''} running" if active else "No active jobs")

    def activate(self) -> None:
        self.clicked.emit()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        if self.hover.value > 0.01:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(with_alpha(pal.text, 0.06 * self.hover.value))
            p.drawRoundedRect(QRectF(self.rect()), 10, 10)


class TitleBar(QWidget):
    searchRequested = Signal()
    themeRequested = Signal()
    activityClicked = Signal()

    def __init__(self, window: QWidget):
        super().__init__(window)
        self.win = window
        self.setFixedHeight(Size.TITLEBAR)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.brand = _Brand(self)
        lay.addWidget(self.brand)
        lay.addStretch(1)
        self.search = CommandButton(self)
        self.search.clicked.connect(self.searchRequested.emit)
        lay.addWidget(self.search, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addStretch(1)
        self.activity = ActivityButton(self)
        self.activity.clicked.connect(self.activityClicked.emit)
        lay.addWidget(self.activity, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addSpacing(4)
        from zerofigure.components.controls import IconButton
        self.theme_btn = IconButton("moon", "Switch theme", self, size=34, icon_size=17)
        self.theme_btn.clicked.connect(self.themeRequested.emit)
        lay.addWidget(self.theme_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addSpacing(10)
        self.min_btn = WindowButton("minimize", "Minimise", self)
        self.max_btn = WindowButton("maximize", "Maximise", self)
        self.close_btn = WindowButton("close", "Close", self, close=True)
        for b in (self.min_btn, self.max_btn, self.close_btn):
            lay.addWidget(b)
            b.setVisible(os.name == "nt")   # macOS/Linux use the system window buttons
        if os.name != "nt":
            lay.addSpacing(8)
        self.min_btn.clicked.connect(window.showMinimized)
        self.max_btn.clicked.connect(self.toggle_max)
        self.close_btn.clicked.connect(window.close)
        theme().changed.connect(self._sync_theme_icon)
        self._sync_theme_icon()

    def _sync_theme_icon(self) -> None:
        mode = theme().mode
        self.theme_btn.set_icon({"dark": "moon", "light": "sun"}.get(mode, "monitor"))
        self.theme_btn.setToolTip(f"Theme: {mode.capitalize()} - click to change")
        self.update()

    def toggle_max(self) -> None:
        if self.win.isMaximized():
            self.win.showNormal()
        else:
            self.win.showMaximized()

    def sync_max_icon(self) -> None:
        self.max_btn.set_icon("restore" if self.win.isMaximized() else "maximize")
        self.max_btn.setToolTip("Restore" if self.win.isMaximized() else "Maximise")

    def is_caption_point(self, pos) -> bool:
        """True when ``pos`` (title bar coordinates) is empty title-bar space (drag area)."""
        child = self.childAt(pos)
        if child is None or child is self.brand:
            return True
        return False

    def mouseDoubleClickEvent(self, e):
        if os.name == "nt":
            self.toggle_max()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        p.fillRect(self.rect(), qcolor(pal.sidebar))
        p.fillRect(QRectF(0, self.height() - 1, self.width(), 1), qcolor(pal.divider))
