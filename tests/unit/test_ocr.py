"""OCR backend tests (zerofigure.ocr.*).

Tests that run Tesseract are marked ``ocr`` and skipped when Tesseract is not installed.
"""
from __future__ import annotations

import hashlib
import threading
from pathlib import Path

import numpy as np
import pikepdf
import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont

from fixtures import factory
from zerofigure.ocr import engine, preprocess as pp, tesseract as tz
from zerofigure.workers.pool import run_inline
from zerofigure.workers.types import OperationError, TaskContext

HAVE_TESSERACT = tz.find_tesseract() is not None


# ------------------------------------------------------------------------------------- helpers
def sha256(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def gray(page, dpi=36) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).astype(np.int16)


def ink_coverage(page) -> tuple[float, float]:
    """(share of dark pixels inside some word box, ink density inside word boxes) at 72 dpi."""
    pix = page.get_pixmap(dpi=72, colorspace=pymupdf.csGRAY)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
    ink = a < 128
    mask = np.zeros_like(ink)
    for w in page.get_text("words"):
        r = pymupdf.Rect(w[:4]) * page.rotation_matrix
        x0, y0, x1, y1 = (int(round(v)) for v in (r.x0 - 1, r.y0 - 1, r.x1 + 1, r.y1 + 1))
        mask[max(0, y0):y1, max(0, x0):x1] = True
    inside = (ink & mask).sum()
    return float(inside / max(1, ink.sum())), float(inside / max(1, mask.sum()))


def ocr(params: dict, ctx: TaskContext | None = None) -> dict:
    return run_inline("ocr", params, ctx)


def text_of(path: Path, password: str | None = None) -> str:
    with pymupdf.open(path) as d:
        if d.needs_pass:
            assert d.authenticate(password or "")
        return "\n".join(p.get_text() for p in d)


def make_signed_like(path: Path, src: Path) -> Path:
    """Add a (fake) signed signature field so the signed-document guard triggers."""
    with pikepdf.open(src) as pdf:
        sig_v = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Sig, Filter=pikepdf.Name("/Adobe.PPKLite")))
        field = pdf.make_indirect(pikepdf.Dictionary(FT=pikepdf.Name.Sig, T=pikepdf.String("Sig1"), V=sig_v))
        pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array([field]), SigFlags=3)
        pdf.save(path)
    return path


# ---------------------------------------------------------------------------- preprocessing
def test_otsu_threshold_separates_bimodal_histogram():
    arr = np.concatenate([np.full(1000, 30, np.uint8), np.full(3000, 220, np.uint8)])
    t = pp.otsu_threshold(arr)
    assert 30 <= t < 220
    img = pp.binarize(Image.fromarray(arr.reshape(40, 100), "L"))
    assert set(np.unique(np.asarray(img)).tolist()) == {0, 255}


@pytest.mark.parametrize("angle", [-6.0, -2.5, 3.0, 7.5])
def test_estimate_skew_recovers_angle_and_sign(angle):
    img = Image.new("L", (1400, 1800), 255)
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 40)
    except OSError:
        font = ImageFont.load_default()
    for row in range(14):
        d.text((120, 150 + row * 100), "The quick brown fox jumps over the lazy dog 1234567", fill=0, font=font)
    rotated = img.rotate(angle, expand=False, fillcolor=255)
    est = pp.estimate_skew(rotated)
    assert est == pytest.approx(angle, abs=0.35)
    straight, _ = pp.rotate_image(rotated, -est)
    assert abs(pp.estimate_skew(straight)) <= 0.3


def test_estimate_skew_blank_page_is_zero():
    assert pp.estimate_skew(Image.new("L", (800, 1000), 255)) == 0.0


@pytest.mark.parametrize("angle", [4.0, -7.0, 90.0, 180.0, 270.0, 33.0])
def test_rotation_back_matrix_maps_points_back(angle):
    img = Image.new("L", (400, 300), 255)
    img.putpixel((300, 50), 0)
    out, back = pp.rotate_image(img, angle)
    ys, xs = np.nonzero(np.asarray(out) < 128)
    x, y = pp.affine_apply(back, xs.mean() + 0.5, ys.mean() + 0.5)
    assert x == pytest.approx(300.5, abs=1.5) and y == pytest.approx(50.5, abs=1.5)


