"""Tests for merge and split (zerofigure.pdf_tools.merge / split)."""
from __future__ import annotations

import hashlib
import io
import os
import threading
from pathlib import Path

import pikepdf
import pymupdf
import pytest

from fixtures import factory
from zerofigure.workers.pool import run_inline
from zerofigure.workers.types import TaskContext


# ----------------------------------------------------------------------------- helpers
def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def page_headings(path: Path, password: str | None = None) -> list[str]:
    doc = pymupdf.open(path)
    if password:
        doc.authenticate(password)
    out = [(p.get_text().strip().splitlines() or [""])[0] for p in doc]
    doc.close()
    return out


def make_linked_pdf(path: Path, pages: int = 4) -> Path:
    """Pages with headings 'L1'.. and an internal GoTo link on page 1 -> page 3."""
    doc = pymupdf.open()
    for i in range(pages):
        p = doc.new_page()
        p.insert_text((72, 72), f"L{i + 1}", fontsize=20)
    doc[0].insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(72, 100, 200, 120), "page": 2,
                        "to": pymupdf.Point(72, 72), "zoom": 0})
    doc.save(path)
    doc.close()
    return path


def make_photo_pages(path: Path, pages: int = 8) -> Path:
    """Each page carries its own distinct JPEG (~25-60 KB)."""
    doc = pymupdf.open()
    for i in range(pages):
        p = doc.new_page(width=612, height=792)
        img = factory.photo_image(700, 500, seed=100 + i)
        p.insert_image(pymupdf.Rect(36, 36, 576, 420), stream=factory.image_bytes(img, "JPEG", quality=85))
        p.insert_text((36, 450), f"Photo page {i + 1}", fontsize=14)
    doc.save(path, garbage=3, deflate=True)
    doc.close()
    return path


def make_shared_resources_pdf(path: Path, pages: int = 4) -> Path:
    """All pages share ONE /Resources dict containing every page's image (common in the wild)."""
    import zlib
    pdf = pikepdf.new()
    xobjs = {}
    for i in range(pages):
        img = factory.photo_image(300, 200, seed=i + 40)
        st = pikepdf.Stream(pdf, zlib.compress(img.tobytes()))
        st.Type, st.Subtype = pikepdf.Name.XObject, pikepdf.Name.Image
        st.Width, st.Height, st.BitsPerComponent = 300, 200, 8
        st.ColorSpace, st.Filter = pikepdf.Name.DeviceRGB, pikepdf.Name.FlateDecode
        xobjs[f"/Im{i}"] = st
    res = pdf.make_indirect(pikepdf.Dictionary(XObject=pikepdf.Dictionary(xobjs)))
    for i in range(pages):
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj.Resources = res
        pg.obj.Contents = pdf.make_stream(f"q 300 0 0 200 50 400 cm /Im{i} Do Q".encode())
    pdf.save(path)
    return path


def make_signed_like_pdf(path: Path, source: Path) -> Path:
    """A PDF with a *signed* signature field (/FT /Sig with /V) - enough for the guard."""
    with pikepdf.open(source) as pdf:
        sig_v = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Sig, Filter=pikepdf.Name("/Adobe.PPKLite"),
                                                     Contents=pikepdf.String(b"\0" * 16)))
        field = pdf.make_indirect(pikepdf.Dictionary(FT=pikepdf.Name.Sig, T=pikepdf.String("Signature1"), V=sig_v,
                                                     Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Widget,
                                                     Rect=[0, 0, 0, 0], P=pdf.pages[0].obj))
        pdf.Root.AcroForm = pikepdf.Dictionary(Fields=[field], SigFlags=3)
        pdf.pages[0].obj.Annots = pdf.make_indirect(pikepdf.Array([field]))
        pdf.save(path)
    return path


def image_xobject_count(path: Path) -> int:
    with pikepdf.open(path) as pdf:
        return sum(1 for o in pdf.objects if isinstance(o, pikepdf.Stream) and o.get("/Subtype") == pikepdf.Name.Image)


