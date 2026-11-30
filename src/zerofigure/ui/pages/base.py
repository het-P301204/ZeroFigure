"""Page scaffolding shared by every screen.

* :class:`Page` - header (title, description) + content area.
* :class:`ToolPage` - the standard tool workflow: *input → options → processing → verified
  result*, with password prompting for encrypted inputs, digital-signature warnings,
  output-folder selection and keyboard access.  Most tools subclass it and only implement
  ``build_options`` and ``make_tasks``.
"""
from __future__ import annotations

import os
from typing import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout,
                               QWidget)

from zerofigure.app.context import ctx
from zerofigure.components.cards import Card, IconTile
from zerofigure.components.controls import Button, CheckBox, ElidedText, IconButton, Text
from zerofigure.components.feedback import InlineAlert, ask_password
from zerofigure.components.files import PDF_EXT, DropZone, FileCard, FileList
from zerofigure.motion.engine import fade_in
from zerofigure.themes.tokens import Motion, Space
from zerofigure.ui.nav import ALL, NavItem
from zerofigure.ui.processing import ProcessingView, ResultView
from zerofigure.workers.jobs import Task


class Page(QWidget):
    def __init__(self, parent: QWidget | None, title: str, subtitle: str = "", icon: str | None = None, *,
                 scroll: bool = False, header: bool = True):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(Space.PAGE, 22, Space.PAGE - 6, 18)
        outer.setSpacing(18)
        if header:
            hl = QHBoxLayout()
            hl.setSpacing(14)
            if icon:
                hl.addWidget(IconTile(icon, self, 40), 0, Qt.AlignmentFlag.AlignVCenter)
            tl = QVBoxLayout()
            tl.setSpacing(2)
            self.title_label = Text(title, "title", "text")
            tl.addWidget(self.title_label)
            if subtitle:
                self.subtitle_label = Text(subtitle, "body", "text_2", wrap=True)
                tl.addWidget(self.subtitle_label)
            hl.addLayout(tl, 1)
            self.header_actions = QHBoxLayout()
            self.header_actions.setSpacing(8)
            hl.addLayout(self.header_actions)
            outer.addLayout(hl)
        if scroll:
            sa = QScrollArea(self)
            sa.setWidgetResizable(True)
            # content is designed to reflow; if it ever cannot, scrolling beats silently clipping
            sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            self.body = QWidget()
            sa.setWidget(self.body)
            outer.addWidget(sa, 1)
        else:
            self.body = QWidget(self)
            outer.addWidget(self.body, 1)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 6 if scroll else 0, 0)
        self.body_layout.setSpacing(16)

    def on_enter(self, **kwargs) -> None:
        files = kwargs.get("files")
        if files and hasattr(self, "accept_files"):
            self.accept_files(files)


class BrokenPage(Page):
    def __init__(self, item: NavItem, exc: Exception, parent: QWidget | None = None):
        super().__init__(parent, item.label, item.description, item.icon)
        self.body_layout.addWidget(InlineAlert("This screen could not be loaded",
                                               f"{type(exc).__name__}: {exc}", "error"))
        self.body_layout.addStretch(1)


class SectionCard(Card):
    """Options card with a title and optional description."""

    def __init__(self, title: str, description: str = "", parent: QWidget | None = None, icon: str | None = None):
        super().__init__(parent, padding=18)
        self.lay.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(10)
        if icon:
            head.addWidget(IconTile(icon, self, 30), 0, Qt.AlignmentFlag.AlignTop)
        tl = QVBoxLayout()
        tl.setSpacing(2)
        tl.addWidget(Text(title, "card", "text"))
        if description:
            tl.addWidget(Text(description, "caption", "text_2", wrap=True))
        head.addLayout(tl, 1)
        self.lay.addLayout(head)

    def add(self, w: QWidget | None = None, layout=None) -> None:
        if w is not None:
            self.lay.addWidget(w)
        if layout is not None:
            self.lay.addLayout(layout)


SAVE_ORIGINAL, SAVE_FOLDER, SAVE_ASK = "original", "folder", "ask"


class _ClickText(ElidedText):
    def __init__(self, text: str, role: str, tone: str, on_click=None):
        super().__init__(text, role, tone, mode=Qt.TextElideMode.ElideMiddle)   # long folder paths keep both ends
        self._on_click = on_click
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, e):
        if self._on_click and e.button() == Qt.MouseButton.LeftButton:
            self._on_click()
        super().mousePressEvent(e)