def test_affine_mul_composes_in_application_order():
    scale = (2.0, 0.0, 0.0, 2.0, 0.0, 0.0)
    shift = (1.0, 0.0, 0.0, 1.0, 10.0, 5.0)
    assert pp.affine_apply(pp.affine_mul(scale, shift), 1, 1) == (12.0, 7.0)


def test_parse_tsv_groups_words_into_lines():
    tsv = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
           "4\t1\t1\t1\t1\t0\t10\t10\t200\t30\t-1\t\n"
           "5\t1\t1\t1\t1\t1\t10\t10\t90\t30\t95.5\tHello\n"
           "5\t1\t1\t1\t1\t2\t110\t10\t100\t30\t91.0\tWorld\n"
           "5\t1\t1\t1\t1\t3\t220\t10\t5\t30\t-1\t \n"
           "4\t1\t1\t1\t2\t0\t10\t50\t200\t30\t-1\t\n"
           "5\t1\t1\t1\t2\t1\t10\t50\t120\t30\t88.0\tZweite\n")
    lines = tz.parse_tsv(tsv)
    assert [[w.text for w in ln.words] for ln in lines] == [["Hello", "World"], ["Zweite"]]
    assert lines[0].words[0].conf == pytest.approx(95.5)


def test_language_code_validation_rejects_bad_codes(tmp_path):
    t = tz.Tesseract(exe=tmp_path / "tesseract.exe", tessdata_dirs=[tmp_path])
    (tmp_path / "eng.traineddata").write_bytes(b"x")
    for bad in ["../eng", "en", "eng;rm", "e ng", "x" * 30]:
        with pytest.raises(OperationError) as ei:
            tz.validate_languages([bad], t)
        assert ei.value.code == "invalid_language"
    with pytest.raises(OperationError) as ei:
        tz.validate_languages(["deu"], t)
    assert ei.value.code == "missing_language"
    assert tz.validate_languages("eng", t) == ["eng"]


def test_prepare_tessdata_merges_languages_from_two_folders(tmp_path):
    sys_dir, user_dir, work = tmp_path / "sys", tmp_path / "user", tmp_path / "work"
    for d in (sys_dir, user_dir, work):
        d.mkdir()
    (sys_dir / "eng.traineddata").write_bytes(b"ENG")
    (sys_dir / "osd.traineddata").write_bytes(b"OSD")
    (user_dir / "deu.traineddata").write_bytes(b"DEU")
    t = tz.Tesseract(exe=tmp_path / "tesseract.exe", tessdata_dirs=[sys_dir, user_dir])
    assert tz.prepare_tessdata(t, ["eng", "osd"], work) == sys_dir          # single folder: used directly
    merged = tz.prepare_tessdata(t, ["eng", "deu"], work)
    assert merged.parent == work
    assert (merged / "eng.traineddata").read_bytes() == b"ENG"
    assert (merged / "deu.traineddata").read_bytes() == b"DEU"
    assert tz.validate_languages(["eng", "deu"], t) == ["eng", "deu"]


# ------------------------------------------------------------------------------ discovery
@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_available_languages_and_info():
    langs = engine.available_languages()
    assert "eng" in langs and "osd" not in langs
    info = engine.tesseract_info()
    assert info is not None
    assert Path(info["path"]).is_file()
    assert info["version"].startswith("5")
    assert Path(info["tessdata"]).is_dir()


