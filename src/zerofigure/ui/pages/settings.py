"""Settings: appearance & motion, defaults, files, performance, OCR, Windows integration, privacy."""
from __future__ import annotations

import os
import shutil

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from zerofigure.app.context import ctx
from zerofigure.components.cards import Card, SettingRow
from zerofigure.components.controls import Button, SegmentedControl, Text, Toggle
from zerofigure.components.feedback import InlineAlert, confirm
from zerofigure.components.inputs import ComboBox, Field, LineEdit, SizeInput, SpinBox
from zerofigure.motion.engine import motion
from zerofigure.storage.settings import DEFAULTS
from zerofigure.ui.pages.base import Page, SectionCard

SUFFIX_LABELS = [("compress", "Compressed"), ("protect", "Protected"), ("unlock", "Unlocked"), ("redact", "Redacted"),
                 ("repair", "Repaired"), ("merge", "Merged"), ("organize", "Organised"), ("ocr", "OCR"),
                 ("watermark", "Watermarked"), ("metadata_clean", "Cleaned"), ("sign", "Signed"), ("pdfa", "PDF/A")]


class SettingsPage(Page):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, "Settings", "Preferences are stored locally. ZeroFigure has no telemetry.", "settings",
                         scroll=True)
        s = ctx().settings
        L = self.body_layout
        # ------------------------------------------------------------------ appearance
        a = SectionCard("Appearance & motion", icon="sun")
        self.theme_seg = SegmentedControl(["System", "Light", "Dark"], icons=["monitor", "sun", "moon"],
                                          current=["system", "light", "dark"].index(s.get("theme", "system")))
        self.theme_seg.changed.connect(lambda i: ctx().window.transition_theme(["system", "light", "dark"][i]))
        a.add(SettingRow("Theme", "Follow Windows or choose a theme.", self.theme_seg))
        self.motion_seg = SegmentedControl(["System", "Full", "Reduced", "Minimal"],
                                           current=["system", "full", "reduced", "minimal"].index(s.get("motion", "system")))
        self.motion_seg.changed.connect(self._motion)
        a.add(SettingRow("Motion", "Reduced removes movement but keeps progress feedback. System follows Windows "
                         "'Show animations'.", self.motion_seg))
        self.intro = Toggle(bool(s.get("show_splash", True)))
        self.intro.toggled.connect(lambda v: s.set("show_splash", v))
        a.add(SettingRow("Startup animation", "A brief, skippable logo animation over the ready workspace.", self.intro))
        L.addWidget(a)
        # ------------------------------------------------------------------ defaults
        d = SectionCard("Compression defaults", icon="compress")
        self.mode = ComboBox(["Strict lossless", "Visually lossless", "Balanced", "Maximum", "Target size", "Custom"],
                             data=["lossless", "visually_lossless", "balanced", "maximum", "target", "custom"])
        self.mode.set_by_data(s.get("default_mode", "balanced"))
        self.mode.currentIndexChanged.connect(lambda _i: s.set("default_mode", self.mode.currentData()))
        d.add(SettingRow("Default mode", "", self.mode))
        self.target = SizeInput(int(s.get("default_target_bytes", 10 * 1024 ** 2)))
        self.target.setFixedWidth(220)
        self.target.changed.connect(lambda b: s.set("default_target_bytes", b))
        d.add(SettingRow("Default target size", "", self.target))
        self.verify = ComboBox(["Quick", "Standard", "Thorough"], data=["quick", "standard", "thorough"])
        self.verify.set_by_data(s.get("verify_level", "standard"))
        self.verify.currentIndexChanged.connect(lambda _i: s.set("verify_level", self.verify.currentData()))
        d.add(SettingRow("Verification level", "Thorough renders every page at two resolutions.", self.verify))
        self.confirm_max = Toggle(bool(s.get("confirm_maximum_mode", True)))
        self.confirm_max.toggled.connect(lambda v: s.set("confirm_maximum_mode", v))
        d.add(SettingRow("Warn before maximum compression", "", self.confirm_max))
        L.addWidget(d)
        # ------------------------------------------------------------------ files
        f = SectionCard("Files & output", "Originals are never overwritten.", icon="folder")
        modes = ["original", "folder", "ask"]
        cur = s.get("save_mode", "") or ("folder" if s.get("output_dir") else "original")
        self.save_mode = SegmentedControl(["Same folder as original", "A folder I choose", "Ask every time"],
                                          small=True, current=modes.index(cur) if cur in modes else 0)
        self.save_mode.changed.connect(self._save_mode_changed)
        f.add(SettingRow("Where results are saved", "The default for every tool. Each tool's “Save to” control can "
                         "change it for that screen.", self.save_mode))
        row = QHBoxLayout()
        self.out_dir = LineEdit(s.get("output_dir", ""), "No folder chosen")
        self.out_dir.setReadOnly(True)
        pick = Button("Choose…", "folder", "secondary")
        pick.clicked.connect(self._pick_out)
        row.addWidget(self.out_dir, 1)
        row.addWidget(pick)
        self.out_dir_field = Field("Folder for results", QWidget())
        f.add(self.out_dir_field)
        f.add(layout=row)
        self._out_row = (self.out_dir, pick)
        self._save_mode_changed(self.save_mode.current(), store=False)
        self.pattern = LineEdit(s.get("naming_pattern", "{name}{suffix}"), "{name}{suffix}")
        self.pattern.editingFinished.connect(lambda: s.set("naming_pattern", self.pattern.text().strip() or "{name}{suffix}"))
        f.add(Field("File naming pattern", self.pattern, "{name} = original name, {suffix} = tool suffix below. "
                    "Existing files are never replaced - a number is appended instead."))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        self.suffix_edits = {}
        suffixes = s.get("suffixes") or {}
        for i, (key, label) in enumerate(SUFFIX_LABELS):
            e = LineEdit(suffixes.get(key, DEFAULTS["suffixes"].get(key, "")), "")
            e.editingFinished.connect(self._save_suffixes)
            self.suffix_edits[key] = e
            grid.addWidget(Text(label, "small", "text_2"), i // 3, (i % 3) * 2)
            grid.addWidget(e, i // 3, (i % 3) * 2 + 1)
        f.add(layout=grid)
        self.open_after = Toggle(bool(s.get("open_folder_after", False)))
        self.open_after.toggled.connect(lambda v: s.set("open_folder_after", v))
        f.add(SettingRow("Open the output folder when done", "", self.open_after))
        L.addWidget(f)
        # ------------------------------------------------------------------ performance
        p = SectionCard("Performance", "Documents are processed in isolated worker processes.", icon="cpu")
        from zerofigure.app import performance
        self.lite = Toggle(performance.is_lite())
        self.lite.toggled.connect(self._lite_changed)
        rec = " Recommended for this PC." if performance.is_low_end() else ""
        p.add(SettingRow("Lite mode", "For older or low-power PCs: no animations, one document at a time, no "
                         "background pre-loading and lighter previews. Every tool and every quality check stays the "
                         f"same. {performance.describe()}{rec}", self.lite))
        cpu = os.cpu_count() or 4
        self.workers = SpinBox(1, max(1, cpu), int(s.get("parallel_workers", 2)))
        self.workers.valueChanged.connect(lambda v: s.set("parallel_workers", v))
        self.workers_row = SettingRow("Parallel workers", f"Up to {cpu} on this PC. More workers use more memory.",
                                      self.workers)
        p.add(self.workers_row)
        self.workers.setEnabled(not performance.is_lite())
        self.mem = SpinBox(512, 65536, int(s.get("worker_memory_limit_mb", 4096)), suffix=" MB")
        self.mem.setSingleStep(512)
        self.mem.valueChanged.connect(lambda v: s.set("worker_memory_limit_mb", v))
        p.add(SettingRow("Memory limit per worker", "A document that needs more is stopped safely instead of "
                         "exhausting system memory. Applies to newly started workers.", self.mem))
        self.timeout = SpinBox(1, 1440, int(s.get("task_timeout_min", 60)), suffix=" min")
        self.timeout.valueChanged.connect(lambda v: s.set("task_timeout_min", v))
        p.add(SettingRow("Time limit per document", "", self.timeout))
        trow = QHBoxLayout()
        self.temp = LineEdit(s.get("temp_dir", ""), "Default (application data folder)")
        self.temp.setReadOnly(True)
        tp = Button("Choose…", "folder", "secondary")
        tp.clicked.connect(self._pick_temp)
        tr = Button("Reset", None, "ghost")
        tr.clicked.connect(lambda: (s.set("temp_dir", ""), self.temp.setText("")))
        trow.addWidget(self.temp, 1)
        trow.addWidget(tp)
        trow.addWidget(tr)
        p.add(Field("Temporary files location (applies after restart)", QWidget()))
        p.add(layout=trow)
        L.addWidget(p)
        # ------------------------------------------------------------------ OCR
        o = SectionCard("OCR languages", "Language packs are Tesseract .traineddata files. Nothing is downloaded "
                        "automatically.", icon="language")
        self.lang_label = Text("", "small", "text", wrap=True)
        o.add(self.lang_label)
        orow = QHBoxLayout()
        add = Button("Install language pack…", "plus", "secondary")
        add.clicked.connect(self._add_lang)
        get = Button("Where to get packs", "external", "ghost")
        get.clicked.connect(self._lang_source)
        orow.addWidget(add)
        orow.addWidget(get)
        orow.addStretch(1)
        o.add(layout=orow)
        L.addWidget(o)
        self._refresh_langs()
        # ------------------------------------------------------------------ Windows
        if os.name == "nt":
            w = SectionCard("Windows integration", "Optional, per-user and fully reversible. No administrator rights "
                            "needed.", icon="context-menu")
            from zerofigure.app import integration
            self.ctxmenu = Toggle(integration.context_menu_registered())
            self.ctxmenu.toggled.connect(self._ctx_menu)
            w.add(SettingRow("Explorer context menu", "Adds Compress / Protect / Open with ZeroFigure to PDF files.",
                             self.ctxmenu))
            self.openwith = Toggle(integration.open_with_registered())
            self.openwith.toggled.connect(self._open_with)
            w.add(SettingRow("Show in 'Open with'", "Makes ZeroFigure available for PDFs. Your default PDF app is not "
                             "changed.", self.openwith))
            dr = QHBoxLayout()
            dflt = Button("Choose default PDF app…", "external", "ghost")
            dflt.clicked.connect(integration.open_default_apps_settings)
            dr.addWidget(dflt)
            dr.addStretch(1)
            w.add(layout=dr)
        else:
            # macOS: Finder "Open With" comes from the app bundle; Linux: from the .desktop file
            w = SectionCard("Desktop integration", "ZeroFigure appears in the “Open With” menu for PDF files. "
                            "Your default PDF app is not changed.", icon="context-menu")
        self.notif = Toggle(bool(s.get("notifications", True)))
        self.notif.toggled.connect(lambda v: s.set("notifications", v))
        w.add(SettingRow("Completion notifications", "Notify when a job finishes while ZeroFigure is in the background.",
                         self.notif))
        L.addWidget(w)
        # ------------------------------------------------------------------ privacy
        pr = SectionCard("Privacy", icon="shield-check")
        pr.add(InlineAlert("No telemetry, no accounts, no uploads",
                           "ZeroFigure makes no network requests for document processing. Worker processes have "
                           "network access disabled.", "success"))
        self.hist = Toggle(bool(s.get("history_enabled", True)))
        self.hist.toggled.connect(lambda v: s.set("history_enabled", v))
        pr.add(SettingRow("Processing history", "Used for dashboard statistics.", self.hist))
        self.paths = Toggle(bool(s.get("history_store_paths", True)))
        self.paths.toggled.connect(lambda v: s.set("history_store_paths", v))
        pr.add(SettingRow("Remember full file paths in history", "", self.paths))
        prow = QHBoxLayout()
        ch = Button("Clear history", "trash", "ghost")
        ch.clicked.connect(lambda: confirm(self.window(), "Clear history?", "Dashboard statistics will be reset.",
                                           confirm_text="Clear", danger=True, icon="trash",
                                           on_result=lambda ok: ok and (ctx().history.clear(),
                                                                        ctx().toast("History cleared", "", "success"))))
        cc = Button("Clear preview cache", "trash", "ghost")
        cc.clicked.connect(lambda: (ctx().renderer.clear_cache(), ctx().toast("Preview cache cleared", "", "success")))
        cp = Button("Forget session passwords", "key", "ghost")
        cp.clicked.connect(lambda: (ctx().passwords.clear(), ctx().toast("Session passwords forgotten", "", "success")))
        for b in (ch, cc, cp):
            prow.addWidget(b)
        prow.addStretch(1)
        pr.add(layout=prow)
        L.addWidget(pr)
        # ------------------------------------------------------------------ reset
        r = SectionCard("Reset", icon="retry")
        rb = Button("Reset all settings", "retry", "danger")
        rb.clicked.connect(self._reset)
        rrow = QHBoxLayout()
        rrow.addWidget(Text("Restores defaults. History and your files are not affected.", "small", "text_2"))
        rrow.addStretch(1)
        rrow.addWidget(rb)
        r.add(layout=rrow)
        L.addWidget(r)
        L.addStretch(1)

    def on_enter(self, **kwargs) -> None:
        self._refresh_langs()

    def _motion(self, i: int) -> None:
        val = ["system", "full", "reduced", "minimal"][i]
        ctx().settings.set("motion", val)
        motion().configure(val)
        if motion().lite and val != "minimal":
            ctx().toast("Lite mode keeps animations off", "Turn Lite mode off under Performance to use this "
                        "motion setting.", "info")

    def _lite_changed(self, on: bool) -> None:
        from zerofigure.app import performance
        ctx().settings.set("lite_mode", bool(on))
        performance.apply(on, ctx().jobs)
        try:
            ctx().renderer.cache_budget = (48 if on else 160) * 1024 * 1024
        except Exception:
            pass
        self.workers.setEnabled(not on)
        ctx().toast("Lite mode on" if on else "Lite mode off",
                    "Animations are off and documents are processed one at a time." if on else
                    "Animations and parallel processing are back.", "success")

    def _pick_out(self) -> None:
        d = QFileDialog.getExistingDirectory(self.window(), "Folder for results")
        if d:
            ctx().settings.set("output_dir", d)
            self.out_dir.setText(d)
            if self.save_mode.current() != 1:
                self.save_mode.set_current(1, emit=True)

    def _save_mode_changed(self, i: int, store: bool = True) -> None:
        mode = ["original", "folder", "ask"][i]
        if mode == "folder" and not ctx().settings.get("output_dir"):
            if store:
                self._pick_out()
            if not ctx().settings.get("output_dir"):
                self.save_mode.set_current(0, animate=False)
                mode = "original"
        if store:
            ctx().settings.set("save_mode", mode)
        for w in (*self._out_row, self.out_dir_field):
            w.setVisible(mode == "folder")

    def _pick_temp(self) -> None:
        d = QFileDialog.getExistingDirectory(self.window(), "Temporary files folder")
        if d:
            ctx().settings.set("temp_dir", d)
            self.temp.setText(d)

    def _save_suffixes(self) -> None:
        from zerofigure.security.paths import safe_filename
        sfx = dict(DEFAULTS["suffixes"])
        for k, e in self.suffix_edits.items():
            v = e.text().strip()
            sfx[k] = safe_filename(v, default="") if v else ""
        ctx().settings.set("suffixes", sfx)

    def _refresh_langs(self) -> None:
        try:
            from zerofigure.ocr.engine import available_languages, tesseract_info
            langs = [l for l in available_languages() if l != "osd"]
            info = tesseract_info()
            ver = f"Tesseract {info.get('version', '')}" if info else "Tesseract not found"
            self.lang_label.setText(f"{ver} · installed: {', '.join(langs) if langs else 'none'}")
        except Exception as exc:
            self.lang_label.setText(f"OCR engine unavailable ({exc})")

    def _add_lang(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self.window(), "Choose .traineddata files", "",
                                                "Tesseract language data (*.traineddata)")
        if not files:
            return
        from zerofigure.app.paths import user_tessdata_dir
        from zerofigure.security.paths import safe_filename
        dest = user_tessdata_dir()
        n = 0
        for f in files:
            name = safe_filename(os.path.basename(f))
            if not name.endswith(".traineddata") or os.path.getsize(f) < 1024:
                continue
            shutil.copy2(f, dest / name)
            n += 1
        self._refresh_langs()
        ctx().toast(f"{n} language pack(s) installed", str(dest), "success" if n else "warning")

    def _lang_source(self) -> None:
        from zerofigure.components.feedback import Modal
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        url = "https://github.com/tesseract-ocr/tessdata_fast"
        m = Modal(self.window(), "Tesseract language packs",
                  message=f"Official language data is published by the Tesseract project at {url}. Download the "
                          "<lang>.traineddata files you need in your browser, then use 'Install language pack…'. "
                          "Opening the link starts your web browser; ZeroFigure itself never downloads anything.",
                  icon="language", buttons=[("Close", "ghost", "reject"), ("Open in browser", "primary", "accept")])
        m.finished.connect(lambda role: role == "accept" and QDesktopServices.openUrl(QUrl(url)))
        m.open()

    def _ctx_menu(self, on: bool) -> None:
        from zerofigure.app import integration
        try:
            integration.register_context_menu() if on else integration.unregister_context_menu()
            ctx().toast("Context menu " + ("added" if on else "removed"), "", "success")
        except Exception as exc:
            ctx().toast("Could not change Explorer integration", str(exc)[:160], "error")

    def _open_with(self, on: bool) -> None:
        from zerofigure.app import integration
        try:
            integration.register_open_with() if on else integration.unregister_open_with()
            ctx().toast("'Open with' entry " + ("added" if on else "removed"), "", "success")
        except Exception as exc:
            ctx().toast("Could not change Explorer integration", str(exc)[:160], "error")

    def _reset(self) -> None:
        def go(ok):
            if not ok:
                return
            ctx().settings.reset()
            ctx().window.transition_theme("system")
            motion().configure("system")
            ctx().toast("Settings reset", "Some changes apply when screens are reopened.", "success")
        confirm(self.window(), "Reset all settings?", "Preferences return to their defaults.", confirm_text="Reset",
                danger=True, icon="retry", on_result=go)


Card, QVBoxLayout, Qt  # noqa
