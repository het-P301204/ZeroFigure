"""Tests for repair and PDF/A conversion (zerofigure.pdf_tools.repair / pdfa)."""
from __future__ import annotations

import hashlib
import io
import os
import sys
from pathlib import Path

import numpy as np
import pikepdf
import pymupdf
import pytest
from PIL import ImageCms

from fixtures import factory
from zerofigure.pdf_tools import pdfa as pdfa_mod
from zerofigure.workers.pool import run_inline


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def opens_cleanly(path: Path) -> pymupdf.Document:
    doc = pymupdf.open(path)
    assert doc.is_repaired is False
    return doc


def render(path: Path, page: int = 0) -> np.ndarray:
    doc = pymupdf.open(path)
    pix = doc[page].get_pixmap(dpi=60, colorspace=pymupdf.csGRAY)
    return np.frombuffer(pix.samples, np.uint8).astype(int)


# ============================================================================== REPAIR
def test_repair_corrupt_xref_recovers_all_pages(text_pdf, tmp_path, out_dir):
    bad = factory.make_corrupt_pdf(tmp_path / "corrupt.pdf", text_pdf)
    before = sha(bad)
    out = out_dir / "fixed.pdf"
    r = run_inline("repair", {"input": str(bad), "output": str(out)})
    assert r["status"] == "success", r["message"]
    d = r["details"]
    assert d["recovered"] is True and d["partial"] is False
    assert d["pages_recovered"] == 3 and d["method"] in ("qpdf", "mupdf")
    assert d["issues"] and any("startxref" in i or "cross-reference" in i for i in d["issues"])
    doc = opens_cleanly(out)
    assert doc.page_count == 3 and "Page 2 heading" in doc[1].get_text()
    assert sha(bad) == before                      # original untouched
    assert not any(str(tmp_path) in i for i in d["issues"])  # no paths leaked into messages


def test_repair_garbage_with_header_fails_cleanly(tmp_path, out_dir):
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"%PDF-1.7\n" + np.random.default_rng(1).bytes(6000))
    r = run_inline("repair", {"input": str(junk), "output": str(out_dir / "j.pdf")})
    assert r["status"] == "failed"
    assert r["details"]["recovered"] is False and r["details"]["pages_recovered"] == 0
    assert "could not be repaired" in r["message"]
    assert r["outputs"] == [] and not (out_dir / "j.pdf").exists()
    assert not list(out_dir.glob(".~zf-*"))


def test_repair_non_pdf_bytes_fails_with_explanation(tmp_path, out_dir):
    junk = tmp_path / "noise.pdf"
    junk.write_bytes(np.random.default_rng(2).bytes(4000).replace(b"%PDF", b"xxxx").replace(b"obj", b"xxx"))
    r = run_inline("repair", {"input": str(junk), "output": str(out_dir / "n.pdf")})
    assert r["status"] == "failed" and "does not contain PDF data" in r["message"]
    assert not (out_dir / "n.pdf").exists()


def test_repair_healthy_file_reports_no_problems(text_pdf, out_dir):
    r = run_inline("repair", {"input": str(text_pdf), "output": str(out_dir / "ok.pdf")})
    assert r["status"] == "success" and r["details"]["issues"] == []
    assert "No problems were detected" in r["message"]
    assert opens_cleanly(out_dir / "ok.pdf").page_count == 3


def test_repair_truncated_file_is_partial(text_pdf, tmp_path, out_dir):
    plain = tmp_path / "plain.pdf"
    d = pymupdf.open(text_pdf)
    d.save(plain, expand=255)
    d.close()
    data = plain.read_bytes()
    trunc = tmp_path / "trunc.pdf"
    trunc.write_bytes(data[: int(len(data) * 0.6)])
    r = run_inline("repair", {"input": str(trunc), "output": str(out_dir / "t.pdf")})
    assert r["status"] == "warning", r["message"]
    d = r["details"]
    assert d["recovered"] is True and d["partial"] is True
    assert 1 <= d["pages_recovered"] < 3 and d["expected_pages"] == 3
    assert opens_cleanly(out_dir / "t.pdf").page_count == d["pages_recovered"]
    assert any("could be recovered" in i for i in d["issues"])


