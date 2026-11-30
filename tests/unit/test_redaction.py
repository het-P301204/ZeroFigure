"""Tests for genuine redaction (redact_scan / redact)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pikepdf
import pymupdf
import pytest

from fixtures import factory
from zerofigure.security import redact as R
from zerofigure.workers.pool import run_inline
from zerofigure.workers.types import OperationError, TaskContext

SENSITIVE = {
    "name": "John Smith",
    "email": "john.smith@example.org",
    "ssn": "123-45-6789",
    "card": "4111 1111 1111 1111",
    "iban": "DE89 3704 0044 0532 0130 00",
    "phone": "+44 20 7946 0958",
}


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def make_pii_pdf(path: Path, *, rotate: int = 0) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    y = 80
    for line in (f"Customer: {SENSITIVE['name']} (account holder)",
                 f"Email: {SENSITIVE['email']}, backup none",
                 f"SSN {SENSITIVE['ssn']} on file",
                 f"Card {SENSITIVE['card']} expires soon",
                 f"IBAN {SENSITIVE['iban']} at the bank",
                 f"Phone {SENSITIVE['phone']} office",
                 "Keep this line intact please",
                 "Secret secret SECRETARY secretive",
                 "The quick brown fox jumps"):
        page.insert_text((72, y), line, fontsize=11, fontname="helv")
        y += 22
    if rotate:
        page.set_rotation(rotate)
    doc.set_metadata({"title": "PII sample", "author": "Records Office"})
    doc.save(str(path))
    doc.close()
    return path


def decoded_page_streams(path: Path, password: str = "") -> bytes:
    out = []
    with pikepdf.open(path, password=password) as pdf:
        for page in pdf.pages:
            contents = page.obj.get("/Contents")
            items = contents if isinstance(contents, pikepdf.Array) else [contents]
            out.extend(bytes(c.read_bytes()) for c in items if c is not None)
            xobjs = page.resources.get("/XObject") or {}
            for _, xo in xobjs.items():
                if xo.get("/Subtype") == pikepdf.Name.Form:
                    out.append(bytes(xo.read_bytes()))
    return b"\n".join(out)


def encodings(s: str) -> list[bytes]:
    b = s.encode("latin-1")
    return [b, b.hex().encode(), b.hex().upper().encode()]


def present(data: bytes, s: str) -> bool:
    return any(e in data for e in encodings(s))


# ---------------------------------------------------------------------------------- pattern unit tests
def finds(kind: str, text: str) -> list[str]:
    m = R.build_matchers([], [kind])[0]
    return [text[a:b] for a, b in m.finder(text)]


def test_email_pattern():
    assert finds("email", "mail jane.doe+x@mail.example.co.uk, or a@b.io.") == ["jane.doe+x@mail.example.co.uk", "a@b.io"]
    assert finds("email", "not an email: foo@bar, @example.com") == []


@pytest.mark.parametrize("phone", ["+1 (555) 123-4567", "+44 20 7946 0958", "(555) 123-4567", "555-123-4567",
                                   "+49 30 1234567", "+33 1 23 45 67 89", "+91-98765-43210", "0049 30 1234567",
                                   "+15551234567", "020 7946 0958"])
def test_phone_pattern_international(phone):
    assert finds("phone", f"call {phone} today") == [phone]


@pytest.mark.parametrize("text", ["order 0123456789.", "on 2026-11-30", "ip 192.168.10.20", "total 1,234,567",
                                  "v1.2.3", "page 12 of 40"])
def test_phone_pattern_rejects_non_phones(text):
    assert finds("phone", text) == []


def test_ssn_pattern():
    assert finds("ssn", "ssn 123-45-6789 and 078 05 1120") == ["123-45-6789", "078 05 1120"]
    assert finds("ssn", "bad 000-12-3456 666-12-3456 123-00-4567 123-45-0000 123-45 6789") == []


def test_credit_card_luhn():
    assert finds("credit_card", "visa 4111 1111 1111 1111 ok") == ["4111 1111 1111 1111"]
    assert finds("credit_card", "mc 5500-0000-0000-0004.") == ["5500-0000-0000-0004"]
    assert finds("credit_card", "amex 378282246310005") == ["378282246310005"]
    assert finds("credit_card", "bad 4111 1111 1111 1112") == []        # Luhn fails
    assert finds("credit_card", "zeros 0000 0000 0000 0000") == []       # degenerate
    assert finds("credit_card", "card 4111 1111 1111 1111 2026") == ["4111 1111 1111 1111"]  # trims trailing group


def test_iban_checksum():
    assert finds("iban", "IBAN DE89 3704 0044 0532 0130 00 BANK") == ["DE89 3704 0044 0532 0130 00"]
    assert finds("iban", "GB82WEST12345698765432") == ["GB82WEST12345698765432"]
    assert finds("iban", "DE88 3704 0044 0532 0130 00") == []  # wrong check digits


def test_ip_pattern():
    assert finds("ip", "hosts 10.0.0.1, 192.168.1.254 and 2001:db8::8a2e:370:7334.") == \
        ["10.0.0.1", "192.168.1.254", "2001:db8::8a2e:370:7334"]
    assert finds("ip", "not 999.1.1.1 or 1.2.3 or 12:30:45") == []


def test_date_pattern():
    got = finds("date", "on 2026-11-30, 30/11/2026, 11.30.26, 3 March 2024, Jan 5th, 2025 and May 2023; v1.2.3")
    assert got == ["2026-11-30", "30/11/2026", "11.30.26", "3 March 2024", "Jan 5th, 2025", "May 2023"]
    assert finds("date", "13/13/2026") == []


def test_custom_regex_guard():
    for bad in [r"(a+)+$", r"(\w*)*x", r"(a|aa)+b", r"(.*a){20}", r"\d*", r"(a)\1", "x" * 300, r"(?P<n>a)(?P=n)",
                r"[unclosed"]:
        with pytest.raises(OperationError) as ei:
            R.compile_custom_regex(bad)
        assert ei.value.code == "bad_pattern", bad
    rx = R.compile_custom_regex(r"ACC-\d{6}")
    assert rx.findall("x ACC-123456 y") == ["ACC-123456"]


# ---------------------------------------------------------------------------------- scan
def test_scan_finds_terms_and_patterns(text_pdf):
    r = run_inline("redact_scan", {"input": str(text_pdf), "terms": [{"text": "jumps over"}],
                                   "patterns": ["email", "phone"]})
    assert r["status"] == "success"
    d = r["details"]
    assert d["counts"] == {"email": 3, "phone": 3, "term": 3}
    m = d["matches"][0]
    assert set(m) == {"id", "page", "rect", "text", "kind"}
    assert {x["text"] for x in d["matches"] if x["kind"] == "email"} == {"jane.doe@example.com"}
    assert {x["text"] for x in d["matches"] if x["kind"] == "phone"} == {"+1 (555) 123-4567"}
    assert all(0 <= x["rect"][0] < x["rect"][2] <= 595 and 0 <= x["rect"][1] < x["rect"][3] <= 842
               for x in d["matches"])
    assert d["scanned_pages"] == []
    assert len({x["id"] for x in d["matches"]}) == len(d["matches"])


def test_scan_case_and_whole_word(tmp_path):
    src = make_pii_pdf(tmp_path / "pii.pdf")
    r = run_inline("redact_scan", {"input": str(src),
                                   "terms": [{"text": "secret", "case_sensitive": True, "whole_word": True}]})
    assert [m["text"] for m in r["details"]["matches"]] == ["secret"]
    r = run_inline("redact_scan", {"input": str(src), "terms": [{"text": "secret"}]})
    assert sorted(m["text"] for m in r["details"]["matches"]) == ["SECRET", "Secret", "secret", "secret"]
    r = run_inline("redact_scan", {"input": str(src), "terms": [{"text": "secret", "whole_word": True}]})
    assert sorted(m["text"] for m in r["details"]["matches"]) == ["Secret", "secret"]


def test_scan_reports_scanned_pages(scanned_pdf):
    r = run_inline("redact_scan", {"input": str(scanned_pdf), "terms": [{"text": "INVOICE"}]})
    assert r["status"] == "warning"
    assert r["details"]["scanned_pages"] == [0]
    assert r["details"]["matches"] == []
    assert any("scanned" in w for w in r["warnings"])


def test_scan_custom_pattern_and_bad_pattern(tmp_path):
    src = make_pii_pdf(tmp_path / "pii.pdf")
    r = run_inline("redact_scan", {"input": str(src), "patterns": [r"custom:\d{3}-\d{2}-\d{4}"]})
    assert [m["text"] for m in r["details"]["matches"]] == [SENSITIVE["ssn"]]
    r = run_inline("redact_scan", {"input": str(src), "patterns": ["custom:(a+)+$"]})
    assert r["status"] == "failed" and r["details"]["error_code"] == "bad_pattern"


# ---------------------------------------------------------------------------------- redact
def test_redact_terms_and_patterns_removes_content(tmp_path, out_dir):
    src = make_pii_pdf(tmp_path / "pii.pdf")
    before = sha(src)
    raw_before = decoded_page_streams(src)
    for v in SENSITIVE.values():  # the content-stream check is meaningful: strings are there before
        assert present(raw_before, v), v
    out = out_dir / "red.pdf"
    r = run_inline("redact", {"input": str(src), "output": str(out),
                              "terms": [{"text": SENSITIVE["name"]}],
                              "patterns": ["email", "ssn", "credit_card", "iban", "phone"]})
    assert r["status"] == "success", (r["message"], r["checks"])
    assert sha(src) == before
    st = {c["name"]: c["status"] for c in r["checks"]}
    assert st["Redacted text no longer extractable"] == "pass"
    assert st["No text inside redacted areas"] == "pass"
    assert st["Content streams free of redacted strings"] == "pass"
    assert st["No previous revisions retained"] == "pass"
    assert st["Metadata removed"] == "pass"
    assert r["details"]["redactions"] == 6 and r["details"]["pages"] == [0]

    doc = pymupdf.open(out)
    text = doc[0].get_text()
    for v in SENSITIVE.values():
        assert v not in text
        assert not doc[0].search_for(v)
    assert "Keep this line intact please" in text
    assert "Customer:" in text and "(account holder)" in text
    assert doc.metadata["author"] == "" and doc.metadata["title"] == ""
    doc.close()
    raw_after = decoded_page_streams(out)
    for v in SENSITIVE.values():
        assert not present(raw_after, v), v
    data = out.read_bytes()
    assert data.count(b"%%EOF") == 1
    for v in SENSITIVE.values():
        assert v.encode() not in data


def test_redact_case_sensitive_whole_word(tmp_path, out_dir):
    src = make_pii_pdf(tmp_path / "pii.pdf")
    out = out_dir / "cs.pdf"
    r = run_inline("redact", {"input": str(src), "output": str(out),
                              "terms": [{"text": "secret", "case_sensitive": True, "whole_word": True}]})
    assert r["status"] == "success", r["checks"]
    words = [w[4] for w in pymupdf.open(out)[0].get_text("words")]
    assert "secret" not in words
    assert {"Secret", "SECRETARY", "secretive"} <= set(words)


def test_redact_multiword_phrase(tmp_path, out_dir):
    src = make_pii_pdf(tmp_path / "pii.pdf")
    out = out_dir / "phrase.pdf"
    r = run_inline("redact", {"input": str(src), "output": str(out), "terms": [{"text": "quick  brown"}]})
    assert r["status"] == "success"
    text = pymupdf.open(out)[0].get_text()
    assert "quick" not in text and "brown" not in text
    assert "The" in text and "fox jumps" in text


def test_redact_manual_area_blanks_image_pixels(image_pdf, out_dir):
    out = out_dir / "img.pdf"
    # image on page 1 occupies (36,100)-(420,364); redact a block in its middle
    area = [150, 180, 250, 260]
    src_doc = pymupdf.open(image_pdf)
    orig_xref = src_doc[0].get_images()[0][0]
    orig = pymupdf.Pixmap(src_doc, orig_xref)
    r = run_inline("redact", {"input": str(image_pdf), "output": str(out), "areas": [{"page": 0, "rect": area}]})
    assert r["status"] in ("success", "warning"), r["checks"]
    st = {c["name"]: c["status"] for c in r["checks"]}
    assert st["Images under redaction areas modified"] == "pass"
    assert st["No text inside redacted areas"] == "pass"
    doc = pymupdf.open(out)
    xref = doc[0].get_images()[0][0]
    pix = pymupdf.Pixmap(doc, xref)
    assert (pix.width, pix.height) == (orig.width, orig.height)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
    b = np.frombuffer(orig.samples, np.uint8).reshape(orig.height, orig.width, orig.n)
    sx, sy = pix.width / 384.0, pix.height / 264.0  # image pixels per point

    def px(x, y):
        return int((x - 36) * sx), int((y - 100) * sy)
    x0, y0 = px(area[0] + 2, area[1] + 2)
    x1, y1 = px(area[2] - 2, area[3] - 2)
    inside = a[y0:y1, x0:x1]
    assert inside.std() < 1.0  # uniform (blanked) — the photo detail is gone
    assert b[y0:y1, x0:x1].std() > 10  # ... and it was detailed before
    # pixels well outside the area are untouched
    ox0, oy0 = px(50, 110)
    ox1, oy1 = px(120, 160)
    assert np.array_equal(a[oy0:oy1, ox0:ox1], b[oy0:oy1, ox0:ox1])
    # page 2 is unaffected
    assert doc[1].get_images()


def test_redact_images_remove_mode(image_pdf, out_dir):
    out = out_dir / "rm.pdf"
    r = run_inline("redact", {"input": str(image_pdf), "output": str(out), "images": "remove",
                              "areas": [{"page": 0, "rect": [150, 180, 250, 260]}]})
    assert r["status"] in ("success", "warning")
    doc = pymupdf.open(out)
    assert doc[0].get_images() == []
    assert doc[1].get_images()


def test_redact_images_none_mode_warns(image_pdf, out_dir):
    r = run_inline("redact", {"input": str(image_pdf), "output": str(out_dir / "n.pdf"), "images": "none",
                              "areas": [{"page": 0, "rect": [150, 180, 250, 260]}]})
    assert r["status"] == "warning"
    assert any("left unchanged" in w for w in r["warnings"])


def test_redact_scanned_page_warns(scanned_pdf, out_dir):
    r = run_inline("redact", {"input": str(scanned_pdf), "output": str(out_dir / "s.pdf"),
                              "terms": [{"text": "INVOICE"}], "areas": [{"page": 0, "rect": [40, 40, 300, 120]}]})
    assert r["status"] == "warning"
    assert r["details"]["scanned_pages"] == [0]
    assert any("scanned" in w for w in r["warnings"])


def test_redact_label_and_fill(tmp_path, out_dir):
    src = make_pii_pdf(tmp_path / "pii.pdf")
    out = out_dir / "label.pdf"
    r = run_inline("redact", {"input": str(src), "output": str(out), "patterns": ["email"],
                              "label": "REDACTED", "fill": "#202020"})
    assert r["status"] == "success", r["checks"]
    text = pymupdf.open(out)[0].get_text()
    assert SENSITIVE["email"] not in text and "REDACTED" in text


def test_redact_scrubs_annotations_bookmarks_metadata(tmp_path, out_dir):
    src = tmp_path / "auxdata.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Contact Alice Example now", fontsize=12)
    page.insert_text((72, 140), "Unrelated text", fontsize=12)
    ft = page.add_freetext_annot(pymupdf.Rect(300, 400, 550, 440), "Owner: Alice Example")
    ft.update()
    note = page.add_text_annot((400, 600), "ping Alice Example about it")
    note.update()
    keep = page.add_text_annot((450, 650), "keep this note")
    keep.update()
    doc.set_toc([[1, "About Alice Example", 1], [1, "Other", 1]])
    doc.set_metadata({"author": "Alice Example", "title": "Report"})
    doc.save(str(src))
    doc.close()
    out = out_dir / "auxdata_red.pdf"
    r = run_inline("redact", {"input": str(src), "output": str(out), "terms": [{"text": "Alice Example"}],
                              "remove_metadata": False})
    assert r["status"] == "success", (r["message"], r["checks"])
    d = pymupdf.open(out)
    assert "Alice Example" not in d[0].get_text()
    assert "Unrelated text" in d[0].get_text()
    contents = [a.info["content"] for a in d[0].annots()]
    assert "keep this note" in contents
    assert not any("Alice Example" in c for c in contents)
    assert [t[1] for t in d.get_toc()] == ["About [REDACTED]", "Other"]
    assert "Alice Example" not in d.metadata["author"] and d.metadata["title"] == "Report"
    d.close()
    with pikepdf.open(out) as pdf:  # no string object or decoded stream anywhere holds it
        for obj in pdf.objects:
            if isinstance(obj, pikepdf.Stream):
                assert b"Alice Example" not in bytes(obj.read_bytes())
            elif isinstance(obj, pikepdf.Dictionary):
                assert "Alice Example" not in str(obj)


def test_redact_drops_previous_revisions(tmp_path, out_dir):
    src = tmp_path / "rev.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Report body with ZETA-7781 code", fontsize=12)
    doc.set_metadata({"title": "OLDTITLE-XYZ"})
    doc.save(str(src))
    doc.close()
    doc = pymupdf.open(src)
    doc.set_metadata({"title": "New title"})
    doc.saveIncr()
    doc.close()
    assert src.read_bytes().count(b"%%EOF") == 2 and b"OLDTITLE-XYZ" in src.read_bytes()
    out = out_dir / "rev_red.pdf"
    r = run_inline("redact", {"input": str(src), "output": str(out), "terms": [{"text": "ZETA-7781"}]})
    assert r["status"] == "success"
    data = out.read_bytes()
    assert data.count(b"%%EOF") == 1
    assert b"OLDTITLE-XYZ" not in data and b"New title" not in data  # metadata removed by default


def test_redact_page_selection(text_pdf, out_dir):
    out = out_dir / "p1.pdf"
    r = run_inline("redact", {"input": str(text_pdf), "output": str(out), "patterns": ["email"], "pages": "1"})
    assert r["status"] == "success"
    assert r["details"]["pages"] == [0]
    d = pymupdf.open(out)
    assert "jane.doe@example.com" not in d[0].get_text()
    assert "jane.doe@example.com" in d[1].get_text()


def test_redact_rotated_page_area_from_scan(tmp_path, out_dir):
    src = make_pii_pdf(tmp_path / "rot.pdf", rotate=90)
    scan = run_inline("redact_scan", {"input": str(src), "patterns": ["email"]})
    m = scan["details"]["matches"][0]
    page = pymupdf.open(src)[0]
    assert page.rect.contains(pymupdf.Rect(m["rect"]))  # display space of the rotated page
    out = out_dir / "rot_red.pdf"
    r = run_inline("redact", {"input": str(src), "output": str(out),
                              "areas": [{"page": m["page"], "rect": m["rect"]}]})
    assert r["status"] == "success", r["checks"]
    text = pymupdf.open(out)[0].get_text()
    assert SENSITIVE["email"] not in text and "Keep this line intact please" in text


def test_redact_encrypted_input_keeps_encryption(encrypted_pdf, out_dir):
    out = out_dir / "enc_red.pdf"
    r = run_inline("redact", {"input": str(encrypted_pdf), "output": str(out), "password": "secret123",
                              "terms": [{"text": "Confidential"}]})
    assert r["status"] == "success", r["checks"]
    assert r["details"]["encryption_kept"] is True
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(out)
    d = pymupdf.open(out)
    assert d.needs_pass and d.authenticate("secret123")
    assert "Confidential" not in d[0].get_text() and "content" in d[0].get_text()
    assert "secret123" not in json.dumps(r)


def test_redact_nothing_to_redact(text_pdf, out_dir):
    r = run_inline("redact", {"input": str(text_pdf), "output": str(out_dir / "x.pdf"),
                              "terms": [{"text": "this text does not occur anywhere"}]})
    assert r["status"] == "failed" and r["details"]["error_code"] == "nothing_to_redact"
    r = run_inline("redact", {"input": str(text_pdf), "output": str(out_dir / "y.pdf")})
    assert r["status"] == "failed" and r["details"]["error_code"] == "nothing_to_redact"


def test_redact_invalid_params(text_pdf, out_dir):
    for params in ({"areas": [{"page": 9, "rect": [0, 0, 10, 10]}]},
                   {"areas": [{"page": 0, "rect": [0, 0, 0, 10]}]},
                   {"areas": [{"page": 0, "rect": [5000, 5000, 6000, 6000]}]},
                   {"areas": [{"page": 0, "rect": [0, 0, 10, 10]}], "images": "explode"},
                   {"areas": [{"page": 0, "rect": [0, 0, 10, 10]}], "fill": "black"},
                   {"patterns": ["telepathy"]}):
        r = run_inline("redact", {"input": str(text_pdf), "output": str(out_dir / "z.pdf"), **params})
        assert r["status"] == "failed" and r["details"]["error_code"] == "invalid_params", params
    assert not (out_dir / "z.pdf").exists()


def test_verifier_detects_unredacted_content(tmp_path):
    """The verification checks are not vacuous: run them against an *unredacted* file."""
    src = make_pii_pdf(tmp_path / "pii.pdf")
    doc = pymupdf.open(src)
    matchers = R.build_matchers([], ["email"])
    matches = R.find_matches(doc[0], 0, matchers, pymupdf)
    doc.close()
    targets = {0: [m.rect for m in matches]}
    checks, _ = R._verify(str(src), None, targets, [0], matchers, {m.text: True for m in matches}, [],
                          "blank_area", None, False, 1, all_pages=True, ctx=TaskContext.null())
    st = {c.name: c.status for c in checks}
    assert st["Redacted text no longer extractable"] == "fail"
    assert st["No text inside redacted areas"] == "fail"
    assert st["Content streams free of redacted strings"] == "fail"


def test_contains_needle_boundaries():
    data = b"BT [<4a616e6574>] TJ (Jane) Tj ET"  # "Janet" (hex) and "Jane" (literal)
    assert R._contains_needle(data, "Jane", boundary=True)          # literal hit
    assert R._contains_needle(b"<4a616e6574>", "Jane", boundary=False)
    assert not R._contains_needle(b"<4a616e6574>", "Jane", boundary=True)  # only inside "Janet"
    assert R._contains_needle(b"<204a616e6520>", "Jane", boundary=True)
    assert not R._contains_needle(b"<14a616e652>", "Jane", boundary=False)  # misaligned hex
