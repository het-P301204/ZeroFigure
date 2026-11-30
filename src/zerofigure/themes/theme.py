"""Runtime theme manager: palette selection, system sync, fonts and global stylesheet.

Custom-painted components read colours from :func:`theme` on every paint, so switching
palettes is instantaneous; the window performs a snapshot cross-fade on top to make the
switch smooth without any white/black flash (see ``MainWindow.transition_theme``).
"""
from __future__ import annotations

import re
from functools import lru_cache

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication

from zerofigure.themes.tokens import DARK, LIGHT, Font, Palette, Radius

_RGBA = re.compile(r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)")


def qcolor(value: str) -> QColor:
    """Parse a colour token. Returns a fresh QColor every time: callers may freely modify it
    (e.g. setAlphaF) without corrupting the shared, cached palette colour."""
    return QColor(_parse_color(value))


@lru_cache(maxsize=512)
def _parse_color(value: str) -> QColor:
    m = _RGBA.match(value.strip())
    if m:
        r, g, b = (int(float(x)) for x in m.groups()[:3])
        a = m.group(4)
        c = QColor(r, g, b)
        if a is not None:
            c.setAlphaF(max(0.0, min(1.0, float(a))))
        return c
    return QColor(value)


def with_alpha(color: QColor | str, alpha: float) -> QColor:
    c = QColor(qcolor(color) if isinstance(color, str) else color)
    c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


def mix(a: QColor | str, b: QColor | str, t: float) -> QColor:
    ca = qcolor(a) if isinstance(a, str) else a
    cb = qcolor(b) if isinstance(b, str) else b
    t = max(0.0, min(1.0, t))
    return QColor.fromRgbF(
        ca.redF() + (cb.redF() - ca.redF()) * t,
        ca.greenF() + (cb.greenF() - ca.greenF()) * t,
        ca.blueF() + (cb.blueF() - ca.blueF()) * t,
        ca.alphaF() + (cb.alphaF() - ca.alphaF()) * t,
    )


def css(color: str) -> str:
    """Normalise a token for use inside Qt stylesheets (Qt accepts rgba() with 0-255 alpha)."""
    c = qcolor(color)
    return f"rgba({c.red()},{c.green()},{c.blue()},{c.alpha()})"


