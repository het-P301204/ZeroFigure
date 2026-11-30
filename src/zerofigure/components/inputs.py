"""Form inputs: labelled fields, search, password with strength meter, combo, spin, size input."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QPainter
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QHBoxLayout, QLineEdit, QListView, QSizePolicy,
                               QSpinBox, QVBoxLayout, QWidget)

from zerofigure.components.base import painter
from zerofigure.components.controls import Text
from zerofigure.components.icons import icon as make_icon
from zerofigure.motion.engine import AnimatedFloat
from zerofigure.themes.theme import mix, qcolor, theme
from zerofigure.themes.tokens import Font, Motion
from zerofigure.utils.fmt import parse_size


class LineEdit(QLineEdit):
    def __init__(self, text: str = "", placeholder: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setPlaceholderText(placeholder)
        self.setMinimumHeight(38)
        self.setClearButtonEnabled(False)

    def set_error(self, on: bool) -> None:
        self.setProperty("error", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)


class SearchField(LineEdit):
    def __init__(self, placeholder: str = "Search", parent: QWidget | None = None):
        super().__init__("", placeholder, parent)
        self._act = QAction(self)
        self.addAction(self._act, QLineEdit.ActionPosition.LeadingPosition)
        self.setClearButtonEnabled(True)
        theme().changed.connect(self._refresh)
        self._refresh()

    def _refresh(self):
        self._act.setIcon(make_icon("search", theme().c("text_3"), 16))


class PasswordField(QWidget):
    """Password input with show/hide toggle and an optional live strength meter."""

    textChanged = Signal(str)

    def __init__(self, placeholder: str = "Password", parent: QWidget | None = None, *, strength: bool = False):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.edit = LineEdit("", placeholder, self)
        self.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, False)
        self.edit.textChanged.connect(self._changed)
        self._eye = QAction(self)
        self._eye.triggered.connect(self._toggle)
        self.edit.addAction(self._eye, QLineEdit.ActionPosition.TrailingPosition)
        lay.addWidget(self.edit)
        self.meter: StrengthMeter | None = None
        if strength:
            self.meter = StrengthMeter(self)
            lay.addWidget(self.meter)
        theme().changed.connect(self._refresh_icon)
        self._refresh_icon()

    def _refresh_icon(self):
        name = "eye-off" if self.edit.echoMode() == QLineEdit.EchoMode.Normal else "eye"
        self._eye.setIcon(make_icon(name, theme().c("text_2"), 16))
        self._eye.setToolTip("Hide password" if name == "eye-off" else "Show password")

    def _toggle(self):
        normal = self.edit.echoMode() == QLineEdit.EchoMode.Normal
        self.edit.setEchoMode(QLineEdit.EchoMode.Password if normal else QLineEdit.EchoMode.Normal)
        self._refresh_icon()

    def _changed(self, t: str):
        if self.meter is not None:
            self.meter.evaluate(t)
        self.textChanged.emit(t)

    def text(self) -> str:
        return self.edit.text()

    def setText(self, t: str) -> None:
        self.edit.setText(t)

    def clear(self) -> None:
        self.edit.clear()

    def set_error(self, on: bool) -> None:
        self.edit.set_error(on)


class StrengthMeter(QWidget):
    LABELS = ("Very weak", "Weak", "Fair", "Strong", "Very strong")
    TONES = ("error", "error", "warning", "success", "success")

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.score = -1
        self.feedback = ""
        self.anim = AnimatedFloat(self, 0.0, Motion.STATE, on_change=self.update)
        self.setFixedHeight(0)
        theme().changed.connect(self.update)

    def evaluate(self, pw: str) -> None:
        self.setFixedHeight(30 if pw else 0)     # no reserved gap while the field is empty
        if not pw:
            self.score = -1
            self.feedback = ""
            self.anim.to(0.0)
            return
        try:
            from zerofigure.encryption.passwords import password_strength
            res = password_strength(pw)
            self.score = int(res.get("score", 0))
            fb = res.get("feedback") or []
            bits = res.get("entropy_bits")
            self.feedback = (fb[0] if fb else "") or (f"≈{int(bits)} bits of entropy" if bits else "")
        except Exception:
            self.score = min(4, len(pw) // 4)
            self.feedback = ""
        self.anim.to((self.score + 1) / 5.0)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        gap = 4
        seg_w = (self.width() - gap * 4) / 5
        filled = self.anim.value * 5
        tone = qcolor(getattr(pal, self.TONES[max(0, self.score)])) if self.score >= 0 else qcolor(pal.border)
        for i in range(5):
            r = QRectF(i * (seg_w + gap), 2, seg_w, 4)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor(pal.border))
            p.drawRoundedRect(r, 2, 2)
            amt = max(0.0, min(1.0, filled - i))
            if amt > 0:
                p.setBrush(tone)
                p.drawRoundedRect(QRectF(r.left(), r.top(), r.width() * amt, r.height()), 2, 2)
        if self.score >= 0:
            p.setFont(theme().font(Font.CAPTION, Font.SEMIBOLD))
            p.setPen(tone)
            label = self.LABELS[self.score]
            p.drawText(QRectF(0, 10, self.width(), 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)
            if self.feedback:
                p.setFont(theme().font(Font.CAPTION))
                p.setPen(qcolor(pal.text_2))
                p.drawText(QRectF(0, 10, self.width(), 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                           self.feedback)


class ComboBox(QComboBox):
    def __init__(self, items: list[str] | None = None, parent: QWidget | None = None, *, data: list | None = None):
        super().__init__(parent)
        self.setView(QListView())
        self.view().window().setWindowFlag(Qt.WindowType.NoDropShadowWindowHint, True)
        self.setMinimumHeight(38)
        # shrinkable: long items elide instead of forcing their column wider than the window
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(10)
        self.setMinimumWidth(96)   # explicit minimum overrides the content-based hint
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for i, it in enumerate(items or []):
            self.addItem(it, (data[i] if data else it))

    def wheelEvent(self, e):  # avoid accidental changes while scrolling a page
        if self.hasFocus():
            super().wheelEvent(e)
        else:
            e.ignore()

    def paintEvent(self, e):
        """Elide the current text with '…' instead of cutting it mid-letter in narrow columns."""
        from PySide6.QtWidgets import QStyle, QStyleOptionComboBox, QStylePainter
        p = QStylePainter(self)
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        p.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        field = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt,
                                            QStyle.SubControl.SC_ComboBoxEditField, self)
        opt.currentText = self.fontMetrics().elidedText(opt.currentText, Qt.TextElideMode.ElideRight,
                                                        max(10, field.width() - 4))
        self.setToolTip(self.currentText() if opt.currentText != self.currentText() else "")
        p.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, opt)

    def set_by_data(self, value) -> None:
        idx = self.findData(value)
        if idx >= 0:
            self.setCurrentIndex(idx)


class SpinBox(QSpinBox):
    def __init__(self, minimum: int = 0, maximum: int = 100, value: int = 0, parent: QWidget | None = None,
                 suffix: str = ""):
        super().__init__(parent)
        self.setRange(minimum, maximum)
        self.setValue(value)
        self.setSuffix(suffix)
        self.setMinimumHeight(38)
        self.setMinimumWidth(76)
        self.setButtonSymbols(QSpinBox.ButtonSymbols.UpDownArrows)
        self.setKeyboardTracking(False)

    def wheelEvent(self, e):
        if self.hasFocus():
            super().wheelEvent(e)
        else:
            e.ignore()


class DoubleSpinBox(QDoubleSpinBox):
    def __init__(self, minimum: float = 0, maximum: float = 100, value: float = 0, parent: QWidget | None = None,
                 suffix: str = "", decimals: int = 1, step: float = 0.5):
        super().__init__(parent)
        self.setRange(minimum, maximum)
        self.setDecimals(decimals)
        self.setSingleStep(step)
        self.setValue(value)
        self.setSuffix(suffix)
        self.setMinimumHeight(38)
        self.setMinimumWidth(76)
        self.setKeyboardTracking(False)

    def wheelEvent(self, e):
        if self.hasFocus():
            super().wheelEvent(e)
        else:
            e.ignore()


class SizeInput(QWidget):
    """Numeric value + unit (KB/MB/GB) for file-size targets."""

    changed = Signal(int)

    def __init__(self, bytes_value: int = 10 * 1024 * 1024, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.num = DoubleSpinBox(0.01, 100000, 10, self, decimals=2, step=1)
        self.unit = ComboBox(["KB", "MB", "GB"], self)
        lay.addWidget(self.num, 1)
        lay.addWidget(self.unit)
        self.set_bytes(bytes_value)
        self.num.valueChanged.connect(lambda _v: self.changed.emit(self.bytes()))
        self.unit.currentIndexChanged.connect(lambda _i: self.changed.emit(self.bytes()))

    def set_bytes(self, n: int) -> None:
        self.num.blockSignals(True)
        self.unit.blockSignals(True)
        if n >= 1024 ** 3:
            self.unit.setCurrentText("GB")
            self.num.setValue(n / 1024 ** 3)
        elif n >= 1024 ** 2:
            self.unit.setCurrentText("MB")
            self.num.setValue(n / 1024 ** 2)
        else:
            self.unit.setCurrentText("KB")
            self.num.setValue(max(0.01, n / 1024))
        self.num.blockSignals(False)
        self.unit.blockSignals(False)

    def bytes(self) -> int:
        return parse_size(f"{self.num.value()} {self.unit.currentText()}") or 0


class Field(QWidget):
    """Label + control + optional hint/error text, vertically stacked."""

    def __init__(self, label: str, control: QWidget, hint: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        # wraps instead of forcing its column wider than the window (long labels, high display scaling)
        self.label = Text(label, "small", "text_2", self, wrap=True)
        self.label.setBuddy(control)
        lay.addWidget(self.label)
        lay.addWidget(control)
        self.control = control
        self.hint = Text(hint, "caption", "text_3", self, wrap=True)
        self.hint.setVisible(bool(hint))
        lay.addWidget(self.hint)
        self._hint_text = hint

    def set_error(self, msg: str | None) -> None:
        if msg:
            self.hint.setText(msg)
            self.hint.set_tone("error")
            self.hint.setVisible(True)
        else:
            self.hint.setText(self._hint_text)
            self.hint.set_tone("text_3")
            self.hint.setVisible(bool(self._hint_text))
        if hasattr(self.control, "set_error"):
            self.control.set_error(bool(msg))


QPainter, QSize, QSizePolicy, mix  # noqa