# ============================================================================== MERGE
def test_merge_ranges_bookmarks_and_page_counts(text_pdf, mixed_pdf, out_dir):
    before = (sha(text_pdf), sha(mixed_pdf))
    out = out_dir / "merged.pdf"
    r = run_inline("merge", {"inputs": [{"path": str(text_pdf), "pages": "2-3"}, {"path": str(mixed_pdf)}],
                             "output": str(out)})
    assert r["status"] == "success", r["message"]
    assert r["outputs"][0]["pages"] == 6 and out.exists()
    doc = pymupdf.open(out)
    assert doc.page_count == 6
    assert doc.is_repaired is False
    toc = doc.get_toc(simple=True)
    # file bookmark + re-based source outlines nested one level deeper
    assert toc == [[1, "text (pages 2-3)", 1], [2, "Chapter 2", 1], [2, "Chapter 3", 2],
                   [1, "mixed", 3], [2, "Start", 3], [3, "Section A", 4], [2, "End", 6]]
    assert page_headings(out)[:2] == ["Page 2 heading", "Page 3 heading"]
    doc.close()
    assert (sha(text_pdf), sha(mixed_pdf)) == before
    assert r["details"]["files"][0]["range"] == "2-3"


def test_merge_without_file_bookmarks_keeps_original_levels(text_pdf, mixed_pdf, out_dir):
    out = out_dir / "m.pdf"
    r = run_inline("merge", {"inputs": [{"path": str(mixed_pdf)}, {"path": str(text_pdf), "pages": "3,1"}],
                             "output": str(out), "file_bookmarks": False})
    assert r["status"] == "success"
    doc = pymupdf.open(out)
    assert doc.get_toc(simple=True) == [[1, "Start", 1], [2, "Section A", 2], [1, "End", 4],
                                        [1, "Chapter 1", 6], [1, "Chapter 3", 5]]
    assert page_headings(out)[4:] == ["Page 3 heading", "Page 1 heading"]


def test_merge_no_bookmarks(text_pdf, out_dir):
    out = out_dir / "nob.pdf"
    r = run_inline("merge", {"inputs": [{"path": str(text_pdf)}, {"path": str(text_pdf)}], "output": str(out),
                             "keep_bookmarks": False, "file_bookmarks": False})
    assert r["status"] == "success"
    doc = pymupdf.open(out)
    assert doc.page_count == 6 and doc.get_toc() == []


def test_merge_keeps_links_annotations_and_retargets_internal_links(text_pdf, tmp_path, out_dir):
    linked = make_linked_pdf(tmp_path / "linked.pdf")
    out = out_dir / "links.pdf"
    # pages "3,1": the GoTo link on source page 1 must now point to output page 2 (source page 3)
    r = run_inline("merge", {"inputs": [{"path": str(text_pdf)}, {"path": str(linked), "pages": "3,1"}],
                             "output": str(out)})
    assert r["status"] == "success"
    doc = pymupdf.open(out)
    uris = [lnk["uri"] for i in range(3) for lnk in doc[i].get_links() if lnk["kind"] == pymupdf.LINK_URI]
    assert uris == [f"https://example.com/page{i}" for i in (1, 2, 3)]
    assert sum(1 for i in range(3) for a in doc[i].annots() if a.type[1] == "Text") == 3
    gotos = [lnk for lnk in doc[4].get_links() if lnk["kind"] == pymupdf.LINK_GOTO]
    assert len(gotos) == 1 and gotos[0]["page"] == 3      # output page 4 (0-based 3) = source page 3
    assert r["details"]["links_relinked"] == 1


def test_merge_encrypted_input_and_wrong_password(text_pdf, encrypted_pdf, out_dir):
    out = out_dir / "enc.pdf"
    r = run_inline("merge", {"inputs": [{"path": str(text_pdf)}, {"path": str(encrypted_pdf), "password": "secret123"}],
                             "output": str(out)})
    assert r["status"] == "warning"
    assert any("not encrypted" in w for w in r["warnings"])
    assert "secret123" not in repr(r)
    doc = pymupdf.open(out)
    assert not doc.needs_pass and doc.page_count == 4
    assert "Confidential content" in doc[3].get_text()
    bad = run_inline("merge", {"inputs": [{"path": str(encrypted_pdf), "password": "nope"}],
                               "output": str(out_dir / "bad.pdf")})
    assert bad["status"] == "failed" and bad["details"]["error_code"] == "bad_password"
    missing = run_inline("merge", {"inputs": [{"path": str(encrypted_pdf)}], "output": str(out_dir / "bad.pdf")})
    assert missing["details"]["error_code"] == "needs_password"
    assert not (out_dir / "bad.pdf").exists()


