"""Tests for the QA engine (zerofigure.validation)."""
from __future__ import annotations

import io
import shutil
import threading
import zlib
from pathlib import Path

import numpy as np
import pikepdf
import pymupdf
import pytest
from PIL import Image

from fixtures import factory
from zerofigure.validation.ssim import ssim
from zerofigure.validation.verify import verify_documents
from zerofigure.workers.types import FAIL, PASS, WARN, Cancelled, TaskContext


# =========================================================================== helpers
def status(checks, name: str) -> str:
    for c in checks:
        if c.name == name:
            return c.status
    raise AssertionError(f"no check named {name!r}: {[c.name for c in checks]}")


def detail(checks, name: str) -> str:
    return next(c.detail for c in checks if c.name == name)


def verify(a: Path, b: Path, lossless: bool = True, level: str = "standard", **kw):
    return verify_documents(str(a), str(b), mode="lossless" if lossless else "balanced", level=level,
                            ctx=TaskContext.null(), expect_lossless=lossless, **kw)


def edit(src: Path, dst: Path, fn) -> Path:
    doc = pymupdf.open(str(src))
    fn(doc)
    doc.save(str(dst))
    doc.close()
    return dst


def replace_first_image(src: Path, dst: Path, fn) -> Path:
    """Re-encode the first image of page 1 after applying ``fn`` to its pixel array."""
    pdf = pikepdf.open(str(src))
    img = next(iter(pdf.pages[0].obj.Resources.XObject.values()))
    w, h = int(img.Width), int(img.Height)
    if img.get("/Filter") == "/DCTDecode":
        arr = np.array(Image.open(io.BytesIO(img.read_raw_bytes())).convert("RGB"))
    else:
        arr = np.frombuffer(img.read_bytes(), np.uint8).reshape(h, w, 3).copy()
    arr, filt = fn(arr)
    if filt == "jpeg":
        buf = io.BytesIO()
        Image.fromarray(arr, "RGB").save(buf, "JPEG", quality=85)
        img.write(buf.getvalue(), filter=pikepdf.Name.DCTDecode)
    else:
        img.write(zlib.compress(arr.tobytes()), filter=pikepdf.Name.FlateDecode)
    pdf.save(str(dst))
    return dst


# =========================================================================== SSIM
def test_ssim_identical_is_one():
    a = (np.random.default_rng(1).random((120, 90)) * 255).astype(np.uint8)
    assert ssim(a, a.copy()) == 1.0
    assert ssim(a.astype(np.float64) / 255.0, a.astype(np.float64) / 255.0) == 1.0


def test_ssim_decreases_with_noise():
    img = np.asarray(factory.photo_image(200, 150, seed=4).convert("L"), dtype=np.float64)
    rng = np.random.default_rng(0)
    weak = np.clip(img + rng.normal(0, 5, img.shape), 0, 255)
    strong = np.clip(img + rng.normal(0, 40, img.shape), 0, 255)
    s_weak, s_strong = ssim(img, weak), ssim(img, strong)
    assert 0.0 < s_strong < s_weak < 1.0
    assert s_weak > 0.8 and s_strong < 0.6
    assert abs(ssim(img, weak) - ssim(weak, img)) < 1e-12  # symmetric


def test_ssim_scale_invariance_and_validation():
    img = np.asarray(factory.photo_image(64, 48, seed=2).convert("L"), dtype=np.uint8)
    noisy = np.clip(img.astype(int) + 10, 0, 255).astype(np.uint8)
    assert abs(ssim(img, noisy) - ssim(img / 255.0, noisy / 255.0)) < 1e-9
    inverted = 255 - img
    assert ssim(img, inverted) < 0.2
    with pytest.raises(ValueError):
        ssim(img, img[:-1])
    tiny = np.array([[0, 255], [255, 0]], dtype=np.uint8)
    assert ssim(tiny, tiny) == 1.0
    assert ssim(tiny, 255 - tiny) < 0.5
    flat = np.full((20, 20), 200, np.uint8)
    assert ssim(flat, flat + 1) > 0.99


