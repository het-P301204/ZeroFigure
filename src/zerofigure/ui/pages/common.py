"""Option panels shared by several tools (compression settings, password protection)."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from zerofigure.app.context import ctx
from zerofigure.components.cards import ExpandablePanel, PresetCard, SettingRow
from zerofigure.components.controls import Button, CheckBox, SegmentedControl, Slider, Text, Toggle
from zerofigure.components.feedback import InlineAlert
from zerofigure.components.inputs import ComboBox, Field, PasswordField, SizeInput, SpinBox
from zerofigure.motion.engine import fade_in
from zerofigure.utils.fmt import human_size


def copy_secret(text: str, clear_after_ms: int = 60_000) -> None:
    """Copy a password without it reaching Windows clipboard history (Win+V) or the cloud clipboard,
    and clear it again after a minute if it is still there."""
    from PySide6.QtCore import QMimeData, QTimer
    md = QMimeData()
    md.setText(text)
    zero = (0).to_bytes(4, "little")   # DWORD 0
    for fmt, value in (("ExcludeClipboardContentFromMonitorProcessing", b"\x00"),
                       ("CanIncludeInClipboardHistory", zero), ("CanUploadToCloudClipboard", zero)):
        md.setData(f'application/x-qt-windows-mime;value="{fmt}"', value)
    cb = QGuiApplication.clipboard()
    cb.setMimeData(md)

    def _clear() -> None:
        try:
            if cb.text() == text:
                cb.clear()
        except Exception:
            pass
    QTimer.singleShot(clear_after_ms, _clear)

MODES = [
    ("lossless", "Strict lossless", "Structural optimisation only. Pixels, text and fonts stay identical.", "diamond", "Exact", "success"),
    ("visually_lossless", "Visually lossless", "Re-encodes oversized images at high quality (~300 dpi).", "eye", "", ""),
    ("balanced", "Balanced", "Good readability at a much smaller size (~150 dpi).", "balance", "Popular", "accent"),
    ("maximum", "Maximum", "Smallest output; visible quality loss is likely (~100 dpi).", "minimize-2", "", ""),
    ("target", "Target size", "Highest quality that fits under a size limit.", "target", "", ""),
    ("custom", "Custom", "Choose DPI, quality, colour and structure options.", "tune", "", ""),
]
TARGET_PRESETS = [("100 KB", 100 * 1024), ("500 KB", 500 * 1024), ("1 MB", 1024 ** 2), ("2 MB", 2 * 1024 ** 2),
                  ("5 MB", 5 * 1024 ** 2), ("10 MB", 10 * 1024 ** 2), ("20 MB", 20 * 1024 ** 2), ("Custom", 0)]


class CompressionOptions(QWidget):
    changed = Signal()

    def __init__(self, parent: QWidget | None = None, *, show_target: bool = True):
        super().__init__(parent)
        s = ctx().settings
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        lay.addWidget(Text("Compression mode", "section", "text"))
        grid = QGridLayout()
        grid.setSpacing(10)
        self.grid = grid
        self._grid_cols = 2
        self.cards: dict[str, PresetCard] = {}
        modes = [m for m in MODES if show_target or m[0] != "target"]
        for i, (key, title, desc, icon, tag, tag_kind) in enumerate(modes):
            c = PresetCard(title, desc, icon, tag=tag, tag_kind=tag_kind or "neutral")
            c.selected.connect(lambda k=key: self.set_mode(k))
            self.cards[key] = c
            grid.addWidget(c, i // 2, i % 2)
        lay.addLayout(grid)
        self.note = InlineAlert("", "", "info")
        lay.addWidget(self.note)
        # --- target size
        self.target_panel = QWidget()
        tl = QVBoxLayout(self.target_panel)
        tl.setContentsMargins(0, 4, 0, 0)
        tl.setSpacing(12)
        tl.addWidget(Text("Maximum output size", "body_medium", "text"))
        self.target_seg = SegmentedControl([t for t, _ in TARGET_PRESETS], small=True, expand=True)
        tl.addWidget(self.target_seg)
        self.target_custom = SizeInput(int(s.get("default_target_bytes", 10 * 1024 ** 2)))
        tl.addWidget(self.target_custom)
        self.allow_lossy = SettingRow("Allow lossy image optimisation",
                                      "Starts lossless; only if needed, reduces image quality down to your limits.",
                                      Toggle(True))
        tl.addWidget(self.allow_lossy)
        self.min_quality = Slider(10, 95, 40, step=5)
        self.min_q_label = Text("", "small", "text_2", tabular=True)
        mq = QHBoxLayout()
        mq.addWidget(Text("Minimum image quality", "small", "text"))
        mq.addStretch(1)
        mq.addWidget(self.min_q_label)
        tl.addLayout(mq)
        tl.addWidget(self.min_quality)
        self.min_dpi = SpinBox(36, 300, 72, suffix=" dpi")
        tl.addWidget(Field("Minimum image resolution", self.min_dpi,
                           "Images are never downsampled below this resolution."))
        lay.addWidget(self.target_panel)
        # --- custom
        self.custom_panel = QWidget()
        cl = QVBoxLayout(self.custom_panel)
        cl.setContentsMargins(0, 4, 0, 0)
        cl.setSpacing(12)
        self.downsample = Toggle(True)
        cl.addWidget(SettingRow("Downsample images", "Reduce images above the target resolution.", self.downsample))
        self.dpi = Slider(72, 600, 150, step=6, ticks=[96, 150, 200, 300])
        self.dpi_label = Text("", "small", "text_2", tabular=True)
        r1 = QHBoxLayout()
        r1.addWidget(Text("Target resolution", "small", "text"))
        r1.addStretch(1)
        r1.addWidget(self.dpi_label)
        cl.addLayout(r1)
        cl.addWidget(self.dpi)
        self.quality = Slider(10, 100, 75, step=1)
        self.q_label = Text("", "small", "text_2", tabular=True)
        r2 = QHBoxLayout()
        r2.addWidget(Text("Image quality (JPEG)", "small", "text"))
        r2.addStretch(1)
        r2.addWidget(self.q_label)
        cl.addLayout(r2)
        cl.addWidget(self.quality)
        self.color = SegmentedControl(["Preserve colour", "Grayscale"], small=True, expand=True)
        cl.addWidget(self.color)
        self.fmt = ComboBox(["Automatic (photos → JPEG, graphics lossless)", "Always JPEG", "Keep original format"],
                            data=["auto", "jpeg", "keep"])
        cl.addWidget(Field("Image format", self.fmt))
        adv = ExpandablePanel("Structure & compatibility", subtitle="Streams, objects, fonts and PDF version")
        self.t_streams = CheckBox("Recompress streams (lossless)", True)
        self.t_objstm = CheckBox("Generate object streams", True)
        self.t_dupes = CheckBox("Remove duplicate objects", True)
        self.t_unused = CheckBox("Remove unused objects", True)
        self.t_thumbs = CheckBox("Remove embedded page thumbnails", True)
        self.t_fonts = CheckBox("Subset embedded fonts where safe", False)
        self.t_linear = CheckBox("Linearize (fast web view)", False)
        for w in (self.t_streams, self.t_objstm, self.t_dupes, self.t_unused, self.t_thumbs, self.t_fonts, self.t_linear):
            adv.body_lay.addWidget(w)
            w.toggled.connect(lambda _v: self.changed.emit())
        self.compat = ComboBox(["Keep original version", "PDF 1.4", "PDF 1.5", "PDF 1.6", "PDF 1.7", "PDF 2.0"],
                               data=["keep", "1.4", "1.5", "1.6", "1.7", "2.0"])
        adv.body_lay.addWidget(Field("Output PDF compatibility", self.compat))
        cl.addWidget(adv)
        lay.addWidget(self.custom_panel)
        # --- general
        self.strip_meta = Toggle(False)
        lay.addWidget(SettingRow("Remove metadata", "Author, title, XMP and other document properties.", self.strip_meta))
        lay.addWidget(Text("Quality verification", "body_medium", "text"))
        self.verify = SegmentedControl(["Quick", "Standard", "Thorough"], small=True, expand=True,
                                       current=["quick", "standard", "thorough"].index(s.get("verify_level", "standard")))
        lay.addWidget(self.verify)
        lay.addWidget(Text("Every output is re-opened and compared with the original (text, pages, links, bookmarks, "
                           "forms, fonts and rendered similarity) before it is saved.", "caption", "text_3", wrap=True))
        # wiring
        self.target_seg.changed.connect(self._target_changed)
        self.target_custom.changed.connect(lambda _b: self.changed.emit())
        self.min_quality.valueChanged.connect(self._labels)
        self.dpi.valueChanged.connect(self._labels)
        self.quality.valueChanged.connect(self._labels)
        self.downsample.toggled.connect(lambda v: (self.dpi.setEnabled(v), self.changed.emit()))
        self.allow_lossy.control.toggled.connect(lambda v: (self.min_quality.setEnabled(v), self.min_dpi.setEnabled(v)))
        for w in (self.quality, self.dpi, self.min_quality):
            w.released.connect(lambda _v: self.changed.emit())
        self.color.changed.connect(lambda _i: self.changed.emit())
        self.strip_meta.toggled.connect(lambda _v: self.changed.emit())
        default_t = int(s.get("default_target_bytes", 10 * 1024 ** 2))
        idx = next((i for i, (_, b) in enumerate(TARGET_PRESETS) if b == default_t), len(TARGET_PRESETS) - 1)
        self.target_seg.set_current(idx, animate=False)
        self._target_changed(idx, emit=False)
        self._labels()
        self.mode = ""
        default_mode = s.get("default_mode", "balanced")
        if default_mode not in self.cards:
            default_mode = "balanced"
        self.set_mode(default_mode, emit=False)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        cols = 1 if self.width() < 500 else 2
        if cols != self._grid_cols:
            self._grid_cols = cols
            for c in self.cards.values():
                self.grid.removeWidget(c)
                # single column: one-line descriptions fit, so cards can be compact
                c.setMinimumHeight(76 if cols == 1 else 100)
                c.setMaximumHeight(76 if cols == 1 else 100)
            for i, c in enumerate(self.cards.values()):
                self.grid.addWidget(c, i // cols, i % cols)

    def _labels(self, *_):
        self.min_q_label.setText(f"{self.min_quality.value()}")
        self.dpi_label.setText(f"{self.dpi.value()} dpi")
        self.q_label.setText(f"{self.quality.value()}")

    def _target_changed(self, i: int, emit: bool = True) -> None:
        self.target_custom.setVisible(TARGET_PRESETS[i][1] == 0)
        if emit:
            self.changed.emit()

    def set_mode(self, key: str, emit: bool = True) -> None:
        if key == self.mode:
            return
        self.mode = key
        for k, c in self.cards.items():
            c.setChecked(k == key)
        notes = {
            "lossless": ("Strict lossless", "No image is downsampled or re-encoded. Size reduction comes from "
                         "structure only, so savings vary (often 0-30%).", "info"),
            "visually_lossless": ("This mode may modify image data",
                                  "Images are re-encoded at high quality targeting no perceptible difference. "
                                  "Text and vector graphics are untouched.", "info"),
            "balanced": ("Images will be re-encoded", "Text, fonts and vector graphics are preserved exactly.", "info"),
            "maximum": ("Visible quality loss is likely", "Images are aggressively downsampled and compressed. "
                        "Use for drafts or upload limits, not archival copies.", "warning"),
            "target": ("Honest target sizing", "If the limit cannot be met within your quality limits, ZeroFigure "
                       "explains why and keeps the best permitted result.", "info"),
            "custom": ("Custom settings", "Lossy options are applied only to images; text is never altered.", "info"),
        }
        t, m, k = notes[key]
        self.note.set(t, m, k)
        for panel, visible in ((self.target_panel, key == "target"), (self.custom_panel, key == "custom")):
            if visible and not panel.isVisible():
                panel.setVisible(True)
                fade_in(panel, 200)
            elif not visible:
                panel.setVisible(False)
        if emit:
            self.changed.emit()

    def target_bytes(self) -> int:
        i = self.target_seg.current()
        b = TARGET_PRESETS[i][1]
        return b or self.target_custom.bytes()

    def params(self) -> dict:
        p: dict = {"mode": self.mode, "strip_metadata": self.strip_meta.isChecked(),
                   "verify": ["quick", "standard", "thorough"][self.verify.current()]}
        if self.mode == "target":
            p.update(target_bytes=self.target_bytes(), allow_lossy=self.allow_lossy.control.isChecked(),
                     min_quality=self.min_quality.value(), min_dpi=self.min_dpi.value())
        if self.mode == "custom":
            p["custom"] = {
                "image_dpi": self.dpi.value() if self.downsample.isChecked() else None,
                "jpeg_quality": self.quality.value(),
                "color": "grayscale" if self.color.current() == 1 else "preserve",
                "image_format": self.fmt.currentData(),
                "recompress_streams": self.t_streams.isChecked(), "object_streams": self.t_objstm.isChecked(),
                "remove_duplicates": self.t_dupes.isChecked(), "remove_unused": self.t_unused.isChecked(),
                "strip_metadata": self.strip_meta.isChecked(), "strip_thumbnails": self.t_thumbs.isChecked(),
                "subset_fonts": self.t_fonts.isChecked(), "compat_level": self.compat.currentData(),
                "linearize": self.t_linear.isChecked(),
            }
        return p

    def describe(self) -> str:
        title = next(t for k, t, *_ in MODES if k == self.mode)
        if self.mode == "target":
            return f"{title} · under {human_size(self.target_bytes())}"
        return title


class ProtectOptions(QWidget):
    """Open password, owner password and permissions (AES-256)."""

    def __init__(self, parent: QWidget | None = None, *, compact: bool = False):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.user = PasswordField("Open password", strength=True)
        self.confirm = PasswordField("Confirm open password")
        self.user_field = Field("Password to open the document", self.user)
        lay.addWidget(self.user_field)
        self.confirm_field = Field("Confirm password", self.confirm)
        lay.addWidget(self.confirm_field)
        gen_row = QHBoxLayout()
        gen = Button("Generate strong password", "sparkle", "ghost", small=True)
        gen.clicked.connect(self._generate)
        self.copy_btn = Button("Copy", "duplicate", "ghost", small=True)
        self.copy_btn.clicked.connect(self._copy)
        self.copy_btn.setVisible(False)
        gen_row.addWidget(gen)
        gen_row.addWidget(self.copy_btn)
        gen_row.addStretch(1)
        lay.addLayout(gen_row)
        self.owner = PasswordField("Owner (permissions) password - optional")
        lay.addWidget(Field("Owner password", self.owner, "Required to change permissions. A random one is used if empty."))
        perms = ExpandablePanel("Permissions", subtitle="What readers may do after opening", expanded=not compact)
        self.p_print = CheckBox("Allow printing", True)
        self.p_print_hi = CheckBox("Allow high-quality printing", True)
        self.p_copy = CheckBox("Allow copying text and images", True)
        self.p_modify = CheckBox("Allow editing", False)
        self.p_annot = CheckBox("Allow comments and annotations", True)
        self.p_forms = CheckBox("Allow filling forms", True)
        self.p_assemble = CheckBox("Allow page assembly (insert, rotate, delete)", False)
        self.p_access = CheckBox("Allow accessibility tools (screen readers)", True)
        for w in (self.p_print, self.p_print_hi, self.p_copy, self.p_modify, self.p_annot, self.p_forms,
                  self.p_assemble, self.p_access):
            perms.body_lay.addWidget(w)
        perms.body_lay.addWidget(InlineAlert(
            "Permissions are advisory", "PDF permission flags depend on the reader honouring them; they are not strong "
            "access control. The open password is what actually encrypts the content (AES-256).", "info"))
        lay.addWidget(perms)

    def _generate(self) -> None:
        try:
            from zerofigure.encryption.passwords import generate_password
            pw = generate_password(20, True)
        except Exception:
            import secrets
            import string
            alphabet = string.ascii_letters + string.digits + "-_.!@#%"
            pw = "".join(secrets.choice(alphabet) for _ in range(20))
        self.user.setText(pw)
        self.confirm.setText(pw)
        self.user.edit.setEchoMode(self.user.edit.EchoMode.Normal)
        self.user._refresh_icon()
        self.copy_btn.setVisible(True)

    def _copy(self) -> None:
        copy_secret(self.user.text())
        ctx().toast("Password copied", "Paste it into your password manager - the clipboard is cleared in "
                    "60 seconds and the password is kept out of clipboard history and cloud sync.", "success")

    def validate(self, require_user: bool = False) -> str | None:
        u, c = self.user.text(), self.confirm.text()
        self.confirm_field.set_error(None)
        if require_user and not u and not self.owner.text():
            return "Enter an open password (or at least an owner password)."
        if u != c:
            self.confirm_field.set_error("Passwords do not match")
            return "The open password and its confirmation do not match."
        if u and len(u) < 4:
            return "The open password is too short."
        return None

    def params(self) -> dict:
        return {"user_password": self.user.text(), "owner_password": self.owner.text(),
                "permissions": {"print": self.p_print.isChecked(), "print_high": self.p_print_hi.isChecked(),
                                "copy": self.p_copy.isChecked(), "modify": self.p_modify.isChecked(),
                                "annotate": self.p_annot.isChecked(), "forms": self.p_forms.isChecked(),
                                "assemble": self.p_assemble.isChecked(), "accessibility": self.p_access.isChecked()}}

    def clear(self) -> None:
        for f in (self.user, self.confirm, self.owner):
            f.clear()
        self.copy_btn.setVisible(False)


Qt  # noqa