def test_merge_never_overwrites_input(text_pdf):
    before = sha(text_pdf)
    r = run_inline("merge", {"inputs": [{"path": str(text_pdf)}], "output": str(text_pdf)})
    assert r["status"] == "failed" and r["details"]["error_code"] == "would_overwrite"
    assert sha(text_pdf) == before


def test_merge_bad_range(text_pdf, out_dir):
    r = run_inline("merge", {"inputs": [{"path": str(text_pdf), "pages": "7-9"}], "output": str(out_dir / "x.pdf")})
    assert r["status"] == "failed" and r["details"]["error_code"] == "bad_range"


def test_merge_signed_document_guard(text_pdf, tmp_path, out_dir):
    signed = make_signed_like_pdf(tmp_path / "signed.pdf", text_pdf)
    r = run_inline("merge", {"inputs": [{"path": str(signed)}, {"path": str(text_pdf)}], "output": str(out_dir / "s.pdf")})
    assert r["status"] == "failed" and r["details"]["error_code"] == "signed_document"
    assert not (out_dir / "s.pdf").exists()
    r = run_inline("merge", {"inputs": [{"path": str(signed)}, {"path": str(text_pdf)}], "output": str(out_dir / "s.pdf"),
                             "allow_signature_invalidation": True})
    assert r["status"] in ("success", "warning") and (out_dir / "s.pdf").exists()


def test_merge_reports_progress_and_can_be_cancelled(text_pdf, mixed_pdf, out_dir):
    events = []
    ctx = TaskContext(emit=lambda kind, *p: events.append((kind, p)), cancel_event=threading.Event(),
                      pause_event=threading.Event())
    r = run_inline("merge", {"inputs": [{"path": str(text_pdf)}, {"path": str(mixed_pdf)}],
                             "output": str(out_dir / "p.pdf")}, ctx)
    assert r["status"] == "success"
    fractions = [p[0] for k, p in events if k == "progress" and p[0] is not None]
    assert fractions[-1] == 1.0 and len(fractions) >= 4
    assert fractions == sorted(fractions)
    cancel = threading.Event()
    cancel.set()
    ctx2 = TaskContext(emit=None, cancel_event=cancel, pause_event=threading.Event())
    r2 = run_inline("merge", {"inputs": [{"path": str(text_pdf)}, {"path": str(mixed_pdf)}],
                              "output": str(out_dir / "c.pdf")}, ctx2)
    assert r2["status"] == "cancelled"
    assert not (out_dir / "c.pdf").exists()
    assert not list(out_dir.glob(".~zf-*"))


def test_merge_with_compress_option(text_pdf, image_pdf, out_dir):
    pytest.importorskip("zerofigure.compression.engine")
    from zerofigure.compression import engine
    if not hasattr(engine, "compress_file"):
        pytest.skip("compress_file not implemented yet")
    out = out_dir / "mc.pdf"
    r = run_inline("merge", {"inputs": [{"path": str(text_pdf)}, {"path": str(image_pdf)}], "output": str(out),
                             "compress": {"mode": "lossless"}})
    assert r["status"] in ("success", "warning"), r["message"]
    assert pymupdf.open(out).page_count == 5
    if r["details"]["compressed"]:
        assert r["output_size"] <= r["details"]["compression"]["before"]


def test_merge_with_protect_option(text_pdf, mixed_pdf, out_dir):
    pytest.importorskip("zerofigure.encryption.protect")
    from zerofigure.encryption import protect
    if not hasattr(protect, "apply_protection"):
        pytest.skip("apply_protection not implemented yet")
    out = out_dir / "mp.pdf"
    r = run_inline("merge", {"inputs": [{"path": str(text_pdf)}, {"path": str(mixed_pdf)}], "output": str(out),
                             "protect": {"user_password": "Open-Sesame-42", "owner_password": "",
                                         "permissions": {"print": True}}})
    assert r["status"] in ("success", "warning"), r["message"]
    assert "Open-Sesame-42" not in repr(r)
    doc = pymupdf.open(out)
    assert doc.needs_pass and doc.authenticate("Open-Sesame-42") and doc.page_count == 7


