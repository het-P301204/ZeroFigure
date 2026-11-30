"""Conversion backend tests (zerofigure.pdf_tools.convert)."""
from __future__ import annotations

import hashlib
import io
import math
import sys
import textwrap
from pathlib import Path

import numpy as np
import pymupdf
import pytest
from PIL import Image

from fixtures import factory
from zerofigure.pdf_tools import convert
from zerofigure.workers.pool import run_inline


def sha256(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def save_image(img: Image.Image, path: Path, fmt: str, **kw) -> Path:
    img.save(path, fmt, **kw)
    return path


@pytest.fixture
def photo():
    return factory.photo_image(600, 400, seed=5)


# ============================================================================ images -> PDF
@pytest.mark.parametrize("ext,fmt", [("jpg", "JPEG"), ("png", "PNG"), ("tif", "TIFF"), ("bmp", "BMP"),
                                     ("webp", "WEBP"), ("gif", "GIF")])
def test_each_image_format_to_pdf_fit_page(tmp_path, out_dir, photo, ext, fmt):
    kw = {"dpi": (150, 150)} if fmt in ("JPEG", "PNG", "TIFF", "BMP") else {}
    src = save_image(photo if fmt != "GIF" else photo.convert("P"), tmp_path / f"img.{ext}", fmt, **kw)
    h0 = sha256(src)
    out = out_dir / f"{ext}.pdf"
    res = run_inline("images_to_pdf", {"inputs": [str(src)], "output": str(out), "page_size": "fit"})
    assert res["status"] == "success", res
    assert sha256(src) == h0
    dpi = 150 if kw else convert.DEFAULT_IMAGE_DPI
    with pymupdf.open(out) as doc:
        assert doc.page_count == 1
        assert doc[0].rect.width == pytest.approx(600 / dpi * 72, abs=0.6)
        assert doc[0].rect.height == pytest.approx(400 / dpi * 72, abs=0.6)
        assert len(doc[0].get_images()) == 1


def test_jpeg_original_bytes_kept_and_exif_orientation(tmp_path, out_dir, photo):
    src = tmp_path / "photo.jpg"
    photo.save(src, "JPEG", quality=88, dpi=(72, 72))
    res = run_inline("images_to_pdf", {"inputs": [str(src)], "output": str(out_dir / "a.pdf")})
    assert res["details"]["jpeg_passthrough"] == 1
    with pymupdf.open(out_dir / "a.pdf") as doc:
        xref = doc[0].get_images()[0][0]
        assert doc.extract_image(xref)["image"] == src.read_bytes()   # byte-identical, no recompression
    # EXIF orientation 6 (rotate 90 CW): stored landscape -> displayed portrait, still passthrough
    exif = Image.Exif()
    exif[0x0112] = 6
    rot = tmp_path / "rot.jpg"
    photo.save(rot, "JPEG", quality=90, exif=exif.tobytes(), dpi=(72, 72))
    res = run_inline("images_to_pdf", {"inputs": [str(rot)], "output": str(out_dir / "b.pdf")})
    assert res["details"]["jpeg_passthrough"] == 1
    with pymupdf.open(out_dir / "b.pdf") as doc:
        assert doc[0].rect.width == pytest.approx(400, abs=0.6) and doc[0].rect.height == pytest.approx(600, abs=0.6)
        pix = doc[0].get_pixmap(dpi=72)
        rendered = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).astype(int)
    expected = np.asarray(photo.transpose(Image.Transpose.ROTATE_270)).astype(int)
    assert rendered.shape == expected.shape
    assert np.abs(rendered - expected).mean() < 12


def test_multipage_tiff_frames_become_pages(tmp_path, out_dir):
    frames = [factory.photo_image(300, 200, seed=i) for i in range(3)]
    src = tmp_path / "multi.tif"
    frames[0].save(src, "TIFF", save_all=True, append_images=frames[1:], compression="tiff_deflate")
    res = run_inline("images_to_pdf", {"inputs": [str(src)], "output": str(out_dir / "m.pdf")})
    assert res["status"] == "success", res
    assert res["details"]["frames"] == 3
    with pymupdf.open(out_dir / "m.pdf") as doc:
        assert doc.page_count == 3


def test_png_alpha_flattened_on_background(tmp_path, out_dir):
    img = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    img.paste((0, 0, 255, 255), (50, 25, 150, 75))
    src = save_image(img, tmp_path / "alpha.png", "PNG", dpi=(72, 72))
    out = out_dir / "alpha.pdf"
    res = run_inline("images_to_pdf", {"inputs": [str(src)], "output": str(out), "background": "#00FF00"})
    assert res["status"] == "success", res
    with pymupdf.open(out) as doc:
        img_info = doc[0].get_images(full=True)[0]
        assert img_info[1] == 0                               # no soft mask left: flattened
        pix = doc[0].get_pixmap(dpi=72)
        assert pix.pixel(5, 5) == (0, 255, 0)                 # transparent area -> background colour
        assert pix.pixel(100, 50) == (0, 0, 255)


