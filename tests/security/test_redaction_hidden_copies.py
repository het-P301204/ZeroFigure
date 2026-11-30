"""Redacted text must not survive in attachments, alt text, page XMP or scripts (any page selection)."""
from __future__ import annotations

import pikepdf
import pymupdf
import pytest

from zerofigure.workers.pool import run_inline

NAME = "Jonathan Smithers"


def _make(path):
    d = pymupdf.open()
    p1 = d.new_page()
    p1.insert_text((72, 100), f"Client: {NAME}, account 4471.", fontsize=12)
    d.new_page().insert_text((72, 100), "Second page without the name.", fontsize=12)
    d.embfile_add("notes.txt", f"Call {NAME} on Monday.".encode(), filename="notes.txt")
    d.save(path)
    d.close()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        elem = pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.Figure,
                                  Alt=pikepdf.String(f"Photo of {NAME}"),
                                  ActualText=pikepdf.String(NAME), Pg=page.obj)
        pdf.Root.StructTreeRoot = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.StructTreeRoot, K=pikepdf.Array([pdf.make_indirect(elem)])))
        page.obj.Metadata = pdf.make_stream(
            f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><dc:creator>{NAME}</dc:creator></x:xmpmeta>'.encode(),
            Type=pikepdf.Name.Metadata, Subtype=pikepdf.Name.XML)
        js = pdf.make_stream(f'app.alert("{NAME}");'.encode())
        pdf.Root.OpenAction = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=js)
        pdf.save(path)
    return path


def _everything(path) -> bytes:
    """Every decoded stream and string in the output, plus attachment payloads."""
    chunks = [open(path, "rb").read()]
    with pikepdf.open(path) as pdf:
        for obj in pdf.objects:
            try:
                if isinstance(obj, pikepdf.Stream):
                    chunks.append(bytes(obj.read_bytes()))
                elif isinstance(obj, pikepdf.Dictionary):
                    chunks.append(repr(obj).encode("utf-8", "ignore"))
            except Exception:
                pass
    with pymupdf.open(path) as d:
        for n in d.embfile_names():
            chunks.append(d.embfile_get(n))
    return b"\n".join(chunks)


@pytest.mark.parametrize("pages", ["", "1"])
def test_hidden_copies_are_removed(tmp_path, pages):
    src = _make(tmp_path / "client.pdf")
    out = tmp_path / "redacted.pdf"
    params = {"input": str(src), "output": str(out), "terms": [{"text": NAME}], "remove_metadata": False}
    if pages:
        params["pages"] = pages
    r = run_inline("redact", params)
    assert r["status"] in ("success", "warning"), r["message"]
    blob = _everything(out)
    assert NAME.encode() not in blob
    assert NAME.encode("utf-16-be") not in blob
    with pymupdf.open(out) as d:
        assert NAME not in d[0].get_text()
        assert "Second page" in d[1].get_text()


def test_remove_metadata_strips_every_xmp_stream(tmp_path):
    src = _make(tmp_path / "client.pdf")
    out = tmp_path / "redacted.pdf"
    r = run_inline("redact", {"input": str(src), "output": str(out), "terms": [{"text": "account"}],
                              "remove_metadata": True})
    assert r["status"] in ("success", "warning"), r["message"]
    with pikepdf.open(out) as pdf:
        assert all("/Metadata" not in o for o in pdf.objects if isinstance(o, pikepdf.Dictionary))