def test_merge_compress_then_protect(text_pdf, image_pdf, out_dir):
    pytest.importorskip("zerofigure.compression.engine")
    pytest.importorskip("zerofigure.encryption.protect")
    from zerofigure.compression import engine
    from zerofigure.encryption import protect
    if not (hasattr(engine, "compress_file") and hasattr(protect, "apply_protection")):
        pytest.skip("compress/protect not implemented yet")
    out = out_dir / "mcp.pdf"
    r = run_inline("merge", {"inputs": [{"path": str(text_pdf)}, {"path": str(image_pdf)}], "output": str(out),
                             "compress": {"mode": "balanced"},
                             "protect": {"user_password": "pw-123456", "owner_password": "owner-987654",
                                         "permissions": {}}})
    assert r["status"] in ("success", "warning"), r["message"]
    doc = pymupdf.open(out)
    assert doc.needs_pass and doc.authenticate("pw-123456") and doc.page_count == 5


# ============================================================================== SPLIT
def test_split_ranges(mixed_pdf, out_dir):
    before = sha(mixed_pdf)
    r = run_inline("split", {"input": str(mixed_pdf), "out_dir": str(out_dir), "method": "ranges",
                             "ranges": "1-2; 3-4", "naming": "{name}_part{n}"})
    assert r["status"] == "success"
    names = [Path(o["path"]).name for o in r["outputs"]]
    assert names == ["mixed_part1.pdf", "mixed_part2.pdf"]
    assert [o["pages"] for o in r["outputs"]] == [2, 2]
    assert page_headings(out_dir / "mixed_part2.pdf") == ["Mixed content page 3", "Mixed content page 4"]
    for o in r["outputs"]:
        assert o["size"] == os.path.getsize(o["path"])
    assert sha(mixed_pdf) == before


def test_split_every_n_extract_odd_even(tmp_path, out_dir):
    src = factory.make_large_pdf(tmp_path / "ten.pdf", pages=10)
    r = run_inline("split", {"input": str(src), "out_dir": str(out_dir / "n"), "method": "every_n", "n": 4})
    assert [o["pages"] for o in r["outputs"]] == [4, 4, 2]
    assert [p["pages"] for p in r["details"]["parts"]] == ["1-4", "5-8", "9-10"]
    r = run_inline("split", {"input": str(src), "out_dir": str(out_dir / "x"), "method": "extract", "pages": "2, 5-6"})
    assert len(r["outputs"]) == 1 and r["outputs"][0]["pages"] == 3
    assert page_headings(r["outputs"][0]["path"]) == [f"Large document page {i}" for i in (2, 5, 6)]
    r = run_inline("split", {"input": str(src), "out_dir": str(out_dir / "o"), "method": "odd"})
    assert r["outputs"][0]["pages"] == 5
    assert page_headings(r["outputs"][0]["path"])[:2] == ["Large document page 1", "Large document page 3"]
    r = run_inline("split", {"input": str(src), "out_dir": str(out_dir / "e"), "method": "even"})
    assert r["outputs"][0]["pages"] == 5
    assert page_headings(r["outputs"][0]["path"])[0] == "Large document page 2"


def test_split_each_page_with_padding_and_placeholders(text_pdf, out_dir):
    r = run_inline("split", {"input": str(text_pdf), "out_dir": str(out_dir), "method": "each_page",
                             "naming": "{name}-{n:03}-of-{total}-p{start}-{end}"})
    assert r["status"] == "success"
    names = sorted(Path(o["path"]).name for o in r["outputs"])
    assert names == ["text-001-of-3-p1-1.pdf", "text-002-of-3-p2-2.pdf", "text-003-of-3-p3-3.pdf"]
    # each part keeps its own link, annotation and re-based bookmark
    doc = pymupdf.open(out_dir / "text-002-of-3-p2-2.pdf")
    assert doc.page_count == 1
    assert [lnk["uri"] for lnk in doc[0].get_links()] == ["https://example.com/page2"]
    assert len(list(doc[0].annots())) == 1
    assert doc.get_toc(simple=True) == [[1, "Chapter 2", 1]]


