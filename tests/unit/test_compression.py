"""Tests for the compression engine (zerofigure.compression)."""
from __future__ import annotations

import hashlib
import io
import os
import zlib
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pikepdf
import pymupdf
import pytest
from PIL import Image, ImageChops

from fixtures import factory
from zerofigure.compression import images as zimages
from zerofigure.compression import lossless as zlossless
from zerofigure.compression.engine import compress_file
from zerofigure.compression.modes import quality_ladder, settings_for
from zerofigure.workers.pool import run_inline
from zerofigure.workers.types import (CANCELLED, FAIL, FAILED, KEPT_ORIGINAL, SUCCESS, WARNING, Cancelled, Check,
                                      OperationError, TaskContext)


# =========================================================================== helpers
def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@contextmanager
def unchanged(*paths: Path):
    """Assert the given (input) files are byte-identical after the block."""
    before = {p: sha(p) for p in paths}
    yield
    for p, h in before.items():
        assert sha(p) == h, f"input {p.name} was modified"


def compress(src: Path, out: Path, mode: str = "balanced", **kw) -> dict:
    params = {"input": str(src), "output": str(out), "mode": mode}
    params.update(kw)
    with unchanged(src):
        r = run_inline("compress", params)
    return r


def check_map(r: dict) -> dict[str, str]:
    return {c["name"]: c["status"] for c in r["checks"]}


def page_texts(path: Path, password: str | None = None) -> list[str]:
    with pymupdf.open(str(path)) as d:
        if d.needs_pass:
            d.authenticate(password)
        return [p.get_text("text") for p in d]


def drawn_image_digests(path: Path) -> list[list[tuple]]:
    """Independent lossless check: MD5 of decoded pixels per drawn image, per page."""
    with pymupdf.open(str(path)) as d:
        return [sorted((i["width"], i["height"], i["digest"]) for i in p.get_image_info(hashes=True)) for p in d]


def smask_digests(path: Path) -> Counter:
    out = Counter()
    with pymupdf.open(str(path)) as d:
        for p in d:
            for item in p.get_images(full=True):
                if item[1]:
                    out[pymupdf.Pixmap(d, item[1]).digest] += 1
    return out


_KEEPALIVE: list[pikepdf.Pdf] = []  # pikepdf objects are invalid once their Pdf is closed/collected


def open_pike(path: Path) -> pikepdf.Pdf:
    pdf = pikepdf.open(str(path))
    _KEEPALIVE.append(pdf)
    return pdf


def image_objects(path: Path) -> list[pikepdf.Stream]:
    pdf = open_pike(path)
    return [o for o in pdf.objects if isinstance(o, pikepdf.Stream) and o.get("/Subtype") == "/Image"]


def structure_snapshot(path: Path, password: str | None = None) -> dict:
    with pymupdf.open(str(path)) as d:
        if d.needs_pass:
            d.authenticate(password)
        links = [[(l["kind"], l.get("uri"), l.get("page"), tuple(round(v, 1) for v in l["from"]))
                  for l in p.get_links()] for p in d]
        annots = [[(a.type[1], tuple(round(v, 1) for v in a.rect), a.info.get("content")) for a in p.annots()]
                  for p in d]
        widgets = [(w.field_name, w.field_type_string, str(w.field_value)) for p in d for w in p.widgets()]
        return {"pages": d.page_count, "toc": d.get_toc(), "links": links, "annots": annots, "widgets": widgets,
                "sizes": [tuple(round(v, 2) for v in p.rect) for p in d], "rot": [p.rotation for p in d]}


def make_duplicate_image_pdf(src: Path, dst: Path) -> Path:
    """Give every page its own byte-identical copy of the shared JPEG (PyMuPDF dedups on insert)."""
    pdf = pikepdf.open(str(src))
    first = None
    for page in pdf.pages:
        xobjs = page.obj.Resources.XObject
        for name, x in list(xobjs.items()):
            if x.get("/Filter") != "/DCTDecode":
                continue
            if first is None:
                first = x
                continue
            copy = pikepdf.Stream(pdf, x.read_raw_bytes())
            for k in x.keys():
                if k != "/Length":
                    copy[k] = x[k]
            xobjs[name] = copy
    pdf.save(str(dst))
    return dst


def make_alpha_pdf(dst: Path) -> Path:
    img = factory.photo_image(1200, 800, seed=3).convert("RGBA")
    a = np.zeros((800, 1200), np.uint8)
    a[:, :] = np.linspace(40, 255, 1200, dtype=np.uint8)[None, :]
    img.putalpha(Image.fromarray(a, "L"))
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 60), "Alpha image page", fontsize=14)
    page.insert_image(pymupdf.Rect(72, 100, 72 + 240, 100 + 160), stream=factory.image_bytes(img, "PNG"))
    doc.save(str(dst))
    doc.close()
    return dst


