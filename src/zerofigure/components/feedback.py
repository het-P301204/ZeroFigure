"""Feedback surfaces: toast notifications, modal dialogs, inline alerts and empty states."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import (QApplication, QGraphicsOpacityEffect, QHBoxLayout, QSizePolicy, QVBoxLayout,
                               QWidget)

from zerofigure.components.base import painter, soft_shadow
from zerofigure.components.controls import Button, IconButton, Text
from zerofigure.components.icons import paint_icon
from zerofigure.motion.engine import AnimatedFloat, animate, motion
from zerofigure.themes.theme import mix, qcolor, theme, with_alpha
from zerofigure.themes.tokens import Elevation, Font, Motion, Radius

_SEVERITY = {
    "success": ("success", "success", "success_soft"),
    "info": ("info", "info", "info_soft"),
    "warning": ("warning", "warning", "warning_soft"),
    "error": ("error", "error", "error_soft"),
}


def announce(widget: QWidget, message: str) -> None:
    """Screen-reader announcement (Qt ≥ 6.8), silently ignored otherwise."""
    try:
        from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
        ev = QAccessibleAnnouncementEvent(widget, message)
        QAccessible.updateAccessibility(ev)
    except Exception:
        pass


# ---------------------------------------------------------------------------------- toasts
class Toast(QWidget):
    closed = Signal(object)
    SHADOW = 14

    def __init__(self, host: "ToastHost", title: str, message: str = "", severity: str = "info",
                 action: tuple[str, Callable[[], None]] | None = None, timeout_ms: int = 5200):
        super().__init__(host.parentWidget())
        self.host = host
        self.severity = severity
        self.timeout_ms = timeout_ms
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAccessibleName(f"{severity}: {title}")
        self.setAccessibleDescription(message)
        s = self.SHADOW
        lay = QHBoxLayout(self)
        lay.setContentsMargins(s + 14, s + 12, s + 8, s + 12)
        lay.setSpacing(12)
        self.icon_box = QWidget(self)
        self.icon_box.setFixedSize(20, 20)
        lay.addWidget(self.icon_box, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        t = Text(title, "body_medium", "text", wrap=True)
        texts.addWidget(t)
        if message:
            texts.addWidget(Text(message, "caption", "text_2", wrap=True))
        if action:
            row = QHBoxLayout()
            row.setContentsMargins(0, 6, 0, 0)
            b = Button(action[0], None, "subtle", small=True)
            b.clicked.connect(lambda: (action[1](), self.dismiss()))
            row.addWidget(b)
            row.addStretch(1)
            texts.addLayout(row)
        lay.addLayout(texts, 1)
        close = IconButton("close", "Dismiss notification", self, size=26, icon_size=14)
        close.clicked.connect(self.dismiss)
        lay.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        self.setFixedWidth(380)
        self.adjustSize()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.dismiss)
        self._closing = False
        self.opacity = QGraphicsOpacityEffect(self)
        self.opacity.setOpacity(0.0)
        self.setGraphicsEffect(self.opacity)
        theme().changed.connect(self.update)

    def start(self) -> None:
        if self.timeout_ms > 0:
            self._timer.start(self.timeout_ms)
        animate(self.opacity, b"opacity", 1.0, Motion.TOAST, start=0.0, essential=True)
        announce(self, self.accessibleName() + ". " + self.accessibleDescription())

    def enterEvent(self, e):
        self._timer.stop()
        super().enterEvent(e)

    def leaveEvent(self, e):
        if self.timeout_ms > 0 and not self._closing:
            self._timer.start(2200)
        super().leaveEvent(e)

    def dismiss(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._timer.stop()

        def _gone():
            self.closed.emit(self)
            self.deleteLater()
        if motion().duration(Motion.TOAST) <= 0:
            _gone()
            return
        animate(self.opacity, b"opacity", 0.0, Motion.TOAST - 80, essential=True, on_finished=_gone)
        if motion().allows_movement:
            animate(self, b"pos", self.pos() + QPoint(24, 0), Motion.TOAST - 80, easing="in")

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        s = self.SHADOW
        r = QRectF(self.rect()).adjusted(s, s, -s, -s)
        blur, dy, key = Elevation.POPOVER
        soft_shadow(p, r, Radius.CARD, blur * 0.7, dy * 0.5, getattr(pal, key), 0.9)
        p.setPen(QPen(qcolor(pal.border), 1))
        p.setBrush(qcolor(pal.elevated))
        p.drawRoundedRect(r, Radius.CARD, Radius.CARD)
        icon_name, fg_t, _bg = _SEVERITY.get(self.severity, _SEVERITY["info"])
        # severity accent bar
        bar = QRectF(r.left() + 0.5, r.top() + 14, 3, r.height() - 28)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(getattr(pal, fg_t)))
        p.drawRoundedRect(bar, 1.5, 1.5)
        ib = self.icon_box.geometry()
        paint_icon(p, icon_name, QRectF(ib), qcolor(getattr(pal, fg_t)), 1.9)


class ToastHost(QWidget):
    """Invisible manager that stacks toasts in the bottom-right corner of its parent."""

    MAX = 4

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.hide()
        self.toasts: list[Toast] = []
        parent.installEventFilter(self)

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Type.Resize:
            self._layout(animate_move=False)
        return False

    def show_toast(self, title: str, message: str = "", severity: str = "info",
                   action: tuple[str, Callable[[], None]] | None = None, timeout_ms: int | None = None) -> Toast:
        if timeout_ms is None:
            timeout_ms = 8000 if severity in ("error", "warning") else 5200
        t = Toast(self, title, message, severity, action, timeout_ms)
        t.closed.connect(self._remove)
        self.toasts.append(t)
        while len(self.toasts) > self.MAX:
            self.toasts[0].dismiss()
            self.toasts.pop(0)
        par = self.parentWidget()
        start = QPoint(par.width() - t.width() - 8 + (28 if motion().allows_movement else 0),
                       par.height() - t.height() - 12)
        t.move(start)
        t.show()
        t.raise_()
        self._layout(animate_move=True)
        t.start()
        return t

    def _remove(self, t: Toast) -> None:
        if t in self.toasts:
            self.toasts.remove(t)
        self._layout(animate_move=True)

    def _layout(self, animate_move: bool) -> None:
        par = self.parentWidget()
        y = par.height() - 12
        for t in reversed(self.toasts):
            y -= t.height() - 8
            target = QPoint(par.width() - t.width() - 8, y)
            if animate_move:
                animate(t, b"pos", target, Motion.TOAST, easing="out")
            else:
                t.move(target)
            y -= 0


# ---------------------------------------------------------------------------------- modal
class Modal(QWidget):
    """In-window modal dialog with an animated scrim. Non-blocking: results via ``finished``."""

    finished = Signal(str)

    def __init__(self, window: QWidget, title: str, body: QWidget | None = None, *, message: str = "",
                 icon: str | None = None, icon_tone: str = "accent",
                 buttons: list[tuple[str, str, str]] | None = None, width: int = 460, dismissable: bool = True):
        root = window.centralWidget() if hasattr(window, "centralWidget") and window.centralWidget() else window
        super().__init__(root)
        self.root = root
        self.dismissable = dismissable
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setGeometry(root.rect())
        self.scrim = AnimatedFloat(self, 0.0, Motion.MODAL, on_change=self.update)
        self.card = _ModalCard(self)
        self.card.setFixedWidth(width)
        cl = self.card.lay
        head = QHBoxLayout()
        head.setSpacing(12)
        if icon:
            from zerofigure.components.cards import IconTile
            head.addWidget(IconTile(icon, self.card, 36, icon_tone), 0, Qt.AlignmentFlag.AlignTop)
        tl = QVBoxLayout()
        tl.setSpacing(4)
        tl.addWidget(Text(title, "section", "text", wrap=True))
        if message:
            msg = Text(message, "body", "text_2", wrap=True)
            tl.addWidget(msg)
        head.addLayout(tl, 1)
        cl.addLayout(head)
        if body is not None:
            cl.addWidget(body)
        self.buttons: dict[str, Button] = {}
        if buttons is None:
            buttons = [("OK", "primary", "accept")]
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        for text, variant, role in buttons:
            b = Button(text, None, variant)
            b.clicked.connect(lambda r=role: self.close_with(r))
            row.addWidget(b)
            self.buttons[role] = b
        cl.addSpacing(6)
        cl.addLayout(row)
        self._result = ""
        self._prev_focus = QApplication.focusWidget()
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=lambda: self.dismissable and self.close_with("reject"))
        root.installEventFilter(self)
        QApplication.instance().focusChanged.connect(self._trap_focus)
        self.card_opacity = QGraphicsOpacityEffect(self.card)
        self.card.setGraphicsEffect(self.card_opacity)
        self.card_opacity.setOpacity(0.0)

    def eventFilter(self, obj, e):
        if obj is self.root and e.type() == QEvent.Type.Resize:
            self.setGeometry(self.root.rect())
            self._center()
        return False

    def _center(self) -> None:
        self.card.adjustSize()
        x = (self.width() - self.card.width()) // 2
        y = max(20, (self.height() - self.card.height()) // 2 - 20)
        self.card.move(x, y)

    def open(self) -> "Modal":
        self.setGeometry(self.root.rect())
        self.show()
        self.raise_()
        self._center()
        self.scrim.to(1.0)
        animate(self.card_opacity, b"opacity", 1.0, Motion.MODAL, start=0.0, essential=True)
        if motion().allows_movement:
            end = self.card.pos()
            animate(self.card, b"pos", end, Motion.MODAL, start=end + QPoint(0, 14), easing="out")
        QTimer.singleShot(0, self._focus_first)
        announce(self, "Dialog opened")
        return self

    def _focus_first(self) -> None:
        from PySide6.QtWidgets import QLineEdit
        edits = self.card.findChildren(QLineEdit)
        if edits:
            edits[0].setFocus(Qt.FocusReason.PopupFocusReason)
        elif "accept" in self.buttons:
            self.buttons["accept"].setFocus(Qt.FocusReason.PopupFocusReason)
        else:
            self.card.setFocus()

    def _trap_focus(self, old, new) -> None:
        if new is None or not self.isVisible():
            return
        w = new
        while w is not None:
            if w is self:
                return
            w = w.parentWidget()
        QTimer.singleShot(0, self._focus_first)

    def close_with(self, role: str) -> None:
        if self._result:
            return
        self._result = role
        try:
            QApplication.instance().focusChanged.disconnect(self._trap_focus)
        except Exception:
            pass
        self.scrim.to(0.0, Motion.MODAL - 60)

        def _done():
            self.hide()
            self.finished.emit(role)
            if self._prev_focus is not None:
                try:
                    self._prev_focus.setFocus()
                except RuntimeError:
                    pass
            self.deleteLater()
        animate(self.card_opacity, b"opacity", 0.0, Motion.MODAL - 80, essential=True, on_finished=_done)

    def mousePressEvent(self, e):
        if self.dismissable and not self.card.geometry().contains(e.position().toPoint()):
            self.close_with("reject")
        e.accept()

    def paintEvent(self, _):
        p = QPainter(self)
        c = qcolor(theme().p.overlay)
        c.setAlphaF(c.alphaF() * self.scrim.value)
        p.fillRect(self.rect(), c)


class _ModalCard(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(26, 24, 26, 22)
        self.lay.setSpacing(14)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        theme().changed.connect(self.update)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(qcolor(pal.border), 1))
        p.setBrush(qcolor(pal.elevated))
        p.drawRoundedRect(r, Radius.MODAL, Radius.MODAL)


def confirm(window: QWidget, title: str, message: str, *, confirm_text: str = "Continue",
            cancel_text: str = "Cancel", danger: bool = False, icon: str = "warning",
            on_result: Callable[[bool], None] | None = None, body: QWidget | None = None) -> Modal:
    m = Modal(window, title, body, message=message, icon=icon,
              icon_tone="error" if danger else ("warning" if icon == "warning" else "accent"),
              buttons=[(cancel_text, "ghost", "reject"), (confirm_text, "danger" if danger else "primary", "accept")])
    if on_result:
        m.finished.connect(lambda role: on_result(role == "accept"))
    return m.open()


def info_dialog(window: QWidget, title: str, message: str, icon: str = "info") -> Modal:
    m = Modal(window, title, None, message=message, icon=icon, buttons=[("Close", "primary", "accept")])
    return m.open()


def ask_password(window: QWidget, title: str, message: str, on_result: Callable[[str | None], None]) -> Modal:
    from zerofigure.components.inputs import PasswordField
    body = QWidget()
    lay = QVBoxLayout(body)
    lay.setContentsMargins(0, 0, 0, 0)
    pw = PasswordField("Document password", body)
    lay.addWidget(pw)
    m = Modal(window, title, body, message=message, icon="key",
              buttons=[("Cancel", "ghost", "reject"), ("Unlock", "primary", "accept")])
    pw.edit.returnPressed.connect(lambda: m.close_with("accept"))
    m.finished.connect(lambda role: on_result(pw.text() if role == "accept" else None))
    return m.open()


# ---------------------------------------------------------------------------------- inline alert
class InlineAlert(QWidget):
    def __init__(self, title: str, message: str = "", kind: str = "info", parent: QWidget | None = None,
                 action: tuple[str, Callable[[], None]] | None = None):
        super().__init__(parent)
        self.kind = kind
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 11, 14, 11)
        lay.setSpacing(10)
        self._icon_slot = QWidget(self)
        self._icon_slot.setFixedSize(18, 18)
        lay.addWidget(self._icon_slot, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.title = Text(title, "body_medium", "text", wrap=True)
        texts.addWidget(self.title)
        self.message = Text(message, "caption", "text_2", wrap=True)
        self.message.setVisible(bool(message))
        texts.addWidget(self.message)
        lay.addLayout(texts, 1)
        if action:
            b = Button(action[0], None, "ghost", small=True)
            b.clicked.connect(action[1])
            lay.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        theme().changed.connect(self.update)

    def set(self, title: str, message: str = "", kind: str | None = None) -> None:
        self.title.setText(title)
        self.message.setText(message)
        self.message.setVisible(bool(message))
        if kind:
            self.kind = kind
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        icon_name, fg_t, bg_t = _SEVERITY.get(self.kind, _SEVERITY["info"])
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(with_alpha(getattr(pal, fg_t), 0.28), 1))
        p.setBrush(qcolor(getattr(pal, bg_t)))
        p.drawRoundedRect(r, 12, 12)
        paint_icon(p, icon_name, QRectF(self._icon_slot.geometry()), qcolor(getattr(pal, fg_t)), 1.9)


# ---------------------------------------------------------------------------------- empty states
class Illustration(QWidget):
    """Original vector illustrations for empty states (documents, history, search, done, folder)."""

    def __init__(self, kind: str = "documents", parent: QWidget | None = None, size: int = 132):
        super().__init__(parent)
        self.kind = kind
        self.setFixedSize(size, int(size * 0.8))
        theme().changed.connect(self.update)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        w, h = self.width(), self.height()
        s = w / 132.0
        p.scale(s, s)
        acc = qcolor(pal.accent)
        line = qcolor(pal.border_strong)
        surf = qcolor(pal.surface_2 if theme().is_dark else pal.surface)
        # soft base ellipse
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(with_alpha(pal.accent, 0.08))
        p.drawEllipse(QRectF(16, 78, 100, 16))
        if self.kind in ("documents", "folder", "search", "done"):
            for i, (dx, dy, op) in enumerate(((-16, 10, 0.55), (0, 0, 1.0))):
                r = QRectF(44 + dx, 10 + dy, 48, 64)
                path = QPainterPath()
                path.moveTo(r.left() + 6, r.top())
                path.lineTo(r.right() - 14, r.top())
                path.lineTo(r.right(), r.top() + 14)
                path.lineTo(r.right(), r.bottom() - 6)
                path.quadTo(r.right(), r.bottom(), r.right() - 6, r.bottom())
                path.lineTo(r.left() + 6, r.bottom())
                path.quadTo(r.left(), r.bottom(), r.left(), r.bottom() - 6)
                path.lineTo(r.left(), r.top() + 6)
                path.quadTo(r.left(), r.top(), r.left() + 6, r.top())
                p.setOpacity(op)
                p.setPen(QPen(line, 1.4))
                p.setBrush(surf)
                p.drawPath(path)
                p.setOpacity(1.0)
                if i == 1:
                    p.setPen(QPen(with_alpha(pal.text_3, 0.7), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    for k, lw in enumerate((26, 30, 20, 26)):
                        p.drawLine(QPointF(r.left() + 9, r.top() + 22 + k * 9), QPointF(r.left() + 9 + lw, r.top() + 22 + k * 9))
                    p.setPen(QPen(acc, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    p.drawLine(QPointF(r.left() + 9, r.top() + 13), QPointF(r.left() + 21, r.top() + 13))
        if self.kind == "search":
            p.setPen(QPen(acc, 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(with_alpha(pal.bg, 0.6))
            p.drawEllipse(QPointF(92, 56), 13, 13)
            p.drawLine(QPointF(101.5, 65.5), QPointF(110, 74))
        elif self.kind == "done":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(acc)
            p.drawEllipse(QPointF(96, 64), 13, 13)
            p.setPen(QPen(qcolor(pal.on_accent), 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPolyline([QPointF(90, 64), QPointF(94.5, 68.5), QPointF(102, 60)])
        elif self.kind == "history":
            p.setPen(QPen(line, 1.6))
            p.setBrush(surf)
            p.drawEllipse(QPointF(66, 46), 32, 32)
            p.setPen(QPen(acc, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(66, 46), QPointF(66, 28))
            p.drawLine(QPointF(66, 46), QPointF(80, 54))
            p.setBrush(acc)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(66, 46), 3, 3)
        elif self.kind == "folder":
            p.setPen(QPen(acc, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(98, 22), QPointF(98, 40))
            p.drawLine(QPointF(89, 31), QPointF(107, 31))


class EmptyState(QWidget):
    def __init__(self, title: str, message: str = "", kind: str = "documents", parent: QWidget | None = None,
                 action: tuple[str, Callable[[], None]] | None = None, compact: bool = False):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(10)
        lay.addStretch(1)
        ill = Illustration(kind, self, 96 if compact else 132)
        lay.addWidget(ill, 0, Qt.AlignmentFlag.AlignHCenter)
        t = Text(title, "section", "text")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(t)
        if message:
            m = Text(message, "body", "text_2", wrap=True)
            m.setAlignment(Qt.AlignmentFlag.AlignCenter)
            m.setMaximumWidth(420)
            # a wrapped label's own size hint is narrow; ask for a comfortable reading width (it still
            # shrinks with the card on very small windows)
            m.setMinimumWidth(min(260, m.fontMetrics().horizontalAdvance(message) + 8))
            m.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            lay.addWidget(m, 0, Qt.AlignmentFlag.AlignHCenter)
        if action:
            b = Button(action[0], "plus", "secondary")
            b.clicked.connect(action[1])
            lay.addSpacing(6)
            lay.addWidget(b, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(1)


QColor, mix, Font  # noqa
