"""Tests for metadata_inspect / metadata_clean."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pikepdf
import pymupdf
import pytest

from zerofigure.workers.pool import run_inline

CATEGORIES = ("info", "xmp", "thumbnails", "comments", "hidden_layers", "embedded_files", "javascript",
              "external_actions", "piece_info", "form_data")


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def make_dirty_pdf(path: Path) -> Path:
    """A PDF carrying every kind of hidden data the inspector reports, plus one incremental revision."""
    base = path.with_name(path.stem + "_base.pdf")
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Visible text on page one", fontsize=12)
    hidden = doc.add_ocg("Secret layer", on=False)
    page.insert_text((72, 120), "HIDDENLAYERTEXT confidential", fontsize=12, oc=hidden)
    shown = doc.add_ocg("Visible layer", on=True)
    page.insert_text((72, 140), "VISIBLELAYERTEXT", fontsize=12, oc=shown)
    note = page.add_text_annot((400, 60), "Reviewer comment")
    note.set_info(title="Reviewer")
    note.update()
    page.add_highlight_annot(pymupdf.Rect(72, 60, 200, 76))
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 200, 200, 220),
                      "uri": "https://tracker.example.com/x"})
    page.add_file_annot((500, 500), b"attached secret", "notes.txt")
    w = pymupdf.Widget()
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.field_name = "full_name"
    w.field_value = "Ada Lovelace"
    w.rect = pymupdf.Rect(72, 300, 300, 325)
    page.add_widget(w)
    doc.new_page().insert_text((72, 72), "Second page", fontsize=12)
    doc.embfile_add("payload.txt", b"embedded secret data", filename="payload.txt")
    doc.save(str(base))
    doc.close()

    with pikepdf.open(base) as pdf:
        js = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert(1);")))
        pdf.Root.Names.JavaScript = pikepdf.Dictionary(Names=pikepdf.Array([pikepdf.String("init"), js]))
        pdf.Root.OpenAction = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("this.print();"))
        pdf.Root.PieceInfo = pikepdf.Dictionary(Illustrator=pikepdf.Dictionary(Private=pikepdf.String("x")))
        p0 = pdf.pages[0]
        p0.obj.PieceInfo = pikepdf.Dictionary(App=pikepdf.Dictionary(Private=pikepdf.String("y")))
        p0.obj.Thumb = pdf.make_stream(b"\x00" * 12, Width=2, Height=2, ColorSpace=pikepdf.Name.DeviceRGB,
                                       BitsPerComponent=8)

        def link(y, action):
            return pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Link,
                                                        Rect=[72, y, 200, y + 20], Border=[0, 0, 0], A=action))
        p0.obj.Annots.append(link(500, pikepdf.Dictionary(S=pikepdf.Name.Launch, F=pikepdf.String("calc.exe"))))
        p0.obj.Annots.append(link(530, pikepdf.Dictionary(S=pikepdf.Name.GoToR, F=pikepdf.String("other.pdf"),
                                                          D=pikepdf.Array([0, pikepdf.Name.Fit]))))
        p0.obj.Annots.append(link(560, pikepdf.Dictionary(
            S=pikepdf.Name.SubmitForm,
            F=pikepdf.Dictionary(FS=pikepdf.Name.URL, F=pikepdf.String("https://collect.example.com/submit")),
            Next=pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("x=1")))))
        p0.obj.Annots.append(link(590, pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("y=2"))))
        pdf.docinfo["/Title"] = "Dirty Title"
        pdf.docinfo["/Author"] = "Dirty Author"
        pdf.docinfo["/Keywords"] = "dirty, keywords"
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as meta:
            meta["dc:title"] = "Dirty XMP Title"
            meta["dc:creator"] = ["Dirty XMP Author"]
        pdf.save(path)
    doc = pymupdf.open(path)  # one incremental revision on top
    doc[1].insert_text((72, 100), "Added in revision two", fontsize=12)
    doc.saveIncr()
    doc.close()
    base.unlink()
    return path


def decoded_streams(path: Path) -> bytes:
    with pikepdf.open(path) as pdf:
        return b"\n".join(bytes(o.read_bytes()) for o in pdf.objects
                          if isinstance(o, pikepdf.Stream) and o.get("/Subtype") != pikepdf.Name.Image)


def has_text(data: bytes, text: str) -> bool:
    """Literal or hex-encoded occurrence (PyMuPDF writes text strings in hex)."""
    b = text.encode("latin-1")
    return b in data or b.hex().encode() in data.lower()


@pytest.fixture
def dirty_pdf(tmp_path: Path) -> Path:
    return make_dirty_pdf(tmp_path / "dirty.pdf")


def counts(d: dict) -> dict:
    return {"info": len(d["info"]), "xmp": int(d["xmp"]["present"]), "thumbnails": d["thumbnails"],
            "comments": d["annotations"]["comments"], "hidden_layers": len(d["hidden_layers"]),
            "embedded_files": len(d["embedded_files"]), "javascript": d["javascript"],
            "external_actions": len(d["external_actions"]), "piece_info": int(d["piece_info"]),
            "form_data": d["form_values"]}


def inspect(path: Path, **kw) -> dict:
    r = run_inline("metadata_inspect", {"input": str(path), **kw})
    assert r["status"] == "success", r["message"]
    return r["details"]


# ----------------------------------------------------------------------------------- inspect
def test_inspect_finds_injected_data(dirty_pdf):
    d = inspect(dirty_pdf)
    assert d["info"]["Title"] == "Dirty Title" and d["info"]["Author"] == "Dirty Author"
    assert d["info"]["Keywords"] == "dirty, keywords"
    assert d["xmp"]["present"] and d["xmp"]["size"] > 0 and "Dirty XMP Title" in d["xmp"]["preview"]
    assert d["thumbnails"] == 1
    assert d["annotations"]["comments"] == 2  # sticky note + highlight
    assert d["annotations"]["other"] >= 6     # links, widget, file attachment
    assert d["hidden_layers"] == ["Secret layer"]
    assert sorted(e["name"] for e in d["embedded_files"]) == ["notes.txt", "payload.txt"]
    assert {e["name"]: e["size"] for e in d["embedded_files"]} == {"notes.txt": 15, "payload.txt": 20}
    assert d["javascript"] == 4  # name tree, OpenAction, Next-chain, link action
    ext = {(a["type"], a["target"]) for a in d["external_actions"]}
    assert ext == {("URI", "https://tracker.example.com/x"), ("Launch", "calc.exe"), ("GoToR", "other.pdf"),
                   ("SubmitForm", "https://collect.example.com/submit")}
    assert d["revisions"] == 1
    assert d["piece_info"] is True
    assert d["form_fields"] == 1 and d["form_values"] == 1


def test_inspect_plain_fixture(text_pdf):
    d = inspect(text_pdf)
    assert d["info"]["Author"] == "Test Author" and d["info"]["Title"] == "ZeroFigure Test Document"
    assert d["info"]["Keywords"] == "test, fixture"
    assert d["annotations"]["comments"] == 3
    assert d["javascript"] == 0 and d["embedded_files"] == [] and d["hidden_layers"] == []
    assert d["revisions"] == 0 and d["piece_info"] is False and d["thumbnails"] == 0
    assert [a["type"] for a in d["external_actions"]] == ["URI"] * 3


def test_inspect_encrypted(encrypted_pdf):
    r = run_inline("metadata_inspect", {"input": str(encrypted_pdf)})
    assert r["status"] == "failed" and r["details"]["error_code"] == "needs_password"
    d = inspect(encrypted_pdf, password="secret123")
    assert d["encrypted"] is True


# ----------------------------------------------------------------------------------- clean
def test_clean_everything(dirty_pdf, out_dir):
    before = sha(dirty_pdf)
    out = out_dir / "clean.pdf"
    r = run_inline("metadata_clean", {"input": str(dirty_pdf), "output": str(out),
                                      "remove": {k: True for k in CATEGORIES}})
    assert r["status"] == "success", (r["message"], r["checks"])
    assert sha(dirty_pdf) == before
    assert all(c["status"] == "pass" for c in r["checks"]), r["checks"]
    assert all(v == 0 for v in counts(inspect(out)).values())
    assert inspect(out)["revisions"] == 0
    data = out.read_bytes()
    assert data.count(b"%%EOF") == 1
    streams = decoded_streams(out)
    assert not has_text(streams, "HIDDENLAYERTEXT") and b"embedded secret" not in streams
    assert b"app.alert" not in streams and b"app.alert" not in data
    text = pymupdf.open(out)[0].get_text()
    assert "Visible text on page one" in text and "VISIBLELAYERTEXT" in text and "HIDDEN" not in text


@pytest.mark.parametrize("category", CATEGORIES)
def test_clean_removes_exactly_the_requested_category(dirty_pdf, out_dir, category):
    before = counts(inspect(dirty_pdf))
    out = out_dir / f"only_{category}.pdf"
    r = run_inline("metadata_clean", {"input": str(dirty_pdf), "output": str(out), "remove": {category: True}})
    if category == "info":  # XMP still holds title/author: the user is told so
        assert r["status"] == "warning" and r["warnings"] == [
            "XMP metadata was kept and may still contain title/author information."]
    else:
        assert r["status"] == "success", (r["message"], r["checks"], r["warnings"])
    after = counts(inspect(out))
    assert after[category] == 0 and before[category] > 0
    for other in CATEGORIES:
        if other != category:
            assert after[other] == before[other], (category, other, before, after)
    st = {c["name"]: c["status"] for c in r["checks"]}
    assert st["Earlier revisions dropped"] == "pass" and st["Page count"] == "pass"
    assert not any(c["status"] in ("fail", "warn") for c in r["checks"]), r["checks"]


def test_clean_hidden_layer_keeps_visible_content(dirty_pdf, out_dir):
    out = out_dir / "layers.pdf"
    r = run_inline("metadata_clean", {"input": str(dirty_pdf), "output": str(out), "remove": {"hidden_layers": True}})
    assert r["status"] == "success"
    assert has_text(decoded_streams(dirty_pdf), "HIDDENLAYERTEXT")
    assert not has_text(decoded_streams(out), "HIDDENLAYERTEXT")
    assert has_text(decoded_streams(out), "VISIBLELAYERTEXT")
    doc = pymupdf.open(out)
    assert "VISIBLELAYERTEXT" in doc[0].get_text()
    layers = doc.get_ocgs()
    assert [v["name"] for v in layers.values()] == ["Visible layer"]


def test_clean_form_data(form_pdf, out_dir):
    out = out_dir / "form_clean.pdf"
    r = run_inline("metadata_clean", {"input": str(form_pdf), "output": str(out), "remove": {"form_data": True}})
    assert r["status"] == "success", r["checks"]
    assert has_text(decoded_streams(form_pdf), "Ada Lovelace")
    assert not has_text(decoded_streams(out), "Ada Lovelace") and b"Ada Lovelace" not in out.read_bytes()
    doc = pymupdf.open(out)
    values = {w.field_name: w.field_value for w in doc[0].widgets()}
    assert values["full_name"] in ("", None)
    assert values["agree"] in ("Off", False, "")
    assert inspect(out)["form_fields"] == 2  # fields themselves are kept


def test_clean_set_info(dirty_pdf, out_dir):
    out = out_dir / "props.pdf"
    r = run_inline("metadata_clean", {"input": str(dirty_pdf), "output": str(out), "remove": {"info": True},
                                      "set_info": {"title": "Public Title", "author": ""}})
    assert r["status"] in ("success", "warning"), r["checks"]
    assert inspect(out)["info"] == {"Title": "Public Title"}
    with pikepdf.open(out) as pdf:  # XMP kept and synchronised with the new title
        assert pdf.open_metadata()["dc:title"] == "Public Title"
    assert any("XMP" in w for w in r["warnings"])  # warns that XMP may still hold old author


def test_clean_only_set_info_without_removal(text_pdf, out_dir):
    out = out_dir / "p.pdf"
    r = run_inline("metadata_clean", {"input": str(text_pdf), "output": str(out),
                                      "set_info": {"author": "Someone Else"}})
    assert r["status"] == "success"
    info = inspect(out)["info"]
    assert info["Author"] == "Someone Else" and info["Title"] == "ZeroFigure Test Document"


def test_clean_nothing_selected_and_bad_params(text_pdf, out_dir):
    r = run_inline("metadata_clean", {"input": str(text_pdf), "output": str(out_dir / "a.pdf"), "remove": {}})
    assert r["status"] == "failed" and r["details"]["error_code"] == "nothing_selected"
    r = run_inline("metadata_clean", {"input": str(text_pdf), "output": str(out_dir / "b.pdf"),
                                      "remove": {"everything": True}})
    assert r["status"] == "failed" and r["details"]["error_code"] == "invalid_params"
    assert not list(out_dir.iterdir())


def test_clean_encrypted_keeps_encryption(encrypted_pdf, out_dir):
    out = out_dir / "enc_clean.pdf"
    r = run_inline("metadata_clean", {"input": str(encrypted_pdf), "output": str(out), "password": "secret123",
                                      "remove": {"info": True, "xmp": True}})
    assert r["status"] == "success", r["checks"]
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(out)
    with pikepdf.open(out, password="secret123") as pdf:
        assert pdf.encryption.R == 6
    assert "secret123" not in json.dumps(r)


def test_clean_drops_incremental_revisions(dirty_pdf, out_dir):
    assert dirty_pdf.read_bytes().count(b"%%EOF") == 2
    out = out_dir / "rev.pdf"
    r = run_inline("metadata_clean", {"input": str(dirty_pdf), "output": str(out), "remove": {"thumbnails": True}})
    assert r["status"] == "success"
    assert r["details"]["revisions_dropped"] == 1
    assert out.read_bytes().count(b"%%EOF") == 1
    assert "Added in revision two" in pymupdf.open(out)[1].get_text()