def make_cmyk_pdf(dst: Path) -> Path:
    """One CMYK Flate image and one CMYK JPEG (Adobe convention: stored inverted), ~400 dpi."""
    photo = factory.photo_image(1000, 700, seed=5).convert("CMYK")
    buf = io.BytesIO()
    ImageChops.invert(photo).save(buf, "JPEG", quality=95, subsampling=0)
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    page = pdf.pages[0]

    def img(data: bytes, filt) -> pikepdf.Stream:
        s = pikepdf.Stream(pdf, data)
        s.Type, s.Subtype = pikepdf.Name.XObject, pikepdf.Name.Image
        s.Width, s.Height, s.BitsPerComponent = 1000, 700, 8
        s.ColorSpace = pikepdf.Name.DeviceCMYK
        s.Filter = filt
        return s

    page.obj.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(
        A=img(zlib.compress(photo.tobytes(), 6), pikepdf.Name.FlateDecode),
        B=img(buf.getvalue(), pikepdf.Name.DCTDecode)))
    page.obj.Contents = pdf.make_stream(b"q 180 0 0 126 50 600 cm /A Do Q q 180 0 0 126 300 600 cm /B Do Q")
    pdf.save(str(dst))
    return dst


def make_tagged_pdf(src: Path, dst: Path) -> Path:
    pdf = pikepdf.open(str(src))
    elems = []
    for i, page in enumerate(pdf.pages):
        page.obj.StructParents = i
        elems.append(pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.P,
                                                          Pg=page.obj, K=0)))
    doc_elem = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.Document,
                                                    K=pikepdf.Array(elems)))
    for e in elems:
        e.P = doc_elem
    nums = []
    for i, e in enumerate(elems):
        nums += [i, pikepdf.Array([e])]
    tree = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot, K=doc_elem,
                                                ParentTree=pikepdf.Dictionary(Nums=pikepdf.Array(nums))))
    doc_elem.P = tree
    pdf.Root.StructTreeRoot = tree
    pdf.Root.MarkInfo = pikepdf.Dictionary(Marked=True)
    pdf.Root.Lang = pikepdf.String("en-GB")
    pdf.save(str(dst))
    return dst


def make_signed_like_pdf(src: Path, dst: Path) -> Path:
    """A PDF with a filled signature field (what count_signatures detects)."""
    pdf = pikepdf.open(str(src))
    sig_v = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Sig, Filter=pikepdf.Name("/Adobe.PPKLite"),
                                                 SubFilter=pikepdf.Name("/adbe.pkcs7.detached"),
                                                 Contents=pikepdf.String(b"\x00" * 64),
                                                 ByteRange=pikepdf.Array([0, 10, 20, 30])))
    field = pdf.make_indirect(pikepdf.Dictionary(FT=pikepdf.Name.Sig, T=pikepdf.String("Signature1"), V=sig_v,
                                                 Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Widget,
                                                 Rect=pikepdf.Array([0, 0, 0, 0]), P=pdf.pages[0].obj))
    pdf.pages[0].obj.Annots = pdf.make_indirect(pikepdf.Array([field]))
    pdf.Root.AcroForm = pdf.make_indirect(pikepdf.Dictionary(Fields=pikepdf.Array([field]), SigFlags=3))
    pdf.save(str(dst))
    return dst


def jpeg_qualities(path: Path) -> list[int]:
    out = []
    for o in image_objects(path):
        if o.get("/Filter") == "/DCTDecode":
            with Image.open(io.BytesIO(o.read_raw_bytes())) as im:
                out.append(zimages.estimate_jpeg_quality(im))
    return out


# =========================================================================== modes
def test_presets_and_custom_settings():
    ll = settings_for("lossless")
    assert not ll.lossy and ll.image_dpi is None and ll.image_format == "keep"
    vl = settings_for("visually_lossless")
    assert vl.image_dpi == 300 and 88 <= vl.jpeg_quality <= 90 and vl.downsample_factor >= 1.5
    bal = settings_for("balanced")
    assert bal.image_dpi == 150 and bal.jpeg_quality == 75 and bal.lossy
    mx = settings_for("maximum")
    assert 96 <= mx.image_dpi <= 110 and mx.jpeg_quality == 50 and mx.show_warning
    c = settings_for("custom", {"image_dpi": 200, "jpeg_quality": 5, "color": "grayscale", "linearize": True})
    assert c.image_dpi == 200 and c.jpeg_quality == 10 and c.color == "grayscale" and c.linearize
    assert not settings_for("custom", {"image_dpi": None, "image_format": "keep"}).lossy
    with pytest.raises(OperationError):
        settings_for("custom", {"color": "sepia"})
    with pytest.raises(OperationError):
        settings_for("custom", {"image_dpi": 5})
    with pytest.raises(OperationError):
        settings_for("ultra")


def test_quality_ladder_respects_floors():
    ladder = quality_ladder(min_quality=60, min_dpi=100)
    assert ladder[0].quality >= ladder[-1].quality
    assert all(s.quality >= 60 and s.dpi >= 100 for s in ladder)
    assert (ladder[-1].dpi, ladder[-1].quality) == (100, 60)


# =========================================================================== low-level lossless helpers
@pytest.mark.parametrize("w,h,colors,bpc", [(37, 23, 3, 8), (64, 9, 1, 8), (50, 31, 1, 1), (13, 7, 4, 8),
                                             (21, 11, 3, 16), (40, 8, 1, 4)])