# =========================================================================== verify: identical & lossy
@pytest.mark.parametrize("fixture", ["text_pdf", "mixed_pdf", "form_pdf"])
def test_identical_copy_passes(request, tmp_path, fixture):
    src = request.getfixturevalue(fixture)
    copy = tmp_path / "copy.pdf"
    shutil.copyfile(src, copy)
    checks = verify(src, copy, lossless=True, level="thorough")
    assert all(c.status in ("pass", "info") for c in checks), checks
    assert "pixel-identical" in detail(checks, "Visual similarity (SSIM)")
    assert "150 dpi" in detail(checks, "Visual similarity (SSIM)")


def test_level_page_selection(tmp_path):
    big = factory.make_large_pdf(tmp_path / "large.pdf", pages=40)
    copy = tmp_path / "copy.pdf"
    shutil.copyfile(big, copy)
    assert "3 page(s) at 50 dpi" in detail(verify(big, copy, level="quick"), "Visual similarity (SSIM)")
    assert "10 page(s) at 72 dpi" in detail(verify(big, copy, level="standard"), "Visual similarity (SSIM)")
    assert "40 page(s) at 72/150 dpi" in detail(verify(big, copy, level="thorough"), "Visual similarity (SSIM)")


def test_ssim_is_not_proof_of_losslessness(tmp_path, image_pdf):
    """A single changed pixel keeps SSIM ~1 but must FAIL the lossless image check."""
    def poke(arr):
        arr[500, 800] = 255 - arr[500, 800]
        return arr, "flate"

    changed = replace_first_image(image_pdf, tmp_path / "poked.pdf", poke)
    checks = verify(image_pdf, changed, lossless=True)
    assert status(checks, "Images") == FAIL
    assert status(checks, "Text content") == PASS


def test_lossy_reencode_passes_lossy_check_but_fails_lossless(tmp_path, image_pdf):
    lossy = replace_first_image(image_pdf, tmp_path / "lossy.pdf", lambda a: (a, "jpeg"))
    lossy_checks = verify(image_pdf, lossy, lossless=False)
    assert status(lossy_checks, "Images") == PASS
    assert status(lossy_checks, "Visual similarity (SSIM)") in (PASS, WARN)
    assert not any(c.status == FAIL for c in lossy_checks)
    assert status(verify(image_pdf, lossy, lossless=True), "Images") == FAIL


def test_destroyed_image_fails_ssim(tmp_path, image_pdf):
    black = replace_first_image(image_pdf, tmp_path / "black.pdf", lambda a: (np.zeros_like(a), "flate"))
    checks = verify(image_pdf, black, lossless=False)
    assert status(checks, "Visual similarity (SSIM)") == FAIL


# =========================================================================== verify: detected changes
def test_text_change_detected(tmp_path, text_pdf):
    def change(doc):
        doc[1].insert_text((300, 300), "Injected words", fontsize=12)

    bad = edit(text_pdf, tmp_path / "text_changed.pdf", change)
    checks = verify(text_pdf, bad, lossless=False)
    assert status(checks, "Text content") == FAIL
    assert "2" in detail(checks, "Text content")


def test_bookmarks_links_annotations_detected(tmp_path, text_pdf):
    def drop_toc(doc):
        doc.set_toc(doc.get_toc()[:-1])

    def drop_link(doc):
        doc[0].delete_link(doc[0].get_links()[0])

    def drop_annot(doc):
        doc[2].delete_annot(next(doc[2].annots()))

    assert status(verify(text_pdf, edit(text_pdf, tmp_path / "a.pdf", drop_toc)), "Bookmarks") == FAIL
    assert status(verify(text_pdf, edit(text_pdf, tmp_path / "b.pdf", drop_link)), "Links") == FAIL
    assert status(verify(text_pdf, edit(text_pdf, tmp_path / "c.pdf", drop_annot)), "Annotations") == FAIL