class OutputFolderPicker(QWidget):
    """Where results are saved: next to the original (default), a chosen folder, or ask every time.

    In *ask* mode :meth:`prepare` opens a Save As dialog (one output file) or a folder chooser (several
    outputs) right before a job starts; cancelling it cancels the run. Originals are never overwritten:
    if the chosen name already exists, a numbered name is used and shown in the result.
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.icon = IconButton("folder", "Choose where results are saved", self, size=30, icon_size=16)
        self.icon.clicked.connect(self._menu)
        lay.addWidget(self.icon)
        self.label = _ClickText("", "small", "text_2", on_click=self._menu)
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lay.addWidget(self.label, 1)
        self.reset_btn = IconButton("close", "Save next to the original again", self, size=26, icon_size=13)
        self.reset_btn.clicked.connect(lambda: self.set_mode(SAVE_ORIGINAL))
        lay.addWidget(self.reset_btn)
        self.folder = ""
        self._run_folder: str | None = None
        self._run_file: str | None = None
        s = ctx().settings
        mode = s.get("save_mode", "") or (SAVE_FOLDER if s.get("output_dir") else SAVE_ORIGINAL)
        self.mode = SAVE_ORIGINAL
        self.folder = s.get("output_dir") or ""
        self.set_mode(mode if mode in (SAVE_ORIGINAL, SAVE_FOLDER, SAVE_ASK) else SAVE_ORIGINAL)

    # ------------------------------------------------------------------ choices
    def _menu(self) -> None:
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QMenu
        m = QMenu(self)
        a1 = m.addAction("Same folder as the original (default)")
        a2 = m.addAction("Choose a folder…")
        a3 = m.addAction("Ask me where to save, every time")
        for a, key in ((a1, SAVE_ORIGINAL), (a2, SAVE_FOLDER), (a3, SAVE_ASK)):
            a.setCheckable(True)
            a.setChecked(self.mode == key)
        chosen = m.exec(QCursor.pos())
        if chosen is a1:
            self.set_mode(SAVE_ORIGINAL)
        elif chosen is a2:
            self.choose()
        elif chosen is a3:
            self.set_mode(SAVE_ASK)

    def choose(self) -> None:
        d = QFileDialog.getExistingDirectory(self.window(), "Choose where results are saved",
                                             self.folder or os.path.expanduser("~"))
        if d:
            self.folder = d
            self.set_mode(SAVE_FOLDER)

    def set_folder(self, d: str) -> None:          # kept for callers that set a folder directly
        self.folder = d if d and os.path.isdir(d) else ""
        self.set_mode(SAVE_FOLDER if self.folder else SAVE_ORIGINAL)

    def set_mode(self, mode: str) -> None:
        if mode == SAVE_FOLDER and not (self.folder and os.path.isdir(self.folder)):
            mode = SAVE_ORIGINAL
        self.mode = mode
        text = {SAVE_ORIGINAL: "Save to: same folder as the original",
                SAVE_FOLDER: f"Save to: {self.folder}",
                SAVE_ASK: "Save to: ask me each time"}[mode]
        tip = {SAVE_ORIGINAL: "Results are saved next to each original file. Click to change.",
               SAVE_FOLDER: f"Results are saved in {self.folder}. Click to change.",
               SAVE_ASK: "You choose the file name and folder before each run. Click to change."}[mode]
        self.label.setText(text)
        self.label.setToolTip(tip)
        self.icon.setToolTip(tip)
        self.reset_btn.setVisible(mode != SAVE_ORIGINAL)

    # ------------------------------------------------------------------ per run
    def prepare(self, files: list[str], *, kind: str = "file", op: str = "compress", ext: str = ".pdf",
                proposed: str | None = None) -> bool:
        """Call right before building tasks. Returns False when the user cancelled the dialog."""
        self._run_folder = None
        self._run_file = None
        if self.mode != SAVE_ASK or not files:
            return True
        first = files[0]
        start_dir = os.path.dirname(os.path.abspath(first))
        if kind == "file" and (len(files) == 1 or proposed):
            suggestion = proposed or ctx().output_path(first, op, ext=ext, out_dir=start_dir)
            filt = {".pdf": "PDF document (*.pdf)", ".txt": "Text file (*.txt)"}.get(ext, f"*{ext}")
            path, _ = QFileDialog.getSaveFileName(self.window(), "Save as", suggestion, filt,
                                                  options=QFileDialog.Option.DontConfirmOverwrite)
            if not path:
                return False
            if not path.lower().endswith(ext):
                path += ext
            from zerofigure.security.paths import same_file
            if any(same_file(path, f) for f in files):
                ctx().toast("Choose a different name", "ZeroFigure never overwrites the original file.", "warning")
                return False
            self._run_file = path
            self._run_folder = os.path.dirname(path)
        else:
            d = QFileDialog.getExistingDirectory(self.window(), "Choose where to save the results", start_dir)
            if not d:
                return False
            self._run_folder = d
        return True

    def resolve(self, input_path: str) -> str:
        if self._run_folder:
            return self._run_folder
        if self.mode == SAVE_FOLDER and self.folder:
            return self.folder
        return os.path.dirname(os.path.abspath(input_path))

    def effective_folder(self) -> str:
        """The single chosen folder for this run, or '' when saving next to each original."""
        return self._run_folder or (self.folder if self.mode == SAVE_FOLDER else "")

    def output_path(self, input_path: str, op: str, ext: str = ".pdf") -> str:
        if self._run_file:
            return self._run_file
        return ctx().output_path(input_path, op, ext=ext, out_dir=self.resolve(input_path))

    def named_output(self, input_path: str, name: str) -> str:
        """Output for tools that name the result themselves (merge, images → PDF)."""
        from zerofigure.security.paths import unique_path
        if self._run_file:
            return self._run_file
        return str(unique_path(os.path.join(self.resolve(input_path), name)))


class ToolPage(Page):
    key = ""
    op_kind = "generic"
    exts: tuple[str, ...] = PDF_EXT
    multiple = True
    folders = True
    modifies = True           # warn about digital signatures
    reorderable = False
    run_label = "Run"
    run_icon = "arrow-right"
    headline_ok = "Done"
    single_column = False
    save_kind = "file"        # "folder" for tools that produce several files per input
    embedded = False          # True when hosted inside another page (no header, no outer margins)

    def __init__(self, parent: QWidget | None = None):
        item = ALL[self.key]
        super().__init__(parent, item.label, item.description, item.icon, header=not self.embedded)
        if self.embedded:
            self.layout().setContentsMargins(0, 0, 0, 0)
        self.item = item
        self.states = QStackedWidget(self.body)
        self.body_layout.addWidget(self.states, 1)
        # --- setup state
        self.setup = QWidget()
        sl = QVBoxLayout(self.setup)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(14)
        cols = QHBoxLayout()
        cols.setSpacing(18)
        self.cols = cols
        self.input_card = Card(self.setup, padding=16)
        self.input_card.lay.setSpacing(12)
        self.dropzone = DropZone(self.input_card, exts=self.exts, multiple=self.multiple, folders=self.folders)
        self.dropzone.files_dropped.connect(self.accept_files)
        self.input_card.lay.addWidget(self.dropzone, 1)
        self.file_list = FileList(self.input_card, reorderable=self.reorderable)
        self.file_list.changed.connect(self._on_list_changed)
        self.file_list.setVisible(False)
        self.input_card.lay.addWidget(self.file_list, 1)
        self.sig_alert = InlineAlert("Digitally signed document",
                                     "Modifying it will invalidate existing signatures. ZeroFigure never does this silently.",
                                     "warning", self.input_card)
        self.sig_allow = CheckBox("I understand - allow invalidating signatures", parent=self.input_card)
        self.sig_alert.setVisible(False)
        self.sig_allow.setVisible(False)
        self.input_card.lay.addWidget(self.sig_alert)
        self.input_card.lay.addWidget(self.sig_allow)
        cols.addWidget(self.input_card, 5)
        self.opts_scroll = QScrollArea(self.setup)
        self.opts_scroll.setWidgetResizable(True)
        self.opts_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        opts_inner = QWidget()
        self.opts = QVBoxLayout(opts_inner)
        self.opts.setContentsMargins(0, 0, 8, 0)
        self.opts.setSpacing(14)
        self.opts_scroll.setWidget(opts_inner)
        self.opts_scroll.setMinimumWidth(300)          # option cards wrap; leaves room for the file list
        cols.addWidget(self.opts_scroll, 4)
        sl.addLayout(cols, 1)
        # action bar
        self.action_bar = QWidget(self.setup)
        bar = QHBoxLayout(self.action_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(10)
        self.out_picker = OutputFolderPicker(self.action_bar)
        bar.addWidget(self.out_picker, 1)
        self.status_text = Text("", "small", "text_3")
        bar.addWidget(self.status_text)
        self.run_btn = Button(self.run_label, self.run_icon, "primary", icon_right=True)
        self.run_btn.clicked.connect(self.run)
        bar.addWidget(self.run_btn)
        sl.addWidget(self.action_bar)
        self.states.addWidget(self.setup)
        # --- processing & result states
        self.processing = ProcessingView(self.op_kind)
        self.states.addWidget(self.processing)
        self.result = ResultView(self.op_kind)
        self.result.anotherRequested.connect(self.reset)
        self.result.retryRequested.connect(self._retry)
        self.result.compareRequested.connect(lambda a, b: ctx().navigate("compare", a=a, b=b))
        self.states.addWidget(self.result)
        self.job = None
        self.infos: dict[str, dict] = {}
        self.build_options()
        self.opts.addStretch(1)
        self._update_run_state()

    # ------------------------------------------------------------------ to override
    def build_options(self) -> None:
        pass

    def make_tasks(self) -> list[Task] | None:
        return None

    def job_title(self) -> str:
        n = len(self.files())
        return self.item.label + (f" - {n} files" if n > 1 else "")

    def validate(self) -> str | None:
        """Return an error message to block running, or None."""
        return None

    # ------------------------------------------------------------------ files
    def files(self) -> list[str]:
        return self.file_list.paths()

    def browse(self) -> None:
        if self.states.currentWidget() is self.setup:
            self.dropzone.browse()

    def accept_files(self, paths: list[str]) -> None:
        if self.states.currentWidget() is not self.setup:
            if self.job is not None and not self.job.is_finished:
                ctx().toast("Please wait for the current operation to finish", severity="info")
                return
            self.reset()
        from zerofigure.components.files import collect_files
        files = collect_files(paths, self.exts, recursive=self.folders)
        if not files:
            self.dropzone.show_error("No supported files were found.")
            return
        if not self.multiple:
            self.file_list.clear()
            files = files[:1]
        self.file_list.add_files(files, on_card=self._inspect_card)

    def _inspect_card(self, card: FileCard) -> None:
        if not card.path.lower().endswith(".pdf"):
            return
        path = card.path

        def done(info: dict, card=card):
            try:
                self.infos[os.path.normcase(path)] = info
                card.set_info(info)
                if info.get("needs_password"):
                    self._prompt_password(card)
                self._update_signature_alert()
                self.on_info(card, info)
                self._update_run_state()
            except RuntimeError:
                pass
        ctx().renderer.doc_info(path, done, ctx().password_for(path))

    def _prompt_password(self, card: FileCard) -> None:
        name = os.path.basename(card.path)

        def got(pw: str | None):
            if not pw:
                card.set_status("failed", text="Locked")
                return
            def check(info: dict):
                if info.get("needs_password"):
                    ctx().toast("Incorrect password", f"The password for {name} was not accepted.", "error")
                    card.set_status("failed", text="Locked")
                else:
                    ctx().remember_password(card.path, pw)
                    self.infos[os.path.normcase(card.path)] = info
                    card.set_info(info)
                    card.set_status(None)
                    card.thumb.load(card.path, 0, pw)
                    self._update_signature_alert()
                    self.on_info(card, info)
                self._update_run_state()
            ctx().renderer.doc_info(card.path, check, pw)
        ask_password(self.window(), "Password required", f"“{name}” is encrypted. Enter its password to use it. "
                     "The password is kept in memory for this session only.", got)

    def on_info(self, card: FileCard, info: dict) -> None:
        """Hook: document info arrived for a file."""

    def info_for(self, path: str) -> dict:
        return self.infos.get(os.path.normcase(path), {})

    def _update_signature_alert(self) -> None:
        signed = self.modifies and any(self.info_for(p).get("signatures") for p in self.files())
        self.sig_alert.setVisible(bool(signed))
        self.sig_allow.setVisible(bool(signed))

    def _on_list_changed(self) -> None:
        has = bool(self.file_list.cards)
        self.dropzone.set_compact(has)
        self.input_card.lay.setStretchFactor(self.dropzone, 0 if has else 1)
        self.file_list.setVisible(has)
        self._update_signature_alert()
        self._update_run_state()
        self.on_files_changed()

    def on_files_changed(self) -> None:
        pass

    def _update_run_state(self) -> None:
        files = self.files()
        locked = [p for p in files if self.info_for(p).get("needs_password") and not ctx().password_for(p)]
        self.run_btn.setEnabled(bool(files) and not locked)
        if locked:
            self.status_text.setText(f"{len(locked)} file(s) need a password")
        elif files:
            self.status_text.setText(f"{len(files)} file{'s' if len(files) != 1 else ''} ready")
        else:
            self.status_text.setText("")

    # ------------------------------------------------------------------ run
    def common_params(self, path: str) -> dict:
        p: dict = {}
        pw = ctx().password_for(path)
        if pw:
            p["password"] = pw
        if self.sig_allow.isVisible() and self.sig_allow.isChecked():
            p["allow_signature_invalidation"] = True
        return p

    def run(self) -> None:
        if not self.files() and self.exts:
            self.dropzone.show_error("Add a file first.")
            return
        if self.sig_alert.isVisible() and not self.sig_allow.isChecked():
            ctx().toast("Signed document", "Tick the confirmation to allow invalidating existing signatures, "
                        "or remove the signed file.", "warning")
            return
        err = self.validate()
        if err:
            ctx().toast("Check the options", err, "warning")
            return
        kind, ext, proposed = self.save_spec()
        if not self.out_picker.prepare(self.files(), kind=kind, op=self.key, ext=ext, proposed=proposed):
            return                                    # the user cancelled "Save as"
        tasks = self.make_tasks()
        if not tasks:
            return
        self.start_job(tasks)

    def save_spec(self) -> tuple[str, str, str | None]:
        """(kind, extension, proposed path) for "ask where to save": kind 'file' = one output per input,
        'folder' = the tool writes several files."""
        return self.save_kind, ".pdf", None

    def start_job(self, tasks: list[Task], title: str | None = None) -> None:
        job = ctx().jobs.submit(title or self.job_title(), self.key, tasks)
        self.job = job
        self.processing.bind(job, self.processing_title())
        self._show_state(self.processing)
        job.finished.connect(lambda j=job: self._finished(j))

    def processing_title(self) -> str:
        return f"{self.item.label}…"

    def _finished(self, job) -> None:
        if job is not self.job:
            return
        self.result.show_job(job, headline_ok=self.headline_ok)
        QTimer.singleShot(120 if job.count("success", "warning") else 0, lambda: self._show_state(self.result))
        self.on_job_finished(job)
        if ctx().settings.get("open_folder_after") and job.count("success", "warning"):
            from zerofigure.utils.winshell import reveal
            outs = [o["path"] for r in job.results() for o in (r.get("outputs") or [])]
            if outs:
                reveal(outs[0])

    def on_job_finished(self, job) -> None:
        pass

    def _retry(self) -> None:
        if self.job is not None and self.job.retry_failed():
            self.processing.bind(self.job, self.processing_title())
            self._show_state(self.processing)
            self.job.finished.connect(lambda j=self.job: self._finished(j))

    def _show_state(self, w: QWidget) -> None:
        if self.states.currentWidget() is w:
            return
        self.states.setCurrentWidget(w)
        fade_in(w, Motion.SCREEN)

    def reset(self) -> None:
        self.job = None
        self.processing.graphic.reset()
        self._show_state(self.setup)
        self.file_list.clear()
        self.infos.clear()

    def task(self, op: str, params: dict, path: str | None = None, label: str = "") -> Task:
        return Task(op=op, params=params, label=label or (os.path.basename(path) if path else ""), input_path=path)


def reserve_outputs(pairs: list[tuple[str, str]]) -> list[str]:
    """Given (input, proposed_output) pairs, make outputs unique within the batch and on disk."""
    from zerofigure.security.paths import unique_path
    used: set[str] = set()
    out = []
    for _src, proposed in pairs:
        p = unique_path(proposed)
        stem, ext = os.path.splitext(str(p))
        n = 2
        while os.path.normcase(str(p)) in used:
            p = unique_path(f"{stem} ({n}){ext}")
            n += 1
        used.add(os.path.normcase(str(p)))
        out.append(str(p))
    return out


def field_row(*widgets: QWidget, spacing: int = 10) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(spacing)
    for w in widgets:
        row.addWidget(w, 1)
    return row


Callable  # noqa