def test_png_predictor_round_trips_through_qpdf_and_mupdf(tmp_path, w, h, colors, bpc):
    rng = np.random.default_rng(w * h)
    row = (w * colors * bpc + 7) // 8
    smooth = np.cumsum(rng.integers(0, 3, size=(h, row)), axis=1) % 256
    raw = smooth.astype(np.uint8).tobytes()
    pred = zlossless.png_predict(raw, w, h, colors, bpc)
    assert pred is not None and len(pred) == (row + 1) * h
    pdf = pikepdf.new()
    pdf.add_blank_page()
    s = pikepdf.Stream(pdf, zlib.compress(pred))
    s.Filter = pikepdf.Name.FlateDecode
    s.DecodeParms = pikepdf.Dictionary(Predictor=15, Colors=colors, BitsPerComponent=bpc, Columns=w)
    assert s.read_bytes() == raw
    if colors in (1, 3) and bpc == 8:  # MuPDF decodes the same samples
        s.Type, s.Subtype = pikepdf.Name.XObject, pikepdf.Name.Image
        s.Width, s.Height, s.BitsPerComponent = w, h, bpc
        s.ColorSpace = pikepdf.Name.DeviceGray if colors == 1 else pikepdf.Name.DeviceRGB
        pdf.pages[0].obj.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im=s))
        pdf.pages[0].obj.Contents = pdf.make_stream(b"q 100 0 0 100 0 0 cm /Im Do Q")
        out = tmp_path / "pred.pdf"
        pdf.save(str(out))
        with pymupdf.open(str(out)) as d:
            pix = pymupdf.Pixmap(d, d[0].get_images()[0][0])
            assert pix.samples == raw


def test_generalized_filters_reencoded_and_codecs_untouched(tmp_path, jpeg_pdf):
    """ASCIIHex content → Flate (same decoded bytes); ASCII85-wrapped JPEG → bare DCT, identical JPEG bytes."""
    import base64

    src = tmp_path / "filters.pdf"
    pdf = pikepdf.open(str(jpeg_pdf))
    page = pdf.pages[0]
    content = page.obj.Contents if isinstance(page.obj.Contents, pikepdf.Stream) else page.obj.Contents[0]
    plain = content.read_bytes()
    content.write(plain.hex().encode() + b">", filter=pikepdf.Name.ASCIIHexDecode)
    img = next(iter(page.obj.Resources.XObject.values()))
    jpeg = img.read_raw_bytes()
    img.write(base64.a85encode(jpeg) + b"~>", filter=pikepdf.Array([pikepdf.Name.ASCII85Decode,
                                                                     pikepdf.Name.DCTDecode]), type_check=False)
    pdf.save(str(src))
    out = tmp_path / "filters_out.pdf"
    r = compress(src, out, "lossless")
    assert r["status"] == SUCCESS, r["message"]
    res = pikepdf.open(str(out))
    page = res.pages[0]
    content = page.obj.Contents if isinstance(page.obj.Contents, pikepdf.Stream) else page.obj.Contents[0]
    assert content.get("/Filter") == "/FlateDecode"
    assert content.read_bytes() == plain
    img = next(iter(page.obj.Resources.XObject.values()))
    assert img.get("/Filter") == "/DCTDecode"
    assert img.read_raw_bytes() == jpeg


# =========================================================================== lossless mode
@pytest.mark.parametrize("fixture", ["text_pdf", "image_pdf", "mixed_pdf", "form_pdf", "scanned_pdf"])
def test_lossless_preserves_everything(request, out_dir, fixture):
    src = request.getfixturevalue(fixture)
    out = out_dir / f"{fixture}_lossless.pdf"
    r = compress(src, out, "lossless", verify="thorough")
    assert r["status"] == SUCCESS, r["message"]
    assert out.exists() and r["output_size"] == out.stat().st_size < src.stat().st_size
    assert r["details"]["lossy"] is False and r["details"]["original_kept"] is False
    assert all(c["status"] in ("pass", "info") for c in r["checks"]), r["checks"]
    # independent re-checks (not relying on the QA engine)
    assert page_texts(out) == page_texts(src)
    assert drawn_image_digests(out) == drawn_image_digests(src)
    assert structure_snapshot(out) == structure_snapshot(src)
    assert r["details"]["images"] == {"total": 0, "recompressed": 0, "downsampled": 0, "skipped": 0}


def test_lossless_keeps_metadata_and_soft_masks(tmp_path, out_dir, text_pdf):
    alpha = make_alpha_pdf(tmp_path / "alpha.pdf")
    out = out_dir / "alpha_lossless.pdf"
    r = compress(alpha, out, "lossless")
    assert r["status"] == SUCCESS
    assert smask_digests(out) == smask_digests(alpha) and sum(smask_digests(out).values()) == 1
    assert drawn_image_digests(out) == drawn_image_digests(alpha)
    out2 = out_dir / "text_meta.pdf"
    assert compress(text_pdf, out2, "lossless")["status"] == SUCCESS
    assert open_pike(out2).docinfo["/Title"] == "ZeroFigure Test Document"


def test_lossless_never_grows_output_kept_original(out_dir, text_pdf):
    first = out_dir / "first.pdf"
    assert compress(text_pdf, first, "lossless")["status"] == SUCCESS
    second = out_dir / "second.pdf"
    r = compress(first, second, "lossless")
    assert r["status"] == KEPT_ORIGINAL
    assert r["details"]["original_kept"] is True
    assert not second.exists() and r["outputs"] == []
    assert "kept" in r["message"].lower()
    assert not list(out_dir.glob(".~zf-*"))


def test_tagged_structure_preserved(tmp_path, out_dir, text_pdf):
    tagged = make_tagged_pdf(text_pdf, tmp_path / "tagged.pdf")
    for mode in ("lossless", "balanced"):
        out = out_dir / f"tagged_{mode}.pdf"
        r = compress(tagged, out, mode)
        assert r["status"] == SUCCESS, r["message"]
        assert check_map(r)["Accessibility tags"] == "pass"
        res = pikepdf.open(str(out))
        assert res.Root.MarkInfo.Marked is True and str(res.Root.Lang) == "en-GB"
        assert len(res.Root.StructTreeRoot.K.K) == 3