def test_split_by_bookmarks_levels(mixed_pdf, out_dir):
    r = run_inline("split", {"input": str(mixed_pdf), "out_dir": str(out_dir / "l1"), "method": "bookmarks",
                             "bookmark_level": 1})
    assert r["status"] == "success"
    assert [(Path(o["path"]).name, o["pages"]) for o in r["outputs"]] == [("mixed_Start.pdf", 3), ("mixed_End.pdf", 1)]
    r = run_inline("split", {"input": str(mixed_pdf), "out_dir": str(out_dir / "l2"), "method": "bookmarks",
                             "bookmark_level": 2, "naming": "{n:02} {title}"})
    assert [(Path(o["path"]).name, o["pages"]) for o in r["outputs"]] == [
        ("01 Start.pdf", 1), ("02 Section A.pdf", 2), ("03 End.pdf", 1)]


def test_split_bookmarks_untrusted_titles_are_sanitised_and_confined(tmp_path, out_dir):
    src = tmp_path / "evil.pdf"
    doc = pymupdf.open()
    for i in range(4):
        doc.new_page().insert_text((72, 72), f"E{i + 1}")
    doc.set_toc([[1, "..\\..\\escape", 1], [1, "CON", 2], [1, "a/b:c*?\"<>|", 3], [1, "CON", 4]])
    doc.save(src)
    doc.close()
    r = run_inline("split", {"input": str(src), "out_dir": str(out_dir), "method": "bookmarks",
                             "naming": "{title}"})
    assert r["status"] == "success"
    paths = [Path(o["path"]) for o in r["outputs"]]
    assert len(paths) == 4 and len(set(paths)) == 4
    for p in paths:
        assert p.parent.resolve() == out_dir.resolve() and p.exists()
        assert not any(ch in p.name for ch in '<>:"/\\|?*')
    assert {p.name for p in paths} >= {"_CON.pdf", "_CON (2).pdf"}
    assert not (tmp_path / "escape.pdf").exists()


def test_split_bookmarks_requires_outline(text_pdf, tmp_path, out_dir):
    src = factory.make_text_pdf(tmp_path / "notoc.pdf", toc=False)
    r = run_inline("split", {"input": str(src), "out_dir": str(out_dir), "method": "bookmarks"})
    assert r["status"] == "failed" and r["details"]["error_code"] == "no_bookmarks"


def test_split_unicode_paths(unicode_pdf, tmp_path):
    out = tmp_path / "выход_输出"
    r = run_inline("split", {"input": str(unicode_pdf), "out_dir": str(out), "method": "each_page"})
    assert r["status"] == "success"
    names = sorted(Path(o["path"]).name for o in r["outputs"])
    assert names == ["résumé_报告_ファイル_part1.pdf", "résumé_报告_ファイル_part2.pdf"]
    assert all(pymupdf.open(o["path"]).page_count == 1 for o in r["outputs"])


def test_split_max_size_every_part_within_limit(tmp_path, out_dir):
    src = make_photo_pages(tmp_path / "photos.pdf", pages=8)
    single = run_inline("split", {"input": str(src), "out_dir": str(tmp_path / "single"), "method": "each_page"})
    single_sizes = [o["size"] for o in single["outputs"]]
    limit = int(max(single_sizes) * 2.6)
    before = sha(src)
    r = run_inline("split", {"input": str(src), "out_dir": str(out_dir), "method": "max_size", "max_bytes": limit})
    assert r["status"] == "success", r["message"]
    sizes = [os.path.getsize(o["path"]) for o in r["outputs"]]
    assert all(s <= limit for s in sizes), (sizes, limit)
    assert all(p["within_limit"] for p in r["details"]["parts"])
    assert sum(o["pages"] for o in r["outputs"]) == 8
    assert 2 <= len(r["outputs"]) <= 5
    # greedy: no part could have taken the next page as well
    starts = [int(p["pages"].split("-")[0]) for p in r["details"]["parts"]]
    for part, nxt in zip(r["details"]["parts"], starts[1:]):
        first = int(part["pages"].split("-")[0])
        doc = pymupdf.open(src)
        trial = pymupdf.open()
        trial.insert_pdf(doc, from_page=first - 1, to_page=nxt - 1)
        assert len(trial.tobytes(garbage=3, deflate=True)) > limit
    # each part only carries its own images
    for o in r["outputs"]:
        assert image_xobject_count(Path(o["path"])) == o["pages"]
    assert sha(src) == before
    assert any(c["name"] == "Part sizes" and c["status"] == "pass" for c in r["checks"])