def test_repair_damaged_content_stream_is_reported(text_pdf, tmp_path, out_dir):
    data = bytearray(text_pdf.read_bytes())
    i = data.find(b"stream", data.find(b"/FlateDecode"))
    data[i + 30:i + 60] = b"A" * 30
    bad = tmp_path / "flate.pdf"
    bad.write_bytes(bytes(data))
    r = run_inline("repair", {"input": str(bad), "output": str(out_dir / "f.pdf")})
    assert r["status"] == "warning"
    d = r["details"]
    assert d["recovered"] is True and d["partial"] is True and d["pages_recovered"] == 3
    assert d["damaged_content_pages"] == [1]
    assert any(c["name"] == "Damaged content" and c["status"] == "warn" for c in r["checks"])


def test_repair_recovers_pages_lost_from_damaged_page_tree(text_pdf, tmp_path, out_dir):
    # drop page 2 from /Kids *and* damage the xref: the orphaned page must be salvaged
    broken = tmp_path / "tree.pdf"
    with pikepdf.open(text_pdf) as pdf:
        del pdf.Root.Pages.Kids[1]
        pdf.Root.Pages.Count = 2
        pdf.save(broken, object_stream_mode=pikepdf.ObjectStreamMode.disable)
    bad = factory.make_corrupt_pdf(tmp_path / "tree_corrupt.pdf", broken)
    r = run_inline("repair", {"input": str(bad), "output": str(out_dir / "tree.pdf")})
    assert r["status"] in ("success", "warning")
    d = r["details"]
    assert d["method"] == "salvage" and d["pages_recovered"] == 3
    doc = opens_cleanly(out_dir / "tree.pdf")
    texts = " ".join(p.get_text() for p in doc)
    assert all(f"Page {i} heading" in texts for i in (1, 2, 3))


def test_repair_encrypted_requires_password_and_keeps_encryption(encrypted_pdf, tmp_path, out_dir):
    # damage the xref table but keep the trailer (and its /Encrypt dictionary) intact
    data = encrypted_pdf.read_bytes()
    assert b"\nxref\n" in data
    bad = tmp_path / "enc_corrupt.pdf"
    bad.write_bytes(data.replace(b"\nxref\n", b"\nxxxx\n", 1))
    r = run_inline("repair", {"input": str(bad), "output": str(out_dir / "e.pdf")})
    assert r["status"] == "failed" and r["details"]["error_code"] == "needs_password"
    r = run_inline("repair", {"input": str(bad), "output": str(out_dir / "e.pdf"), "password": "secret123"})
    assert r["status"] in ("success", "warning") and r["details"]["pages_recovered"] == 1
    doc = pymupdf.open(out_dir / "e.pdf")
    assert doc.needs_pass and doc.authenticate("secret123")
    assert "Confidential content" in doc[0].get_text()
    assert "secret123" not in repr(r)


def test_repair_encrypted_with_lost_encryption_dictionary_fails(encrypted_pdf, tmp_path, out_dir):
    # the fixture corruption truncates the trailer, which holds the /Encrypt dictionary
    bad = factory.make_corrupt_pdf(tmp_path / "enc_lost.pdf", encrypted_pdf)
    r = run_inline("repair", {"input": str(bad), "output": str(out_dir / "lost.pdf"), "password": "secret123"})
    assert r["status"] == "failed" and "encryption dictionary is damaged" in r["message"]
    assert not (out_dir / "lost.pdf").exists()