def test_duplicate_images_are_merged(tmp_path, out_dir, mixed_pdf):
    dup = make_duplicate_image_pdf(mixed_pdf, tmp_path / "dups.pdf")
    dct_before = [o for o in image_objects(dup) if o.get("/Filter") == "/DCTDecode"]
    assert len(dct_before) == 4
    out = out_dir / "dedup.pdf"
    r = compress(dup, out, "lossless")
    assert r["status"] == SUCCESS
    assert r["details"]["structure"]["duplicates_merged"] >= 3
    dct_after = [o for o in image_objects(out) if o.get("/Filter") == "/DCTDecode"]
    assert len(dct_after) == 1
    assert drawn_image_digests(out) == drawn_image_digests(dup)
    assert out.stat().st_size < dup.stat().st_size - 3 * 150_000


def test_metadata_stripped_only_when_requested(out_dir, text_pdf):
    keep = out_dir / "keep.pdf"
    compress(text_pdf, keep, "balanced")
    assert open_pike(keep).docinfo.get("/Author") == "Test Author"
    strip = out_dir / "strip.pdf"
    r = compress(text_pdf, strip, "lossless", strip_metadata=True)
    assert r["status"] == SUCCESS and check_map(r)["Metadata"] == "pass"
    res = pikepdf.open(str(strip))
    assert "/Info" not in res.trailer or len(res.docinfo) == 0
    assert "/Metadata" not in res.Root
    assert page_texts(strip) == page_texts(text_pdf)


# =========================================================================== lossy modes
@pytest.mark.parametrize("fixture", ["image_pdf", "jpeg_pdf", "mixed_pdf"])
@pytest.mark.parametrize("mode", ["visually_lossless", "balanced", "maximum"])
def test_lossy_modes_reduce_size_and_keep_text(request, out_dir, fixture, mode):
    src = request.getfixturevalue(fixture)
    out = out_dir / f"{fixture}_{mode}.pdf"
    r = compress(src, out, mode)
    assert r["status"] in (SUCCESS, WARNING), r["message"]
    assert out.exists()
    size = out.stat().st_size
    assert size == r["output_size"] < src.stat().st_size
    assert page_texts(out) == page_texts(src)
    assert structure_snapshot(out)["pages"] == structure_snapshot(src)["pages"]
    assert not any(c["status"] == FAIL for c in r["checks"])
    d = r["details"]
    assert d["mode"] == mode and d["lossy"] is True
    assert d["images"]["recompressed"] >= 1
    assert d["images"]["total"] == d["images"]["recompressed"] + d["images"]["skipped"]
    names = [s["name"] for s in d["stages"]]
    assert names[0] == "original" and "structure" in names and names[-1] == "final"
    if mode in ("balanced", "maximum"):
        assert size < src.stat().st_size * 0.25
        assert d["images"]["downsampled"] >= 1
    assert "→" in r["message"] and "smaller" in r["message"]


def test_balanced_downsamples_to_target_dpi(out_dir, image_pdf):
    out = out_dir / "bal.pdf"
    r = compress(image_pdf, out, "balanced")
    assert r["status"] == SUCCESS
    for o in image_objects(out):
        # 1600 px over 384 pt (5.33 in) ≈ 300 dpi → 150 dpi ≈ 800 px
        assert 790 <= int(o.Width) <= 810 and o.get("/Filter") == "/DCTDecode"
    assert all(q is not None and 70 <= q <= 80 for q in jpeg_qualities(out))


def test_alpha_images_resampled_with_soft_mask(tmp_path, out_dir):
    alpha = make_alpha_pdf(tmp_path / "alpha.pdf")
    out = out_dir / "alpha_bal.pdf"
    r = compress(alpha, out, "balanced")
    assert r["status"] == SUCCESS, r["message"]
    pdf = pikepdf.open(str(out))
    img = next(o for o in image_objects(out) if "/SMask" in o)
    sm = img.SMask
    assert int(img.Width) < 1200 and (int(sm.Width), int(sm.Height)) == (int(img.Width), int(img.Height))
    assert sm.get("/Filter") == "/FlateDecode"  # alpha kept lossless
    del pdf


def test_cmyk_images_keep_their_colours(tmp_path, out_dir):
    src = make_cmyk_pdf(tmp_path / "cmyk.pdf")
    out = out_dir / "cmyk_bal.pdf"
    r = compress(src, out, "balanced")
    assert r["status"] == SUCCESS, r["message"]
    assert r["details"]["images"]["recompressed"] == 2
    filters = sorted(str(o.get("/Filter")) for o in image_objects(out))
    assert filters == ["/DCTDecode", "/DCTDecode"]
    with pymupdf.open(str(src)) as a, pymupdf.open(str(out)) as b:
        pa = np.frombuffer(a[0].get_pixmap(dpi=72).samples, np.uint8).astype(int)
        pb = np.frombuffer(b[0].get_pixmap(dpi=72).samples, np.uint8).astype(int)
    assert np.abs(pa - pb).mean() < 3.0  # inverted CMYK would differ by ~100


