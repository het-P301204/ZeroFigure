"""Watermark, page numbers, headers & footers - with a live preview rendered in the isolated worker."""
from __future__ import annotations

from zerofigure.app.performance import render_dpr

import os

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPen
from PySide6.QtWidgets import QColorDialog, QFileDialog, QHBoxLayout, QVBoxLayout, QWidget

from zerofigure.app.context import ctx
from zerofigure.components.base import Interactive, focus_ring, painter
from zerofigure.components.cards import Card, SettingRow
from zerofigure.components.controls import Button, IconButton, SegmentedControl, Slider, Text, Toggle
from zerofigure.components.inputs import ComboBox, DoubleSpinBox, Field, LineEdit, SpinBox
from zerofigure.components.tabs import Tabs
from zerofigure.themes.theme import qcolor, theme
from zerofigure.ui.pages.base import ToolPage, reserve_outputs

POSITIONS = [("Center", "center"), ("Top left", "top-left"), ("Top center", "top-center"), ("Top right", "top-right"),
             ("Middle left", "middle-left"), ("Middle right", "middle-right"), ("Bottom left", "bottom-left"),
             ("Bottom center", "bottom-center"), ("Bottom right", "bottom-right"), ("Custom", "custom")]
FONTS = [("Helvetica", "helv"), ("Times", "tiro"), ("Courier", "cour")]


class ColorButton(Interactive):
    changed = Signal(str)

    def __init__(self, color: str = "#D0021B", parent: QWidget | None = None):
        super().__init__(parent)
        self.color = color
        self.setFixedSize(38, 38)
        self.setToolTip("Choose colour")
        self.setAccessibleName("Colour")

    def activate(self) -> None:
        c = QColorDialog.getColor(QColor(self.color), self.window(), "Choose colour")
        if c.isValid():
            self.color = c.name().upper()
            self.update()
            self.changed.emit(self.color)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(qcolor(pal.border_strong), 1))
        p.setBrush(qcolor(pal.surface_3))
        p.drawRoundedRect(r, 11, 11)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self.color))
        p.drawRoundedRect(r.adjusted(7, 7, -7, -7), 6, 6)
        focus_ring(p, r, 11, self.focus_amt.value)


class PreviewPane(Card):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, padding=14)
        head = QHBoxLayout()
        head.addWidget(Text("Live preview", "card", "text"))
        head.addStretch(1)
        self.prev = IconButton("chevron-left", "Previous page", size=28, icon_size=14)
        self.label = Text("", "caption", "text_2", tabular=True)
        self.next = IconButton("chevron-right", "Next page", size=28, icon_size=14)
        for w in (self.prev, self.label, self.next):
            head.addWidget(w)
        self.lay.addLayout(head)
        self.canvas = _ImageCanvas(self)
        self.lay.addWidget(self.canvas, 1)
        self.note = Text("Preview of the selected page. The actual output is verified after processing.", "caption",
                         "text_3", wrap=True)
        self.lay.addWidget(self.note)


class _ImageCanvas(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.img: QImage | None = None
        self.busy = False
        self.message = "Add a PDF to preview"
        self.setMinimumSize(240, 320)
        theme().changed.connect(self.update)

    def set_image(self, img: QImage | None, message: str = "") -> None:
        self.img = img
        self.message = message
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(pal.surface_3))
        p.drawRoundedRect(r, 12, 12)
        if self.img is None or self.img.isNull():
            p.setPen(qcolor(pal.text_3))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.message)
            return
        a = r.adjusted(12, 12, -12, -12)
        s = min(a.width() / self.img.width(), a.height() / self.img.height())
        tw, th = self.img.width() * s, self.img.height() * s
        t = QRectF(a.center().x() - tw / 2, a.center().y() - th / 2, tw, th)
        p.setBrush(QColor(0, 0, 0, 40))
        p.drawRoundedRect(t.adjusted(-1, 1, 1, 3), 3, 3)
        p.drawImage(t, self.img)
        if self.busy:
            p.setBrush(QColor(0, 0, 0, 30))
            p.drawRoundedRect(t, 3, 3)


