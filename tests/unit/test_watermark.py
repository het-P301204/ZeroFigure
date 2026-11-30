"""Watermark / page number / header-footer tests (zerofigure.pdf_tools.watermark)."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import os
import re
from pathlib import Path

import numpy as np
import pikepdf
import pymupdf
import pytest
from PIL import Image

from fixtures import factory
from zerofigure.pdf_tools.watermark import render_preview
from zerofigure.workers.pool import run_inline
from zerofigure.workers.types import OperationError

ARIAL = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arial.ttf"


def sha256(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def gray(page, dpi=30) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).astype(np.int16)


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " "))


def wm(params: dict) -> dict:
    return run_inline("watermark", params)


def blank_pdf(path: Path, pages: int = 1) -> Path:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page(width=595, height=842)
    doc.save(path)
    return path


def opacities(path: Path) -> set[float]:
    vals = set()
    with pymupdf.open(path) as doc:
        for x in range(1, doc.xref_length()):
            try:
                obj = doc.xref_object(x, compressed=True)
            except Exception:
                continue
            for m in re.finditer(r"/ca\s+([0-9.]+)", obj):
                vals.add(round(float(m.group(1)), 3))
    return vals


def test_text_watermark_foreground_is_extractable_and_translucent(text_pdf, out_dir):
    h0 = sha256(text_pdf)
    out = out_dir / "wm.pdf"
    res = wm({"input": str(text_pdf), "output": str(out),
              "text": {"text": "CONFIDENTIAL", "size": 50, "color": "#FF0000", "opacity": 0.3, "rotation": 0,
                       "position": "center"}})
    assert res["status"] == "success", res
    assert sha256(text_pdf) == h0
    assert all(c["status"] in ("pass", "info", "skip") for c in res["checks"]), res["checks"]
    with pymupdf.open(out) as doc, pymupdf.open(text_pdf) as orig:
        assert doc.page_count == 3
        for page in doc:
            words = page.get_text("words")
            hit = [w for w in words if w[4] == "CONFIDENTIAL"]
            assert len(hit) == 1
            cx, cy = (hit[0][0] + hit[0][2]) / 2, (hit[0][1] + hit[0][3]) / 2
            assert cx == pytest.approx(page.rect.width / 2, abs=3)
            assert cy == pytest.approx(page.rect.height / 2, abs=10)
        assert np.abs(gray(doc[0]) - gray(orig[0])).max() > 0       # visibly added
    assert 0.3 in opacities(out)


def test_text_opacity_blends_with_page(tmp_path, out_dir):
    src = blank_pdf(tmp_path / "blank.pdf")
    out = out_dir / "red.pdf"
    res = wm({"input": str(src), "output": str(out),
              "text": {"text": "MMMM", "size": 120, "color": "#FF0000", "opacity": 0.3, "rotation": 0}})
    assert res["status"] == "success", res
    with pymupdf.open(out) as doc:
        pix = doc[0].get_pixmap(dpi=72)
        arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).astype(int)
    ink = arr[(arr[..., 1] < 250)]
    assert len(ink) > 500
    # 30 % red over white: R stays 255, G/B drop to about 255 * 0.7 = 178 (never to 0)
    assert ink[:, 0].min() >= 250
    assert 170 <= ink[:, 1].min() <= 186 and 170 <= ink[:, 2].min() <= 186


def test_tiled_rotated_watermark(text_pdf, out_dir):
    out = out_dir / "tiles.pdf"
    res = wm({"input": str(text_pdf), "output": str(out),
              "text": {"text": "DRAFT", "size": 24, "opacity": 0.2, "rotation": 0, "tile": True, "tile_gap": 40}})
    assert res["status"] == "success", res
    tiles = res["details"]["tiles_per_page"]
    assert tiles >= 20
    with pymupdf.open(out) as doc:
        complete = [w for w in doc[0].get_text("words") if w[4] == "DRAFT"]
        assert 0.5 * tiles <= len(complete) <= tiles
        # shared layer: one Form XObject reused for all pages of the same size
        assert res["details"]["shared_layers"] == 1
    res = wm({"input": str(text_pdf), "output": str(out_dir / "tiles45.pdf"),
              "text": {"text": "DRAFT", "size": 24, "rotation": 45, "tile": True, "tile_gap": 40}})
    assert res["status"] == "success" and res["details"]["tiles_per_page"] > 10
    with pymupdf.open(out_dir / "tiles45.pdf") as doc:
        dirs = [ln["dir"] for b in doc[0].get_text("dict")["blocks"] for ln in b.get("lines", [])
                if "DRAFT" in "".join(s["text"] for s in ln["spans"])]
        assert dirs and all(abs(np.degrees(np.arctan2(-dy, dx)) - 45) < 1 for dx, dy in dirs)


def test_page_numbers_on_every_page(tmp_path, out_dir):
    src = factory.make_text_pdf(tmp_path / "five.pdf", pages=5)
    out = out_dir / "num.pdf"
    res = wm({"input": str(src), "output": str(out),
              "page_numbers": {"format": "Page {n} of {total}", "position": "bottom-right", "size": 9}})
    assert res["status"] == "success", res
    with pymupdf.open(out) as doc:
        for i, page in enumerate(doc):
            text = norm(page.get_text())
            assert f"Page {i + 1} of 5" in text
            r = page.search_for(f"Page {i + 1} of 5")[0]
            assert r.y1 > page.rect.height - 40 and r.x1 > page.rect.width - 40
    res = wm({"input": str(src), "output": str(out_dir / "num2.pdf"), "pages": "2-5",
              "page_numbers": {"format": "{n}/{total}", "start": 1}})
    with pymupdf.open(out_dir / "num2.pdf") as doc:
        assert "1/4" in doc[1].get_text() and "4/4" in doc[4].get_text()
        assert "/4" not in doc[0].get_text()


def test_header_footer_fields(text_pdf, out_dir):
    out = out_dir / "hf.pdf"
    res = wm({"input": str(text_pdf), "output": str(out),
              "header": {"left": "{filename}", "center": "{title}", "right": "{date}", "size": 8},
              "footer": {"left": "Printed {time}", "right": "{n} / {total}", "size": 8}})
    assert res["status"] == "success", res
    today = dt.date.today().isoformat()
    with pymupdf.open(out) as doc:
        for i, page in enumerate(doc):
            text = norm(page.get_text())
            assert "text.pdf" in text and "ZeroFigure Test Document" in text and today in text
            assert f"{i + 1} / 3" in text and re.search(r"Printed \d\d:\d\d", text)
            top = page.search_for("text.pdf")[0]
            assert top.y0 < 40 and top.x0 < 40
            bottom = page.search_for(f"{i + 1} / 3")[0]
            assert bottom.y1 > page.rect.height - 40 and bottom.x1 > page.rect.width - 40


def test_background_layer_is_beneath_content(tmp_path, out_dir):
    doc = pymupdf.open()
    page = doc.new_page()
    page.draw_rect(page.rect, color=None, fill=(0.9, 0.9, 1.0))     # opaque full-page content
    page.insert_text((72, 72), "Body text", fontsize=12)
    src = tmp_path / "opaque.pdf"
    doc.save(src)
    spec = {"text": "BEHIND", "size": 60, "opacity": 1.0, "rotation": 0, "color": "#000000"}
    res_bg = wm({"input": str(src), "output": str(out_dir / "bg.pdf"), "text": {**spec, "layer": "background"}})
    res_fg = wm({"input": str(src), "output": str(out_dir / "fg.pdf"), "text": {**spec, "layer": "foreground"}})
    assert res_bg["details"]["layer"]["text"] == "background"
    with pymupdf.open(src) as o, pymupdf.open(out_dir / "bg.pdf") as b, pymupdf.open(out_dir / "fg.pdf") as f:
        assert np.array_equal(gray(o[0]), gray(b[0]))       # hidden beneath the opaque content
        assert not np.array_equal(gray(o[0]), gray(f[0]))   # visible on top
        assert "BEHIND" in b[0].get_text() and "BEHIND" in f[0].get_text()
        # the background XObject is drawn before the original content stream
        cont = b.xref_stream(b[0].get_contents()[0]).decode("latin-1")
        assert "Do" in cont


def test_page_range_limits_and_other_pages_untouched(text_pdf, out_dir):
    out = out_dir / "range.pdf"
    res = wm({"input": str(text_pdf), "output": str(out), "pages": "2",
              "text": {"text": "ONLY TWO", "rotation": 0}})
    assert res["status"] == "success", res
    assert res["details"]["pages"] == [2]
    with pymupdf.open(out) as doc, pymupdf.open(text_pdf) as orig:
        assert "ONLY TWO" in doc[1].get_text()
        for i in (0, 2):
            assert "ONLY TWO" not in doc[i].get_text()
            assert np.array_equal(gray(doc[i]), gray(orig[i]))
    assert any(c["name"] == "Other pages unchanged" and c["status"] == "pass" for c in res["checks"])


def test_rotated_page_marks_follow_visible_orientation(text_pdf, tmp_path, out_dir):
    with pymupdf.open(text_pdf) as d:
        d[0].set_rotation(90)
        d.save(tmp_path / "rot.pdf")
    out = out_dir / "rot_wm.pdf"
    res = wm({"input": str(tmp_path / "rot.pdf"), "output": str(out),
              "text": {"text": "TOPMARK", "size": 20, "rotation": 0, "position": "top-center", "opacity": 1},
              "footer": {"center": "FOOTMARK"}})
    assert res["status"] == "success", res
    with pymupdf.open(out) as doc:
        page = doc[0]
        vw, vh = page.rect.width, page.rect.height             # visible (landscape) size
        assert vw > vh
        for word, at_top in (("TOPMARK", True), ("FOOTMARK", False)):
            r = page.search_for(word)[0] * page.rotation_matrix     # -> visible coordinates
            assert r.width > r.height                            # upright, reads left-to-right
            assert (r.x0 + r.x1) / 2 == pytest.approx(vw / 2, abs=3)
            assert (r.y1 < 80) if at_top else (r.y0 > vh - 80)


def test_image_watermark_opacity_rotation_and_tiles(text_pdf, tmp_path, out_dir):
    logo = tmp_path / "logo.png"
    Image.new("RGB", (200, 100), (0, 0, 200)).save(logo)
    out = out_dir / "img.pdf"
    res = wm({"input": str(blank_pdf(tmp_path / "blank.pdf")), "output": str(out),
              "image": {"path": str(logo), "scale": 0.5, "opacity": 0.5, "rotation": 0, "position": "center"}})
    assert res["status"] == "success", res
    with pymupdf.open(out) as doc:
        info = doc[0].get_image_info()
        assert len(info) == 1
        bbox = pymupdf.Rect(info[0]["bbox"])
        assert bbox.width == pytest.approx(0.5 * 595, abs=1) and bbox.height == pytest.approx(0.25 * 595, abs=1)
        pix = doc[0].get_pixmap(dpi=72, clip=pymupdf.Rect(bbox.x0 + 140, bbox.y0 + 60, bbox.x0 + 141, bbox.y0 + 61))
        r, g, b = pix.pixel(0, 0)[:3]
        assert 110 < r < 145 and 200 < b                         # 50 % blue over white
    res = wm({"input": str(text_pdf), "output": str(out_dir / "img_rot.pdf"),
              "image": {"path": str(logo), "scale": 0.2, "opacity": 0.8, "rotation": 30, "tile": True,
                        "tile_gap": 30, "layer": "background"}})
    assert res["status"] == "success", res
    with pymupdf.open(out_dir / "img_rot.pdf") as doc:
        assert len(doc[0].get_image_info()) == res["details"]["tiles_per_page"] > 4
        assert len({x[0] for x in doc.get_page_images(0)}) == 1      # one image object, reused


def test_ttf_font_and_non_latin_text(text_pdf, out_dir):
    if not ARIAL.exists():
        pytest.skip("arial.ttf not available")
    res = wm({"input": str(text_pdf), "output": str(out_dir / "ttf.pdf"),
              "text": {"text": "Entwurf Ä", "font": str(ARIAL), "rotation": 0, "opacity": 1}})
    assert res["status"] == "success", res
    with pymupdf.open(out_dir / "ttf.pdf") as doc:
        assert "Entwurf Ä" in norm(doc[0].get_text())
        assert any("Arial" in f[3] for f in doc[0].get_fonts())
    res = wm({"input": str(text_pdf), "output": str(out_dir / "cyr.pdf"),
              "text": {"text": "Конфиденциально", "font": "helv", "rotation": 0}})
    assert res["status"] == "success", res                 # falls back to a Unicode system font
    with pymupdf.open(out_dir / "cyr.pdf") as doc:
        assert "Конфиденциально" in doc[0].get_text()


def test_encrypted_input_keeps_encryption(encrypted_pdf, out_dir):
    out = out_dir / "enc.pdf"
    res = wm({"input": str(encrypted_pdf), "output": str(out), "text": {"text": "SECRET", "rotation": 0}})
    assert res["status"] == "failed" and res["details"]["error_code"] == "needs_password"
    res = wm({"input": str(encrypted_pdf), "output": str(out), "password": "secret123",
              "text": {"text": "SECRET", "rotation": 0}})
    assert res["status"] == "success", res
    assert "secret123" not in repr(res)
    with pymupdf.open(out) as doc:
        assert doc.needs_pass and doc.authenticate("secret123")
        assert "SECRET" in doc[0].get_text()


def test_signed_document_guard(text_pdf, tmp_path, out_dir):
    with pikepdf.open(text_pdf) as pdf:
        v = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Sig))
        f = pdf.make_indirect(pikepdf.Dictionary(FT=pikepdf.Name.Sig, T=pikepdf.String("S"), V=v))
        pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array([f]), SigFlags=3)
        pdf.save(tmp_path / "signed.pdf")
    res = wm({"input": str(tmp_path / "signed.pdf"), "output": str(out_dir / "s.pdf"), "text": {"text": "X"}})
    assert res["status"] == "failed" and res["details"]["error_code"] == "signed_document"


def test_invalid_parameters(text_pdf, out_dir):
    out = out_dir / "x.pdf"
    for params in ({}, {"text": {"text": "   "}}, {"text": {"text": "A", "color": "red!"}},
                   {"text": {"text": "A", "opacity": 2}}, {"text": {"text": "A", "position": "nowhere"}},
                   {"text": {"text": "A", "font": "NoSuchFont"}}):
        res = wm({"input": str(text_pdf), "output": str(out), **params})
        assert res["status"] == "failed" and res["details"]["error_code"] == "invalid_params", params
    res = wm({"input": str(text_pdf), "output": str(text_pdf), "text": {"text": "A"}})
    assert res["details"]["error_code"] == "would_overwrite"
    fake = out_dir.parent / "fake.png"
    fake.write_bytes(b"not an image")
    res = wm({"input": str(text_pdf), "output": str(out), "image": {"path": str(fake)}})
    assert res["status"] == "failed" and res["details"]["error_code"] == "invalid_image"
    assert not out.exists()


def test_render_preview_returns_png(text_pdf):
    params = {"text": {"text": "PREVIEW", "size": 60, "opacity": 0.5, "color": "#0000FF", "rotation": 0},
              "page_numbers": {"format": "{n} of {total}"}}
    h0 = sha256(text_pdf)
    png = render_preview(str(text_pdf), 1, params, 400)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    with Image.open(io.BytesIO(png)) as im:
        assert im.width == 400 and im.height == pytest.approx(400 * 842 / 595, abs=2)
        marked = np.asarray(im.convert("RGB")).astype(int)
    plain = render_preview(str(text_pdf), 1, {}, 400)
    with Image.open(io.BytesIO(plain)) as im:
        base = np.asarray(im.convert("RGB")).astype(int)
    diff = np.abs(marked - base).sum(axis=2) > 30
    assert diff.mean() > 0.002
    # page outside the selection -> no watermark
    unsel = render_preview(str(text_pdf), 0, {**params, "pages": "2-3"}, 400)
    with Image.open(io.BytesIO(unsel)) as im:
        assert np.array_equal(np.asarray(im.convert("RGB")).astype(int),
                              np.asarray(Image.open(io.BytesIO(render_preview(str(text_pdf), 0, {}, 400))).convert("RGB")).astype(int))
    assert sha256(text_pdf) == h0
    with pytest.raises(OperationError):
        render_preview(str(text_pdf), 9, params, 400)


def test_render_preview_is_fast_even_with_large_photo(text_pdf, tmp_path):
    import time
    big = tmp_path / "big.jpg"
    factory.photo_image(4000, 3000, seed=2).save(big, quality=90)
    params = {"text": {"text": "CONFIDENTIAL", "tile": True, "rotation": 30},
              "image": {"path": str(big), "scale": 0.5, "opacity": 0.3, "rotation": 20},
              "page_numbers": {}, "footer": {"left": "{filename}", "right": "{date}"}}
    times = []
    for _ in range(3):
        t = time.perf_counter()
        png = render_preview(str(text_pdf), 0, params, 600)
        times.append(time.perf_counter() - t)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert min(times) < 0.3, times              # UI budget for live preview of a normal page
    with Image.open(io.BytesIO(png)) as im:
        assert im.width == 600