def test_grayscale_option(out_dir, image_pdf):
    out = out_dir / "gray.pdf"
    r = compress(image_pdf, out, "custom", custom={"image_dpi": 150, "jpeg_quality": 70, "color": "grayscale",
                                                    "image_format": "auto"})
    assert r["status"] == SUCCESS, r["message"]
    imgs = image_objects(out)
    assert imgs and all(o.ColorSpace == "/DeviceGray" for o in imgs)
    with pymupdf.open(str(out)) as d:
        for item in d[0].get_images():
            assert pymupdf.Pixmap(d, item[0]).n == 1
    assert page_texts(out) == page_texts(image_pdf)


def test_custom_linearize_and_no_object_streams(out_dir, mixed_pdf):
    out = out_dir / "lin.pdf"
    r = compress(mixed_pdf, out, "custom", custom={"linearize": True, "object_streams": False, "image_dpi": None,
                                                   "image_format": "keep"})
    assert r["status"] == SUCCESS
    res = pikepdf.open(str(out))
    assert res.is_linearized
    assert not any(isinstance(o, pikepdf.Stream) and o.get("/Type") == "/ObjStm" for o in res.objects)
    assert r["details"]["lossy"] is False


def test_compat_level_14(out_dir, mixed_pdf):
    out = out_dir / "v14.pdf"
    r = compress(mixed_pdf, out, "custom", custom={"compat_level": "1.4", "image_dpi": None,
                                                   "image_format": "keep"})
    assert r["status"] == SUCCESS
    res = open_pike(out)
    assert res.pdf_version == "1.4"
    assert not any(isinstance(o, pikepdf.Stream) and o.get("/Type") == "/ObjStm" for o in res.objects)


def test_thumbnails_removed_only_in_lossy_presets(tmp_path, out_dir, text_pdf):
    src = tmp_path / "thumbs.pdf"
    with pikepdf.open(str(text_pdf)) as pdf:
        for page in pdf.pages:
            th = pikepdf.Stream(pdf, bytes(range(256)) * 30)
            th.Width, th.Height, th.BitsPerComponent = 64, 40, 8
            th.ColorSpace = pikepdf.Name.DeviceRGB
            page.obj.Thumb = th
        pdf.save(str(src))
    keep = out_dir / "thumbs_ll.pdf"
    assert compress(src, keep, "lossless")["status"] == SUCCESS
    assert all("/Thumb" in p.obj for p in open_pike(keep).pages)
    drop = out_dir / "thumbs_bal.pdf"
    r = compress(src, drop, "balanced")
    assert r["status"] == SUCCESS and r["details"]["structure"]["thumbnails_removed"] == 3
    assert not any("/Thumb" in p.obj for p in open_pike(drop).pages)


def test_only_smaller_images_are_replaced(tmp_path, out_dir):
    """A tiny, already heavily compressed JPEG must never be replaced by a bigger one."""
    img = factory.photo_image(800, 600, seed=9)
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(pymupdf.Rect(0, 0, 192, 144), stream=factory.image_bytes(img, "JPEG", quality=20))
    src = tmp_path / "lowq.pdf"
    doc.save(str(src))
    raw_before = image_objects(src)[0].read_raw_bytes()
    out = out_dir / "lowq_vl.pdf"
    r = compress(src, out, "visually_lossless")
    assert r["details"]["images"]["recompressed"] == 0
    if out.exists():
        assert image_objects(out)[0].read_raw_bytes() == raw_before


def test_line_art_kept_lossless(out_dir, scanned_pdf):
    out = out_dir / "scan_vl.pdf"
    r = compress(scanned_pdf, out, "visually_lossless")
    assert r["status"] == SUCCESS
    assert r["details"]["images"]["recompressed"] == 0
    assert r["details"]["lossy"] is False
    assert check_map(r)["Images"] == "pass"
    assert drawn_image_digests(out) == drawn_image_digests(scanned_pdf)


def test_images_inside_form_xobjects_use_form_scale(tmp_path, out_dir, image_pdf):
    """show_pdf_page() embeds the page as a Form XObject at half size → images are ~600 dpi there."""
    src_doc = pymupdf.open(str(image_pdf))
    doc = pymupdf.open()
    page = doc.new_page()
    page.show_pdf_page(pymupdf.Rect(0, 0, 306, 396), src_doc, 0)
    src = tmp_path / "formimg.pdf"
    doc.save(str(src))
    pl = zimages.collect_placements(open_pike(src))
    assert len(pl.dpi) == 1 and abs(next(iter(pl.dpi.values())) - 600) < 2
    out = out_dir / "formimg_bal.pdf"
    r = compress(src, out, "balanced")
    assert r["status"] == SUCCESS and r["details"]["images"]["downsampled"] == 1
    img = image_objects(out)[0]
    assert 390 <= int(img.Width) <= 410  # 1600 px at 600 dpi → 150 dpi
    assert page_texts(out) == page_texts(src)


