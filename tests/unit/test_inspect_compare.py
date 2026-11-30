"""Tests for inspect and compare (zerofigure.pdf_tools.inspector / compare)."""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

import numpy as np
import pikepdf
import pymupdf
import pytest

from fixtures import factory
from zerofigure.pdf_tools.compare import ssim
from zerofigure.workers.pool import run_inline


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ============================================================================== INSPECT
def test_inspect_image_pdf_dpi_and_storage(image_pdf):
    before = sha(image_pdf)
    r = run_inline("inspect", {"input": str(image_pdf)})
    assert r["status"] == "success"
    d = r["details"]
    assert d["file"]["pages"] == 2 and d["file"]["encrypted"] is False and d["file"]["version"] == "1.7"
    assert len(d["images"]) == 2
    for im in d["images"]:
        assert (im["width"], im["height"]) == (1600, 1100)
        assert im["dpi_x"] == pytest.approx(300, abs=2) and im["dpi_y"] == pytest.approx(300, abs=2)
        assert im["bytes"] > 0 and im["bpc"] == 8
    assert d["page_sizes"] == [{"w": 612, "h": 792, "count": 2, "name": "Letter"}]
    st = d["storage"]
    assert set(st) == {"images", "fonts", "content", "attachments", "other", "overhead"}
    assert sum(st.values()) == d["file"]["size"]
    assert st["images"] / d["file"]["size"] > 0.9
    assert any("Images make up" in rec for rec in d["recommendations"])
    assert sha(image_pdf) == before


def test_inspect_jpeg_filter_and_high_dpi_recommendation(tmp_path):
    src = factory.make_image_pdf(tmp_path / "hi.pdf", fmt="JPEG", size=(2400, 1650))   # ~450 dpi
    d = run_inline("inspect", {"input": str(src)})["details"]
    assert {im["filter"] for im in d["images"]} == {"DCTDecode"}
    assert all(im["dpi_x"] > 440 for im in d["images"])
    assert any(rec.startswith("2 images are above 300 dpi") for rec in d["recommendations"])


def test_inspect_text_pdf_fonts_annots_links_toc(text_pdf):
    d = run_inline("inspect", {"input": str(text_pdf)})["details"]
    names = {f["name"]: f for f in d["fonts"]}
    assert set(names) == {"Helvetica", "Times-Roman"}
    assert all(not f["embedded"] and not f["subset"] and f["type"] == "Type1" for f in names.values())
    assert d["annotations"] == {"total": 9, "by_type": {"Link": 3, "Text": 3, "Popup": 3}}
    assert d["external_links"] == [f"https://example.com/page{i}" for i in (1, 2, 3)]
    assert d["bookmarks"] == {"count": 3, "max_depth": 1}
    assert d["metadata"]["Title"] == "ZeroFigure Test Document"
    assert d["file"]["producer"] == "ZeroFigure tests" and d["file"]["creator"] == "pytest"
    assert d["images"] == [] and d["javascript"] == 0 and d["attachments"] == []
    assert any("not embedded" in rec for rec in d["recommendations"])


def test_inspect_forms(form_pdf):
    d = run_inline("inspect", {"input": str(form_pdf)})["details"]
    assert d["forms"] == {"fields": 2, "by_type": {"text": 1, "checkbox": 1}}
    assert d["annotations"]["by_type"] == {"Widget": 2}


def test_inspect_encrypted(encrypted_pdf):
    r = run_inline("inspect", {"input": str(encrypted_pdf)})
    assert r["status"] == "failed" and r["details"]["error_code"] == "needs_password"
    r = run_inline("inspect", {"input": str(encrypted_pdf), "password": "secret123"})
    f = r["details"]["file"]
    assert f["encrypted"] is True and f["encryption_method"] == "AES-256"
    assert "secret123" not in repr(r)