def test_split_max_size_oversized_single_page_warns(tmp_path, out_dir):
    src = make_photo_pages(tmp_path / "photos.pdf", pages=3)
    r = run_inline("split", {"input": str(src), "out_dir": str(out_dir), "method": "max_size", "max_bytes": 8192})
    assert r["status"] == "warning"
    assert len(r["outputs"]) == 3
    assert any("could not be split further" in w for w in r["warnings"])
    assert all(p["within_limit"] is False for p in r["details"]["parts"])
    r = run_inline("split", {"input": str(src), "out_dir": str(out_dir), "method": "max_size", "max_bytes": 100})
    assert r["status"] == "failed" and r["details"]["error_code"] == "invalid_input"


def test_split_prunes_shared_resources(tmp_path, out_dir):
    src = make_shared_resources_pdf(tmp_path / "shared.pdf", pages=4)
    src_size = os.path.getsize(src)
    r = run_inline("split", {"input": str(src), "out_dir": str(out_dir), "method": "each_page"})
    assert r["status"] == "success" and r["details"]["resources_pruned"] is True
    for o in r["outputs"]:
        assert image_xobject_count(Path(o["path"])) == 1
        assert o["size"] < src_size * 0.4


def test_split_never_collides(text_pdf, out_dir):
    r1 = run_inline("split", {"input": str(text_pdf), "out_dir": str(out_dir), "method": "ranges", "ranges": "1-2;3"})
    first = {o["path"]: sha(Path(o["path"])) for o in r1["outputs"]}
    r2 = run_inline("split", {"input": str(text_pdf), "out_dir": str(out_dir), "method": "ranges", "ranges": "1;2-3"})
    assert [Path(o["path"]).name for o in r2["outputs"]] == ["text_part1 (2).pdf", "text_part2 (2).pdf"]
    for p, h in first.items():
        assert sha(Path(p)) == h
    # a naming pattern without {n} still yields distinct files
    r3 = run_inline("split", {"input": str(text_pdf), "out_dir": str(out_dir / "same"), "method": "each_page",
                              "naming": "{name}"})
    assert sorted(Path(o["path"]).name for o in r3["outputs"]) == ["text (2).pdf", "text (3).pdf", "text.pdf"]


def test_split_encrypted_input(encrypted_pdf, out_dir):
    r = run_inline("split", {"input": str(encrypted_pdf), "out_dir": str(out_dir), "method": "each_page",
                             "password": "secret123"})
    assert r["status"] == "success"
    assert "Confidential content" in pymupdf.open(r["outputs"][0]["path"])[0].get_text()
    r = run_inline("split", {"input": str(encrypted_pdf), "out_dir": str(out_dir), "method": "each_page"})
    assert r["details"]["error_code"] == "needs_password"


def test_split_invalid_method_and_ranges(text_pdf, out_dir):
    assert run_inline("split", {"input": str(text_pdf), "out_dir": str(out_dir), "method": "zigzag"})["status"] == "failed"
    r = run_inline("split", {"input": str(text_pdf), "out_dir": str(out_dir), "method": "ranges", "ranges": "5-9"})
    assert r["details"]["error_code"] == "bad_range"
    r = run_inline("split", {"input": str(text_pdf), "out_dir": str(out_dir), "method": "every_n", "n": 0})
    assert r["details"]["error_code"] == "invalid_input"
    assert list(out_dir.iterdir()) == []