def test_indexed_images_are_not_converted(tmp_path, out_dir):
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    rng = np.random.default_rng(3)
    idx = rng.integers(0, 64, size=(900, 1200), dtype=np.uint8)
    palette = bytes(rng.integers(0, 256, size=64 * 3, dtype=np.uint8))
    img = pikepdf.Stream(pdf, zlib.compress(idx.tobytes()))
    img.Type, img.Subtype = pikepdf.Name.XObject, pikepdf.Name.Image
    img.Width, img.Height, img.BitsPerComponent = 1200, 900, 8
    img.ColorSpace = pikepdf.Array([pikepdf.Name.Indexed, pikepdf.Name.DeviceRGB, 63, pikepdf.String(palette)])
    img.Filter = pikepdf.Name.FlateDecode
    pdf.pages[0].obj.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im=img))
    pdf.pages[0].obj.Contents = pdf.make_stream(b"q 144 0 0 108 72 600 cm /Im Do Q")
    src = tmp_path / "indexed.pdf"
    pdf.save(str(src))
    out = out_dir / "indexed_max.pdf"
    r = compress(src, out, "maximum")
    assert r["details"]["images"]["recompressed"] == 0
    assert any("colour space" in k for k in r["details"]["image_notes"])
    if out.exists():
        assert drawn_image_digests(out) == drawn_image_digests(src)


def test_pdfa1_keeps_classic_structure(tmp_path, out_dir, mixed_pdf):
    src = tmp_path / "pdfa1.pdf"
    with pikepdf.open(str(mixed_pdf)) as pdf:
        with pdf.open_metadata() as meta:
            meta["pdfaid:part"] = "1"
            meta["pdfaid:conformance"] = "B"
        pdf.save(str(src), object_stream_mode=pikepdf.ObjectStreamMode.disable, force_version="1.4")
    out = out_dir / "pdfa1_out.pdf"
    r = compress(src, out, "balanced")
    assert r["status"] == SUCCESS
    res = open_pike(out)
    assert res.pdf_version == "1.4"
    assert not any(isinstance(o, pikepdf.Stream) and o.get("/Type") == "/ObjStm" for o in res.objects)
    assert res.open_metadata().pdfa_status == "1B"
    assert res.Root.Metadata.get("/Filter") is None  # XMP left uncompressed


# =========================================================================== target size
def test_target_size_met(out_dir, image_pdf):
    out = out_dir / "target.pdf"
    target = 500_000
    r = compress(image_pdf, out, "target", target_bytes=target)
    assert r["status"] == SUCCESS, r["message"]
    assert out.stat().st_size <= target
    t = r["details"]["target"]
    assert t["requested"] == target and t["met"] is True and t["achieved"] == out.stat().st_size
    # the best (highest) quality rung that meets the target was chosen
    attempts = [a for a in t["attempts"] if "quality" in a]
    met = [a for a in attempts if a["met"]]
    chosen = r["details"]["settings"]
    assert max(a["quality"] * 1000 + a["dpi"] for a in met) == chosen["jpeg_quality"] * 1000 + chosen["image_dpi"]


def test_target_lossless_sufficient(out_dir, image_pdf):
    out = out_dir / "target_ll.pdf"
    r = compress(image_pdf, out, "target", target_bytes=9_000_000)
    assert r["status"] == SUCCESS and r["details"]["target"]["met"] is True
    assert r["details"]["lossy"] is False
    assert drawn_image_digests(out) == drawn_image_digests(image_pdf)


def test_target_unreachable_gives_honest_warning(out_dir, image_pdf):
    out = out_dir / "tiny.pdf"
    r = compress(image_pdf, out, "target", target_bytes=1024)
    assert r["status"] == WARNING
    t = r["details"]["target"]
    assert t["met"] is False and t["reason"]
    assert "text, fonts and vector" in t["reason"].lower() or "minimum quality" in t["reason"].lower()
    assert out.exists() and out.stat().st_size < image_pdf.stat().st_size  # best permitted output written
    assert "not reached" in r["message"]


def test_target_min_quality_respected(out_dir, image_pdf):
    out = out_dir / "minq.pdf"
    r = compress(image_pdf, out, "target", target_bytes=1024, min_quality=60, min_dpi=100)
    assert r["status"] == WARNING
    s = r["details"]["settings"]
    assert s["jpeg_quality"] >= 60 and s["image_dpi"] >= 100
    qualities = jpeg_qualities(out)
    assert qualities and min(qualities) >= 57
    for a in r["details"]["target"]["attempts"]:
        if "quality" in a:
            assert a["quality"] >= 60 and a["dpi"] >= 100


def test_target_without_lossy_allowed(out_dir, jpeg_pdf):
    out = out_dir / "nolossy.pdf"
    r = compress(jpeg_pdf, out, "target", target_bytes=100_000, allow_lossy=False)
    assert r["details"]["target"]["met"] is False
    assert "not allowed" in r["details"]["target"]["reason"]
    assert r["details"]["lossy"] is False


# =========================================================================== passwords / signatures
def test_encrypted_input_with_password(out_dir, encrypted_pdf):
    """Compression must never strip protection: the copy stays encrypted with the same open
    password and the original permissions (fixture allows printing only)."""
    import pikepdf
    out = out_dir / "enc_compressed.pdf"
    r = compress(encrypted_pdf, out, "lossless", password="secret123")
    assert r["status"] in (SUCCESS, KEPT_ORIGINAL), r["message"]
    if r["status"] == SUCCESS:
        assert r["details"]["encryption_preserved"] is True
        with pytest.raises(pikepdf.PasswordError):
            pikepdf.open(str(out))
        with pikepdf.open(str(out), password="secret123") as pdf:
            assert pdf.encryption.R == 6          # re-applied as AES-256
            assert pdf.allow.print_lowres and not pdf.allow.extract
        with pymupdf.open(str(out)) as d:
            assert d.authenticate("secret123")
        assert any("preserved" in w for w in r["warnings"])
    assert "secret123" not in repr(r)


