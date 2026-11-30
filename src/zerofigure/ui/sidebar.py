"""Collapsible navigation sidebar with a spring-animated travelling selection indicator."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from zerofigure.components.base import Interactive, focus_ring, painter
from zerofigure.components.icons import paint_icon
from zerofigure.motion.engine import AnimatedFloat, Spring, motion
from zerofigure.themes.theme import mix, qcolor, theme, with_alpha
from zerofigure.themes.tokens import Font, Motion, Radius, Size
from zerofigure.ui.nav import SECTIONS, NavItem


class NavButton(Interactive):
    def __init__(self, item: NavItem, sidebar: "Sidebar"):
        super().__init__(sidebar.inner)
        self.item = item
        self.sidebar = sidebar
        self.active = AnimatedFloat(self, 0.0, Motion.STATE, on_change=self.update)
        self.setFixedHeight(Size.NAV_ITEM)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(item.label)
        self.setAccessibleDescription(item.description)
        self.setToolTip("")

    def activate(self) -> None:
        self.sidebar.select(self.item.key, emit=True)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            self.sidebar.move_focus(self, 1 if e.key() == Qt.Key.Key_Down else -1)
            e.accept()
            return
        super().keyPressEvent(e)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect()).adjusted(0, 1, 0, -1)
        h = self.hover.value * (1 - self.active.value)
        if h > 0.01:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(with_alpha(pal.text, (0.045 if theme().is_dark else 0.05) * h))
            p.drawRoundedRect(r, Radius.NAV, Radius.NAV)
        focus_ring(p, r.adjusted(1, 1, -1, -1), Radius.NAV, self.focus_amt.value)
        a = self.active.value
        icon_color = mix(mix(pal.text_2, pal.text, self.hover.value * 0.7), pal.accent_fg, a)
        text_color = mix(mix(pal.text_2, pal.text, self.hover.value), pal.text, a)
        icon_x = (Size.SIDEBAR_COLLAPSED - 16) / 2 - 10 - 1
        isz = Size.ICON_NAV
        paint_icon(p, self.item.icon, QRectF(icon_x, r.center().y() - isz / 2, isz, isz), icon_color, 1.7)
        reveal = self.sidebar.label_reveal
        if reveal > 0.01:
            p.setOpacity(reveal)
            p.setPen(text_color)
            p.setFont(theme().font(Font.BODY, Font.SEMIBOLD if a > 0.5 else Font.MEDIUM))
            tx = icon_x + isz + 12 - (1 - reveal) * 6
            p.drawText(QRectF(tx, r.top(), r.width() - tx - 8, r.height()), Qt.AlignmentFlag.AlignVCenter, self.item.label)


class _GroupLabel(QWidget):
    def __init__(self, text: str, sidebar: "Sidebar"):
        super().__init__(sidebar.inner)
        self.text = text.upper()
        self.sidebar = sidebar
        self.setFixedHeight(30)
        theme().changed.connect(self.update)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        reveal = self.sidebar.label_reveal
        if reveal > 0.02:
            p.setOpacity(reveal)
            p.setPen(qcolor(pal.text_3))
            p.setFont(theme().font(Font.OVERLINE, Font.SEMIBOLD, letter_spacing=0.8))
            p.drawText(QRectF(14, 8, self.width() - 14, 20), Qt.AlignmentFlag.AlignVCenter, self.text)
        p.setOpacity(1 - reveal)
        if reveal < 0.98:
            p.fillRect(QRectF(18, 18, self.width() - 36, 1), qcolor(pal.divider))


class _Inner(QWidget):
    def __init__(self, sidebar: "Sidebar"):
        super().__init__()
        self.sb = sidebar

    def paintEvent(self, _):
        # travelling selection indicator painted beneath the nav buttons
        sb = self.sb
        if sb._ind_y.x < -50:
            return
        p = painter(self)
        pal = theme().p
        r = QRectF(0, sb._ind_y.x + 1, self.width(), Size.NAV_ITEM - 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(pal.accent_soft))
        p.drawRoundedRect(r, Radius.NAV, Radius.NAV)
        p.setBrush(qcolor(pal.accent))
        bar_h = 16
        p.drawRoundedRect(QRectF(0.5, r.center().y() - bar_h / 2, 3, bar_h), 1.5, 1.5)


class Sidebar(QWidget):
    navigated = Signal(str)
    collapsedChanged = Signal(bool)

    def __init__(self, parent: QWidget | None = None, collapsed: bool = False):
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.collapsed = collapsed
        self.user_choice = collapsed          # what the user picked (auto-collapse never overwrites it)
        w0 = Size.SIDEBAR_COLLAPSED if collapsed else Size.SIDEBAR_EXPANDED
        self.width_anim = AnimatedFloat(self, w0, Motion.SIDEBAR, easing="in_out", on_change=self._apply_width)
        self.setFixedWidth(int(w0))
        self.label_reveal = 0.0 if collapsed else 1.0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(0)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.verticalScrollBar().setStyleSheet(
            "QScrollBar:vertical { width: 6px; margin: 0; background: transparent; }"
            "QScrollBar::handle:vertical { border-radius: 2px; margin: 0 1px; }")
        self.inner = _Inner(self)
        il = QVBoxLayout(self.inner)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(2)
        self.buttons: dict[str, NavButton] = {}
        self._order: list[NavButton] = []
        for title, items in SECTIONS:
            il.addWidget(_GroupLabel(title, self))
            for it in items:
                b = NavButton(it, self)
                self.buttons[it.key] = b
                self._order.append(b)
                il.addWidget(b)
            il.addSpacing(4)
        il.addStretch(1)
        self.scroll.setWidget(self.inner)
        lay.addWidget(self.scroll, 1)
        self.footer = _Footer(self)
        lay.addWidget(self.footer)
        # soft edge fades: items scrolling out of view dissolve instead of being cut in half
        self.fade_top = _EdgeFade(self, top=True)
        self.fade_bottom = _EdgeFade(self, top=False)
        vs = self.scroll.verticalScrollBar()
        vs.valueChanged.connect(self._update_fades)
        vs.rangeChanged.connect(lambda *_: self._update_fades())
        self.current: str | None = None
        self._ind_y = Spring(self, -100.0, Motion.SPRING_STIFFNESS, Motion.SPRING_DAMPING)
        self._ind_y.valueChanged.connect(lambda _v: self.inner.update())
        theme().changed.connect(self.update)
        self._update_tooltips()

    # ------------------------------------------------------------------ selection
    def select(self, key: str, emit: bool = False, animate: bool = True) -> None:
        b = self.buttons.get(key)
        if b is None:
            return
        prev = self.buttons.get(self.current) if self.current else None
        if prev is not None:
            prev.active.to(0.0)
        self.current = key
        b.active.to(1.0)
        y = b.geometry().top()
        first = self._ind_y.x < -50
        self._ind_y.to(y, immediate=first or not animate)
        self.scroll.ensureWidgetVisible(b, 0, 20)
        if emit:
            self.navigated.emit(key)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.current:
            b = self.buttons[self.current]
            self._ind_y.to(b.geometry().top(), immediate=True)
        self._update_fades()

    def _update_fades(self, *_):
        g = self.scroll.geometry()
        h = 28
        self.fade_top.setGeometry(g.left(), g.top(), g.width() - 6, h)
        self.fade_bottom.setGeometry(g.left(), g.bottom() - h + 1, g.width() - 6, h)
        vs = self.scroll.verticalScrollBar()
        self.fade_top.setVisible(vs.value() > 0)
        self.fade_bottom.setVisible(vs.value() < vs.maximum())
        self.fade_top.raise_()
        self.fade_bottom.raise_()

    def showEvent(self, e):
        super().showEvent(e)
        if self.current:
            self._ind_y.to(self.buttons[self.current].geometry().top(), immediate=True)

    def move_focus(self, btn: NavButton, delta: int) -> None:
        i = self._order.index(btn)
        j = max(0, min(len(self._order) - 1, i + delta))
        self._order[j].setFocus(Qt.FocusReason.TabFocusReason)

    # ------------------------------------------------------------------ collapse
    def set_collapsed(self, collapsed: bool, *, user: bool = True) -> None:
        """``user`` False = automatic (narrow window): applied, but not saved as the user's preference."""
        self.collapsed = collapsed
        self.width_anim.to(Size.SIDEBAR_COLLAPSED if collapsed else Size.SIDEBAR_EXPANDED)
        self._update_tooltips()
        if user:
            self.user_choice = collapsed
            self.collapsedChanged.emit(collapsed)

    def toggle(self) -> None:
        self.set_collapsed(not self.collapsed)

    def _apply_width(self) -> None:
        w = self.width_anim.value
        self.setFixedWidth(int(round(w)))
        span = Size.SIDEBAR_EXPANDED - Size.SIDEBAR_COLLAPSED
        self.label_reveal = max(0.0, min(1.0, (w - Size.SIDEBAR_COLLAPSED - span * 0.35) / (span * 0.65)))
        for b in self._order:
            b.update()
        for w_ in self.inner.findChildren(_GroupLabel):
            w_.update()
        self.footer.update()

    def _update_tooltips(self) -> None:
        for b in self._order:
            b.setToolTip(b.item.label if self.collapsed else "")

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        p.fillRect(self.rect(), qcolor(pal.sidebar))
        p.fillRect(QRectF(self.width() - 1, 0, 1, self.height()), qcolor(pal.divider))