class WatermarkPage(ToolPage):
    key = "watermark"
    op_kind = "generic"
    run_label = "Apply"
    run_icon = "watermark"
    headline_ok = "Watermark applied"

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.preview_page = 0
        self.preview = PreviewPane()
        self.preview.setMinimumWidth(280)
        self.preview.prev.clicked.connect(lambda: self._step_page(-1))
        self.preview.next.clicked.connect(lambda: self._step_page(1))
        self.cols.addWidget(self.preview, 4)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(260)
        self._timer.timeout.connect(self._render_preview)
        self._seq = 0
        self._wire(self.opts.parentWidget())

    # ------------------------------------------------------------------ options
    def build_options(self) -> None:
        self.tabs = Tabs()
        self.tabs.add("Text", self._text_tab())
        self.tabs.add("Image", self._image_tab())
        self.tabs.add("Page numbers", self._numbers_tab())
        self.tabs.add("Header & footer", self._hf_tab())
        self.opts.addWidget(self.tabs)
        self.pages = LineEdit("", "All pages")
        self.opts.addWidget(Field("Apply to pages", self.pages, "e.g. 1-3, 5, 8- · odd · even"))

    def _common_place(self, lay: QVBoxLayout, prefix: str):
        pos = ComboBox([t for t, _ in POSITIONS], data=[d for _, d in POSITIONS])
        x = Slider(0, 100, 50)
        y = Slider(0, 100, 50)
        lay.addWidget(Field("Position", pos))
        cx = Field("Horizontal position", x)
        cy = Field("Vertical position", y)
        lay.addWidget(cx)
        lay.addWidget(cy)
        cx.setVisible(False)
        cy.setVisible(False)
        pos.currentIndexChanged.connect(lambda _i: (cx.setVisible(pos.currentData() == "custom"),
                                                    cy.setVisible(pos.currentData() == "custom")))
        layer = SegmentedControl(["Foreground", "Background"], small=True, expand=True)
        lay.addWidget(Field("Layer", layer))
        tile = Toggle(False)
        lay.addWidget(SettingRow("Repeat as a pattern", "Tile the watermark across the page.", tile))
        gap = SpinBox(10, 600, 120, suffix=" pt")
        lay.addWidget(Field("Pattern spacing", gap))
        setattr(self, f"{prefix}_pos", pos)
        setattr(self, f"{prefix}_x", x)
        setattr(self, f"{prefix}_y", y)
        setattr(self, f"{prefix}_layer", layer)
        setattr(self, f"{prefix}_tile", tile)
        setattr(self, f"{prefix}_gap", gap)

    def _text_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(12)
        self.t_on = Toggle(True)
        lay.addWidget(SettingRow("Text watermark", "", self.t_on))
        self.t_text = LineEdit("CONFIDENTIAL", "Watermark text")
        lay.addWidget(Field("Text", self.t_text, "Fields: {date} {time} {filename} {title} {n} {total}"))
        row = QHBoxLayout()
        self.t_font = ComboBox([t for t, _ in FONTS] + ["Custom font…"], data=[d for _, d in FONTS] + ["custom"])
        self.t_font_path = ""
        self.t_font.currentIndexChanged.connect(self._font_changed)
        self.t_size = DoubleSpinBox(4, 400, 54, suffix=" pt", decimals=0, step=2)
        self.t_color = ColorButton("#D0021B")
        row.addWidget(Field("Font", self.t_font), 3)
        row.addWidget(Field("Size", self.t_size), 2)
        row.addWidget(Field("Colour", self.t_color), 0)
        lay.addLayout(row)
        self.t_opacity = Slider(5, 100, 30)
        lay.addWidget(Field("Opacity", self.t_opacity))
        self.t_rot = Slider(-180, 180, 45)
        rot_row = QHBoxLayout()
        rot_row.addWidget(Field("Rotation", self.t_rot), 1)
        for deg in (0, 45, 90):
            b = Button(f"{deg}°", None, "ghost", small=True)
            b.clicked.connect(lambda d=deg: (self.t_rot.setValue(d, emit=True), self._schedule()))
            rot_row.addWidget(b, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(rot_row)
        self._common_place(lay, "t")
        lay.addStretch(1)
        return w

    def _font_changed(self, _i: int) -> None:
        if self.t_font.currentData() == "custom":
            f, _ = QFileDialog.getOpenFileName(self.window(), "Choose a font", "C:/Windows/Fonts", "Fonts (*.ttf *.otf)")
            if f:
                self.t_font_path = f
                self.t_font.setItemText(self.t_font.currentIndex(), os.path.basename(f))
            else:
                self.t_font.setCurrentIndex(0)
        self._schedule()

    def _image_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(12)
        self.i_on = Toggle(False)
        lay.addWidget(SettingRow("Image watermark", "PNG with transparency works best.", self.i_on))
        row = QHBoxLayout()
        self.i_path = LineEdit("", "No image selected")
        self.i_path.setReadOnly(True)
        pick = Button("Choose…", "image", "secondary")
        pick.clicked.connect(self._pick_image)
        row.addWidget(self.i_path, 1)
        row.addWidget(pick)
        lay.addLayout(row)
        self.i_scale = Slider(5, 100, 35)
        lay.addWidget(Field("Width (% of page)", self.i_scale))
        self.i_opacity = Slider(5, 100, 40)
        lay.addWidget(Field("Opacity", self.i_opacity))
        self.i_rot = Slider(-180, 180, 0)
        lay.addWidget(Field("Rotation", self.i_rot))
        self._common_place(lay, "i")
        lay.addStretch(1)
        return w

    def _pick_image(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self.window(), "Choose an image", "", "Images (*.png *.jpg *.jpeg *.bmp *.webp)")
        if f:
            self.i_path.setText(f)
            self.i_on.setChecked(True, emit=True)
            self._schedule()

    def _numbers_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(12)
        self.n_on = Toggle(False)
        lay.addWidget(SettingRow("Page numbers", "", self.n_on))
        self.n_fmt = LineEdit("Page {n} of {total}", "")
        lay.addWidget(Field("Format", self.n_fmt, "{n} = page number, {total} = page count"))
        row = QHBoxLayout()
        self.n_pos = ComboBox([t for t, _ in POSITIONS[1:-1]], data=[d for _, d in POSITIONS[1:-1]])
        self.n_pos.set_by_data("bottom-center")
        self.n_size = DoubleSpinBox(5, 72, 10, suffix=" pt", decimals=0, step=1)
        self.n_color = ColorButton("#333333")
        row.addWidget(Field("Position", self.n_pos), 3)
        row.addWidget(Field("Size", self.n_size), 2)
        row.addWidget(Field("Colour", self.n_color), 0)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        self.n_start = SpinBox(0, 100000, 1)
        self.n_margin = SpinBox(4, 144, 28, suffix=" pt")
        row2.addWidget(Field("Start at", self.n_start))
        row2.addWidget(Field("Margin", self.n_margin))
        lay.addLayout(row2)
        lay.addStretch(1)
        return w

    def _hf_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(12)
        self.h_on = Toggle(False)
        lay.addWidget(SettingRow("Header", "", self.h_on))
        self.h_l, self.h_c, self.h_r = LineEdit("", "Left"), LineEdit("{title}", "Center"), LineEdit("{date}", "Right")
        row = QHBoxLayout()
        for e in (self.h_l, self.h_c, self.h_r):
            row.addWidget(e)
        lay.addLayout(row)
        self.f_on = Toggle(False)
        lay.addWidget(SettingRow("Footer", "", self.f_on))
        self.f_l, self.f_c, self.f_r = LineEdit("{filename}", "Left"), LineEdit("", "Center"), LineEdit("{n} / {total}", "Right")
        row2 = QHBoxLayout()
        for e in (self.f_l, self.f_c, self.f_r):
            row2.addWidget(e)
        lay.addLayout(row2)
        row3 = QHBoxLayout()
        self.hf_size = DoubleSpinBox(5, 48, 9, suffix=" pt", decimals=0, step=1)
        self.hf_color = ColorButton("#555555")
        self.hf_margin = SpinBox(4, 144, 24, suffix=" pt")
        row3.addWidget(Field("Size", self.hf_size))
        row3.addWidget(Field("Margin", self.hf_margin))
        row3.addWidget(Field("Colour", self.hf_color), 0)
        lay.addLayout(row3)
        lay.addWidget(Text("Fields: {n} {total} {date} {time} {filename} {title}", "caption", "text_3"))
        lay.addStretch(1)
        return w

    def _wire(self, root: QWidget) -> None:
        from zerofigure.components.controls import Slider as _S, SegmentedControl as _Seg, Toggle as _T
        from zerofigure.components.inputs import ComboBox as _C, DoubleSpinBox as _D, LineEdit as _L, SpinBox as _Sp
        for w in root.findChildren(QWidget):
            if isinstance(w, _L):
                w.textChanged.connect(self._schedule)
            elif isinstance(w, _S):
                w.valueChanged.connect(self._schedule)
            elif isinstance(w, _Seg):
                w.changed.connect(self._schedule)
            elif isinstance(w, _T):
                w.toggled.connect(self._schedule)
            elif isinstance(w, _C):
                w.currentIndexChanged.connect(self._schedule)
            elif isinstance(w, (_D, _Sp)):
                w.valueChanged.connect(self._schedule)
            elif isinstance(w, ColorButton):
                w.changed.connect(self._schedule)

    # ------------------------------------------------------------------ params
    def wm_params(self) -> dict:
        def place(prefix):
            return {"position": getattr(self, f"{prefix}_pos").currentData(),
                    "x": getattr(self, f"{prefix}_x").value() / 100.0, "y": getattr(self, f"{prefix}_y").value() / 100.0,
                    "layer": ["foreground", "background"][getattr(self, f"{prefix}_layer").current()],
                    "tile": getattr(self, f"{prefix}_tile").isChecked(), "tile_gap": float(getattr(self, f"{prefix}_gap").value())}
        p: dict = {"pages": self.pages.text().strip()}
        if self.t_on.isChecked() and self.t_text.text().strip():
            font = self.t_font_path if self.t_font.currentData() == "custom" and self.t_font_path else (
                self.t_font.currentData() if self.t_font.currentData() != "custom" else "helv")
            p["text"] = {"text": self.t_text.text(), "font": font, "size": self.t_size.value(), "color": self.t_color.color,
                         "opacity": self.t_opacity.value() / 100.0, "rotation": float(self.t_rot.value()), **place("t")}
        if self.i_on.isChecked() and self.i_path.text():
            p["image"] = {"path": self.i_path.text(), "scale": self.i_scale.value() / 100.0,
                          "opacity": self.i_opacity.value() / 100.0, "rotation": float(self.i_rot.value()), **place("i")}
        if self.n_on.isChecked():
            p["page_numbers"] = {"format": self.n_fmt.text() or "{n}", "position": self.n_pos.currentData(),
                                 "size": self.n_size.value(), "color": self.n_color.color, "font": "helv",
                                 "start": self.n_start.value(), "margin": float(self.n_margin.value())}
        common = {"size": self.hf_size.value(), "color": self.hf_color.color, "font": "helv",
                  "margin": float(self.hf_margin.value())}
        if self.h_on.isChecked():
            p["header"] = {"left": self.h_l.text(), "center": self.h_c.text(), "right": self.h_r.text(), **common}
        if self.f_on.isChecked():
            p["footer"] = {"left": self.f_l.text(), "center": self.f_c.text(), "right": self.f_r.text(), **common}
        return p

    def validate(self) -> str | None:
        p = self.wm_params()
        if not any(k in p for k in ("text", "image", "page_numbers", "header", "footer")):
            return "Enable at least one element: text, image, page numbers, header or footer."
        return None

    # ------------------------------------------------------------------ preview
    def on_files_changed(self) -> None:
        self.preview_page = 0
        self._schedule()

    def on_info(self, card, info: dict) -> None:
        self._schedule()

    def _step_page(self, d: int) -> None:
        files = self.files()
        if not files:
            return
        n = int(self.info_for(files[0]).get("pages") or 1)
        self.preview_page = max(0, min(n - 1, self.preview_page + d))
        self._schedule()

    def _schedule(self, *_):
        self._timer.start()

    def _render_preview(self) -> None:
        files = self.files()
        if not files:
            self.preview.canvas.set_image(None, "Add a PDF to preview")
            self.preview.label.setText("")
            return
        f = files[0]
        info = self.info_for(f)
        if info.get("needs_password") and not ctx().password_for(f):
            self.preview.canvas.set_image(None, "Password required")
            return
        n = int(info.get("pages") or 0)
        self.preview.label.setText(f"Page {self.preview_page + 1}" + (f" of {n}" if n else ""))
        self._seq += 1
        seq = self._seq
        self.preview.canvas.busy = True
        self.preview.canvas.update()
        dpr = render_dpr(self)
        params = {"input": f, "page": self.preview_page, "wm": self.wm_params(),
                  "width_px": int(min(1400, max(400, self.preview.canvas.width() * dpr)))}
        pw = ctx().password_for(f)
        if pw:
            params["password"] = pw

        def done(res: dict, seq=seq):
            try:
                if seq != self._seq:
                    return
                self.preview.canvas.busy = False
                png = (res.get("details") or {}).get("png")
                if res.get("status") == "success" and png:
                    img = QImage()
                    img.loadFromData(png, "PNG")
                    self.preview.canvas.set_image(img)
                else:
                    self.preview.canvas.set_image(None, res.get("message") or "Preview unavailable")
            except RuntimeError:
                pass
        ctx().renderer.call("watermark_preview", params, done)

    def make_tasks(self):
        files = self.files()
        wm = self.wm_params()
        outs = reserve_outputs([(f, self.out_picker.output_path(f, "watermark")) for f in files])
        return [self.task("watermark", dict(wm, input=f, output=o, **self.common_params(f)), f) for f, o in zip(files, outs)]