def test_inspect_attachments_javascript_duplicates_scanned(tmp_path):
    src = tmp_path / "rich.pdf"
    doc = pymupdf.open()
    p1 = doc.new_page()
    p1.insert_text((72, 72), "Has text")
    jpg = factory.image_bytes(factory.photo_image(400, 300, seed=3), "JPEG", quality=80)
    p2 = doc.new_page()
    p2.insert_image(p2.rect, stream=jpg)                       # image-only page (scan-like)
    doc.embfile_add("big.bin", b"x" * 50000, filename="big.bin")
    doc.save(src)
    doc.close()
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.Root.OpenAction = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.JavaScript,
                                                                    JS=pikepdf.String("app.alert('x')")))
        # a second, byte-identical copy of the image on page 1
        img = next(iter(pdf.pages[1].resources.XObject.values()))
        dup = pikepdf.Stream(pdf, img.read_raw_bytes())
        for k, v in img.stream_dict.items():
            if k != "/Length":
                dup[k] = v
        pdf.pages[0].obj.Resources.XObject = pikepdf.Dictionary(Dup=dup)
        pdf.save(src)
    d = run_inline("inspect", {"input": str(src)})["details"]
    assert d["attachments"] == [{"name": "big.bin", "size": 50000}]
    assert d["javascript"] == 1
    recs = " | ".join(d["recommendations"])
    assert "1 embedded file" in recs and "Metadata Cleaner" in recs
    assert "1 JavaScript action" in recs
    assert "1 duplicate image" in recs
    assert "1 page contains only images" in recs
    assert d["storage"]["attachments"] > 0


def test_inspect_is_fast_on_300_pages(tmp_path):
    src = factory.make_large_pdf(tmp_path / "large.pdf", pages=300)
    t0 = time.perf_counter()
    r = run_inline("inspect", {"input": str(src)})
    elapsed = time.perf_counter() - t0
    assert r["status"] == "success" and r["details"]["file"]["pages"] == 300
    assert r["details"]["page_sizes"][0]["count"] == 300
    assert elapsed < 3.0, elapsed


# ============================================================================== COMPARE
def test_ssim_basics():
    rng = np.random.default_rng(0)
    a = rng.integers(0, 256, (80, 90)).astype(np.float64)
    assert ssim(a, a) == pytest.approx(1.0)
    noisy = np.clip(a + rng.normal(0, 25, a.shape), 0, 255)
    assert 0 < ssim(a, noisy) < 0.95
    assert ssim(np.full((40, 40), 255.0), np.full((40, 40), 255.0)) == pytest.approx(1.0)
    with pytest.raises(ValueError):
        ssim(a, a[:, :-1])


def test_compare_same_file_is_byte_identical(text_pdf):
    r = run_inline("compare", {"a": str(text_pdf), "b": str(text_pdf)})
    d = r["details"]
    assert r["status"] == "success" and d["identical_bytes"] is True and d["verdict"] == "Byte-identical files."
    assert d["text"]["identical"] is True and d["visual"]["identical"] is True
    assert d["pages"] == [3, 3] and d["sizes"][0] == d["sizes"][1]
    assert all(p["ssim"] == pytest.approx(1.0) for p in d["visual"]["pages"])


def test_compare_regenerated_copy_is_content_identical(tmp_path):
    a = factory.make_text_pdf(tmp_path / "a.pdf")
    b = factory.make_text_pdf(tmp_path / "b.pdf")
    d = run_inline("compare", {"a": str(a), "b": str(b)})["details"]
    assert d["text"]["identical"] is True and d["visual"]["identical"] is True
    s = d["structure"]
    assert s["bookmarks_equal"] and s["links_equal"] and s["fonts_a"] == s["fonts_b"] == ["Helvetica", "Times-Roman"]
    assert d["verdict"].startswith("Content identical and visually indistinguishable")