class _EdgeFade(QWidget):
    def __init__(self, parent: QWidget, top: bool):
        super().__init__(parent)
        self.top = top
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        theme().changed.connect(self.update)

    def paintEvent(self, _):
        from PySide6.QtGui import QLinearGradient
        p = painter(self)
        c = qcolor(theme().p.sidebar)
        g = QLinearGradient(0, 0, 0, self.height())
        solid, clear = QColor(c), QColor(c)
        clear.setAlpha(0)
        g.setColorAt(0.0, solid if self.top else clear)
        g.setColorAt(1.0, clear if self.top else solid)
        p.fillRect(self.rect(), g)


class _Footer(QWidget):
    """Privacy status + collapse toggle."""

    def __init__(self, sidebar: Sidebar):
        super().__init__(sidebar)
        self.sb = sidebar
        self.setFixedHeight(84)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(6)
        self.status = _PrivacyPill(self)
        lay.addWidget(self.status)
        self.toggle = _CollapseButton(sidebar)
        lay.addWidget(self.toggle)


class _PrivacyPill(QWidget):
    def __init__(self, footer: _Footer):
        super().__init__(footer)
        self.footer = footer
        self.setFixedHeight(34)
        self.setToolTip("All processing happens on this computer. No uploads, no telemetry.")
        self.setAccessibleName("Privacy status: offline, local processing only")
        theme().changed.connect(self.update)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        reveal = self.footer.sb.label_reveal
        p.setPen(QPen(qcolor(pal.border), 1))
        p.setBrush(qcolor(pal.surface) if not theme().is_dark else with_alpha(pal.surface, 0.7))
        p.drawRoundedRect(r, Radius.NAV, Radius.NAV)
        ix = (Size.SIDEBAR_COLLAPSED - 16) / 2 - 10 - 1
        paint_icon(p, "shield-check", QRectF(ix, r.center().y() - 8, 16, 16), qcolor(pal.accent_fg), 1.8)
        if reveal > 0.02:
            p.setOpacity(reveal)
            p.setPen(qcolor(pal.text))
            p.setFont(theme().font(Font.CAPTION, Font.SEMIBOLD))
            p.drawText(QRectF(ix + 26, r.top(), r.width() - ix - 30, r.height()), Qt.AlignmentFlag.AlignVCenter,
                       "Local · Offline")
            p.setPen(qcolor(pal.text_3))
            p.setFont(theme().font(Font.CAPTION))
            p.drawText(QRectF(ix + 26, r.top(), r.width() - ix - 38, r.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, "No uploads")


class _CollapseButton(Interactive):
    def __init__(self, sidebar: Sidebar):
        super().__init__(sidebar)
        self.sb = sidebar
        self.setFixedHeight(32)
        self.setAccessibleName("Collapse sidebar")
        self.setToolTip("Collapse sidebar  (Ctrl+B)")

    def activate(self) -> None:
        self.sb.toggle()
        self.setToolTip("Expand sidebar  (Ctrl+B)" if self.sb.collapsed else "Collapse sidebar  (Ctrl+B)")

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect())
        if self.hover.value > 0.01:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(with_alpha(pal.text, 0.045 * self.hover.value))
            p.drawRoundedRect(r, Radius.NAV, Radius.NAV)
        focus_ring(p, r.adjusted(1, 1, -1, -1), Radius.NAV, self.focus_amt.value)
        ix = (Size.SIDEBAR_COLLAPSED - 16) / 2 - 10 - 1
        p.save()
        c = QRectF(ix, r.center().y() - 8, 16, 16)
        p.translate(c.center())
        p.rotate(180 * (1 - self.sb.label_reveal))
        p.translate(-c.center())
        paint_icon(p, "chevron-left", c, mix(pal.text_3, pal.text, self.hover.value), 2.0)
        p.restore()
        if self.sb.label_reveal > 0.02:
            p.setOpacity(self.sb.label_reveal)
            p.setPen(mix(pal.text_3, pal.text_2, self.hover.value))
            p.setFont(theme().font(Font.CAPTION, Font.MEDIUM))
            p.drawText(QRectF(ix + 26, r.top(), r.width(), r.height()), Qt.AlignmentFlag.AlignVCenter, "Collapse")


QSize, motion  # noqa
