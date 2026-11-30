"""Surfaces: cards (with hover elevation), statistic cards with animated counters, selectable
preset cards, expandable panels and settings rows."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from zerofigure.components.base import Interactive, focus_ring, painter, soft_shadow
from zerofigure.components.controls import Text
from zerofigure.components.icons import paint_icon
from zerofigure.motion.engine import AnimatedFloat, motion
from zerofigure.themes.theme import mix, qcolor, theme, with_alpha
from zerofigure.themes.tokens import Elevation, Font, Motion, Radius


class Card(QWidget):
    """Rounded surface. ``hoverable`` adds subtle elevation + border interpolation on hover."""

    def __init__(self, parent: QWidget | None = None, *, radius: int = Radius.CARD, padding: int = 18,
                 hoverable: bool = False, tone: str = "surface", shadow: bool = True, border: bool = True):
        super().__init__(parent)
        self.radius = radius
        self.tone = tone
        self.hoverable = hoverable
        self.shadow = shadow
        self.has_border = border
        self.hover = AnimatedFloat(self, 0.0, Motion.HOVER + 40, on_change=self.update)
        self.lay = QVBoxLayout(self)
        m = padding
        self.lay.setContentsMargins(m, m, m, m)
        self.lay.setSpacing(12)
        if hoverable:
            self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        theme().changed.connect(self.update)

    def enterEvent(self, e):
        if self.hoverable:
            self.hover.to(1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):
        if self.hoverable:
            self.hover.to(0.0)
        super().leaveEvent(e)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        h = self.hover.value
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.hoverable and motion().allows_movement:
            r.translate(0, -1.5 * h)
        if self.shadow:
            blur, dy, key = Elevation.CARD_HOVER if h > 0.5 else Elevation.CARD
            soft_shadow(p, r, self.radius, blur * (0.7 + 0.5 * h), dy * (0.6 + 0.6 * h), getattr(pal, key),
                        0.55 + 0.45 * h if theme().is_dark else 0.8 + 0.6 * h)
        bg = qcolor(getattr(pal, self.tone))
        if self.hoverable:
            bg = mix(bg, qcolor(pal.surface_2), h * 0.6)
        p.setBrush(bg)
        if self.has_border:
            p.setPen(QPen(mix(pal.border, pal.border_strong, h), 1))
        else:
            p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(r, self.radius, self.radius)


class StatCard(Card):
    """Dashboard statistic with an animated, tabular counter. Values come from real history."""

    def __init__(self, title: str, icon: str, parent: QWidget | None = None,
                 formatter: Callable[[float], str] = lambda v: f"{int(round(v)):,}"):
        super().__init__(parent, hoverable=True, padding=18)
        self.formatter = formatter
        self._icon = icon
        self.value_anim = AnimatedFloat(self, 0.0, Motion.COUNTER, easing="expo", on_change=self._render_value)
        self._has_value = False
        head = QHBoxLayout()
        head.setSpacing(10)
        self.title = Text(title, "small", "text_2")
        head.addWidget(self.title)
        head.addStretch(1)
        self.lay.addLayout(head)
        self.value_label = Text("-", "metric", "text", tabular=True)
        self.lay.addWidget(self.value_label)
        self.caption = Text("", "caption", "text_3")
        self.lay.addWidget(self.caption)
        self.lay.addStretch(1)
        self.setMinimumHeight(128)

    def set_value(self, v: float | None, caption: str = "", animate: bool = True) -> None:
        self.caption.setText(caption)
        if v is None:
            self.value_label.setText("-")
            self._has_value = False
            return
        if not self._has_value:
            self._has_value = True
            if animate:
                self.value_anim.set(0.0)
        if animate:
            self.value_anim.to(float(v))
        else:
            self.value_anim.set(float(v))

    def _render_value(self):
        if self._has_value:
            self.value_label.setText(self.formatter(self.value_anim.value))

    def paintEvent(self, e):
        super().paintEvent(e)
        p = painter(self)
        pal = theme().p
        r = QRectF(self.width() - 18 - 32, 16, 32, 32)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(pal.accent_soft))
        p.drawRoundedRect(r, 10, 10)
        paint_icon(p, self._icon, r.adjusted(7, 7, -7, -7), qcolor(pal.accent_fg), 1.8)


class PresetCard(Interactive):
    """Selectable compression preset card (icon, title, description, optional tag)."""

    selected = Signal()

    def __init__(self, title: str, description: str, icon: str, parent: QWidget | None = None, *,
                 tag: str = "", tag_kind: str = "neutral"):
        super().__init__(parent)
        self.title = title
        self.description = description
        self._icon = icon
        self.tag = tag
        self.tag_kind = tag_kind
        self._checked = False
        self.sel = AnimatedFloat(self, 0.0, Motion.STATE, on_change=self.update)
        self.setMinimumHeight(100)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(title)
        self.setAccessibleDescription(description)

    def sizeHint(self) -> QSize:
        return QSize(220, 100)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, on: bool) -> None:
        self._checked = on
        self.sel.to(1.0 if on else 0.0)

    def activate(self) -> None:
        if not self._checked:
            self.setChecked(True)
        self.selected.emit()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        s, h = self.sel.value, self.hover.value
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        bg = mix(mix(pal.surface, pal.surface_2, h * 0.7), qcolor(pal.surface), 0)
        if s > 0:
            bg = mix(bg, mix(pal.surface, pal.accent, 0.07 if theme().is_dark else 0.06), s)
        p.setBrush(bg)
        p.setPen(QPen(mix(mix(pal.border, pal.border_strong, h), pal.accent_line, s), 1 + 0.4 * s))
        p.drawRoundedRect(r, Radius.CARD, Radius.CARD)
        focus_ring(p, r, Radius.CARD, self.focus_amt.value)
        ir = QRectF(r.left() + 14, r.top() + 14, 34, 34)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(mix(qcolor(pal.surface_2), qcolor(pal.accent_soft), max(s, 0.0)) if theme().is_dark else
                   mix(qcolor(pal.surface_3), qcolor(pal.accent_soft), s))
        p.drawRoundedRect(ir, 10, 10)
        paint_icon(p, self._icon, ir.adjusted(8, 8, -8, -8), mix(pal.text_2, pal.accent_fg, s), 1.8)
        x = ir.right() + 12
        from PySide6.QtGui import QFontMetricsF
        tf = theme().font(Font.CARD_TITLE, Font.SEMIBOLD)
        fm = QFontMetricsF(tf)
        title_avail = r.right() - 34 - x
        title = fm.elidedText(self.title, Qt.TextElideMode.ElideRight, title_avail)
        title_w = fm.horizontalAdvance(title)
        p.setPen(qcolor(pal.text))
        p.setFont(tf)
        p.drawText(QRectF(x, r.top() + 13, title_avail + 2, 20), Qt.AlignmentFlag.AlignVCenter, title)
        p.setPen(qcolor(pal.text_2))
        p.setFont(theme().font(Font.CAPTION))
        p.drawText(QRectF(x, r.top() + 34, r.right() - x - 12, r.height() - 40),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap, self.description)
        # selection check
        cr = QRectF(r.right() - 28, r.top() + 14, 16, 16)
        p.setPen(QPen(mix(pal.border_strong, pal.accent, s), 1.3))
        p.setBrush(with_alpha(pal.accent, s))
        p.drawEllipse(cr)
        if s > 0.05:
            paint_icon(p, "check", cr.adjusted(2.5, 2.5, -2.5, -2.5), with_alpha(pal.on_accent, s), 2.6)
        if self.tag:
            from zerofigure.components.controls import _KIND_TOKENS, text_width
            fg_t, bg_t = _KIND_TOKENS.get(self.tag_kind, _KIND_TOKENS["neutral"])
            f = theme().font(Font.OVERLINE, Font.SEMIBOLD)
            tw = text_width(f, self.tag) + 12
            tx = x + title_w + 8
            if tx + tw > cr.left() - 6:      # no room beside the title: omit rather than overlap
                return
            tr = QRectF(tx, r.top() + 14, tw, 18)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor(getattr(pal, bg_t)))
            p.drawRoundedRect(tr, 6, 6)
            p.setPen(qcolor(getattr(pal, fg_t)))
            p.setFont(f)
            p.drawText(tr, Qt.AlignmentFlag.AlignCenter, self.tag)


class ExpandablePanel(QWidget):
    """Collapsible section with an animated chevron and smooth height animation."""

    toggled = Signal(bool)

    def __init__(self, title: str, parent: QWidget | None = None, *, expanded: bool = False, subtitle: str = ""):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.header = _PanelHeader(title, subtitle, self)
        self.header.clicked_cb = self.toggle
        lay.addWidget(self.header)
        self.body = QWidget(self)
        self.body_lay = QVBoxLayout(self.body)
        self.body_lay.setContentsMargins(2, 10, 2, 6)
        self.body_lay.setSpacing(12)
        lay.addWidget(self.body)
        self._expanded = expanded
        self.body.setVisible(expanded)
        self.header.set_expanded(expanded, animate=False)

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)

    def set_expanded(self, on: bool) -> None:
        if on == self._expanded:
            return
        self._expanded = on
        self.header.set_expanded(on)
        if on:
            self.body.setVisible(True)
            from zerofigure.motion.engine import fade_in
            fade_in(self.body, Motion.STATE + 40)
        else:
            self.body.setVisible(False)
        self.toggled.emit(on)

    def is_expanded(self) -> bool:
        return self._expanded


class _PanelHeader(Interactive):
    def __init__(self, title: str, subtitle: str, parent: QWidget):
        super().__init__(parent)
        self.title = title
        self.subtitle = subtitle
        self.rot = AnimatedFloat(self, 0.0, Motion.STATE, on_change=self.update)
        self.clicked_cb = None
        self.setFixedHeight(44 if subtitle else 36)
        self.setAccessibleName(title)

    def set_expanded(self, on: bool, animate: bool = True) -> None:
        if animate:
            self.rot.to(1.0 if on else 0.0)
        else:
            self.rot.set(1.0 if on else 0.0)

    def activate(self) -> None:
        if self.clicked_cb:
            self.clicked_cb()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect())
        if self.hover.value > 0.01:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(with_alpha(pal.text, 0.035 * self.hover.value))
            p.drawRoundedRect(r, 10, 10)
        focus_ring(p, r.adjusted(1, 1, -1, -1), 10, self.focus_amt.value)
        p.save()
        c = QRectF(6, r.center().y() - 8, 16, 16)
        p.translate(c.center())
        p.rotate(-90 + 90 * self.rot.value)
        p.translate(-c.center())
        paint_icon(p, "chevron-down", c, qcolor(pal.text_2), 2.0)
        p.restore()
        p.setPen(qcolor(pal.text))
        p.setFont(theme().font(Font.BODY, Font.SEMIBOLD))
        if self.subtitle:
            p.drawText(QRectF(30, 4, r.width() - 30, 20), Qt.AlignmentFlag.AlignVCenter, self.title)
            p.setPen(qcolor(pal.text_3))
            p.setFont(theme().font(Font.CAPTION))
            p.drawText(QRectF(30, 22, r.width() - 30, 18), Qt.AlignmentFlag.AlignVCenter, self.subtitle)
        else:
            p.drawText(QRectF(30, 0, r.width() - 30, r.height()), Qt.AlignmentFlag.AlignVCenter, self.title)


class SettingRow(QWidget):
    """Title + description on the left, a control on the right."""

    def __init__(self, title: str, description: str, control: QWidget, parent: QWidget | None = None,
                 icon: str | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 8)
        lay.setSpacing(14)
        if icon:
            ic = IconTile(icon, self)
            lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.title = Text(title, "body_medium", "text")
        texts.addWidget(self.title)
        if description:
            d = Text(description, "caption", "text_2", wrap=True)
            texts.addWidget(d)
            texts.addStretch(1)
        # a title-only row stays vertically centred on its control
        lay.addLayout(texts, 1)
        lay.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        self.control = control


class IconTile(QWidget):
    def __init__(self, icon: str, parent: QWidget | None = None, size: int = 34, tone: str = "accent"):
        super().__init__(parent)
        self._icon = icon
        self.tone = tone
        self.setFixedSize(size, size)
        theme().changed.connect(self.update)

    def set_icon(self, icon: str, tone: str | None = None) -> None:
        self._icon = icon
        if tone:
            self.tone = tone
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect())
        fg = {"accent": pal.accent_fg, "warning": pal.warning, "error": pal.error, "info": pal.info,
              "neutral": pal.text_2}.get(self.tone, pal.accent_fg)
        bg = {"accent": pal.accent_soft, "warning": pal.warning_soft, "error": pal.error_soft, "info": pal.info_soft,
              "neutral": pal.surface_2}.get(self.tone, pal.accent_soft)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(bg))
        p.drawRoundedRect(r, 10, 10)
        m = r.width() * 0.24
        paint_icon(p, self._icon, r.adjusted(m, m, -m, -m), qcolor(fg), 1.8)


QPainter  # noqa