# ------------------------------------------------------------------------------- OCR task
@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_ocr_scanned_pdf_creates_searchable_identical_looking_pdf(tmp_path, out_dir):
    src = factory.make_scanned_pdf(tmp_path / "scan.pdf", pages=2)
    before_hash = sha256(src)
    out = out_dir / "scan_ocr.pdf"
    txt = out_dir / "scan.txt"
    events = []
    ctx = TaskContext(emit=lambda kind, *p: events.append((kind, p)), cancel_event=threading.Event(),
                      pause_event=threading.Event())
    res = ocr({"input": str(src), "output": str(out), "languages": ["eng"], "dpi": 300, "deskew": True,
               "auto_rotate": True, "text_output": str(txt)}, ctx)
    assert res["status"] == "success", res
    assert sha256(src) == before_hash
    d = res["details"]
    assert d["pages_processed"] == 2 and d["pages_skipped"] == 0
    assert d["mean_confidence"] > 60
    assert d["languages"] == ["eng"]
    assert [p["page"] for p in d["per_page"]] == [1, 2]
    for p in d["per_page"]:
        assert p["words"] >= 30 and p["mean_confidence"] > 60 and p["rotation"] == 0
    assert all(c["status"] in ("pass", "info") for c in res["checks"]), res["checks"]

    text = text_of(out)
    assert "INVOICE" in text and "TOTAL" in text and "AMOUNT" in text
    with pymupdf.open(src) as a, pymupdf.open(out) as b:
        assert b.page_count == a.page_count
        for pa, pb in zip(a, b):
            ga, gb = gray(pa), gray(pb)
            assert ga.shape == gb.shape
            assert np.abs(ga - gb).max() == 0          # invisible text: pixel-identical render
            assert not pa.get_text().strip() and "INVOICE" in pb.get_text()
        cov, density = ink_coverage(b[0])
        assert cov > 0.97 and density > 0.15          # word boxes sit on the printed words
        words = [w[4] for w in b[0].get_text("words")]
        assert words[:6] == ["INVOICE", "2026", "TOTAL", "AMOUNT", "1234", "10"]
    assert txt.read_text(encoding="utf-8").startswith("INVOICE 2026 TOTAL AMOUNT 1234 10")
    assert any(o["path"] == str(txt) for o in res["outputs"])
    fractions = [p[0] for k, p in events if k == "progress" and p[0] is not None]
    assert fractions and fractions[-1] == 1.0
    assert fractions == sorted(fractions)


@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_ocr_skewed_scan_is_deskewed_and_recognised(tmp_path, out_dir):
    src = factory.make_scanned_pdf(tmp_path / "skew.pdf", skew=4)
    res = ocr({"input": str(src), "output": str(out_dir / "skew_ocr.pdf"), "deskew": True})
    assert res["status"] == "success", res
    page = res["details"]["per_page"][0]
    assert page["skew"] == pytest.approx(4.0, abs=0.5)
    assert page["mean_confidence"] > 60
    with pymupdf.open(out_dir / "skew_ocr.pdf") as doc:
        text = doc[0].get_text()
        assert "INVOICE" in text and "TOTAL" in text
        assert ink_coverage(doc[0])[0] > 0.95
        # text lines follow the skew: line direction about 4 degrees upward
        dirs = [ln["dir"] for b in doc[0].get_text("dict")["blocks"] for ln in b.get("lines", [])]
        assert dirs and all(abs(np.degrees(np.arctan2(-dy, dx)) - 4.0) < 0.6 for dx, dy in dirs)


@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_ocr_rotated_page_and_sideways_content(tmp_path, out_dir):
    src = factory.make_scanned_pdf(tmp_path / "r.pdf")
    with pymupdf.open(src) as d:
        d[0].set_cropbox(pymupdf.Rect(20, 30, 590, 770))
        d[0].set_rotation(90)
        d.save(tmp_path / "rot90.pdf")
    res = ocr({"input": str(tmp_path / "rot90.pdf"), "output": str(out_dir / "rot90_ocr.pdf"), "auto_rotate": True})
    assert res["status"] in ("success", "warning"), res
    assert res["details"]["per_page"][0]["rotation"] in (90, 270)
    with pymupdf.open(out_dir / "rot90_ocr.pdf") as doc:
        assert doc[0].rotation == 90                     # the page itself is not changed
        assert "INVOICE 2026 TOTAL AMOUNT 1234 10" in doc[0].get_text()
        cov, density = ink_coverage(doc[0])
        assert cov > 0.95 and density > 0.15


