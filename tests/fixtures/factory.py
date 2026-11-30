"""Synthetic test document factory.

All fixtures are generated on the fly so no third-party sample PDFs are redistributed.
"""
from __future__ import annotations

import io
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import pymupdf

LOREM = ("ZeroFigure verifies that compressed documents keep their substance. "
         "The quick brown fox jumps over the lazy dog. 0123456789. "
         "Contact: jane.doe@example.com, phone +1 (555) 123-4567. ")


def photo_image(w: int = 1600, h: int = 1100, seed: int = 1, mode: str = "RGB") -> Image.Image:
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    r = 127 + 100 * np.sin(x / 97.0 + seed) * np.cos(y / 131.0)
    g = 127 + 100 * np.sin((x + y) / 173.0)
    b = 127 + 100 * np.cos(x / 61.0 - y / 89.0)
    arr = np.stack([r, g, b], axis=-1) + rng.normal(0, 9, (h, w, 3))
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")
    return img.convert(mode) if mode != "RGB" else img


def image_bytes(img: Image.Image, fmt: str = "PNG", quality: int = 95) -> bytes:
    buf = io.BytesIO()
    if fmt.upper() == "JPEG":
        img.convert("RGB").save(buf, "JPEG", quality=quality)
    else:
        img.save(buf, fmt)
    return buf.getvalue()


def make_text_pdf(path: Path, pages: int = 3, *, links: bool = True, toc: bool = True,
                  annots: bool = True, metadata: bool = True) -> Path:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), f"Page {i + 1} heading", fontsize=20, fontname="helv")
        y = 110
        for line in range(18):
            page.insert_text((72, y), f"{line + 1:02d}. {LOREM[:80]}", fontsize=10, fontname="helv")
            y += 16
        page.insert_text((72, y + 10), LOREM[80:], fontsize=10, fontname="tiro")
        page.draw_rect(pymupdf.Rect(72, 600, 300, 700), color=(0.1, 0.5, 0.3), fill=(0.8, 0.95, 0.9), width=1.5)
        page.draw_line((72, 720), (520, 760), color=(0.8, 0.1, 0.1), width=2)
        if links:
            page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 780, 250, 800),
                              "uri": f"https://example.com/page{i + 1}"})
            page.insert_text((72, 795), "https://example.com", fontsize=10, color=(0, 0, 1))
        if annots:
            a = page.add_text_annot((500, 60), f"Reviewer note {i + 1}")
            a.set_info(title="Reviewer")
            a.update()
    if toc:
        doc.set_toc([[1, f"Chapter {i + 1}", i + 1] for i in range(pages)])
    if metadata:
        doc.set_metadata({"title": "ZeroFigure Test Document", "author": "Test Author",
                          "subject": "Fixtures", "keywords": "test, fixture", "creator": "pytest",
                          "producer": "ZeroFigure tests"})
    doc.save(str(path))
    doc.close()
    return path


def make_image_pdf(path: Path, pages: int = 2, *, fmt: str = "PNG", size=(1600, 1100), gray: bool = False) -> Path:
    """Image-heavy PDF. 1600x1100 px over 5.33in -> ~300 dpi."""
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=612, height=792)
        img = photo_image(*size, seed=i + 1, mode="L" if gray else "RGB")
        page.insert_image(pymupdf.Rect(36, 100, 36 + 384, 100 + 264), stream=image_bytes(img, fmt))
        page.insert_text((36, 80), f"Image page {i + 1}", fontsize=16)
    doc.save(str(path))
    doc.close()
    return path


def make_mixed_pdf(path: Path, pages: int = 4) -> Path:
    doc = pymupdf.open()
    shared = image_bytes(photo_image(900, 600, seed=7), "JPEG", quality=92)
    for i in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((60, 70), f"Mixed content page {i + 1}", fontsize=18)
        page.insert_textbox(pymupdf.Rect(60, 90, 535, 300), LOREM * 4, fontsize=10)
        page.insert_image(pymupdf.Rect(60, 320, 360, 520), stream=shared)  # duplicate image on every page
        if i % 2 == 0:
            page.insert_image(pymupdf.Rect(370, 320, 535, 430),
                              stream=image_bytes(photo_image(500, 330, seed=20 + i), "PNG"))
        for k in range(10):
            page.draw_circle((100 + k * 40, 650), 15, color=(0.2, 0.2, 0.8), fill=(0.6, 0.7, 1.0))
    doc.set_toc([[1, "Start", 1], [2, "Section A", 2], [1, "End", pages]])
    doc.save(str(path))
    doc.close()
    return path


def make_form_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 60), "Application form", fontsize=18)
    w = pymupdf.Widget()
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.field_name = "full_name"
    w.field_value = "Ada Lovelace"
    w.rect = pymupdf.Rect(72, 100, 300, 125)
    page.add_widget(w)
    c = pymupdf.Widget()
    c.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
    c.field_name = "agree"
    c.field_value = True
    c.rect = pymupdf.Rect(72, 140, 90, 158)
    page.add_widget(c)
    doc.save(str(path))
    doc.close()
    return path


def make_scanned_pdf(path: Path, pages: int = 1, *, text: str = "INVOICE 2026 TOTAL AMOUNT 1234",
                     skew: float = 0.0) -> Path:
    """A page that is a raster image of text (no text layer) - input for OCR tests."""
    doc = pymupdf.open()
    for i in range(pages):
        img = Image.new("L", (1700, 2200), 255)
        d = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("arial.ttf", 64)
        except OSError:
            font = ImageFont.load_default()
        for row in range(6):
            d.text((150, 200 + row * 160), f"{text} {i + 1}{row}", fill=0, font=font)
        if skew:
            img = img.rotate(skew, expand=False, fillcolor=255)
        page = doc.new_page(width=612, height=792)
        page.insert_image(page.rect, stream=image_bytes(img, "PNG"))
    doc.save(str(path))
    doc.close()
    return path


def make_encrypted_pdf(path: Path, user_pw: str = "secret123", owner_pw: str = "owner456") -> Path:
    src = pymupdf.open()
    p = src.new_page()
    p.insert_text((72, 72), "Confidential content", fontsize=14)
    src.save(str(path), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=user_pw, owner_pw=owner_pw,
             permissions=pymupdf.PDF_PERM_PRINT)
    src.close()
    return path


def make_large_pdf(path: Path, pages: int = 300) -> Path:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page()
        page.insert_text((72, 72), f"Large document page {i + 1}", fontsize=14)
        page.insert_textbox(pymupdf.Rect(72, 90, 540, 700), LOREM * 6, fontsize=9)
    doc.save(str(path))
    doc.close()
    return path


def make_corrupt_pdf(path: Path, source: Path) -> Path:
    """Truncate/damage the xref of an otherwise valid PDF."""
    data = bytearray(source.read_bytes())
    idx = data.rfind(b"xref")
    if idx > 0:
        data[idx:idx + 4] = b"xxxx"
    data = data[: len(data) - 40]
    path.write_bytes(bytes(data))
    return path