def test_page_size_orientation_margins_and_fit_modes(tmp_path, out_dir, photo):
    src = save_image(photo, tmp_path / "p.png", "PNG")
    a4w, a4h = convert.PAGE_SIZES["a4"]
    margin_pt = 10 * 72 / 25.4
    for fit in ("contain", "cover", "stretch"):
        out = out_dir / f"{fit}.pdf"
        res = run_inline("images_to_pdf", {"inputs": [str(src)], "output": str(out), "page_size": "A4",
                                           "orientation": "portrait", "margin_mm": 10, "fit": fit,
                                           "background": "#FFFFFF"})
        assert res["status"] == "success", res
        with pymupdf.open(out) as doc:
            page = doc[0]
            assert (page.rect.width, page.rect.height) == pytest.approx((a4w, a4h), abs=0.01)
            bbox = page.get_image_info()[0]["bbox"]
            content_w = a4w - 2 * margin_pt
            assert bbox[0] == pytest.approx(margin_pt, abs=0.5)
            assert bbox[2] - bbox[0] == pytest.approx(content_w, abs=0.5)
            if fit == "contain":
                assert bbox[3] - bbox[1] == pytest.approx(content_w * 400 / 600, abs=0.5)
            else:
                assert bbox[3] - bbox[1] == pytest.approx(a4h - 2 * margin_pt, abs=0.5)
    res = run_inline("images_to_pdf", {"inputs": [str(src)], "output": str(out_dir / "auto.pdf"),
                                       "page_size": "Letter", "orientation": "auto"})
    with pymupdf.open(out_dir / "auto.pdf") as doc:
        assert (doc[0].rect.width, doc[0].rect.height) == (792, 612)   # landscape image -> landscape page


def test_jpeg_quality_reencodes_and_multiple_inputs(tmp_path, out_dir, photo):
    png = save_image(photo, tmp_path / "a.png", "PNG")
    jpg = save_image(photo, tmp_path / "b.jpg", "JPEG", quality=95)
    out = out_dir / "q.pdf"
    res = run_inline("images_to_pdf", {"inputs": [str(png), str(jpg)], "output": str(out), "jpeg_quality": 40})
    assert res["status"] == "success", res
    assert res["details"]["reencoded"] == 2 and res["details"]["jpeg_passthrough"] == 0
    with pymupdf.open(out) as doc:
        assert doc.page_count == 2
        for i in range(2):
            assert doc[i].get_images(full=True)[0][8] == "DCTDecode"


def test_images_to_pdf_rejects_bad_input(tmp_path, out_dir):
    bad = tmp_path / "fake.png"
    bad.write_bytes(b"this is not an image at all")
    res = run_inline("images_to_pdf", {"inputs": [str(bad)], "output": str(out_dir / "x.pdf")})
    assert res["status"] == "failed" and res["details"]["error_code"] == "invalid_image"
    res = run_inline("images_to_pdf", {"inputs": [], "output": str(out_dir / "x.pdf")})
    assert res["status"] == "failed"
    assert not (out_dir / "x.pdf").exists()


# ============================================================================ PDF -> images
@pytest.mark.parametrize("fmt,ext", [("png", ".png"), ("jpg", ".jpg"), ("tiff", ".tif")])
def test_pdf_to_images_formats_and_dimensions(text_pdf, out_dir, fmt, ext):
    h0 = sha256(text_pdf)
    res = run_inline("pdf_to_images", {"input": str(text_pdf), "out_dir": str(out_dir), "format": fmt, "dpi": 100,
                                       "jpeg_quality": 80})
    assert res["status"] == "success", res
    assert sha256(text_pdf) == h0
    files = [Path(o["path"]) for o in res["outputs"]]
    assert len(files) == 3 and all(f.suffix == ext and f.parent == out_dir for f in files)
    for f in files:
        with Image.open(f) as im:
            assert im.size == (math.ceil(595 * 100 / 72), math.ceil(842 * 100 / 72))
            dpi = im.info.get("dpi")
            assert dpi and round(float(dpi[0])) == 100
    assert [f.name for f in files] == [f"text_page{i}{ext}" for i in (1, 2, 3)]