@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_ocr_image_file_input(tmp_path, out_dir):
    img = Image.new("L", (1700, 2200), 255)
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype("arial.ttf", 64)
    for row in range(5):
        d.text((150, 200 + row * 160), f"RECEIPT NUMBER {row} TOTAL", fill=0, font=font)
    src = tmp_path / "receipt.png"
    img.save(src, dpi=(200, 200))
    out = out_dir / "receipt.pdf"
    res = ocr({"input": str(src), "output": str(out), "languages": ["eng"]})
    assert res["status"] == "success", res
    assert res["details"]["source"] == "image"
    with pymupdf.open(out) as doc:
        assert doc.page_count == 1
        assert doc[0].rect.width == pytest.approx(1700 / 200 * 72, abs=0.5)
        assert "RECEIPT NUMBER" in doc[0].get_text()
        assert len(doc[0].get_images()) == 1
    # implausible 72 dpi metadata (phone photo / screenshot): native pixels are used at the OCR dpi
    src72 = tmp_path / "photo72.jpg"
    img.convert("RGB").save(src72, "JPEG", quality=90, dpi=(72, 72))
    res = ocr({"input": str(src72), "output": str(out_dir / "photo72.pdf"), "dpi": 300})
    assert res["status"] == "success", res
    with pymupdf.open(out_dir / "photo72.pdf") as doc:
        assert doc[0].rect.width == pytest.approx(1700 / 300 * 72, abs=0.5)
        assert "RECEIPT NUMBER" in doc[0].get_text()


@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_ocr_missing_language_is_clean_error(scanned_pdf, out_dir):
    out = out_dir / "x.pdf"
    res = ocr({"input": str(scanned_pdf), "output": str(out), "languages": ["xyz"]})
    assert res["status"] == "failed"
    assert res["details"]["error_code"] == "missing_language"
    assert "xyz" in res["message"]
    assert not out.exists()
    res = ocr({"input": str(scanned_pdf), "output": str(out), "languages": ["eng;del"]})
    assert res["details"]["error_code"] == "invalid_language"


@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_ocr_skips_pages_with_text_and_respects_page_selection(tmp_path, text_pdf, out_dir):
    res = ocr({"input": str(text_pdf), "output": str(out_dir / "t.pdf")})
    assert res["status"] == "warning"
    assert res["details"]["pages_skipped"] == 3 and res["details"]["pages_processed"] == 0
    with pymupdf.open(text_pdf) as a, pymupdf.open(out_dir / "t.pdf") as b:
        assert a[0].get_text() == b[0].get_text()

    src = factory.make_scanned_pdf(tmp_path / "three.pdf", pages=3)
    res = ocr({"input": str(src), "output": str(out_dir / "p2.pdf"), "pages": "2"})
    assert res["status"] == "success", res
    assert res["details"]["pages_processed"] == 1
    with pymupdf.open(out_dir / "p2.pdf") as b:
        assert not b[0].get_text().strip() and not b[2].get_text().strip()
        assert "INVOICE 2026 TOTAL AMOUNT 1234 20" in b[1].get_text()


