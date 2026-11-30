"""Navigation model: sections, tools, their pages and command-palette descriptions."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    icon: str
    page: str            # "module:Class"
    description: str
    keywords: str = ""


SECTIONS: list[tuple[str, list[NavItem]]] = [
    ("Workspace", [
        NavItem("dashboard", "Dashboard", "dashboard", "zerofigure.ui.pages.dashboard:DashboardPage",
                "Overview of your local activity and quick actions", "home overview stats"),
        NavItem("compress", "Compress PDF", "compress", "zerofigure.ui.pages.compress:CompressPage",
                "Reduce file size with lossless, visual or target-size compression", "shrink reduce size optimize"),
        NavItem("batch", "Batch Compression", "batch", "zerofigure.ui.pages.batch:BatchPage",
                "Compress many PDFs or whole folders in parallel", "bulk folder many portal 10 mb"),
    ]),
    ("PDF tools", [
        NavItem("merge", "Merge PDF", "merge", "zerofigure.ui.pages.simple_tools:MergePage",
                "Combine documents with page ranges and bookmarks", "combine join"),
        NavItem("split", "Split PDF", "split", "zerofigure.ui.pages.simple_tools:SplitPage",
                "Split by ranges, page count, bookmarks or file size", "extract separate pages"),
        NavItem("organize", "Organize Pages", "organize", "zerofigure.ui.pages.organize:OrganizePage",
                "Reorder, rotate, delete, duplicate and insert pages", "reorder rotate delete pages"),
        NavItem("convert", "Convert PDF", "convert", "zerofigure.ui.pages.simple_tools:ConvertPage",
                "Images to PDF, PDF to images or text, extract images", "jpg png tiff image text"),
        NavItem("ocr", "OCR", "ocr", "zerofigure.ui.pages.simple_tools:OcrPage",
                "Make scanned documents searchable, offline", "scan text recognition searchable"),
        NavItem("watermark", "Watermark", "watermark", "zerofigure.ui.pages.watermark:WatermarkPage",
                "Text or image watermarks, page numbers, headers and footers", "stamp page numbers header footer"),
        NavItem("repair", "Repair PDF", "repair", "zerofigure.ui.pages.simple_tools:RepairPage",
                "Recover damaged documents without touching the original", "fix broken corrupt"),
    ]),
    ("Security", [
        NavItem("protect", "Protect PDF", "protect", "zerofigure.ui.pages.simple_tools:ProtectPage",
                "AES-256 encryption with passwords and permissions", "encrypt password lock"),
        NavItem("unlock", "Unlock PDF", "unlock", "zerofigure.ui.pages.simple_tools:UnlockPage",
                "Remove encryption from documents you have the password for", "decrypt remove password"),
        NavItem("redact", "Redact PDF", "redact", "zerofigure.ui.pages.redact:RedactPage",
                "Permanently remove sensitive text, areas and patterns", "black out censor sensitive"),
        NavItem("metadata", "Metadata Cleaner", "metadata", "zerofigure.ui.pages.metadata:MetadataPage",
                "Inspect and remove hidden metadata and active content", "privacy author sanitize"),
        NavItem("signatures", "Digital Signatures", "signature", "zerofigure.ui.pages.signatures:SignaturesPage",
                "Sign with a certificate and verify existing signatures", "sign certificate verify p12"),
    ]),
    ("Utilities", [
        NavItem("inspector", "PDF Inspector", "inspector", "zerofigure.ui.pages.inspector:InspectorPage",
                "Analyse structure, fonts, images and storage", "analyze details fonts images"),
        NavItem("compare", "Compare PDFs", "compare", "zerofigure.ui.pages.compare:ComparePage",
                "Side-by-side visual and text comparison", "diff difference"),
        NavItem("pdfa", "PDF/A Conversion", "pdfa", "zerofigure.ui.pages.simple_tools:PdfaPage",
                "Archival conversion with pre-flight checks", "archive long-term"),
        NavItem("history", "Processing History", "history", "zerofigure.ui.pages.history:HistoryPage",
                "Your local processing log", "log activity"),
        NavItem("settings", "Settings", "settings", "zerofigure.ui.pages.settings:SettingsPage",
                "Appearance, defaults, performance and privacy", "preferences options theme"),
        NavItem("about", "About ZeroFigure", "about", "zerofigure.ui.pages.about:AboutPage",
                "Version, licences and privacy statement", "version license"),
    ]),
]

ALL: dict[str, NavItem] = {it.key: it for _, items in SECTIONS for it in items}