def test_pdf_to_images_multipage_tiff_selection_and_alpha(text_pdf, out_dir):
    res = run_inline("pdf_to_images", {"input": str(text_pdf), "out_dir": str(out_dir), "format": "tiff", "dpi": 50,
                                       "multipage_tiff": True, "pages": "1,3"})
    assert res["status"] == "success", res
    assert len(res["outputs"]) == 1
    with Image.open(res["outputs"][0]["path"]) as im:
        assert im.n_frames == 2
    res = run_inline("pdf_to_images", {"input": str(text_pdf), "out_dir": str(out_dir), "format": "png", "dpi": 40,
                                       "pages": "2", "background": None, "naming": "{name}-{n}"})
    out = Path(res["outputs"][0]["path"])
    assert out.name == "text-2.png"
    with Image.open(out) as im:
        assert im.mode == "RGBA" and im.getpixel((2, 2))[3] == 0      # transparent page background
    res = run_inline("pdf_to_images", {"input": str(text_pdf), "out_dir": str(out_dir), "format": "png", "dpi": 40,
                                       "pages": "2", "background": "#FF0000", "naming": "red-{n}"})
    with Image.open(res["outputs"][0]["path"]) as im:
        assert im.mode == "RGB" and im.getpixel((2, 2)) == (255, 0, 0)


def test_pdf_to_images_names_are_confined_and_unique(text_pdf, out_dir):
    for _ in range(2):
        res = run_inline("pdf_to_images", {"input": str(text_pdf), "out_dir": str(out_dir), "format": "png",
                                           "dpi": 20, "pages": "1", "naming": r"..\..\evil{n}"})
        assert res["status"] == "success", res
    names = sorted(p.name for p in out_dir.iterdir())
    assert len(names) == 2 and all(Path(o["path"]).parent == out_dir for o in res["outputs"])


def test_pdf_to_images_refuses_huge_render(tmp_path, out_dir):
    doc = pymupdf.open()
    doc.new_page(width=14000, height=14000)
    src = tmp_path / "huge.pdf"
    doc.save(src)
    res = run_inline("pdf_to_images", {"input": str(src), "out_dir": str(out_dir), "format": "png", "dpi": 300})
    assert res["status"] == "failed" and res["details"]["error_code"] == "too_large"
    assert "dpi or less" in res["message"]
    assert not list(out_dir.iterdir())


# ============================================================================== PDF -> text
def test_pdf_to_text_plain_layout_and_separators(text_pdf, out_dir):
    out = out_dir / "t.txt"
    res = run_inline("pdf_to_text", {"input": str(text_pdf), "output": str(out), "page_separators": True})
    assert res["status"] == "success", res
    text = out.read_text(encoding="utf-8")
    assert "Page 1 heading" in text and "Page 3 heading" in text
    assert "jane.doe@example.com" in text
    assert "----- Page 2 -----" in text
    assert res["details"]["pages"] == 3 and res["details"]["characters"] > 1000

    out2 = out_dir / "layout.txt"
    res = run_inline("pdf_to_text", {"input": str(text_pdf), "output": str(out2), "layout": True,
                                     "page_separators": False, "pages": "2"})
    assert res["status"] == "success", res
    lay = out2.read_text(encoding="utf-8")
    assert "Page 2 heading" in lay and "Page 1 heading" not in lay and "-----" not in lay
    lines = lay.splitlines()
    numbered = [ln for ln in lines if ln.lstrip().startswith(("01.", "02.", "03."))]
    assert len(numbered) == 3
    assert len({len(ln) - len(ln.lstrip()) for ln in numbered}) == 1     # same column -> aligned


def test_pdf_to_text_scanned_document_reports_no_text(scanned_pdf, out_dir):
    res = run_inline("pdf_to_text", {"input": str(scanned_pdf), "output": str(out_dir / "s.txt")})
    assert res["status"] == "failed" and res["details"]["error_code"] == "no_text"
    assert not (out_dir / "s.txt").exists()


def test_pdf_to_text_unicode_and_password(unicode_pdf, encrypted_pdf, out_dir):
    res = run_inline("pdf_to_text", {"input": str(unicode_pdf), "output": str(out_dir / "u.txt")})
    assert res["status"] == "success"
    res = run_inline("pdf_to_text", {"input": str(encrypted_pdf), "output": str(out_dir / "e.txt"),
                                     "password": "secret123"})
    assert res["status"] == "success"
    assert "Confidential content" in (out_dir / "e.txt").read_text(encoding="utf-8")


