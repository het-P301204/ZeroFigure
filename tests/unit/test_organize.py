"""Tests for organize (zerofigure.pdf_tools.organize)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pikepdf
import pymupdf
import pytest

from fixtures import factory
from zerofigure.workers.pool import run_inline


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def headings(doc) -> list[str]:
    return [(p.get_text().strip().splitlines() or [""])[0] for p in doc]


def make_rotated_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    for i in range(3):
        p = doc.new_page(width=400, height=600)
        p.insert_text((50, 50), f"R{i + 1}", fontsize=18)
    doc[1].set_rotation(90)
    doc.save(path)
    doc.close()
    return path


def test_organize_reorder_rotate_duplicate_delete_blank_insert(text_pdf, encrypted_pdf, out_dir):
    before = (sha(text_pdf), sha(encrypted_pdf))
    out = out_dir / "org.pdf"
    pages = [
        {"src": "", "index": 2, "rotate": 90},          # page 3 rotated
        {"src": "", "index": 0},                        # page 1
        {"blank": True},                                # blank, size of previous page
        {"src": str(encrypted_pdf), "index": 0, "rotate": 180},
        {"src": "", "index": 2},                        # duplicate of page 3, NOT rotated
        {"blank": True, "width": 300, "height": 200},
    ]                                                   # page 2 deleted (omitted)
    r = run_inline("organize", {"input": str(text_pdf), "output": str(out), "pages": pages,
                                "passwords": {str(encrypted_pdf): "secret123"}})
    assert r["status"] == "success", r["message"]
    assert "secret123" not in repr(r)
    d = r["details"]
    assert (d["pages"], d["deleted"], d["rotated"], d["blank"], d["inserted"], d["duplicated"]) == (6, 1, 2, 2, 1, 1)
    doc = pymupdf.open(out)
    assert doc.page_count == 6 and not doc.needs_pass
    assert headings(doc) == ["Page 3 heading", "Page 1 heading", "", "Confidential content", "Page 3 heading", ""]
    assert [p.rotation for p in doc] == [90, 0, 0, 180, 0, 0]
    assert (round(doc[2].rect.width), round(doc[2].rect.height)) == (595, 842)
    assert (round(doc[5].rect.width), round(doc[5].rect.height)) == (300, 200)
    # annotations and links travel with their pages (also on the duplicate)
    for i in (0, 1, 4):
        assert len(list(doc[i].annots())) == 1
        assert [lnk["kind"] for lnk in doc[i].get_links()] == [pymupdf.LINK_URI]
    assert doc[0].get_links()[0]["uri"] == "https://example.com/page3"
    # outline: entries of the deleted page are gone, the rest are re-targeted
    toc = doc.get_toc(simple=True)
    assert [t[1] for t in toc] == ["Chapter 1", "Chapter 3"]
    assert dict((t[1], t[2]) for t in toc)["Chapter 1"] == 2
    assert (sha(text_pdf), sha(encrypted_pdf)) == before


def test_rotation_is_additive(tmp_path, out_dir):
    src = make_rotated_pdf(tmp_path / "rot.pdf")
    r = run_inline("organize", {"input": str(src), "output": str(out_dir / "o.pdf"),
                                "pages": [{"index": 1, "rotate": 90}, {"index": 0, "rotate": 270},
                                          {"index": 2, "rotate": 360}, {"index": 1, "rotate": -90}]})
    assert r["status"] == "success"
    doc = pymupdf.open(out_dir / "o.pdf")
    assert [p.rotation for p in doc] == [180, 270, 0, 0]
    assert headings(doc) == ["R2", "R1", "R3", "R2"]


def test_internal_links_survive_reordering(tmp_path, out_dir):
    src = tmp_path / "links.pdf"
    doc = pymupdf.open()
    for i in range(3):
        doc.new_page().insert_text((72, 72), f"P{i + 1}")
    doc[0].insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(72, 100, 150, 120), "page": 2,
                        "to": pymupdf.Point(0, 0), "zoom": 0})
    doc.save(src)
    doc.close()
    r = run_inline("organize", {"input": str(src), "output": str(out_dir / "o.pdf"),
                                "pages": [{"index": 2}, {"index": 1}, {"index": 0}]})
    assert r["status"] == "success"
    out = pymupdf.open(out_dir / "o.pdf")
    links = out[2].get_links()
    assert len(links) == 1 and links[0]["kind"] == pymupdf.LINK_GOTO and links[0]["page"] == 0


def test_only_foreign_and_blank_pages(text_pdf, mixed_pdf, out_dir):
    r = run_inline("organize", {"input": str(text_pdf), "output": str(out_dir / "o.pdf"),
                                "pages": [{"blank": True}, {"src": str(mixed_pdf), "index": 1},
                                          {"src": str(mixed_pdf), "index": 2}, {"src": str(mixed_pdf), "index": 0}]})
    assert r["status"] == "success"
    doc = pymupdf.open(out_dir / "o.pdf")
    assert headings(doc) == ["", "Mixed content page 2", "Mixed content page 3", "Mixed content page 1"]
    assert (round(doc[0].rect.width), round(doc[0].rect.height)) == (595, 842)
    assert len(doc.get_page_images(1)) >= 1
    assert r["details"]["deleted"] == 3


def test_form_fields_from_other_pdf(text_pdf, form_pdf, out_dir):
    r = run_inline("organize", {"input": str(text_pdf), "output": str(out_dir / "o.pdf"),
                                "pages": [{"index": 0}, {"src": str(form_pdf), "index": 0}]})
    assert r["status"] == "success"
    doc = pymupdf.open(out_dir / "o.pdf")
    names = sorted(w.field_name for w in doc[1].widgets())
    assert names == ["agree", "full_name"]


def test_encrypted_main_input_keeps_encryption(encrypted_pdf, out_dir):
    r = run_inline("organize", {"input": str(encrypted_pdf), "output": str(out_dir / "o.pdf"), "password": "secret123",
                                "pages": [{"index": 0}, {"blank": True}, {"index": 0, "rotate": 90}]})
    assert r["status"] == "success" and r["details"]["encrypted"] is True
    doc = pymupdf.open(out_dir / "o.pdf")
    assert doc.needs_pass and doc.authenticate("secret123")
    assert doc.page_count == 3 and [p.rotation for p in doc] == [0, 0, 90]
    assert "Confidential content" in doc[2].get_text()
    r = run_inline("organize", {"input": str(encrypted_pdf), "output": str(out_dir / "x.pdf"), "pages": [{"index": 0}]})
    assert r["status"] == "failed" and r["details"]["error_code"] == "needs_password"


@pytest.mark.parametrize("pages,code", [
    ([], "invalid_input"),
    ([{"index": 7}], "bad_range"),
    ([{"index": 0, "rotate": 45}], "invalid_input"),
    ([{"index": -1}], "invalid_input"),
    ([{"blank": True, "width": 0, "height": 10}], "invalid_input"),
])
def test_invalid_page_lists(text_pdf, out_dir, pages, code):
    r = run_inline("organize", {"input": str(text_pdf), "output": str(out_dir / "o.pdf"), "pages": pages})
    assert r["status"] == "failed" and r["details"]["error_code"] == code
    assert not (out_dir / "o.pdf").exists()


def test_foreign_pdf_wrong_password(text_pdf, encrypted_pdf, out_dir):
    r = run_inline("organize", {"input": str(text_pdf), "output": str(out_dir / "o.pdf"),
                                "pages": [{"src": str(encrypted_pdf), "index": 0}],
                                "passwords": {str(encrypted_pdf): "wrong"}})
    assert r["status"] == "failed" and r["details"]["error_code"] == "bad_password"


def test_never_overwrites_input(text_pdf):
    before = sha(text_pdf)
    r = run_inline("organize", {"input": str(text_pdf), "output": str(text_pdf), "pages": [{"index": 0}]})
    assert r["details"]["error_code"] == "would_overwrite" and sha(text_pdf) == before


def test_signed_input_is_guarded(text_pdf, tmp_path, out_dir):
    signed = tmp_path / "signed.pdf"
    with pikepdf.open(text_pdf) as pdf:
        v = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Sig, Contents=pikepdf.String(b"\0" * 8)))
        f = pdf.make_indirect(pikepdf.Dictionary(FT=pikepdf.Name.Sig, T=pikepdf.String("Sig1"), V=v))
        pdf.Root.AcroForm = pikepdf.Dictionary(Fields=[f])
        pdf.save(signed)
    r = run_inline("organize", {"input": str(signed), "output": str(out_dir / "o.pdf"), "pages": [{"index": 0}]})
    assert r["details"]["error_code"] == "signed_document"
    r = run_inline("organize", {"input": str(signed), "output": str(out_dir / "o.pdf"), "pages": [{"index": 0}],
                                "allow_signature_invalidation": True})
    assert r["status"] == "success"


def test_large_reverse_order(tmp_path, out_dir):
    src = factory.make_large_pdf(tmp_path / "big.pdf", pages=120)
    pages = [{"index": i} for i in reversed(range(120))]
    r = run_inline("organize", {"input": str(src), "output": str(out_dir / "rev.pdf"), "pages": pages})
    assert r["status"] == "success"
    doc = pymupdf.open(out_dir / "rev.pdf")
    assert headings(doc)[0] == "Large document page 120" and headings(doc)[-1] == "Large document page 1"