def test_owner_only_restrictions_survive_compression(out_dir, tmp_path):
    """A PDF that opens without a password but carries owner restrictions keeps them."""
    import pikepdf
    src = tmp_path / "restricted.pdf"
    from fixtures import factory
    factory.make_image_pdf(tmp_path / "plain.pdf", pages=1)
    with pikepdf.open(tmp_path / "plain.pdf") as pdf:
        pdf.save(src, encryption=pikepdf.Encryption(owner="the-owner", user="", R=6,
                                                   allow=pikepdf.Permissions(extract=False, modify_other=False)))
    out = out_dir / "restricted_compressed.pdf"
    r = compress(src, out, "balanced")
    assert r["status"] == SUCCESS, r["message"]
    with pikepdf.open(str(out)) as pdf:          # still opens without a password …
        assert pdf.is_encrypted
        assert not pdf.allow.extract and not pdf.allow.modify_other   # … but restrictions remain
    assert "the-owner" not in repr(r)


def test_encrypted_input_balanced(out_dir, encrypted_pdf):
    out = out_dir / "enc_bal.pdf"
    r = compress(encrypted_pdf, out, "balanced", password="secret123")
    assert r["status"] in (SUCCESS, KEPT_ORIGINAL)
    assert "secret123" not in repr(r)


def test_wrong_or_missing_password_fails_cleanly(out_dir, encrypted_pdf):
    out = out_dir / "x.pdf"
    r = compress(encrypted_pdf, out, "balanced", password="nope")
    assert r["status"] == FAILED and r["details"]["error_code"] == "bad_password"
    assert "nope" not in repr(r)
    r = compress(encrypted_pdf, out, "balanced")
    assert r["status"] == FAILED and r["details"]["error_code"] == "needs_password"
    assert not out.exists()


def test_signed_document_guard(tmp_path, out_dir, text_pdf):
    signed = make_signed_like_pdf(text_pdf, tmp_path / "signed.pdf")
    out = out_dir / "signed_out.pdf"
    r = compress(signed, out, "balanced")
    assert r["status"] == FAILED and r["details"]["error_code"] == "signed_document"
    assert not out.exists()
    r = compress(signed, out, "balanced", allow_signature_invalidation=True)
    assert r["status"] in (SUCCESS, KEPT_ORIGINAL)
    assert any("signature" in w.lower() for w in r["warnings"])


def test_protect_after_compress(out_dir, image_pdf):
    try:
        from zerofigure.encryption.protect import apply_protection  # noqa: F401
    except ImportError:
        pytest.skip("zerofigure.encryption.protect is not available yet")
    out = out_dir / "protected.pdf"
    r = compress(image_pdf, out, "balanced", protect={"user_password": "user-pw-1", "owner_password": "own-pw-2",
                                                      "permissions": {"print": True, "copy": False}})
    assert r["status"] == SUCCESS, r["message"]
    with pymupdf.open(str(out)) as d:
        assert d.needs_pass and d.authenticate("user-pw-1")
        assert d.page_count == 2
    assert "user-pw-1" not in repr(r) and "own-pw-2" not in repr(r)


# =========================================================================== robustness
def test_cancellation(out_dir, image_pdf):
    out = out_dir / "cancel.pdf"
    ctx = TaskContext.null()
    ctx._cancel.set()
    with unchanged(image_pdf):
        with pytest.raises(Cancelled):
            compress_file({"input": str(image_pdf), "output": str(out), "mode": "balanced"}, ctx)
    ctx.cleanup()
    assert not out.exists() and not list(out_dir.glob(".~zf-*"))
    ctx2 = TaskContext.null()
    ctx2._cancel.set()
    r = run_inline("compress", {"input": str(image_pdf), "output": str(out), "mode": "balanced"}, ctx2)
    assert r["status"] == CANCELLED and not out.exists()


def test_cancellation_mid_run(out_dir, image_pdf):
    """Cancel from inside the image pass (first image progress event)."""
    out = out_dir / "cancel2.pdf"
    ctx_holder = {}

    def emit(kind, fraction, stage, detail):
        if detail and detail.startswith("Image 1 of"):
            ctx_holder["ctx"]._cancel.set()

    import threading
    ctx = TaskContext(emit=emit, cancel_event=threading.Event(), pause_event=threading.Event())
    ctx_holder["ctx"] = ctx
    r = run_inline("compress", {"input": str(image_pdf), "output": str(out), "mode": "balanced"}, ctx)
    assert r["status"] == CANCELLED
    assert not out.exists() and not list(out_dir.glob(".~zf-*"))


def test_corrupt_input_fails_gracefully(tmp_path, out_dir, text_pdf):
    bad = factory.make_corrupt_pdf(tmp_path / "corrupt.pdf", text_pdf)
    out = out_dir / "corrupt_out.pdf"
    r = compress(bad, out, "balanced")  # must not raise
    assert r["status"] in (SUCCESS, WARNING, FAILED, KEPT_ORIGINAL)
    if r["status"] == FAILED:
        assert r["message"] and not out.exists()
    else:
        assert any("damage" in w.lower() for w in r["warnings"]) or r["status"] == KEPT_ORIGINAL
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"%PDF-1.7\n" + os.urandom(4000))
    r = compress(junk, out_dir / "junk_out.pdf", "balanced")
    assert r["status"] == FAILED and r["message"]
    notpdf = tmp_path / "notpdf.pdf"
    notpdf.write_bytes(b"hello world")
    r = compress(notpdf, out_dir / "np.pdf", "balanced")
    assert r["status"] == FAILED and r["details"]["error_code"] == "not_pdf"