def test_form_value_change_detected(tmp_path, form_pdf):
    def change(doc):
        for w in doc[0].widgets():
            if w.field_name == "full_name":
                w.field_value = "Grace Hopper"
                w.update()

    checks = verify(form_pdf, edit(form_pdf, tmp_path / "form2.pdf", change))
    assert status(checks, "Form fields") == FAIL


def test_geometry_and_page_count_detected(tmp_path, text_pdf):
    def rotate(doc):
        doc[0].set_rotation(90)

    def drop_page(doc):
        doc.delete_page(1)

    assert status(verify(text_pdf, edit(text_pdf, tmp_path / "r.pdf", rotate)), "Page geometry") == FAIL
    assert status(verify(text_pdf, edit(text_pdf, tmp_path / "d.pdf", drop_page)), "Page count") == FAIL


def test_metadata_checks(tmp_path, text_pdf):
    def change(doc):
        m = doc.metadata
        m["author"] = "Someone Else"
        doc.set_metadata(m)

    changed = edit(text_pdf, tmp_path / "meta.pdf", change)
    assert status(verify(text_pdf, changed), "Metadata") == FAIL
    copy = tmp_path / "copy.pdf"
    shutil.copyfile(text_pdf, copy)
    assert status(verify(text_pdf, copy, options={"strip_metadata": True}), "Metadata") == FAIL
    stripped = tmp_path / "stripped.pdf"
    with pikepdf.open(str(text_pdf)) as pdf:
        del pdf.trailer["/Info"]
        pdf.save(str(stripped))
    assert status(verify(text_pdf, stripped, options={"strip_metadata": True}), "Metadata") == PASS


def test_accessibility_tags_detected(tmp_path, text_pdf):
    tagged = tmp_path / "tagged.pdf"
    with pikepdf.open(str(text_pdf)) as pdf:
        elem = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.P,
                                                    Pg=pdf.pages[0].obj, K=0))
        root = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot, K=elem))
        elem.P = root
        pdf.Root.StructTreeRoot = root
        pdf.Root.MarkInfo = pikepdf.Dictionary(Marked=True)
        pdf.save(str(tagged))
    untagged = tmp_path / "untagged.pdf"
    with pikepdf.open(str(tagged)) as pdf:
        del pdf.Root["/StructTreeRoot"]
        pdf.save(str(untagged))
    copy = tmp_path / "copy.pdf"
    shutil.copyfile(tagged, copy)
    assert status(verify(tagged, copy), "Accessibility tags") == PASS
    assert status(verify(tagged, untagged), "Accessibility tags") == FAIL


def test_broken_output_fails_structure(tmp_path, text_pdf):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.7\nthis is not a pdf body\n")
    checks = verify(text_pdf, broken)
    assert status(checks, "Structure") == FAIL
    assert len(checks) == 1


def test_encrypted_original_with_password(tmp_path, encrypted_pdf):
    plain = tmp_path / "plain.pdf"
    with pikepdf.open(str(encrypted_pdf), password="secret123") as pdf:
        pdf.save(str(plain), encryption=False)
    checks = verify_documents(str(encrypted_pdf), str(plain), mode="lossless", level="quick", ctx=None,
                              password="secret123", expect_lossless=True)
    assert status(checks, "Text content") == PASS
    assert not any(c.status == FAIL for c in checks)


def test_verify_honours_cancellation(tmp_path, text_pdf):
    copy = tmp_path / "copy.pdf"
    shutil.copyfile(text_pdf, copy)
    ctx = TaskContext(cancel_event=threading.Event())
    ctx._cancel.set()
    with pytest.raises(Cancelled):
        verify_documents(str(text_pdf), str(copy), mode="lossless", level="standard", ctx=ctx,
                         expect_lossless=True)
