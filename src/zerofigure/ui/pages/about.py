"""About ZeroFigure: version, philosophy, privacy statement, components and licences."""
from __future__ import annotations

import platform
import sys

from PySide6.QtCore import QRectF, Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from zerofigure import TAGLINE, __version__
from zerofigure.app.paths import resource_root
from zerofigure.components.base import painter
from zerofigure.components.brand import paint_mark
from zerofigure.components.cards import Card
from zerofigure.components.controls import Button, Text
from zerofigure.themes.theme import theme
from zerofigure.ui.pages.base import Page
from zerofigure.utils.winshell import open_path


class _Mark(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(88, 88)
        theme().changed.connect(self.update)

    def paintEvent(self, _):
        p = painter(self)
        paint_mark(p, QRectF(self.rect()), tile=True, mark=theme().p.accent)


def versions() -> list[tuple[str, str]]:
    out = [("ZeroFigure", __version__), ("Python", platform.python_version())]
    try:
        import PySide6
        from PySide6.QtCore import qVersion
        out.append(("Qt / PySide6", f"{qVersion()} / {PySide6.__version__}"))
    except Exception:
        pass
    try:
        import pymupdf
        out.append(("MuPDF / PyMuPDF", f"{pymupdf.mupdf_version} / {pymupdf.VersionBind}"))
    except Exception:
        pass
    try:
        import pikepdf
        out.append(("QPDF / pikepdf", f"{pikepdf.__libqpdf_version__} / {pikepdf.__version__}"))
    except Exception:
        pass
    try:
        from importlib.metadata import version
        out.append(("pyHanko", version("pyhanko")))
    except Exception:
        pass
    try:
        from zerofigure.ocr.engine import tesseract_info
        info = tesseract_info()
        out.append(("Tesseract OCR", info.get("version", "found") if info else "not available"))
    except Exception:
        pass
    out.append(("Platform", f"{platform.system()} {platform.release()} ({platform.machine()})"))
    return out


LEGAL_DOCS = (("Privacy policy", "PRIVACY_POLICY.md"), ("Terms of use", "TERMS_OF_USE.md"),
              ("Security", "SECURITY.md"), ("Licence (AGPL-3.0)", "LICENSE"),
              ("Third-party notices", "THIRD_PARTY_NOTICES.md"), ("User guide", "USER_GUIDE.md"))


def show_document(window: QWidget, title: str, filename: str) -> None:
    """Show a bundled document inside the app (read-only, links are not followed: nothing goes online)."""
    from PySide6.QtWidgets import QTextBrowser
    from zerofigure.components.feedback import Modal
    path = resource_root() / filename
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = f"{filename} could not be found in this installation."
    view = QTextBrowser()
    view.setOpenLinks(False)
    view.setOpenExternalLinks(False)
    view.setMinimumSize(640, 420)
    if filename.lower().endswith(".md"):
        view.setMarkdown(text)
    else:
        view.setPlainText(text)
    Modal(window, title, view, buttons=[("Close", "primary", "accept")], width=720).open()


class AboutPage(Page):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, "About ZeroFigure", TAGLINE, "about", scroll=True)
        hero = Card(padding=24)
        hl = QHBoxLayout()
        hl.setSpacing(22)
        hl.addWidget(_Mark())
        tl = QVBoxLayout()
        tl.setSpacing(4)
        tl.addWidget(Text("ZeroFigure", "display", "text"))
        tl.addWidget(Text(TAGLINE, "body", "text_2"))
        tl.addWidget(Text("A private, offline workspace for compressing, optimising and securing PDF documents.",
                          "body", "text_2", wrap=True))
        tl.addSpacing(4)
        from zerofigure.components.madeby import MadeBy
        tl.addWidget(MadeBy("body_medium", "accent_fg"))
        hl.addLayout(tl, 1)
        hero.lay.addLayout(hl)
        self.body_layout.addWidget(hero)
        story = Card(padding=20)
        story.lay.addWidget(Text("Why ZeroFigure exists", "card", "text"))
        story.lay.addWidget(Text(
            "I didn't feel safe uploading contracts, IDs and other private documents to online PDF tools just to "
            "make them smaller. Most of those services keep a copy on someone else's server, want an account or a "
            "subscription, and limit how much you can do. ZeroFigure does the same work entirely on your own "
            "computer, so the document never leaves it. - Het", "body", "text_2", wrap=True))
        self.body_layout.addWidget(story)
        priv = Card(padding=20)
        priv.lay.addWidget(Text("Privacy commitment", "card", "text"))
        for line in ("All document processing happens on this computer. Nothing is uploaded.",
                     "No accounts, subscriptions, advertisements, telemetry or usage limits.",
                     "Documents are parsed in isolated worker processes that cannot open network connections.",
                     "Originals are never overwritten; outputs are verified before they are saved.",
                     "Passwords are never written to disk, logs or history."):
            priv.lay.addWidget(Text("•  " + line, "body", "text_2", wrap=True))
        self.body_layout.addWidget(priv)
        legal = Card(padding=20)
        legal.lay.addWidget(Text("Legal", "card", "text"))
        legal.lay.addWidget(Text(
            "ZeroFigure is free software under the GNU Affero General Public License v3.0. It is provided as is, "
            "without warranty. Read the documents below in the app; nothing is fetched from the internet.",
            "body", "text_2", wrap=True))
        from zerofigure.components.flow import FlowLayout
        links = QWidget()
        brow = FlowLayout(links, spacing=6)          # wraps onto a second line on narrow windows
        for label, fname in LEGAL_DOCS:
            b = Button(label, "file", "ghost", small=True)
            b.clicked.connect(lambda _=False, t=label, f=fname: show_document(self.window(), t, f))
            brow.addWidget(b)
        legal.lay.addWidget(links)
        self.body_layout.addWidget(legal)
        # version and component details are kept out of the way until asked for
        from zerofigure.components.cards import ExpandablePanel
        tech = ExpandablePanel("Technical details", subtitle="Version and bundled components")
        g = QGridLayout()
        g.setHorizontalSpacing(16)
        g.setVerticalSpacing(5)
        for i, (k, v) in enumerate(versions()):
            g.addWidget(Text(k, "small", "text_2"), i, 0)
            g.addWidget(Text(v, "small", "text", selectable=True, tabular=True), i, 1)
        g.setColumnStretch(1, 1)
        tech.body_lay.addLayout(g)
        self.body_layout.addWidget(tech)
        self.body_layout.addStretch(1)


sys, Qt  # noqa
