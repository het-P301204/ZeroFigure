"""Core custom controls: text, buttons, toggles, checkboxes, radios, segmented controls,
sliders, progress indicators, badges and skeletons.

Every control has default / hover / pressed / focused / disabled states (plus loading and
error where meaningful), animated through the motion engine and painted from theme tokens.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from zerofigure.components.base import Interactive, focus_ring, painter, rounded
from zerofigure.components.icons import paint_icon
from zerofigure.motion.engine import AnimatedFloat, Spring, Ticker, motion
from zerofigure.themes.theme import css, mix, qcolor, theme, with_alpha
from zerofigure.themes.tokens import Font, Motion, Radius, Size

# ---------------------------------------------------------------------------------- text
_ROLES = {
    "display": (Font.DISPLAY, Font.SEMIBOLD, True),
    "metric": (Font.METRIC, Font.SEMIBOLD, True),
    "title": (Font.TITLE, Font.SEMIBOLD, True),
    "section": (Font.SECTION, Font.SEMIBOLD, False),
    "card": (Font.CARD_TITLE, Font.SEMIBOLD, False),
    "body": (Font.BODY, Font.REGULAR, False),
    "body_medium": (Font.BODY, Font.MEDIUM, False),
    "small": (Font.BODY_SMALL, Font.REGULAR, False),
    "caption": (Font.CAPTION, Font.REGULAR, False),
    "overline": (Font.OVERLINE, Font.SEMIBOLD, False),
    "mono": (Font.MONO, Font.REGULAR, False),
}


class Text(QLabel):
    """Themed label. ``role`` picks the type level, ``tone`` the palette colour token."""

    def __init__(self, text: str = "", role: str = "body", tone: str = "text", parent: QWidget | None = None,
                 *, wrap: bool = False, tabular: bool = False, selectable: bool = False):
        super().__init__(text, parent)
        self.role = role
        self.tone = tone
        self.tabular = tabular
        self.setWordWrap(wrap)
        if wrap:
            self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        if selectable:
            self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setTextFormat(Qt.TextFormat.PlainText)
        theme().changed.connect(self._apply)
        self._apply()

    def _wrapped_height(self, width: int) -> int:
        """Height of the wrapped text at ``width`` - from font metrics, not heightForWidth(), which keeps
        honouring a previously set minimum height and would never let the label shrink again."""
        from PySide6.QtCore import QRect
        m = self.contentsMargins()
        avail = max(1, width - m.left() - m.right() - 2 * self.margin())
        br = self.fontMetrics().boundingRect(QRect(0, 0, avail, 1_000_000), int(Qt.TextFlag.TextWordWrap),
                                             self.text() or " ")
        return br.height() + m.top() + m.bottom() + 2 * self.margin()

    def _sync_wrap_height(self) -> None:
        if self.wordWrap() and self.width() > 0:
            h = self._wrapped_height(self.width())
            if h != self.minimumHeight():
                self.setMinimumHeight(h)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._sync_wrap_height()

    def setText(self, text: str) -> None:
        super().setText(text)
        self._sync_wrap_height()

    def set_tone(self, tone: str) -> None:
        self.tone = tone
        self._apply()

    def set_role(self, role: str) -> None:
        self.role = role
        self._apply()

    def _apply(self) -> None:
        size, weight, display = _ROLES.get(self.role, _ROLES["body"])
        t = theme()
        spacing = 0.6 if self.role == "overline" else 0.0
        self.setFont(t.font(size, weight, display=display, mono=self.role == "mono", tabular=self.tabular,
                            letter_spacing=spacing))
        color = getattr(t.p, self.tone, t.p.text)
        self.setStyleSheet(f"color: {css(color)}; background: transparent;")


class ElidedText(Text):
    """Single-line text that shortens itself with "…" when space runs out (instead of being cut off).
    The full text stays available as the tooltip."""

    elides = True

    def __init__(self, text: str = "", role: str = "body", tone: str = "text", parent: QWidget | None = None,
                 *, mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight):
        self._full = text
        self._mode = mode
        super().__init__(text, role, tone, parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(40)

    def setText(self, text: str) -> None:
        self._full = text
        self._elide()

    def full_text(self) -> str:
        return self._full

    def _elide(self) -> None:
        avail = max(10, self.contentsRect().width() - 2 * self.margin())
        QLabel.setText(self, self.fontMetrics().elidedText(self._full, self._mode, avail))

    def _apply(self) -> None:
        super()._apply()
        if hasattr(self, "_full"):
            self._elide()

    def resizeEvent(self, e):
        QLabel.resizeEvent(self, e)
        self._elide()


def text_width(font, s: str) -> float:
    return QFontMetricsF(font).horizontalAdvance(s)


# ---------------------------------------------------------------------------------- buttons
class Button(Interactive):
    """Rounded button. Variants: primary, secondary, ghost, danger, subtle."""

    clicked = Signal()

    def __init__(self, text: str = "", icon: str | None = None, variant: str = "secondary",
                 parent: QWidget | None = None, *, small: bool = False, icon_right: bool = False):
        super().__init__(parent)
        self._text = text
        self._icon = icon
        self.variant = variant
        self.small = small
        self.icon_right = icon_right
        self._loading = False
        self._spin = 0.0
        self._tick_on = False
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(text or (icon or "button"))
        self._update_geometry()

    # API -----------------------------------------------------------------------------------
    def text(self) -> str:
        return self._text

    def setText(self, text: str) -> None:
        self._text = text
        self.setAccessibleName(text)
        self._update_geometry()
        self.update()

    def set_icon(self, icon: str | None) -> None:
        self._icon = icon
        self._update_geometry()
        self.update()

    def set_loading(self, loading: bool, text: str | None = None) -> None:
        self._loading = loading
        if text is not None:
            self._text = text
        self._update_geometry()
        if loading and not self._tick_on:
            self._tick_on = True
            Ticker.get().subscribe(self)
        elif not loading and self._tick_on:
            self._tick_on = False
            Ticker.get().unsubscribe(self)
        self.setCursor(Qt.CursorShape.BusyCursor if loading else Qt.CursorShape.PointingHandCursor)
        self.update()

    @property
    def loading(self) -> bool:
        return self._loading

    def on_frame(self, now: float) -> None:
        self._spin = (now * 1.15) % 1.0
        self.update()

    def activate(self) -> None:
        if not self._loading:
            self.clicked.emit()

    # geometry ------------------------------------------------------------------------------
    def _font(self):
        return theme().font(Font.BODY_SMALL if self.small else Font.BODY, Font.SEMIBOLD)

    def _update_geometry(self) -> None:
        h = Size.BUTTON_SMALL if self.small else Size.BUTTON
        pad = 12 if self.small else 16
        w = pad * 2
        has_icon = bool(self._icon) or self._loading
        if self._text:
            w += text_width(self._font(), self._text)
        if has_icon:
            w += 16 + (8 if self._text else 0)
        if not self._text and has_icon:
            w = h
        self.setFixedSize(QSize(int(math.ceil(w)), h))

    def sizeHint(self) -> QSize:
        return self.size()

    # painting ------------------------------------------------------------------------------
    def _colors(self) -> tuple[QColor, QColor, QColor | None]:
        p = theme().p
        h, pr = self.hover.value, self.press.value
        enabled = self.isEnabled()
        if self.variant == "primary":
            bg = mix(mix(p.accent, p.accent_hover, h), p.accent_pressed, pr)
            fg = qcolor(p.on_accent)
            border = None
            if not enabled:   # still recognisable as the page's main action, clearly inactive
                bg = mix(p.accent, p.surface_3, 0.62)
                fg = with_alpha(p.on_accent, 0.5)
        elif self.variant == "danger":
            bg = mix(qcolor(p.error_soft), with_alpha(p.error, 0.22), h * 0.8 + pr * 0.2)
            fg = qcolor(p.error)
            border = None
        elif self.variant == "ghost":
            bg = with_alpha(p.surface_2, (0.0 + h * 1.0) * (1 - pr * 0.3)) if theme().is_dark else with_alpha(p.surface_3, h)
            fg = mix(p.text_2, p.text, h)
            border = None
        elif self.variant == "subtle":
            bg = mix(qcolor(p.accent_soft), with_alpha(p.accent, 0.2), h)
            fg = qcolor(p.accent_fg)
            border = None
        else:  # secondary
            bg = mix(mix(p.surface_2, p.surface_3 if not theme().is_dark else "#2A2F37", h), p.surface_3, pr)
            fg = qcolor(p.text)
            border = mix(p.border, p.border_strong, h)
        if not enabled and self.variant != "primary":
            fg = qcolor(p.text_disabled)
            bg = with_alpha(p.surface_2, 0.6) if self.variant in ("secondary",) else bg
        return bg, fg, border

    def paintEvent(self, _):
        p = painter(self)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        scale = 1.0 - 0.025 * self.press.value
        if scale != 1.0:
            c = r.center()
            p.translate(c)
            p.scale(scale, scale)
            p.translate(-c)
        bg, fg, border = self._colors()
        radius = Radius.BUTTON - (2 if self.small else 0)
        p.setPen(QPen(border, 1) if border is not None else Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, radius, radius)
        focus_ring(p, r, radius, self.focus_amt.value)
        # content
        font = self._font()
        p.setFont(font)
        tw = text_width(font, self._text) if self._text else 0
        isz = 16
        has_icon = bool(self._icon) or self._loading
        total = tw + (isz + (8 if self._text else 0) if has_icon else 0)
        x = r.center().x() - total / 2
        cy = r.center().y()
        if has_icon and not self.icon_right:
            self._paint_glyph(p, QRectF(x, cy - isz / 2, isz, isz), fg)
            x += isz + (8 if self._text else 0)
        if self._text:
            p.setPen(fg)
            p.drawText(QRectF(x, r.top(), tw + 1, r.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       self._text)
            x += tw + 8
        if has_icon and self.icon_right:
            self._paint_glyph(p, QRectF(x, cy - isz / 2, isz, isz), fg)

    def _paint_glyph(self, p: QPainter, rect: QRectF, color: QColor) -> None:
        if self._loading:
            p.save()
            pen = QPen(with_alpha(color, 0.25), 2)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            rr = rect.adjusted(1.5, 1.5, -1.5, -1.5)
            p.drawEllipse(rr)
            pen.setColor(color)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            start = int(-self._spin * 360 * 16)
            p.drawArc(rr, start, 100 * 16)
            p.restore()
        elif self._icon:
            paint_icon(p, self._icon, rect, color, 1.8)


class IconButton(Interactive):
    clicked = Signal()

    def __init__(self, icon: str, tooltip: str = "", parent: QWidget | None = None, *, size: int = 34,
                 icon_size: int = 18, checkable: bool = False, tone: str = "text_2"):
        super().__init__(parent)
        self._icon = icon
        self.icon_size = icon_size
        self.checkable = checkable
        self.checked = False
        self.tone = tone
        self.danger_hover = False
        self.setFixedSize(size, size)
        if tooltip:
            self.setToolTip(tooltip)
            self.setAccessibleName(tooltip)
        self.check_amt = AnimatedFloat(self, 0.0, Motion.STATE, on_change=self.update)

    def set_icon(self, icon: str) -> None:
        self._icon = icon
        self.update()

    def set_checked(self, on: bool) -> None:
        self.checked = on
        self.check_amt.to(1.0 if on else 0.0)

    def activate(self) -> None:
        if self.checkable:
            self.set_checked(not self.checked)
        self.clicked.emit()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        h = self.hover.value
        if self.danger_hover:
            bg = with_alpha(pal.titlebar_close_hover, h)
            fg = mix(getattr(pal, self.tone), "#FFFFFF", h)
        else:
            bg = with_alpha(pal.surface_2 if theme().is_dark else pal.surface_3, h * (1 - 0.3 * self.press.value))
            ca = self.check_amt.value
            if ca > 0:
                bg = mix(bg, qcolor(pal.accent_soft), ca)
            fg = mix(mix(getattr(pal, self.tone), pal.text, h), pal.accent_fg, self.check_amt.value)
        if not self.isEnabled():
            fg = qcolor(pal.text_disabled)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, Radius.BUTTON - 2, Radius.BUTTON - 2)
        focus_ring(p, r, Radius.BUTTON - 2, self.focus_amt.value)
        s = self.icon_size
        paint_icon(p, self._icon, QRectF(r.center().x() - s / 2, r.center().y() - s / 2, s, s), fg, 1.7)


# ---------------------------------------------------------------------------------- toggle / checkbox / radio
class Toggle(Interactive):
    toggled = Signal(bool)

    def __init__(self, checked: bool = False, parent: QWidget | None = None, *, accessible_name: str = ""):
        super().__init__(parent)
        self._checked = checked
        self.knob = AnimatedFloat(self, 1.0 if checked else 0.0, Motion.STATE + 40, easing="out", on_change=self.update)
        self.setFixedSize(40, 24)
        if accessible_name:
            self.setAccessibleName(accessible_name)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, on: bool, *, emit: bool = False) -> None:
        if on == self._checked:
            return
        self._checked = on
        self.knob.to(1.0 if on else 0.0)
        if emit:
            self.toggled.emit(on)

    def activate(self) -> None:
        self.setChecked(not self._checked)
        self.toggled.emit(self._checked)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(2, 2, 36, 20)
        k = self.knob.value
        off_bg = mix(pal.border, pal.border_strong, self.hover.value)
        bg = mix(off_bg, pal.accent, k)
        if not self.isEnabled():
            bg = with_alpha(bg, 0.45)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, 10, 10)
        focus_ring(p, r, 10, self.focus_amt.value)
        d = 14 + 2 * self.press.value
        x = r.left() + 3 + k * (r.width() - 6 - d)
        knob_c = mix("#FFFFFF" if not theme().is_dark else "#D9DDE3", pal.on_accent if theme().is_dark else "#FFFFFF", k)
        if theme().is_dark:
            knob_c = mix(qcolor("#C9CED6"), qcolor(pal.on_accent), k)
        p.setBrush(knob_c)
        p.drawEllipse(QRectF(x, r.center().y() - 7, d, 14))


class CheckBox(Interactive):
    toggled = Signal(bool)

    def __init__(self, text: str = "", checked: bool = False, parent: QWidget | None = None, *, tone: str = "text"):
        super().__init__(parent)
        self._text = text
        self._checked = checked
        self.tone = tone
        self.mark = AnimatedFloat(self, 1.0 if checked else 0.0, Motion.STATE + 40, on_change=self.update)
        self.setAccessibleName(text)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(24)

    def sizeHint(self) -> QSize:
        f = theme().font(Font.BODY)
        return QSize(int(26 + text_width(f, self._text) + 4), 24)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, on: bool, *, emit: bool = False) -> None:
        if on == self._checked:
            return
        self._checked = on
        self.mark.to(1.0 if on else 0.0)
        if emit:
            self.toggled.emit(on)

    def setText(self, t: str) -> None:
        self._text = t
        self.updateGeometry()
        self.update()

    def activate(self) -> None:
        self.setChecked(not self._checked)
        self.toggled.emit(self._checked)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        m = self.mark.value
        box = QRectF(1.5, (self.height() - 18) / 2, 18, 18)
        border = mix(mix(pal.border_strong, pal.text_3, self.hover.value), pal.accent, m)
        p.setPen(QPen(border, 1.4))
        p.setBrush(mix(qcolor(pal.surface_3), qcolor(pal.accent), m))
        if not self.isEnabled():
            p.setOpacity(0.5)
        p.drawRoundedRect(box, 5, 5)
        focus_ring(p, box, 5, self.focus_amt.value)
        if m > 0.01:
            path = QPainterPath()
            a, b, c = QPointF(box.left() + 4.5, box.center().y() + 0.3), QPointF(box.left() + 7.8, box.bottom() - 4.8), \
                QPointF(box.right() - 4.2, box.top() + 5.2)
            path.moveTo(a)
            path.lineTo(b)
            path.lineTo(c)
            pen = QPen(qcolor(pal.on_accent), 2.0, Qt.PenStyle.CustomDashLine, Qt.PenCapStyle.RoundCap,
                       Qt.PenJoinStyle.RoundJoin)
            total = path.length() / 2.0
            pen.setDashPattern([max(0.01, total * m), total + 1])
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        if self._text:
            p.setPen(qcolor(pal.text_disabled) if not self.isEnabled() else qcolor(getattr(pal, self.tone)))
            p.setFont(theme().font(Font.BODY))
            p.drawText(QRectF(28, 0, self.width() - 28, self.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._text)


class RadioButton(Interactive):
    selected = Signal()

    def __init__(self, text: str, description: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self._text = text
        self._desc = description
        self._checked = False
        self.mark = AnimatedFloat(self, 0.0, Motion.STATE, on_change=self.update)
        self.setAccessibleName(text)
        self.setMinimumHeight(40 if description else 24)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        f = theme().font(Font.BODY, Font.MEDIUM)
        w = 28 + max(text_width(f, self._text), text_width(theme().font(Font.CAPTION), self._desc))
        return QSize(int(w + 4), 40 if self._desc else 24)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, on: bool) -> None:
        self._checked = on
        self.mark.to(1.0 if on else 0.0)

    def activate(self) -> None:
        if not self._checked:
            self.setChecked(True)
            self.selected.emit()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        m = self.mark.value
        cy = 12 if self._desc else self.height() / 2
        circ = QRectF(1.5, cy - 9, 18, 18)
        p.setPen(QPen(mix(mix(pal.border_strong, pal.text_3, self.hover.value), pal.accent, m), 1.4))
        p.setBrush(qcolor(pal.surface_3))
        p.drawEllipse(circ)
        focus_ring(p, circ, 9, self.focus_amt.value)
        if m > 0.01:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor(pal.accent))
            d = 9 * m
            p.drawEllipse(circ.center(), d / 2 + 0.5, d / 2 + 0.5)
        p.setPen(qcolor(pal.text))
        p.setFont(theme().font(Font.BODY, Font.MEDIUM))
        if self._desc:
            p.drawText(QRectF(28, 2, self.width() - 28, 20), Qt.AlignmentFlag.AlignVCenter, self._text)
            p.setPen(qcolor(pal.text_2))
            p.setFont(theme().font(Font.CAPTION))
            p.drawText(QRectF(28, 21, self.width() - 28, 18), Qt.AlignmentFlag.AlignVCenter, self._desc)
        else:
            p.drawText(QRectF(28, 0, self.width() - 28, self.height()), Qt.AlignmentFlag.AlignVCenter, self._text)


class RadioGroup(QWidget):
    changed = Signal(int)

    def __init__(self, options: list[tuple[str, str]], parent: QWidget | None = None, current: int = 0,
                 horizontal: bool = False):
        super().__init__(parent)
        lay = QHBoxLayout(self) if horizontal else QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14 if horizontal else 8)
        self.buttons: list[RadioButton] = []
        for i, (label, desc) in enumerate(options):
            b = RadioButton(label, desc, self)
            b.selected.connect(lambda i=i: self._select(i))
            lay.addWidget(b)
            self.buttons.append(b)
        if horizontal:
            lay.addStretch(1)
        self._current = -1
        self.set_current(current)

    def _select(self, i: int) -> None:
        self.set_current(i)
        self.changed.emit(i)

    def set_current(self, i: int) -> None:
        self._current = i
        for j, b in enumerate(self.buttons):
            b.setChecked(j == i)

    def current(self) -> int:
        return self._current


# ---------------------------------------------------------------------------------- segmented control
class SegmentedControl(Interactive):
    """Pill segmented control with a spring-animated travelling indicator."""

    changed = Signal(int)

    def __init__(self, options: list[str], parent: QWidget | None = None, current: int = 0,
                 icons: list[str] | None = None, *, expand: bool = False, small: bool = False):
        super().__init__(parent)
        self.options = options
        self.icons = icons or [None] * len(options)
        self._current = current
        self._hover_idx = -1
        self.small = small
        self.expand = expand
        self._ix = Spring(self, 0.0, Motion.SPRING_STIFFNESS, Motion.SPRING_DAMPING)
        self._iw = Spring(self, 0.0, Motion.SPRING_STIFFNESS, Motion.SPRING_DAMPING)
        self._ix.valueChanged.connect(lambda _v: self.update())
        self._iw.valueChanged.connect(lambda _v: self.update())
        self._initialized = False
        h = 32 if small else 36
        self.setFixedHeight(h)
        if expand:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.setFixedWidth(int(self._natural_width()))
        self.setAccessibleName("Segmented control")

    def _font(self):
        return theme().font(Font.BODY_SMALL if self.small else Font.BODY, Font.MEDIUM)

    def _seg_widths(self) -> list[float]:
        f = self._font()
        return [text_width(f, o) + (22 if self.icons[i] else 0) + (24 if self.small else 30)
                for i, o in enumerate(self.options)]

    def _natural_width(self) -> float:
        return sum(self._seg_widths()) + 8

    def _rects(self) -> list[QRectF]:
        widths = self._seg_widths()
        avail = self.width() - 8
        if self.expand or sum(widths) < avail:
            scale = avail / max(1.0, sum(widths)) if self.expand else 1.0
            widths = [w * scale for w in widths]
        x = 4.0
        out = []
        for w in widths:
            out.append(QRectF(x, 4, w, self.height() - 8))
            x += w
        return out

    def current(self) -> int:
        return self._current

    def set_current(self, i: int, *, animate: bool = True, emit: bool = False) -> None:
        if not (0 <= i < len(self.options)):
            return
        changed = i != self._current
        self._current = i
        rs = self._rects()
        self._ix.to(rs[i].x(), immediate=not animate or not self._initialized)
        self._iw.to(rs[i].width(), immediate=not animate or not self._initialized)
        self.update()
        if emit and changed:
            self.changed.emit(i)

    def resizeEvent(self, e):
        rs = self._rects()
        if rs:
            self._ix.to(rs[self._current].x(), immediate=True)
            self._iw.to(rs[self._current].width(), immediate=True)
        self._initialized = True
        super().resizeEvent(e)

    def mouseMoveEvent(self, e):
        idx = -1
        for i, r in enumerate(self._rects()):
            if r.contains(e.position()):
                idx = i
        if idx != self._hover_idx:
            self._hover_idx = idx
            self.update()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        self._hover_idx = -1
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            for i, r in enumerate(self._rects()):
                if r.contains(e.position()):
                    self.set_current(i, emit=True)
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Up):
            self.set_current(max(0, self._current - 1), emit=True)
        elif e.key() in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            self.set_current(min(len(self.options) - 1, self._current + 1), emit=True)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(qcolor(pal.border), 1))
        p.setBrush(qcolor(pal.surface_3))
        p.drawRoundedRect(outer, outer.height() / 2, outer.height() / 2)
        focus_ring(p, outer, outer.height() / 2, self.focus_amt.value)
        rs = self._rects()
        # hover wash
        if 0 <= self._hover_idx < len(rs) and self._hover_idx != self._current:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(with_alpha(pal.text, 0.04))
            r = rs[self._hover_idx]
            p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        # travelling indicator
        ind = QRectF(self._ix.x, 4, max(8.0, self._iw.x), self.height() - 8)
        p.setPen(QPen(qcolor(pal.border_strong if theme().is_dark else pal.border), 1))
        p.setBrush(qcolor(pal.surface_2 if theme().is_dark else pal.surface))
        p.drawRoundedRect(ind, ind.height() / 2, ind.height() / 2)
        font = self._font()
        p.setFont(font)
        for i, r in enumerate(rs):
            active = i == self._current
            color = qcolor(pal.text) if active else mix(pal.text_2, pal.text, 0.5 if i == self._hover_idx else 0)
            if not self.isEnabled():
                color = qcolor(pal.text_disabled)
            ic = self.icons[i]
            tw = text_width(font, self.options[i])
            total = tw + (22 if ic else 0)
            x = r.center().x() - total / 2
            if ic:
                paint_icon(p, ic, QRectF(x, r.center().y() - 8, 16, 16), qcolor(pal.accent_fg) if active else color)
                x += 22
            p.setPen(color)
            p.drawText(QRectF(x, r.top(), tw + 2, r.height()), Qt.AlignmentFlag.AlignVCenter, self.options[i])


# ---------------------------------------------------------------------------------- slider
class Slider(Interactive):
    valueChanged = Signal(int)
    released = Signal(int)

    def __init__(self, minimum: int = 0, maximum: int = 100, value: int = 50, parent: QWidget | None = None,
                 *, step: int = 1, ticks: list[int] | None = None):
        super().__init__(parent)
        self.minimum, self.maximum, self.step = minimum, maximum, max(1, step)
        self._value = value
        self.ticks = ticks or []
        self._drag = False
        self.knob = AnimatedFloat(self, self._frac(value), Motion.HOVER, on_change=self.update)
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Slider")

    def _frac(self, v: float) -> float:
        span = self.maximum - self.minimum
        return 0.0 if span <= 0 else (v - self.minimum) / span

    def value(self) -> int:
        return self._value

    def setValue(self, v: int, *, emit: bool = False, animate: bool = True) -> None:
        v = int(max(self.minimum, min(self.maximum, round(v / self.step) * self.step)))
        changed = v != self._value
        self._value = v
        if animate:
            self.knob.to(self._frac(v))
        else:
            self.knob.set(self._frac(v))
        if emit and changed:
            self.valueChanged.emit(v)

    def _track(self) -> QRectF:
        return QRectF(10, self.height() / 2 - 2, self.width() - 20, 4)

    def _value_at(self, x: float) -> int:
        t = self._track()
        f = max(0.0, min(1.0, (x - t.left()) / max(1.0, t.width())))
        return int(round(self.minimum + f * (self.maximum - self.minimum)))

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._drag = True
            self.press.to(1.0)
            self.setValue(self._value_at(e.position().x()), emit=True, animate=True)
            e.accept()

    def mouseMoveEvent(self, e):
        if self._drag:
            self.setValue(self._value_at(e.position().x()), emit=True, animate=False)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._drag:
            self._drag = False
            self.press.to(0.0)
            self.released.emit(self._value)
            e.accept()

    def wheelEvent(self, e):
        if self.hasFocus():
            delta = 1 if e.angleDelta().y() > 0 else -1
            self.setValue(self._value + delta * self.step, emit=True)
            e.accept()
        else:
            e.ignore()

    def keyPressEvent(self, e):
        k = e.key()
        big = max(self.step, (self.maximum - self.minimum) // 10)
        if k in (Qt.Key.Key_Left, Qt.Key.Key_Down):
            self.setValue(self._value - self.step, emit=True)
        elif k in (Qt.Key.Key_Right, Qt.Key.Key_Up):
            self.setValue(self._value + self.step, emit=True)
        elif k == Qt.Key.Key_PageDown:
            self.setValue(self._value - big, emit=True)
        elif k == Qt.Key.Key_PageUp:
            self.setValue(self._value + big, emit=True)
        elif k == Qt.Key.Key_Home:
            self.setValue(self.minimum, emit=True)
        elif k == Qt.Key.Key_End:
            self.setValue(self.maximum, emit=True)
        else:
            return super().keyPressEvent(e)
        self.released.emit(self._value)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        t = self._track()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(pal.border))
        p.drawRoundedRect(t, 2, 2)
        f = self.knob.value
        fill = QRectF(t.left(), t.top(), t.width() * f, t.height())
        p.setBrush(qcolor(pal.accent) if self.isEnabled() else qcolor(pal.text_disabled))
        p.drawRoundedRect(fill, 2, 2)
        for tick in self.ticks:
            x = t.left() + t.width() * self._frac(tick)
            p.setBrush(qcolor(pal.text_3))
            p.drawEllipse(QPointF(x, t.bottom() + 6), 1.3, 1.3)
        cx = t.left() + t.width() * f
        halo = 0.5 * self.hover.value + 0.5 * self.press.value
        if halo > 0.01:
            p.setBrush(with_alpha(pal.accent, 0.16 * halo))
            p.drawEllipse(QPointF(cx, t.center().y()), 12, 12)
        focus_ring(p, QRectF(cx - 8, t.center().y() - 8, 16, 16), 8, self.focus_amt.value)
        p.setBrush(qcolor("#FFFFFF") if not theme().is_dark else qcolor("#F1F3F5"))
        p.setPen(QPen(qcolor(pal.accent) if self.isEnabled() else qcolor(pal.text_disabled), 2))
        r = 7 + 1 * self.press.value
        p.drawEllipse(QPointF(cx, t.center().y()), r, r)


class RangeSlider(Interactive):
    """Two-handle slider (e.g. page range)."""

    changed = Signal(int, int)

    def __init__(self, minimum: int = 1, maximum: int = 10, lo: int | None = None, hi: int | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.minimum, self.maximum = minimum, maximum
        self.lo = minimum if lo is None else lo
        self.hi = maximum if hi is None else hi
        self._active: int | None = None
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_range(self, minimum: int, maximum: int) -> None:
        self.minimum, self.maximum = minimum, max(minimum, maximum)
        self.lo, self.hi = self.minimum, self.maximum
        self.update()

    def _track(self) -> QRectF:
        return QRectF(10, self.height() / 2 - 2, self.width() - 20, 4)

    def _x(self, v: int) -> float:
        t = self._track()
        span = max(1, self.maximum - self.minimum)
        return t.left() + t.width() * (v - self.minimum) / span

    def _v(self, x: float) -> int:
        t = self._track()
        f = max(0.0, min(1.0, (x - t.left()) / max(1.0, t.width())))
        return int(round(self.minimum + f * (self.maximum - self.minimum)))

    def mousePressEvent(self, e):
        x = e.position().x()
        self._active = 0 if abs(x - self._x(self.lo)) <= abs(x - self._x(self.hi)) else 1
        self.press.to(1.0)
        self.mouseMoveEvent(e)

    def mouseMoveEvent(self, e):
        if self._active is None:
            return super().mouseMoveEvent(e)
        v = self._v(e.position().x())
        if self._active == 0:
            self.lo = min(v, self.hi)
        else:
            self.hi = max(v, self.lo)
        self.changed.emit(self.lo, self.hi)
        self.update()

    def mouseReleaseEvent(self, e):
        self._active = None
        self.press.to(0.0)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        t = self._track()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(pal.border))
        p.drawRoundedRect(t, 2, 2)
        x0, x1 = self._x(self.lo), self._x(self.hi)
        p.setBrush(qcolor(pal.accent))
        p.drawRoundedRect(QRectF(x0, t.top(), x1 - x0, t.height()), 2, 2)
        for x in (x0, x1):
            p.setBrush(qcolor("#FFFFFF"))
            p.setPen(QPen(qcolor(pal.accent), 2))
            p.drawEllipse(QPointF(x, t.center().y()), 7, 7)


# ---------------------------------------------------------------------------------- progress
class ProgressBar(QWidget):
    """Rounded progress bar. ``set_value(None)`` switches to an honest indeterminate state."""

    def __init__(self, parent: QWidget | None = None, *, height: int = 6, tone: str = "accent"):
        super().__init__(parent)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.tone = tone
        self._value: float | None = 0.0
        self.anim = AnimatedFloat(self, 0.0, 260, on_change=self.update, essential=True)
        self._phase = 0.0
        self._ticking = False
        theme().changed.connect(self.update)

    def set_value(self, v: float | None) -> None:
        self._value = v
        if v is None:
            self._start_tick()
        else:
            self._stop_tick()
            self.anim.to(max(0.0, min(1.0, v)))
        self.update()

    def set_tone(self, tone: str) -> None:
        self.tone = tone
        self.update()

    def value(self) -> float | None:
        return self._value

    def _start_tick(self):
        if not self._ticking and self.isVisible():
            self._ticking = True
            Ticker.get().subscribe(self)

    def _stop_tick(self):
        if self._ticking:
            self._ticking = False
            Ticker.get().unsubscribe(self)

    def showEvent(self, e):
        if self._value is None:
            self._start_tick()
        super().showEvent(e)

    def hideEvent(self, e):
        self._stop_tick()
        super().hideEvent(e)

    def on_frame(self, now: float) -> None:
        w = self.window()
        if w is not None and w.isMinimized():
            return
        self._phase = (now * (0.55 if motion().allows_movement else 0.3)) % 1.0
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect())
        rad = r.height() / 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(pal.border) if theme().is_dark else qcolor(pal.surface_3))
        p.drawRoundedRect(r, rad, rad)
        color = qcolor(getattr(pal, self.tone, pal.accent))
        p.setBrush(color)
        if self._value is None:
            if motion().level == "minimal":
                p.setBrush(with_alpha(color, 0.5))
                p.drawRoundedRect(r, rad, rad)
                return
            seg = r.width() * 0.28
            x = -seg + (r.width() + seg) * self._phase
            p.setClipPath(rounded(r, rad))
            p.drawRoundedRect(QRectF(x, r.top(), seg, r.height()), rad, rad)
        else:
            w = r.width() * self.anim.value
            if w > 0.5:
                p.drawRoundedRect(QRectF(r.left(), r.top(), max(w, r.height()), r.height()), rad, rad)


class ProgressRing(QWidget):
    def __init__(self, parent: QWidget | None = None, *, size: int = 64, width: float = 5.0, show_text: bool = True):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.stroke = width
        self.show_text = show_text
        self._value: float | None = 0.0
        self.anim = AnimatedFloat(self, 0.0, 300, on_change=self.update, essential=True)
        self._phase = 0.0
        self._ticking = False
        self.tone = "accent"
        theme().changed.connect(self.update)

    def set_value(self, v: float | None) -> None:
        self._value = v
        if v is None:
            if not self._ticking:
                self._ticking = True
                Ticker.get().subscribe(self)
        else:
            if self._ticking:
                self._ticking = False
                Ticker.get().unsubscribe(self)
            self.anim.to(max(0.0, min(1.0, v)))
        self.update()

    def hideEvent(self, e):
        if self._ticking:
            self._ticking = False
            Ticker.get().unsubscribe(self)
        super().hideEvent(e)

    def showEvent(self, e):
        if self._value is None and not self._ticking:
            self._ticking = True
            Ticker.get().subscribe(self)
        super().showEvent(e)

    def on_frame(self, now: float) -> None:
        self._phase = (now * 0.9) % 1.0
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        s = self.stroke
        r = QRectF(self.rect()).adjusted(s / 2 + 1, s / 2 + 1, -s / 2 - 1, -s / 2 - 1)
        pen = QPen(qcolor(pal.border), s, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawEllipse(r)
        pen.setColor(qcolor(getattr(pal, self.tone, pal.accent)))
        p.setPen(pen)
        if self._value is None:
            p.drawArc(r, int((90 - self._phase * 360) * 16), int(-90 * 16))
        else:
            span = self.anim.value
            if span > 0.001:
                p.drawArc(r, 90 * 16, int(-span * 360 * 16))
            if self.show_text:
                p.setPen(qcolor(pal.text))
                p.setFont(theme().font(Font.BODY_SMALL, Font.SEMIBOLD, tabular=True))
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, f"{int(round(span * 100))}%")


# ---------------------------------------------------------------------------------- badges / pills
_KIND_TOKENS = {
    "success": ("success", "success_soft"),
    "warning": ("warning", "warning_soft"),
    "error": ("error", "error_soft"),
    "info": ("info", "info_soft"),
    "accent": ("accent_fg", "accent_soft"),
    "neutral": ("text_2", "surface_2"),
}

STATUS_KIND = {"success": "success", "warning": "warning", "failed": "error", "kept_original": "info",
               "cancelled": "neutral", "running": "accent", "queued": "neutral", "paused": "warning"}
STATUS_TEXT = {"success": "Done", "warning": "Warning", "failed": "Failed", "kept_original": "Original kept",
               "cancelled": "Cancelled", "running": "Processing", "queued": "Queued", "paused": "Paused"}


class Badge(QWidget):
    def __init__(self, text: str, kind: str = "neutral", parent: QWidget | None = None, *, dot: bool = False,
                 icon: str | None = None):
        super().__init__(parent)
        self._text = text
        self.kind = kind
        self.dot = dot
        self._icon = icon
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        theme().changed.connect(self._relayout)
        self._relayout()

    def set(self, text: str, kind: str | None = None) -> None:
        self._text = text
        if kind:
            self.kind = kind
        self._relayout()

    def _relayout(self):
        f = theme().font(Font.CAPTION, Font.SEMIBOLD)
        w = text_width(f, self._text) + 18 + (12 if self.dot else 0) + (16 if self._icon else 0)
        self.setFixedSize(int(math.ceil(w)), 22)
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        fg_t, bg_t = _KIND_TOKENS.get(self.kind, _KIND_TOKENS["neutral"])
        fg, bg = qcolor(getattr(pal, fg_t)), qcolor(getattr(pal, bg_t))
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, Radius.BADGE, Radius.BADGE)
        x = 9.0
        if self.dot:
            p.setBrush(fg)
            p.drawEllipse(QPointF(x + 3, r.center().y()), 3, 3)
            x += 12
        if self._icon:
            paint_icon(p, self._icon, QRectF(x - 1, r.center().y() - 6.5, 13, 13), fg, 2.0)
            x += 16
        p.setPen(fg)
        p.setFont(theme().font(Font.CAPTION, Font.SEMIBOLD))
        p.drawText(QRectF(x, 0, self.width() - x, self.height()), Qt.AlignmentFlag.AlignVCenter, self._text)


class Skeleton(QWidget):
    """Shimmering placeholder shown while real content loads (no fake data)."""

    def __init__(self, parent: QWidget | None = None, *, radius: float = 8, height: int | None = None):
        super().__init__(parent)
        self.radius = radius
        if height:
            self.setFixedHeight(height)
        self._phase = 0.0
        self._on = False
        theme().changed.connect(self.update)

    def showEvent(self, e):
        if motion().level != "minimal" and not self._on:
            self._on = True
            Ticker.get().subscribe(self)
        super().showEvent(e)

    def hideEvent(self, e):
        if self._on:
            self._on = False
            Ticker.get().unsubscribe(self)
        super().hideEvent(e)

    def on_frame(self, now: float) -> None:
        self._phase = (now * 0.7) % 1.0
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect())
        base = qcolor(pal.surface_2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(base)
        p.drawRoundedRect(r, self.radius, self.radius)
        if self._on:
            from PySide6.QtGui import QLinearGradient
            x = -r.width() * 0.5 + r.width() * 2 * self._phase
            g = QLinearGradient(x - 80, 0, x + 80, 0)
            hl = with_alpha(pal.text, 0.05)
            g.setColorAt(0, with_alpha(pal.text, 0))
            g.setColorAt(0.5, hl)
            g.setColorAt(1, with_alpha(pal.text, 0))
            p.setBrush(g)
            p.drawRoundedRect(r, self.radius, self.radius)


class StatusDot(QWidget):
    def __init__(self, kind: str = "success", parent: QWidget | None = None, size: int = 8):
        super().__init__(parent)
        self.kind = kind
        self.setFixedSize(size + 4, size + 4)
        theme().changed.connect(self.update)

    def set_kind(self, kind: str) -> None:
        self.kind = kind
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        fg_t, bg_t = _KIND_TOKENS.get(self.kind, _KIND_TOKENS["neutral"])
        c = QRectF(self.rect()).center()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(getattr(pal, bg_t)))
        p.drawEllipse(c, self.width() / 2, self.width() / 2)
        p.setBrush(qcolor(getattr(pal, fg_t)))
        p.drawEllipse(c, self.width() / 2 - 2, self.width() / 2 - 2)


QTimer, css  # noqa: re-export
