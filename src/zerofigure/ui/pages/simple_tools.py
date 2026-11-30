"""Tool screens built on the standard ToolPage workflow."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from zerofigure.app.context import ctx
from zerofigure.components.cards import ExpandablePanel, SettingRow
from zerofigure.components.controls import (Badge, Button, CheckBox, RadioGroup, SegmentedControl, Slider, Text,
                                            Toggle)
from zerofigure.components.feedback import InlineAlert
from zerofigure.components.files import IMAGE_EXT, OFFICE_EXT, PDF_EXT
from zerofigure.components.inputs import ComboBox, DoubleSpinBox, Field, LineEdit, PasswordField, SizeInput, SpinBox
from zerofigure.ui.pages.base import SectionCard, ToolPage, reserve_outputs
from zerofigure.ui.pages.common import CompressionOptions, ProtectOptions
from zerofigure.utils.fmt import human_size


# ====================================================================================== merge
class MergePage(ToolPage):
    key = "merge"
    op_kind = "merge"
    reorderable = True
    run_label = "Merge"
    run_icon = "merge"
    headline_ok = "Documents merged"

    def save_spec(self):
        from zerofigure.security.paths import safe_filename
        files = self.files()
        name = safe_filename(self.name.text().strip() or "merged")
        name += "" if name.lower().endswith(".pdf") else ".pdf"
        return "file", ".pdf", os.path.join(os.path.dirname(os.path.abspath(files[0])), name) if files else None

    def build_options(self) -> None:
        c = SectionCard("Order & pages", "Drag files to reorder. Optionally pick a page range per file.", icon="list")
        self.ranges_box = QVBoxLayout()
        self.ranges_box.setSpacing(8)
        c.add(layout=self.ranges_box)
        self.ranges_hint = Text("Add at least two PDFs.", "caption", "text_3")
        c.add(self.ranges_hint)
        self.opts.addWidget(c)
        o = SectionCard("Output", icon="file")
        self.name = LineEdit("merged", "Output file name")
        o.add(Field("File name", self.name))
        self.keep_bm = CheckBox("Keep each document's bookmarks", True)
        self.file_bm = CheckBox("Add a bookmark for each source file", True)
        o.add(self.keep_bm)
        o.add(self.file_bm)
        self.opts.addWidget(o)
        p = ExpandablePanel("Compress after merging", subtitle="Run compression on the merged document")
        self.do_compress = Toggle(False)
        p.body_lay.addWidget(SettingRow("Compress the merged file", "", self.do_compress))
        self.comp = CompressionOptions(show_target=True)
        self.comp.setEnabled(False)
        self.do_compress.toggled.connect(self.comp.setEnabled)
        p.body_lay.addWidget(self.comp)
        self.opts.addWidget(p)
        q = ExpandablePanel("Protect after merging", subtitle="AES-256 encryption is applied last")
        self.do_protect = Toggle(False)
        q.body_lay.addWidget(SettingRow("Encrypt the merged file", "", self.do_protect))
        self.prot = ProtectOptions(compact=True)
        self.prot.setEnabled(False)
        self.do_protect.toggled.connect(self.prot.setEnabled)
        q.body_lay.addWidget(self.prot)
        self.opts.addWidget(q)
        self.range_edits: dict[str, LineEdit] = {}

    def on_files_changed(self) -> None:
        while self.ranges_box.count():
            item = self.ranges_box.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        old = {k: e.text() for k, e in self.range_edits.items()}
        self.range_edits = {}
        for i, f in enumerate(self.files()):
            row = QWidget()
            hl = QHBoxLayout(row)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(8)
            hl.addWidget(Badge(str(i + 1), "accent"))
            t = Text(os.path.basename(f), "small", "text")
            t.setMinimumWidth(80)
            hl.addWidget(t, 1)
            e = LineEdit(old.get(f, ""), "All pages")
            e.setFixedWidth(130)
            e.setToolTip("Page ranges, e.g. 1-3, 5, 8-")
            hl.addWidget(e)
            self.range_edits[f] = e
            self.ranges_box.addWidget(row)
        self.ranges_hint.setVisible(len(self.files()) < 2)
        if self.files() and self.name.text() in ("", "merged"):
            self.name.setText(os.path.splitext(os.path.basename(self.files()[0]))[0] + "_merged")

    def validate(self) -> str | None:
        if len(self.files()) < 2:
            return "Add at least two PDFs to merge."
        if self.do_protect.isChecked():
            return self.prot.validate(require_user=True)
        if not self.name.text().strip():
            return "Enter an output file name."
        return None

    def make_tasks(self):
        files = self.files()
        from zerofigure.security.paths import safe_filename, unique_path
        name = safe_filename(self.name.text().strip() or "merged")
        if not name.lower().endswith(".pdf"):
            name += ".pdf"
        out = self.out_picker.named_output(files[0], name)
        inputs = []
        allow_sig = False
        for f in files:
            item = {"path": f, "pages": self.range_edits.get(f).text().strip() if f in self.range_edits else ""}
            pw = ctx().password_for(f)
            if pw:
                item["password"] = pw
            inputs.append(item)
            allow_sig = allow_sig or self.common_params(f).get("allow_signature_invalidation", False)
        params = {"inputs": inputs, "output": out, "keep_bookmarks": self.keep_bm.isChecked(),
                  "file_bookmarks": self.file_bm.isChecked(),
                  "compress": self.comp.params() if self.do_compress.isChecked() else None,
                  "protect": self.prot.params() if self.do_protect.isChecked() else None}
        if allow_sig:
            params["allow_signature_invalidation"] = True
        return [self.task("merge", params, files[0], label=f"{len(files)} documents")]


# ====================================================================================== split
class SplitPage(ToolPage):
    key = "split"
    op_kind = "split"
    multiple = False
    run_label = "Split"
    run_icon = "split"
    headline_ok = "Document split"
    save_kind = "folder"
    METHODS = [("ranges", "By page ranges", "Each range becomes a file, e.g. 1-3; 4-8; 9-"),
               ("every_n", "Every N pages", "Fixed-size chunks"),
               ("extract", "Extract pages", "Selected pages into one file"),
               ("odd", "Odd pages", "Pages 1, 3, 5 …"),
               ("even", "Even pages", "Pages 2, 4, 6 …"),
               ("each_page", "Each page", "One file per page"),
               ("bookmarks", "By bookmarks", "Split at chapter bookmarks"),
               ("max_size", "By file size", "Parts no larger than a size limit")]

    def build_options(self) -> None:
        c = SectionCard("Split method", icon="split")
        self.method = RadioGroup([(t, d) for _, t, d in self.METHODS])
        self.method.changed.connect(self._method_changed)
        c.add(self.method)
        self.opts.addWidget(c)
        p = SectionCard("Parameters", icon="tune")
        self.ranges = LineEdit("", "1-3; 4-8; 9-")
        self.f_ranges = Field("Page ranges (separate files with ;)", self.ranges)
        self.n = SpinBox(1, 100000, 5, suffix=" pages")
        self.f_n = Field("Pages per file", self.n)
        self.pages = LineEdit("", "1, 3, 5-7")
        self.f_pages = Field("Pages to extract", self.pages)
        self.level = SpinBox(1, 6, 1)
        self.f_level = Field("Bookmark level", self.level)
        self.size = SizeInput(5 * 1024 * 1024)
        self.f_size = Field("Maximum size per part", self.size, "Every part's real size is measured and verified.")
        for w in (self.f_ranges, self.f_n, self.f_pages, self.f_level, self.f_size):
            p.add(w)
        self.naming = LineEdit("{name}_part{n}", "")
        p.add(Field("Output naming", self.naming, "Placeholders: {name} {n} {start} {end} {title}"))
        self.opts.addWidget(p)
        self._method_changed(0)

    def _method_changed(self, i: int) -> None:
        m = self.METHODS[i][0]
        self.f_ranges.setVisible(m == "ranges")
        self.f_n.setVisible(m == "every_n")
        self.f_pages.setVisible(m == "extract")
        self.f_level.setVisible(m == "bookmarks")
        self.f_size.setVisible(m == "max_size")

    def validate(self) -> str | None:
        m = self.METHODS[self.method.current()][0]
        if m == "ranges" and not self.ranges.text().strip():
            return "Enter at least one page range."
        if m == "extract" and not self.pages.text().strip():
            return "Enter the pages to extract."
        return None

    def make_tasks(self):
        f = self.files()[0]
        m = self.METHODS[self.method.current()][0]
        base = os.path.splitext(os.path.basename(f))[0]
        from zerofigure.security.paths import safe_filename, unique_path
        out_dir = str(unique_path(os.path.join(self.out_picker.resolve(f), safe_filename(base + "_split"))))
        params = {"input": f, "out_dir": out_dir, "method": m, "ranges": self.ranges.text(), "n": self.n.value(),
                  "pages": self.pages.text(), "max_bytes": self.size.bytes(), "bookmark_level": self.level.value(),
                  "naming": self.naming.text().strip() or "{name}_part{n}", **self.common_params(f)}
        return [self.task("split", params, f)]


# ====================================================================================== convert
class ConvertPage(ToolPage):
    key = "convert"
    op_kind = "generic"
    exts = PDF_EXT + IMAGE_EXT + OFFICE_EXT
    run_label = "Convert"
    run_icon = "convert"
    headline_ok = "Conversion complete"
    modifies = False
    MODES = [("images_to_pdf", "Images → PDF"), ("pdf_to_images", "PDF → Images"), ("pdf_to_text", "PDF → Text"),
             ("extract_images", "Extract images"), ("office_to_pdf", "Office → PDF")]

    def build_options(self) -> None:
        c = SectionCard("Conversion", icon="convert")
        self.mode = SegmentedControl([t for _, t in self.MODES[:4]] + ["Office"], small=True, expand=True)
        self.mode.changed.connect(self._mode_changed)
        c.add(self.mode)
        self.mode_hint = Text("", "caption", "text_2", wrap=True)
        c.add(self.mode_hint)
        self.opts.addWidget(c)
        # images -> pdf
        self.p_img = SectionCard("Page layout", icon="image")
        self.page_size = ComboBox(["Fit to image", "A4", "Letter", "Legal", "A3", "A5"],
                                  data=["fit", "A4", "Letter", "Legal", "A3", "A5"])
        self.orient = ComboBox(["Automatic", "Portrait", "Landscape"], data=["auto", "portrait", "landscape"])
        self.margin = DoubleSpinBox(0, 50, 0, suffix=" mm", decimals=1, step=1)
        self.fit = ComboBox(["Fit inside page", "Fill page (crop)", "Stretch"], data=["contain", "cover", "stretch"])
        self.bg = ComboBox(["White", "Light gray", "Black"], data=["#FFFFFF", "#F2F2F2", "#000000"])
        self.keep_jpeg = Toggle(True)
        self.img_quality = Slider(30, 100, 90)
        for w in (Field("Page size", self.page_size), Field("Orientation", self.orient), Field("Margins", self.margin),
                  Field("Image placement", self.fit), Field("Background", self.bg)):
            self.p_img.add(w)
        self.p_img.add(SettingRow("Keep original image data", "No re-encoding when possible (lossless).",
                                  self.keep_jpeg))
        self.p_img.add(Field("JPEG quality when re-encoding", self.img_quality))
        self.keep_jpeg.toggled.connect(lambda v: self.img_quality.setEnabled(not v))
        self.img_quality.setEnabled(False)
        self.name = LineEdit("images", "Output file name")
        self.p_img.add(Field("Output name", self.name))
        self.opts.addWidget(self.p_img)
        # pdf -> images
        self.p_rast = SectionCard("Image output", icon="image")
        self.fmt = SegmentedControl(["JPG", "PNG", "TIFF"], small=True, expand=True)
        self.dpi = SpinBox(36, 1200, 150, suffix=" dpi")
        self.quality = Slider(30, 100, 90)
        self.pages = LineEdit("", "All pages")
        self.multi_tiff = CheckBox("Single multi-page TIFF", False)
        for w in (self.fmt, Field("Resolution", self.dpi), Field("JPEG quality", self.quality),
                  Field("Pages", self.pages), self.multi_tiff):
            self.p_rast.add(w)
        self.opts.addWidget(self.p_rast)
        # text
        self.p_text = SectionCard("Text output", icon="text")
        self.layout_mode = CheckBox("Preserve layout", False)
        self.seps = CheckBox("Insert page separators", True)
        self.t_pages = LineEdit("", "All pages")
        for w in (self.layout_mode, self.seps, Field("Pages", self.t_pages)):
            self.p_text.add(w)
        self.opts.addWidget(self.p_text)
        # extract
        self.p_ext = SectionCard("Embedded images", icon="image")
        self.min_w = SpinBox(1, 10000, 32, suffix=" px")
        self.dedupe = CheckBox("Skip duplicates", True)
        self.as_png = CheckBox("Save everything as PNG (otherwise original format)", False)
        for w in (Field("Ignore images narrower/shorter than", self.min_w), self.dedupe, self.as_png):
            self.p_ext.add(w)
        self.opts.addWidget(self.p_ext)
        # office
        self.p_off = SectionCard("Office documents", icon="file")
        self.office_status = InlineAlert("", "", "info")
        self.p_off.add(self.office_status)
        self.opts.addWidget(self.p_off)
        self._mode_changed(0)

    def _mode_changed(self, i: int) -> None:
        key = self.MODES[i][0]
        hints = {"images_to_pdf": "JPG, PNG, TIFF (multi-page), BMP, WebP and GIF become pages of one PDF.",
                 "pdf_to_images": "Each page is rendered to an image file.",
                 "pdf_to_text": "Extracts the text layer. Scanned pages need OCR first.",
                 "extract_images": "Saves the images embedded in the PDF without re-rendering.",
                 "office_to_pdf": "Uses a locally installed LibreOffice. Formatting may differ from the original application."}
        self.mode_hint.setText(hints[key])
        self.p_img.setVisible(key == "images_to_pdf")
        self.p_rast.setVisible(key == "pdf_to_images")
        self.p_text.setVisible(key == "pdf_to_text")
        self.p_ext.setVisible(key == "extract_images")
        self.p_off.setVisible(key == "office_to_pdf")
        if key == "office_to_pdf":
            try:
                from zerofigure.pdf_tools.convert import find_office_converter
                found = find_office_converter()
            except Exception:
                found = None
            if found:
                self.office_status.set("LibreOffice found", found, "success")
            else:
                self.office_status.set("No local converter found",
                                       "Install LibreOffice to convert Word, Excel and PowerPoint files offline.", "warning")
        self.dropzone.exts = {"images_to_pdf": IMAGE_EXT, "office_to_pdf": OFFICE_EXT}.get(key, PDF_EXT)
        self.exts = self.dropzone.exts

    def current_mode(self) -> str:
        return self.MODES[self.mode.current()][0]

    def accept_files(self, paths: list[str]) -> None:
        if paths and all(os.path.splitext(p)[1].lower() in IMAGE_EXT for p in paths if os.path.isfile(p)):
            if self.current_mode() != "images_to_pdf":
                self.mode.set_current(0, emit=True)
        super().accept_files(paths)

    def make_tasks(self):
        files = self.files()
        mode = self.current_mode()
        from zerofigure.security.paths import safe_filename, unique_path
        if mode == "images_to_pdf":
            name = safe_filename(self.name.text().strip() or "images")
            name += "" if name.lower().endswith(".pdf") else ".pdf"
            out = self.out_picker.named_output(files[0], name)
            params = {"inputs": files, "output": out, "page_size": self.page_size.currentData(),
                      "orientation": self.orient.currentData(), "margin_mm": self.margin.value(),
                      "background": self.bg.currentData(), "fit": self.fit.currentData(),
                      "jpeg_quality": None if self.keep_jpeg.isChecked() else self.img_quality.value()}
            return [self.task("images_to_pdf", params, files[0], label=f"{len(files)} images")]
        tasks = []
        for f in files:
            base = os.path.splitext(os.path.basename(f))[0]
            folder = self.out_picker.resolve(f)
            common = self.common_params(f)
            if mode == "pdf_to_images":
                out_dir = str(unique_path(os.path.join(folder, safe_filename(base + "_images"))))
                params = {"input": f, "out_dir": out_dir, "format": ["jpg", "png", "tiff"][self.fmt.current()],
                          "dpi": self.dpi.value(), "jpeg_quality": self.quality.value(), "pages": self.pages.text(),
                          "multipage_tiff": self.multi_tiff.isChecked(), "naming": "{name}_page{n}", **common}
            elif mode == "pdf_to_text":
                out = self.out_picker.output_path(f, "convert", ext=".txt")
                params = {"input": f, "output": out, "pages": self.t_pages.text(), "layout": self.layout_mode.isChecked(),
                          "page_separators": self.seps.isChecked(), **common}
            elif mode == "extract_images":
                out_dir = str(unique_path(os.path.join(folder, safe_filename(base + "_extracted_images"))))
                params = {"input": f, "out_dir": out_dir, "min_width": self.min_w.value(), "min_height": self.min_w.value(),
                          "dedupe": self.dedupe.isChecked(), "format": "png" if self.as_png.isChecked() else "original", **common}
            else:
                out = self.out_picker.output_path(f, "convert")
                params = {"input": f, "output": out}
            tasks.append(self.task(mode, params, f))
        return tasks

    def save_spec(self):
        mode = self.current_mode()
        files = self.files()
        if mode == "images_to_pdf" and files:
            from zerofigure.security.paths import safe_filename
            name = safe_filename(self.name.text().strip() or "images")
            name += "" if name.lower().endswith(".pdf") else ".pdf"
            return "file", ".pdf", os.path.join(os.path.dirname(os.path.abspath(files[0])), name)
        if mode == "pdf_to_text":
            return "file", ".txt", None
        if mode == "office_to_pdf":
            return "file", ".pdf", None
        return "folder", ".pdf", None


# ====================================================================================== OCR
class OcrPage(ToolPage):
    key = "ocr"
    op_kind = "ocr"
    exts = PDF_EXT + IMAGE_EXT
    run_label = "Recognise text"
    run_icon = "ocr"
    headline_ok = "Searchable PDF created"

    def build_options(self) -> None:
        c = SectionCard("Languages", "Recognition runs fully offline with Tesseract.", icon="language")
        self.lang_box = QVBoxLayout()
        self.lang_box.setSpacing(4)
        c.add(layout=self.lang_box)
        self.lang_note = Text("", "caption", "text_3", wrap=True)
        c.add(self.lang_note)
        add = Button("Add language pack…", "plus", "ghost", small=True)
        add.clicked.connect(lambda: ctx().navigate("settings", section="ocr"))
        c.add(add)
        self.opts.addWidget(c)
        p = SectionCard("Recognition", icon="ocr")
        self.pages = LineEdit("", "All pages")
        p.add(Field("Pages", self.pages))
        self.dpi = SegmentedControl(["200 dpi", "300 dpi", "400 dpi"], small=True, expand=True, current=1)
        p.add(Field("Scan resolution", self.dpi))
        self.skip = Toggle(True)
        p.add(SettingRow("Skip pages that already have text", "", self.skip))
        self.rotate = Toggle(True)
        p.add(SettingRow("Detect page rotation", "Uses orientation detection per page.", self.rotate))
        self.deskew = Toggle(True)
        p.add(SettingRow("Deskew", "Straightens tilted scans for recognition; page appearance is unchanged.", self.deskew))
        self.opts.addWidget(p)
        pre = ExpandablePanel("Image preprocessing", subtitle="Applied to the recognition image only")
        self.gray = CheckBox("Grayscale", True)
        self.contrast = CheckBox("Enhance contrast", True)
        self.denoise = CheckBox("Reduce noise", False)
        self.binarize = CheckBox("Binarize (black & white)", False)
        for w in (self.gray, self.contrast, self.denoise, self.binarize):
            pre.body_lay.addWidget(w)
        self.opts.addWidget(pre)
        self.txt = CheckBox("Also export recognised text (.txt)", False)
        self.opts.addWidget(self.txt)
        self.lang_checks: dict[str, CheckBox] = {}
        self._load_languages()

    def _load_languages(self) -> None:
        try:
            from zerofigure.ocr.engine import available_languages, tesseract_info
            langs = available_languages()
            info = tesseract_info()
        except Exception as exc:
            langs, info = [], None
            self.lang_note.setText(f"OCR engine unavailable: {exc}")
        chosen = set(ctx().settings.get("ocr_languages", ["eng"]))
        names = {"eng": "English", "deu": "German", "fra": "French", "spa": "Spanish", "ita": "Italian", "por": "Portuguese",
                 "nld": "Dutch", "hin": "Hindi", "chi_sim": "Chinese (Simplified)", "jpn": "Japanese", "rus": "Russian",
                 "ara": "Arabic", "kor": "Korean", "pol": "Polish", "tur": "Turkish", "osd": "Orientation detection"}
        for code in langs:
            if code == "osd":
                continue
            cb = CheckBox(f"{names.get(code, code)}  ({code})", code in chosen)
            self.lang_checks[code] = cb
            self.lang_box.addWidget(cb)
        if info:
            self.lang_note.setText(f"Tesseract {info.get('version', '')} · {len(self.lang_checks)} language pack(s) installed")
        elif not self.lang_note.text():
            self.lang_note.setText("Tesseract was not found. OCR is unavailable in this installation.")
            self.run_btn.setEnabled(False)

    def validate(self) -> str | None:
        if not any(c.isChecked() for c in self.lang_checks.values()):
            return "Select at least one language."
        return None

    def make_tasks(self):
        langs = [k for k, c in self.lang_checks.items() if c.isChecked()]
        ctx().settings.set("ocr_languages", langs)
        files = self.files()
        outs = reserve_outputs([(f, self.out_picker.output_path(f, "ocr")) for f in files])
        tasks = []
        for f, out in zip(files, outs):
            params = {"input": f, "output": out, "languages": langs, "pages": self.pages.text(),
                      "dpi": [200, 300, 400][self.dpi.current()], "deskew": self.deskew.isChecked(),
                      "auto_rotate": self.rotate.isChecked(), "skip_text_pages": self.skip.isChecked(),
                      "preprocess": {"grayscale": self.gray.isChecked(), "contrast": self.contrast.isChecked(),
                                     "denoise": self.denoise.isChecked(), "binarize": self.binarize.isChecked()},
                      "text_output": os.path.splitext(out)[0] + ".txt" if self.txt.isChecked() else None,
                      **self.common_params(f)}
            tasks.append(self.task("ocr", params, f))
        return tasks


# ====================================================================================== repair
class RepairPage(ToolPage):
    key = "repair"
    op_kind = "generic"
    run_label = "Repair"
    run_icon = "repair"
    headline_ok = "Repair finished"
    modifies = False

    def build_options(self) -> None:
        c = SectionCard("How repair works", icon="repair")
        c.add(Text("ZeroFigure analyses the document structure (cross-reference tables, object references and "
                   "streams) and tries several recovery strategies in order. The original file is never modified, "
                   "and partial recovery is reported honestly.", "body", "text_2", wrap=True))
        self.opts.addWidget(c)

    def _inspect_card(self, card) -> None:  # damaged files may not open: don't prompt for passwords eagerly
        super()._inspect_card(card)

    def make_tasks(self):
        files = self.files()
        outs = reserve_outputs([(f, self.out_picker.output_path(f, "repair")) for f in files])
        return [self.task("repair", {"input": f, "output": o, **self.common_params(f)}, f) for f, o in zip(files, outs)]


# ====================================================================================== protect
class ProtectPage(ToolPage):
    key = "protect"
    op_kind = "protect"
    run_label = "Protect"
    run_icon = "protect"
    headline_ok = "Document encrypted"

    def build_options(self) -> None:
        c = SectionCard("Encryption", "AES-256 (PDF 2.0 / revision 6). Passwords are never stored or logged.",
                        icon="protect")
        self.prot = ProtectOptions()
        c.add(self.prot)
        self.opts.addWidget(c)
        p = ExpandablePanel("Compress before encrypting", subtitle="Compression must run first to be effective")
        self.do_compress = Toggle(False)
        p.body_lay.addWidget(SettingRow("Compress as well", "", self.do_compress))
        self.comp = CompressionOptions(show_target=False)
        self.comp.setEnabled(False)
        self.do_compress.toggled.connect(self.comp.setEnabled)
        p.body_lay.addWidget(self.comp)
        self.opts.addWidget(p)

    def validate(self) -> str | None:
        return self.prot.validate(require_user=True)

    def make_tasks(self):
        files = self.files()
        outs = reserve_outputs([(f, self.out_picker.output_path(f, "protect")) for f in files])
        prot = self.prot.params()
        comp = self.comp.params() if self.do_compress.isChecked() else None
        return [self.task("protect", {"input": f, "output": o, **prot, "compress": comp, **self.common_params(f)}, f)
                for f, o in zip(files, outs)]

    def on_job_finished(self, job) -> None:
        if job.count("success", "warning"):
            self.prot.clear()


# ====================================================================================== unlock
class UnlockPage(ToolPage):
    key = "unlock"
    op_kind = "protect"
    run_label = "Unlock"
    run_icon = "unlock"
    headline_ok = "Encryption removed"
    modifies = False

    def build_options(self) -> None:
        c = SectionCard("Password", "Unlocking requires the document's password. ZeroFigure does not crack, guess or "
                        "bypass encryption.", icon="key")
        self.pw = PasswordField("Document password")
        c.add(Field("Password (used for files without a saved session password)", self.pw))
        self.opts.addWidget(c)

    def _prompt_password(self, card) -> None:  # passwords are entered in the options panel instead
        card.set_status("warning", text="Encrypted")

    def _update_run_state(self) -> None:
        super()._update_run_state()
        if self.files():
            self.run_btn.setEnabled(True)

    def validate(self) -> str | None:
        missing = [f for f in self.files() if not (ctx().password_for(f) or self.pw.text())]
        if missing:
            return "Enter the document password."
        return None

    def make_tasks(self):
        files = self.files()
        outs = reserve_outputs([(f, self.out_picker.output_path(f, "unlock")) for f in files])
        return [self.task("unlock", {"input": f, "output": o, "password": ctx().password_for(f) or self.pw.text()}, f)
                for f, o in zip(files, outs)]

    def on_job_finished(self, job) -> None:
        self.pw.clear()


# ====================================================================================== PDF/A
class PdfaPage(ToolPage):
    key = "pdfa"
    op_kind = "generic"
    run_label = "Convert to PDF/A"
    run_icon = "pdfa"
    headline_ok = "PDF/A conversion finished"

    def build_options(self) -> None:
        c = SectionCard("Conformance level", icon="pdfa")
        self.level = RadioGroup([("PDF/A-2b", "Recommended for most archives (ISO 19005-2)"),
                                 ("PDF/A-3b", "Like 2b, allows embedded files of any type"),
                                 ("PDF/A-1b", "Oldest profile, no transparency")])
        c.add(self.level)
        self.opts.addWidget(c)
        self.opts.addWidget(InlineAlert(
            "Compliance is claimed only when validated",
            "ZeroFigure converts the structure (colour profile, XMP, fonts, actions) and runs an internal pre-flight. "
            "Full ISO conformance is claimed only if a local veraPDF validator confirms it.", "info"))

    def make_tasks(self):
        files = self.files()
        lvl = ["2b", "3b", "1b"][self.level.current()]
        outs = reserve_outputs([(f, self.out_picker.output_path(f, "pdfa")) for f in files])
        return [self.task("pdfa", {"input": f, "output": o, "level": lvl, **self.common_params(f)}, f)
                for f, o in zip(files, outs)]


Qt, human_size, Badge  # noqa