def test_never_overwrites_input(text_pdf):
    r = compress(text_pdf, text_pdf, "lossless")
    assert r["status"] == FAILED and r["details"]["error_code"] == "would_overwrite"


def test_unicode_paths(unicode_pdf):
    out = unicode_pdf.parent / "压缩_résumé_out.pdf"
    r = compress(unicode_pdf, out, "lossless")
    assert r["status"] == SUCCESS, r["message"]
    assert out.exists() and Path(r["outputs"][0]["path"]) == out
    assert page_texts(out) == page_texts(unicode_pdf)


def test_verification_failure_discards_output(monkeypatch, out_dir, image_pdf):
    import zerofigure.validation.verify as verify

    monkeypatch.setattr(verify, "verify_documents",
                        lambda *a, **k: [Check("Text content", FAIL, "Extracted text differs on page(s) 1.")])
    out = out_dir / "bad.pdf"
    r = compress(image_pdf, out, "balanced")
    assert r["status"] == FAILED and r["details"]["error_code"] == "verification_failed"
    assert "Text content" in r["message"] and not out.exists()
    assert not list(out_dir.glob(".~zf-*"))


def test_progress_and_stage_names(out_dir, image_pdf):
    events = []
    import threading
    ctx = TaskContext(emit=lambda *a: events.append(a), cancel_event=threading.Event())
    r = compress_file({"input": str(image_pdf), "output": str(out_dir / "p.pdf"), "mode": "balanced"}, ctx)
    ctx.cleanup()
    assert r.status == SUCCESS
    stages = [e[2] for e in events if e[2]]
    for name in ("Analysing document", "Optimising structure", "Optimising images", "Writing output",
                 "Verifying quality"):
        assert name in stages
    fractions = [e[1] for e in events if e[1] is not None]
    assert fractions and max(fractions) <= 1.0 and fractions[-1] >= 0.9


def test_temp_files_cleaned_up(out_dir, mixed_pdf, tmp_path):
    root = tmp_path / "tmproot"
    ctx = TaskContext.null(temp_root=root)
    r = compress_file({"input": str(mixed_pdf), "output": str(out_dir / "t.pdf"), "mode": "target",
                       "target_bytes": 100_000}, ctx)
    assert r.status in (SUCCESS, WARNING)
    leftovers = [p for p in root.rglob("*") if p.is_file()]
    assert leftovers == []
    ctx.cleanup()


# =========================================================================== analysis
def test_analyze_compression(image_pdf, text_pdf):
    with unchanged(image_pdf):
        r = run_inline("analyze_compression", {"input": str(image_pdf)})
    assert r["status"] == SUCCESS
    d = r["details"]
    assert d["pages"] == 2 and d["size"] == image_pdf.stat().st_size
    assert d["images"]["count"] == 2 and d["images"]["flate"] == 2
    assert 290 <= d["images"]["max_dpi"] <= 310
    est = d["estimates"]
    assert set(est) == {"lossless", "visually_lossless", "balanced", "maximum"}
    assert est["lossless"]["bytes"] >= est["visually_lossless"]["bytes"] >= est["balanced"]["bytes"] \
        >= est["maximum"]["bytes"]
    assert all(v["confidence"] in ("low", "medium") for v in est.values())
    assert d["recommended_mode"] == "balanced"
    assert any("150 dpi" in s for s in d["reasons"])
    # estimate is honest: within 30% of the real balanced result
    real = compress(image_pdf, image_pdf.parent / "real_bal.pdf", "balanced")["output_size"]
    assert abs(est["balanced"]["bytes"] - real) / real < 0.3
    t = run_inline("analyze_compression", {"input": str(text_pdf)})["details"]
    assert t["recommended_mode"] == "lossless" and t["images"]["count"] == 0


def test_analyze_encrypted(encrypted_pdf):
    r = run_inline("analyze_compression", {"input": str(encrypted_pdf), "password": "secret123"})
    assert r["status"] == SUCCESS and r["details"]["pages"] == 1
    r = run_inline("analyze_compression", {"input": str(encrypted_pdf), "password": "bad"})
    assert r["status"] == FAILED


# =========================================================================== image helpers
def test_placements_use_largest_display_size(tmp_path):
    """Same image drawn small and large → effective dpi from the large placement."""
    img = factory.image_bytes(factory.photo_image(600, 400, seed=2), "JPEG", quality=90)
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(pymupdf.Rect(0, 0, 72, 48), stream=img)        # 600 dpi
    page2 = doc.new_page()
    page2.insert_image(pymupdf.Rect(0, 0, 288, 192), stream=img)     # 150 dpi
    src = tmp_path / "place.pdf"
    doc.save(str(src))
    pdf = pikepdf.open(str(src))
    pl = zimages.collect_placements(pdf)
    (og, dpi), = pl.dpi.items()
    assert abs(dpi - 150) < 1 and pl.count[og] == 2


def test_estimate_jpeg_quality():
    img = factory.photo_image(200, 150)
    for q in (30, 50, 75, 90):
        with Image.open(io.BytesIO(factory.image_bytes(img, "JPEG", quality=q))) as im:
            assert abs(zimages.estimate_jpeg_quality(im) - q) <= 3