# ============================================================================== PDF/A
def lzw_encode(data: bytes) -> bytes:
    """Minimal PDF LZW encoder (EarlyChange=1) for test input."""
    table = {bytes([i]): i for i in range(256)}
    next_code, width = 258, 9
    out_bits, nbits, out = 0, 0, bytearray()

    def emit(code: int) -> None:
        nonlocal out_bits, nbits
        out_bits = (out_bits << width) | code
        nbits += width
        while nbits >= 8:
            nbits -= 8
            out.append((out_bits >> nbits) & 0xFF)

    emit(256)
    w = b""
    for ch in data:
        wc = w + bytes([ch])
        if wc in table:
            w = wc
            continue
        emit(table[w])
        table[wc] = next_code
        next_code += 1
        if next_code + 1 > (1 << width) and width < 12:
            width += 1
        w = bytes([ch])
    if w:
        emit(table[w])
    emit(257)
    if nbits:
        out.append((out_bits << (8 - nbits)) & 0xFF)
    return bytes(out)


def make_hostile_pdf(path: Path) -> Path:
    """JavaScript (name tree, OpenAction, annotation), Launch action, attachment, LZW content, hidden annot."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Archive me", fontsize=16)
    page.insert_link({"kind": pymupdf.LINK_LAUNCH, "from": pymupdf.Rect(72, 100, 200, 120), "file": "calc.exe"})
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 130, 200, 150), "uri": "https://example.org"})
    a = page.add_text_annot((300, 300), "hidden note")
    a.set_flags(pymupdf.PDF_ANNOT_IS_HIDDEN)
    a.update()
    page.add_text_annot((300, 400), "visible note").update()
    doc.embfile_add("notes.txt", b"plain text attachment", filename="notes.txt")
    doc.save(path)
    doc.close()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        js = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert(1)")))
        pdf.Root.OpenAction = js
        names = pdf.Root.get("/Names")
        names.JavaScript = pikepdf.Dictionary(Names=[pikepdf.String("x"), js])
        pg = pdf.pages[0]
        content = pg.obj.Contents.read_bytes() if isinstance(pg.obj.Contents, pikepdf.Stream) else b"".join(
            s.read_bytes() for s in pg.obj.Contents)
        pg.obj.Contents = pikepdf.Stream(pdf, lzw_encode(content))
        pg.obj.Contents.Filter = pikepdf.Name.LZWDecode
        pg.obj.AA = pikepdf.Dictionary(O=pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("1")))
        # keep the LZW stream as is (QPDF would otherwise re-encode it with Flate)
        pdf.save(path, stream_decode_level=pikepdf.StreamDecodeLevel.none, compress_streams=False)
    return path


def rows_by_rule(result: dict) -> dict:
    return {row["rule"]: row for row in result["details"]["preflight"]}


def test_pdfa_2b_structure_and_honest_claims(text_pdf, out_dir, monkeypatch):
    monkeypatch.setattr(pdfa_mod, "find_verapdf", lambda: None)
    before = sha(text_pdf)
    out = out_dir / "a2b.pdf"
    r = run_inline("pdfa", {"input": str(text_pdf), "output": str(out), "level": "2b"})
    d = r["details"]
    assert r["status"] == "warning"                       # never "success" without a validator
    assert d["validator"] == "internal" and d["compliant"] is None
    assert d["claims"] == ("Converted to PDF/A-2b structure; internal pre-flight passed. "
                           "Not validated by an ISO conformance validator.")
    assert all({"rule", "status", "detail"} <= set(row) for row in d["preflight"]) and len(d["preflight"]) >= 10
    assert not [row for row in d["preflight"] if row["status"] == "fail"]
    with pikepdf.open(out) as pdf:
        assert pdf.pdf_version == "1.7" and not pdf.is_encrypted
        ois = pdf.Root.OutputIntents
        assert len(ois) == 1 and ois[0].S == pikepdf.Name.GTS_PDFA1
        prof = ois[0].DestOutputProfile
        assert int(prof.N) == 3 and prof.read_bytes()[36:40] == b"acsp"
        meta = pdf.open_metadata()
        assert meta["pdfaid:part"] == "2" and meta["pdfaid:conformance"] == "B"
        assert meta["dc:title"] == str(pdf.docinfo.Title) == "ZeroFigure Test Document"
        assert "/Filter" not in pdf.Root.Metadata
        # standard fonts are now embedded
        for page in pdf.pages:
            for _, font in page.resources.Font.items():
                assert "/FontFile3" in font.FontDescriptor
        # annotations printable
        for page in pdf.pages:
            for annot in page.obj.get("/Annots", []):
                if annot.Subtype != pikepdf.Name.Popup:
                    assert int(annot.F) & 4
    assert np.abs(render(text_pdf) - render(out)).max() == 0   # visually unchanged
    assert sha(text_pdf) == before


def test_pdfa_1b_uses_pdf14_without_object_streams(text_pdf, out_dir, monkeypatch):
    monkeypatch.setattr(pdfa_mod, "find_verapdf", lambda: None)
    out = out_dir / "a1b.pdf"
    r = run_inline("pdfa", {"input": str(text_pdf), "output": str(out), "level": "1b"})
    assert r["details"]["compliant"] is None and r["status"] == "warning"
    rows = rows_by_rule(r)
    assert rows["No object or cross-reference streams"]["status"] == "pass"
    assert rows["Transparency"]["status"] == "pass"
    raw = out.read_bytes()
    assert raw.startswith(b"%PDF-1.4") and b"/ObjStm" not in raw
    with pikepdf.open(out) as pdf:
        assert pdf.open_metadata()["pdfaid:part"] == "1"


def test_pdfa_removes_javascript_launch_lzw_hidden_and_attachments(tmp_path, out_dir, monkeypatch):
    monkeypatch.setattr(pdfa_mod, "find_verapdf", lambda: None)
    src = make_hostile_pdf(tmp_path / "hostile.pdf")
    r = run_inline("pdfa", {"input": str(src), "output": str(out_dir / "clean.pdf"), "level": "2b"})
    rows = rows_by_rule(r)
    assert rows["No JavaScript or forbidden actions"]["status"] == "pass"
    assert rows["No LZW compression"]["status"] == "pass"
    assert rows["Embedded files"]["status"] == "pass"
    assert rows["Annotations"]["status"] == "pass"
    ch = r["details"]["changes"]
    assert ch["lzw_converted"] == 1 and ch["embedded_files_removed"] == 1 and ch["hidden_annotations_removed"] == 1
    with pikepdf.open(out_dir / "clean.pdf") as pdf:
        assert "/OpenAction" not in pdf.Root and "/JavaScript" not in pdf.Root.get("/Names", {})
        assert "/AA" not in pdf.pages[0].obj
        subtypes = [str(a.Subtype) for a in pdf.pages[0].obj.Annots]
        assert subtypes.count("/Text") == 1                  # hidden note removed, visible kept
        actions = [a.get("/A") for a in pdf.pages[0].obj.Annots if a.Subtype == pikepdf.Name.Link]
        assert all(act is None or act.S != pikepdf.Name.Launch for act in actions)
        assert any(act is not None and act.S == pikepdf.Name.URI for act in actions)
    assert "Archive me" in pymupdf.open(out_dir / "clean.pdf")[0].get_text()


def test_pdfa_3b_keeps_attachments_as_associated_files(tmp_path, out_dir, monkeypatch):
    monkeypatch.setattr(pdfa_mod, "find_verapdf", lambda: None)
    src = tmp_path / "att.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "with attachment")
    doc.embfile_add("data.csv", b"a,b\n1,2\n", filename="data.csv")
    doc.save(src)
    doc.close()
    r = run_inline("pdfa", {"input": str(src), "output": str(out_dir / "a3.pdf"), "level": "3b"})
    assert rows_by_rule(r)["Embedded files (associated files)"]["status"] == "pass"
    with pikepdf.open(out_dir / "a3.pdf") as pdf:
        assert len(pdf.Root.AF) == 1
        fs = pdf.Root.AF[0]
        assert fs.AFRelationship == pikepdf.Name.Unspecified and "/Subtype" in fs.EF.F
    out = pymupdf.open(out_dir / "a3.pdf")
    assert out.embfile_names() == ["data.csv"] and out.embfile_get("data.csv") == b"a,b\n1,2\n"
    r1 = run_inline("pdfa", {"input": str(src), "output": str(out_dir / "a1.pdf"), "level": "1b"})
    assert pymupdf.open(out_dir / "a1.pdf").embfile_count() == 0
    assert rows_by_rule(r1)["Embedded files"]["status"] == "pass"


def test_pdfa_unembedded_font_is_a_preflight_fail(form_pdf, out_dir, monkeypatch):
    # the checkbox appearance uses ZapfDingbats, which ZeroFigure cannot embed
    monkeypatch.setattr(pdfa_mod, "find_verapdf", lambda: None)
    r = run_inline("pdfa", {"input": str(form_pdf), "output": str(out_dir / "f.pdf"), "level": "2b"})
    row = rows_by_rule(r)["Fonts embedded"]
    assert row["status"] == "fail" and "ZapfDingbats" in row["detail"]
    assert r["details"]["compliant"] is False and r["status"] == "warning"
    assert "NOT PDF/A compliant" in r["details"]["claims"]


def test_pdfa_1b_rejects_real_transparency(tmp_path, out_dir, monkeypatch):
    monkeypatch.setattr(pdfa_mod, "find_verapdf", lambda: None)
    src = tmp_path / "transp.pdf"
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 72), "see-through")
    p.draw_rect(pymupdf.Rect(100, 100, 300, 300), color=(1, 0, 0), fill=(1, 0, 0), fill_opacity=0.4)
    doc.save(src)
    doc.close()
    r = run_inline("pdfa", {"input": str(src), "output": str(out_dir / "t1.pdf"), "level": "1b"})
    assert rows_by_rule(r)["Transparency"]["status"] == "fail" and r["details"]["compliant"] is False
    r2 = run_inline("pdfa", {"input": str(src), "output": str(out_dir / "t2.pdf"), "level": "2b"})
    assert rows_by_rule(r2)["Transparency"]["status"] == "info" and r2["details"]["compliant"] is None


def test_pdfa_encrypted_input_output_is_unencrypted(encrypted_pdf, out_dir, monkeypatch):
    monkeypatch.setattr(pdfa_mod, "find_verapdf", lambda: None)
    r = run_inline("pdfa", {"input": str(encrypted_pdf), "output": str(out_dir / "e.pdf"), "password": "secret123"})
    assert r["status"] == "warning" and rows_by_rule(r)["No encryption"]["status"] == "pass"
    assert not pymupdf.open(out_dir / "e.pdf").needs_pass
    assert any("Encryption removed" in w for w in r["warnings"])
    r = run_inline("pdfa", {"input": str(encrypted_pdf), "output": str(out_dir / "x.pdf")})
    assert r["status"] == "failed" and r["details"]["error_code"] == "needs_password"


def test_pdfa_invalid_level(text_pdf, out_dir):
    r = run_inline("pdfa", {"input": str(text_pdf), "output": str(out_dir / "x.pdf"), "level": "4u"})
    assert r["status"] == "failed" and r["details"]["error_code"] == "invalid_input"


def test_generated_icc_profile_is_valid_srgb_v2():
    icc = pdfa_mod.srgb_icc_profile()
    prof = ImageCms.ImageCmsProfile(io.BytesIO(icc))
    assert prof.profile.version == pytest.approx(2.1)
    assert prof.profile.device_class == "mntr" and prof.profile.xcolor_space.strip() == "RGB"
    assert int.from_bytes(icc[:4], "big") == len(icc)
    # behaves like LittleCMS' own sRGB: an identity transform
    from PIL import Image
    t = ImageCms.buildTransform(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")), prof, "RGB", "RGB")
    img = Image.new("RGB", (3, 1))
    img.putpixel((0, 0), (255, 0, 0)); img.putpixel((1, 0), (12, 200, 99)); img.putpixel((2, 0), (128, 128, 128))
    out = ImageCms.applyTransform(img, t)
    for x in range(3):
        assert max(abs(a - b) for a, b in zip(out.getpixel((x, 0)), img.getpixel((x, 0)))) <= 1


def test_verapdf_report_parser():
    ok = ('<report><jobs><job><validationReport jobEndStatus="normal" profileName="PDF/A-2B validation profile" '
          'statement="PDF file is compliant" isCompliant="true"><details passedRules="140" failedRules="0" '
          'passedChecks="900" failedChecks="0"/></validationReport></job></jobs></report>')
    assert pdfa_mod.parse_verapdf_report(ok) == {"compliant": True, "failed_rules": 0,
                                                 "profile": "PDF/A-2B validation profile", "failed": []}
    bad = ('<validationReport profileName="PDF/A-1B validation profile" isCompliant="false">'
           '<details passedRules="120" failedRules="2"><rule specification="ISO 19005-1:2005" clause="6.3.4" '
           'testNumber="1" status="failed" failedChecks="3"/><rule specification="ISO 19005-1:2005" clause="6.7.3" '
           'testNumber="2" status="failed" failedChecks="1"/></details></validationReport>')
    p = pdfa_mod.parse_verapdf_report(bad)
    assert p["compliant"] is False and p["failed_rules"] == 2 and p["failed"] == ["6.3.4-1", "6.7.3-2"]
    assert pdfa_mod.parse_verapdf_report("java not found")["compliant"] is None


def _fake_verapdf(tmp_path: Path, compliant: bool) -> Path:
    script = tmp_path / "fake_verapdf.py"
    script.write_text(
        "import sys\n"
        "args = sys.argv[1:]\n"
        "assert args[:4] == ['--flavour', args[1], '--format', 'mrr'] and args[-1].endswith('.pdf')\n"
        f"state = {'true' if compliant else 'false'!r}\n"
        "failed = '0' if state == 'true' else '3'\n"
        "print(f'<report><validationReport profileName=\"PDF/A-{args[1].upper()} validation profile\" '\n"
        "      f'isCompliant=\"{state}\"><details failedRules=\"{failed}\"/></validationReport></report>')\n",
        encoding="utf-8")
    if os.name == "nt":
        bat = tmp_path / "verapdf.bat"
        bat.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return bat
    sh = tmp_path / "verapdf"           # macOS / Linux: a shell launcher, like the real veraPDF script
    sh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    sh.chmod(0o755)
    return sh


@pytest.mark.parametrize("compliant", [True, False])
def test_pdfa_with_external_validator(text_pdf, tmp_path, out_dir, monkeypatch, compliant):
    bat = _fake_verapdf(tmp_path, compliant)
    monkeypatch.setenv("ZEROFIGURE_VERAPDF", str(bat))
    r = run_inline("pdfa", {"input": str(text_pdf), "output": str(out_dir / "v.pdf"), "level": "2b"})
    d = r["details"]
    assert d["validator"] == "veraPDF"
    assert d["compliant"] is compliant
    if compliant:
        assert r["status"] == "success" and d["claims"].startswith("Validated as PDF/A-2b by veraPDF")
    else:
        assert r["status"] == "warning" and "NOT PDF/A-2b compliant" in d["claims"]
        assert d["verapdf"]["failed_rules"] == 3


def test_pdfa_validator_that_crashes_is_not_trusted(text_pdf, tmp_path, out_dir, monkeypatch):
    bat = tmp_path / "verapdf.bat"
    bat.write_text("@echo Error: no Java runtime found\r\n@exit /b 1\r\n", encoding="utf-8")
    monkeypatch.setenv("ZEROFIGURE_VERAPDF", str(bat))
    r = run_inline("pdfa", {"input": str(text_pdf), "output": str(out_dir / "v.pdf"), "level": "2b"})
    assert r["details"]["validator"] == "internal" and r["details"]["compliant"] is None
    assert any("could not validate" in w for w in r["warnings"])