def test_compare_detects_text_and_visual_changes_with_diff_png(text_pdf, tmp_path):
    changed = tmp_path / "changed.pdf"
    doc = pymupdf.open(text_pdf)
    doc[1].insert_text((300, 450), "INSERTED CHANGE", fontsize=22)
    doc.save(changed)
    doc.close()
    diff_dir = tmp_path / "diffs"
    before = (sha(text_pdf), sha(changed))
    r = run_inline("compare", {"a": str(text_pdf), "b": str(changed), "diff_dir": str(diff_dir), "dpi": 72})
    d = r["details"]
    assert d["text"]["identical"] is False and d["text"]["changed_pages"] == [2]
    assert ("+", "INSERTED CHANGE") in [tuple(x) for x in d["text"]["pages"][1]["diff"]]
    assert d["text"]["pages"][0]["identical"] and d["text"]["pages"][1]["ratio"] < 1
    vp = d["visual"]["pages"]
    assert vp[0]["ssim"] == pytest.approx(1.0) and vp[0]["diff_png"] is None
    assert vp[1]["ssim"] < 0.999 and vp[1]["diff_png"]
    png = Path(vp[1]["diff_png"])
    assert png.exists() and png.parent == diff_dir and png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert vp[1]["changed_pixels"] > 0
    assert "text content differs" in d["verdict"] or d["verdict"].startswith("Different")
    assert (sha(text_pdf), sha(changed)) == before


def test_compare_visually_similar_but_not_identical(image_pdf, jpeg_pdf):
    # same layout, PNG vs JPEG images: same text, visually similar, not identical
    d = run_inline("compare", {"a": str(image_pdf), "b": str(jpeg_pdf)})["details"]
    assert d["text"]["identical"] is True
    assert d["visual"]["similar"] is True and d["visual"]["identical"] is False
    assert 0.98 <= d["visual"]["min_ssim"] < 0.999
    assert d["verdict"].startswith("Content identical (same text); visually similar")


def test_compare_page_count_and_structure_differences(text_pdf, mixed_pdf):
    r = run_inline("compare", {"a": str(text_pdf), "b": str(mixed_pdf)})
    d = r["details"]
    assert d["pages"] == [3, 4] and d["text"]["identical"] is False
    assert d["visual"]["pages"][3]["ssim"] is None
    assert d["structure"]["bookmarks_equal"] is False and d["structure"]["images_b"] > d["structure"]["images_a"]
    assert d["verdict"].startswith("Different: page count 3 vs 4")


def test_compare_max_pages_and_passwords(encrypted_pdf, tmp_path):
    big = factory.make_large_pdf(tmp_path / "big.pdf", pages=12)
    r = run_inline("compare", {"a": str(big), "b": str(big), "max_pages": 5})
    assert r["details"]["compared_pages"] == 5 and len(r["details"]["visual"]["pages"]) == 5
    assert any("first 5 of 12" in w for w in r["warnings"])
    r = run_inline("compare", {"a": str(encrypted_pdf), "b": str(encrypted_pdf), "password_a": "secret123"})
    assert r["status"] == "failed" and r["details"]["error_code"] == "needs_password"
    r = run_inline("compare", {"a": str(encrypted_pdf), "b": str(encrypted_pdf), "password_a": "secret123",
                               "password_b": "secret123"})
    assert r["details"]["text"]["identical"] is True


def test_compare_without_diff_dir_writes_nothing(text_pdf, tmp_path):
    changed = tmp_path / "c.pdf"
    doc = pymupdf.open(text_pdf)
    doc[0].draw_rect(pymupdf.Rect(100, 100, 200, 200), fill=(0, 0, 0))
    doc.save(changed)
    doc.close()
    files_before = set(os.listdir(tmp_path))
    d = run_inline("compare", {"a": str(text_pdf), "b": str(changed)})["details"]
    assert d["visual"]["pages"][0]["diff_png"] is None and d["visual"]["pages"][0]["ssim"] < 0.999
    assert d["text"]["identical"] is True
    assert set(os.listdir(tmp_path)) == files_before
