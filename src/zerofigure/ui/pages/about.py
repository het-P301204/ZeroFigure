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
        tl.addWidget(Text(f"Version {__version__} · {TAGLINE}", "body", "text_2"))
        tl.addWidget(Text("A private, offline workspace for compressing, optimising and securing PDF documents.",
                          "body", "text_2", wrap=True))
        hl.addLayout(tl, 1)
        hero.lay.addLayout(hl)
        self.body_layout.addWidget(hero)
        row = QHBoxLayout()
        row.setSpacing(16)
        priv = Card(padding=20)
        priv.lay.addWidget(Text("Privacy commitment", "card", "text"))
        for line in ("All document processing happens on this computer.",
                     "No accounts, subscriptions, advertisements or usage limits.",
                     "No telemetry. Worker processes cannot open network connections.",
                     "Originals are never overwritten; outputs are verified before saving.",
                     "Passwords are never written to disk, logs or history."):
            priv.lay.addWidget(Text("•  " + line, "body", "text_2", wrap=True))
        priv.lay.addStretch(1)
        row.addWidget(priv, 1)
        comp = Card(padding=20)
        comp.lay.addWidget(Text("Components", "card", "text"))
        g = QGridLayout()
        g.setHorizontalSpacing(16)
        g.setVerticalSpacing(5)
        for i, (k, v) in enumerate(versions()):
            g.addWidget(Text(k, "small", "text_2"), i, 0)
            g.addWidget(Text(v, "small", "text", selectable=True, tabular=True), i, 1)
        comp.lay.addLayout(g)
        comp.lay.addStretch(1)
        row.addWidget(comp, 1)
        self.body_layout.addLayout(row)
        lic = Card(padding=20)
        lic.lay.addWidget(Text("Licences", "card", "text"))
        lic.lay.addWidget(Text(
            "ZeroFigure is free software licensed under the GNU Affero General Public License v3.0 (it builds on "
            "MuPDF/PyMuPDF, which is AGPL-licensed). The complete source code is distributed with the application. "
            "Third-party components and their licences — Qt/PySide6 (LGPL-3.0), QPDF (Apache-2.0), pikepdf (MPL-2.0), "
            "pyHanko (MIT), Tesseract (Apache-2.0), NumPy and Pillow — are listed in THIRD_PARTY_NOTICES.", "body",
            "text_2", wrap=True))
        brow = QHBoxLayout()
        for label, fname in (("Third-party notices", "THIRD_PARTY_NOTICES.md"), ("Licence", "LICENSE"),
                             ("User guide", "USER_GUIDE.md")):
            b = Button(label, "file", "ghost", small=True)
            b.clicked.connect(lambda f=fname: open_path(str(resource_root() / f)))
            brow.addWidget(b)
        brow.addStretch(1)
        lic.lay.addLayout(brow)
        self.body_layout.addWidget(lic)
        self.body_layout.addStretch(1)


sys, Qt  # noqa