# ============================================================================ extract images
def test_extract_images_dedupe_and_original_encoding(mixed_pdf, out_dir):
    h0 = sha256(mixed_pdf)
    res = run_inline("extract_images", {"input": str(mixed_pdf), "out_dir": str(out_dir / "d")})
    assert res["status"] == "success", res
    assert sha256(mixed_pdf) == h0
    d = res["details"]
    assert d["found"] == 6 and d["extracted"] == 3 and d["duplicates_skipped"] == 3
    files = [Path(o["path"]) for o in res["outputs"]]
    assert sorted(f.suffix for f in files) == [".jpg", ".png", ".png"]
    with pymupdf.open(mixed_pdf) as doc:
        xref = doc[0].get_images()[0][0]
        jpeg_bytes = doc.extract_image(xref)["image"]
    assert [f for f in files if f.suffix == ".jpg"][0].read_bytes() == jpeg_bytes

    res = run_inline("extract_images", {"input": str(mixed_pdf), "out_dir": str(out_dir / "all"), "dedupe": False})
    assert res["details"]["extracted"] == 6

    res = run_inline("extract_images", {"input": str(mixed_pdf), "out_dir": str(out_dir / "png"), "format": "png",
                                        "min_width": 600})
    assert res["details"]["extracted"] == 1 and res["details"]["too_small"] == 2
    f = Path(res["outputs"][0]["path"])
    assert f.suffix == ".png"
    with Image.open(f) as im:
        assert im.size == (900, 600)


def test_extract_images_merges_soft_mask(tmp_path, out_dir):
    img = Image.new("RGBA", (120, 80), (255, 0, 0, 255))
    img.putalpha(Image.linear_gradient("L").resize((120, 80)))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    doc = pymupdf.open()
    doc.new_page().insert_image(pymupdf.Rect(50, 50, 170, 130), stream=buf.getvalue())
    src = tmp_path / "smask.pdf"
    doc.save(src)
    res = run_inline("extract_images", {"input": str(src), "out_dir": str(out_dir)})
    assert res["status"] == "success", res
    with Image.open(res["outputs"][0]["path"]) as im:
        assert im.mode in ("RGBA", "LA") and im.size == (120, 80)
        alpha = np.asarray(im.getchannel("A"))
        assert alpha.min() < 30 and alpha.max() > 220


def test_extract_images_none_found(text_pdf, out_dir):
    res = run_inline("extract_images", {"input": str(text_pdf), "out_dir": str(out_dir)})
    assert res["status"] == "warning" and res["outputs"] == []


# ============================================================================ office -> PDF
def test_office_to_pdf_without_converter(tmp_path, out_dir, monkeypatch):
    src = tmp_path / "letter.docx"
    src.write_bytes(b"PK\x03\x04 fake docx")
    monkeypatch.setattr(convert, "find_office_converter", lambda: None)
    res = run_inline("office_to_pdf", {"input": str(src), "output": str(out_dir / "letter.pdf")})
    assert res["status"] == "failed"
    assert res["details"]["error_code"] == "no_converter"
    assert "LibreOffice" in res["message"]


def test_office_to_pdf_rejects_unsupported_type(tmp_path, out_dir):
    src = tmp_path / "tool.exe"
    src.write_bytes(b"MZ....")
    res = run_inline("office_to_pdf", {"input": str(src), "output": str(out_dir / "x.pdf")})
    assert res["status"] == "failed" and res["details"]["error_code"] == "unsupported_format"


def test_office_to_pdf_pipeline_with_stub_converter(tmp_path, out_dir, monkeypatch):
    """Exercise staging, private profile, timeout path and verification with a stand-in converter."""
    stub = tmp_path / "stub_soffice.py"
    stub.write_text(textwrap.dedent("""
        import sys, pathlib, pymupdf
        args = sys.argv[1:]
        assert "--headless" in args and "--convert-to" in args
        assert any(a.startswith("-env:UserInstallation=file:///") for a in args)
        outdir = pathlib.Path(args[args.index("--outdir") + 1])
        src = pathlib.Path(args[-1])
        assert src.name.startswith("document.")
        doc = pymupdf.open(); page = doc.new_page(); page.insert_text((72, 72), "Converted " + src.suffix)
        doc.save(outdir / (src.stem + ".pdf"))
    """), encoding="utf-8")
    monkeypatch.setattr(convert, "find_office_converter", lambda: sys.executable)
    real = convert._office_command
    monkeypatch.setattr(convert, "_office_command",
                        lambda exe, i, o, p: [sys.executable, str(stub)] + real("soffice", i, o, p)[1:])
    src = tmp_path / "Quarterly report (final).docx"
    src.write_bytes(b"PK\x03\x04 fake docx")
    h0 = sha256(src)
    out = out_dir / "report.pdf"
    res = run_inline("office_to_pdf", {"input": str(src), "output": str(out)})
    assert res["status"] == "success", res
    assert "differ" in res["details"]["notice"]
    assert sha256(src) == h0
    with pymupdf.open(out) as doc:
        assert "Converted .docx" in doc[0].get_text()


def test_find_office_converter_returns_str_or_none():
    found = convert.find_office_converter()
    assert found is None or (isinstance(found, str) and Path(found).is_file())