@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_ocr_encrypted_input_keeps_protection(tmp_path, out_dir):
    plain = factory.make_scanned_pdf(tmp_path / "plain.pdf")
    enc = tmp_path / "enc.pdf"
    with pymupdf.open(plain) as d:
        d.save(enc, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret123", owner_pw="owner456")
    out = out_dir / "enc_ocr.pdf"
    res = ocr({"input": str(enc), "output": str(out)})
    assert res["status"] == "failed" and res["details"]["error_code"] == "needs_password"
    res = ocr({"input": str(enc), "output": str(out), "password": "secret123"})
    assert res["status"] == "success", res
    assert "secret123" not in repr(res)
    with pymupdf.open(out) as d:
        assert d.needs_pass
    assert "INVOICE" in text_of(out, "secret123")


@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_ocr_signed_document_guard(tmp_path, scanned_pdf, out_dir):
    signed = make_signed_like(tmp_path / "signed.pdf", scanned_pdf)
    res = ocr({"input": str(signed), "output": str(out_dir / "s.pdf")})
    assert res["status"] == "failed" and res["details"]["error_code"] == "signed_document"
    res = ocr({"input": str(signed), "output": str(out_dir / "s.pdf"), "allow_signature_invalidation": True})
    assert res["status"] == "success"


@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_ocr_cancel_and_never_overwrite_input(scanned_pdf, out_dir):
    ctx = TaskContext.null()
    ctx._cancel.set()
    out = out_dir / "c.pdf"
    res = ocr({"input": str(scanned_pdf), "output": str(out)}, ctx)
    assert res["status"] == "cancelled"
    assert not out.exists() and not list(out_dir.glob(".~zf-*"))
    res = ocr({"input": str(scanned_pdf), "output": str(scanned_pdf)})
    assert res["status"] == "failed" and res["details"]["error_code"] == "would_overwrite"


@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_ocr_preprocessing_options_and_invalid_dpi(scanned_pdf, out_dir):
    res = ocr({"input": str(scanned_pdf), "output": str(out_dir / "b.pdf"), "dpi": 200,
               "preprocess": {"grayscale": True, "binarize": True, "denoise": True, "contrast": True}})
    assert res["status"] == "success", res
    assert res["details"]["preprocess"]["binarize"] is True
    assert "TOTAL" in text_of(out_dir / "b.pdf")
    res = ocr({"input": str(scanned_pdf), "output": str(out_dir / "c.pdf"), "dpi": 5000})
    assert res["status"] == "failed" and res["details"]["error_code"] == "invalid_params"


def test_cli_safe_path_handles_non_ansi_names(tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    plain.mkdir()
    odd = tmp_path / "José_文件"
    odd.mkdir()
    monkeypatch.setattr(tz, "_ansi_codepage", lambda: "ascii")
    assert tz.cli_safe_path(plain) == str(plain) or not str(plain).isascii()
    safe = tz.cli_safe_path(odd)
    assert safe is None or (safe.isascii() and Path(safe).samefile(odd))
    if safe is None:
        with pytest.raises(OperationError) as ei:
            tz.tessdata_arg(odd)
        assert ei.value.code == "tessdata_path"


@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_ocr_with_non_ascii_temp_folder(tmp_path, scanned_pdf, out_dir):
    ctx = TaskContext.null(temp_root=tmp_path / "José_文件")
    res = ocr({"input": str(scanned_pdf), "output": str(out_dir / "u.pdf")}, ctx)
    assert res["status"] == "success", res
    assert "INVOICE" in text_of(out_dir / "u.pdf")


@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_ocr_pipe_mode_when_temp_path_unusable(tmp_path, out_dir, monkeypatch):
    """No CLI-safe temp path -> images go through stdin/stdout (also for orientation detection)."""
    real = tz.cli_safe_path
    monkeypatch.setattr(tz, "cli_safe_path", lambda p: None if "zf-" in str(p) else real(p))
    src = factory.make_scanned_pdf(tmp_path / "r.pdf")
    with pymupdf.open(src) as d:
        d[0].set_rotation(270)
        d.save(tmp_path / "rot.pdf")
    res = ocr({"input": str(tmp_path / "rot.pdf"), "output": str(out_dir / "pipe.pdf"), "auto_rotate": True})
    assert res["status"] in ("success", "warning"), res
    assert res["details"]["per_page"][0]["rotation"] in (90, 270)
    assert "INVOICE 2026 TOTAL" in text_of(out_dir / "pipe.pdf")


@pytest.mark.ocr
@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_tesseract_version_is_cached_on_disk(tmp_path, monkeypatch):
    cache = tmp_path / "tesseract-version.json"
    monkeypatch.setattr(tz, "_version_cache_file", lambda: cache)
    monkeypatch.setattr(tz, "_version_cache", {})
    exe = tz.find_tesseract_exe()
    first = tz.tesseract_version(exe)
    assert first.startswith("5") and cache.is_file()

    def boom(*a, **k):
        raise AssertionError("tesseract must not be started again")
    monkeypatch.setattr(tz, "_version_cache", {})          # new process: memory cache empty
    monkeypatch.setattr(tz, "run_tesseract", boom)
    assert tz.tesseract_version(exe) == first
    assert engine.tesseract_info()["version"] == first


def test_engine_import_is_lightweight():
    """The UI imports the OCR module for available_languages()/tesseract_info(): no numpy/PIL/PyMuPDF."""
    import subprocess
    import sys
    src = str(Path(__file__).resolve().parents[2] / "src")
    code = ("import sys; sys.path.insert(0, %r); import zerofigure.ocr.engine as e; "
            "print(any(m in sys.modules for m in ('numpy', 'PIL', 'pymupdf')))" % src)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False"