class ThemeManager(QObject):
    changed = Signal()

    _instance: "ThemeManager | None" = None

    def __init__(self, settings=None):
        super().__init__()
        ThemeManager._instance = self
        self.settings = settings
        self.mode = (settings.get("theme") if settings else "system") or "system"
        self.p: Palette = self._resolve()
        self._families = self._pick_families()
        hints = QGuiApplication.styleHints()
        try:
            hints.colorSchemeChanged.connect(self._on_system_scheme)
        except Exception:
            pass

    # ------------------------------------------------------------------ palette
    @staticmethod
    def system_is_dark() -> bool:
        try:
            return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        except Exception:
            return True

    def _resolve(self) -> Palette:
        if self.mode == "light":
            return LIGHT
        if self.mode == "dark":
            return DARK
        return DARK if self.system_is_dark() else LIGHT

    @property
    def is_dark(self) -> bool:
        return self.p.name == "dark"

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        if self.settings:
            self.settings.set("theme", mode)
        self.refresh()

    def refresh(self) -> None:
        new = self._resolve()
        changed = new is not self.p
        self.p = new
        self.apply_stylesheet()
        if changed:
            self.changed.emit()

    def _on_system_scheme(self, *_):
        if self.mode == "system":
            self.refresh()

    def c(self, token: str) -> QColor:
        return qcolor(getattr(self.p, token))

    # ------------------------------------------------------------------ fonts
    @staticmethod
    def _pick_families() -> dict[str, str]:
        available = set(QFontDatabase.families())

        def first(cands):
            for f in cands:
                if f in available:
                    return f
            return cands[-1]
        return {"text": first(Font.FAMILY_CANDIDATES), "display": first(Font.DISPLAY_CANDIDATES),
                "mono": first(Font.MONO_CANDIDATES)}

    def font(self, size: float = Font.BODY, weight: int = Font.REGULAR, *, display: bool = False,
             mono: bool = False, tabular: bool = False, letter_spacing: float = 0.0) -> QFont:
        fam = self._families["mono" if mono else ("display" if display else "text")]
        f = QFont(fam)
        f.setPixelSize(max(1, round(size)))
        f.setWeight(QFont.Weight(weight))
        f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        if letter_spacing:
            f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, letter_spacing)
        if tabular:
            try:
                f.setFeature(QFont.Tag("tnum"), 1)
            except Exception:
                pass
        return f

    @property
    def families(self) -> dict[str, str]:
        return dict(self._families)

    # ------------------------------------------------------------------ stylesheet for native widgets
    def apply_stylesheet(self) -> None:
        app = QGuiApplication.instance()
        if app is None or not hasattr(app, "setStyleSheet"):
            return
        app.setFont(self.font(Font.BODY))
        app.setStyleSheet(self.stylesheet())

    def _glyph(self, name: str, color: str) -> str:
        """Write a themed icon SVG for stylesheet use (Qt QSS cannot draw CSS triangles)."""
        try:
            from zerofigure.app.paths import data_dir
            from zerofigure.components.icons import svg_source
            folder = data_dir() / "ui-cache"
            folder.mkdir(parents=True, exist_ok=True)
            c = qcolor(color)
            hexc = f"#{c.red():02x}{c.green():02x}{c.blue():02x}"
            path = folder / f"{name}-{hexc[1:]}.svg"
            if not path.exists():
                path.write_text(svg_source(name, hexc, 2.2), encoding="utf-8")
            return str(path).replace("\\", "/")
        except Exception:
            return ""

    def stylesheet(self) -> str:
        p = self.p
        fam = self._families["text"]
        mono = self._families["mono"]
        down = self._glyph("chevron-down", p.text_2)
        up = self._glyph("chevron-up", p.text_2)
        down_dis = self._glyph("chevron-down", p.text_disabled)
        return f"""
QWidget {{ color: {css(p.text)}; background: transparent; selection-background-color: {css(p.selection)}; selection-color: {css(p.text)}; }}
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QDateEdit, QComboBox, QMenu, QToolTip, QListView,
QTableView, QTreeView, QHeaderView, QAbstractItemView {{ font-family: "{fam}"; font-size: {Font.BODY}px; }}
QMainWindow, #ZFRoot {{ background: {css(p.bg)}; }}
QToolTip {{ background: {css(p.elevated)}; color: {css(p.text)}; border: 1px solid {css(p.border)};
            border-radius: {Radius.TOOLTIP}px; padding: 6px 9px; font-size: {Font.BODY_SMALL}px; }}
QLabel {{ background: transparent; }}
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QDateEdit {{
    background: {css(p.surface_3)}; border: 1px solid {css(p.border)}; border-radius: {Radius.INPUT}px;
    padding: 0px 10px; min-height: 36px; color: {css(p.text)}; }}
QPlainTextEdit, QTextEdit {{ padding: 8px 10px; }}
QSpinBox, QDoubleSpinBox {{ padding-left: 15px; padding-right: 26px; }}
QPlainTextEdit[mono="true"], QTextEdit[mono="true"] {{ font-family: "{mono}"; font-size: {Font.MONO}px; }}
QLineEdit:hover, QPlainTextEdit:hover, QTextEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {{ border-color: {css(p.border_strong)}; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border: 1px solid {css(p.focus)}; background: {css(p.surface_3)}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{ color: {css(p.text_disabled)}; background: {css(p.surface_2)}; }}
QLineEdit[error="true"] {{ border-color: {css(p.error)}; }}
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    width: 18px; border: none; background: transparent; subcontrol-origin: border; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-position: top right; margin: 4px 6px 0 0; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-position: bottom right; margin: 0 6px 4px 0; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url("{up}"); width: 10px; height: 10px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url("{down}"); width: 10px; height: 10px; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover, QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {css(p.surface_2)}; border-radius: 4px; }}
QComboBox {{ background: {css(p.surface_3)}; border: 1px solid {css(p.border)}; border-radius: {Radius.INPUT}px;
    padding: 0 30px 0 11px; min-height: 36px; }}
QComboBox:hover {{ border-color: {css(p.border_strong)}; }}
QComboBox:focus {{ border-color: {css(p.focus)}; }}
QComboBox::drop-down {{ width: 26px; border: none; background: transparent; }}
QComboBox::down-arrow {{ image: url("{down}"); width: 12px; height: 12px; margin-right: 10px; }}
QComboBox::down-arrow:disabled {{ image: url("{down_dis}"); }}
QComboBox:disabled {{ color: {css(p.text_disabled)}; }}
QComboBox QAbstractItemView {{ background: {css(p.elevated)}; border: 1px solid {css(p.border)}; border-radius: 10px;
    padding: 4px; outline: 0; selection-background-color: {css(p.accent_soft)}; selection-color: {css(p.text)}; }}
QComboBox QAbstractItemView::item {{ min-height: 30px; padding: 0 8px; border-radius: 7px; }}
QMenu {{ background: {css(p.elevated)}; border: 1px solid {css(p.border)}; border-radius: 12px; padding: 6px; }}
QMenu::item {{ padding: 7px 26px 7px 12px; border-radius: 8px; }}
QMenu::item:selected {{ background: {css(p.surface_2)}; }}
QMenu::separator {{ height: 1px; background: {css(p.divider)}; margin: 5px 8px; }}
QScrollArea, QScrollArea > QWidget > QWidget, QAbstractScrollArea {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {css(p.border)}; border-radius: 3px; min-height: 36px; margin: 0 2px; }}
QScrollBar::handle:horizontal {{ background: {css(p.border)}; border-radius: 3px; min-width: 36px; margin: 2px 0; }}
QScrollBar::handle:hover {{ background: {css(p.border_strong)}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; background: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QHeaderView {{ background: transparent; border: none; }}
QHeaderView::section {{ background: transparent; color: {css(p.text_2)}; border: none; border-bottom: 1px solid {css(p.divider)};
    padding: 8px 10px; font-size: {Font.BODY_SMALL}px; font-weight: 600; }}
QTableView, QTreeView, QListView {{ background: transparent; border: none; gridline-color: transparent; outline: 0;
    alternate-background-color: {css(p.surface_2)}; }}
QTableView::item, QTreeView::item {{ padding: 6px 8px; border-bottom: 1px solid {css(p.divider)}; }}
QTableView::item:selected, QTreeView::item:selected, QListView::item:selected {{ background: {css(p.accent_soft)}; color: {css(p.text)}; }}
QTableCornerButton::section {{ background: transparent; border: none; }}
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:hover {{ background: {css(p.accent_line)}; }}
QCheckBox, QRadioButton {{ spacing: 8px; }}
"""


def theme() -> ThemeManager:
    inst = ThemeManager._instance
    if inst is None:
        inst = ThemeManager(None)
    return inst
