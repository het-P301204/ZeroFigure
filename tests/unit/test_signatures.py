"""Tests for certificates, signing and offline signature verification."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

import pikepdf
import pymupdf
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from PIL import Image

from zerofigure.signatures.certs import create_self_signed_p12, load_p12_info
from zerofigure.signatures.sign import display_rect_to_pdf_box
from zerofigure.signatures.verify import UNTRUSTED_TEXT, verify_file
from zerofigure.workers.pool import run_inline
from zerofigure.workers.types import OperationError

P12_PW = "p12-Pass!word#9"


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def p12(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("certs")
    info = create_self_signed_p12(d / "signer.p12", "Jane Tester", P12_PW, days=30, key_size=2048,
                                  organization="ZeroFigure QA", email="jane@example.com", country="DE")
    return Path(info["path"])


@pytest.fixture(scope="module")
def cert_pem(p12, tmp_path_factory) -> Path:
    bundle = pkcs12.load_pkcs12(p12.read_bytes(), P12_PW.encode())
    path = tmp_path_factory.mktemp("pem") / "signer.pem"
    path.write_bytes(bundle.cert.certificate.public_bytes(serialization.Encoding.PEM))
    return path


def sign(src: Path, out: Path, p12: Path, **extra) -> dict:
    params = {"input": str(src), "output": str(out), "p12_path": str(p12), "p12_password": P12_PW,
              "field_name": "Signature1", "reason": "Approval", "location": "Berlin", "contact": "jane@example.com"}
    params.update(extra)
    return run_inline("sign", params)


def statuses(r: dict) -> dict[str, str]:
    return {c["name"]: c["status"] for c in r["checks"]}


# ----------------------------------------------------------------------------------- certificates
def test_create_self_signed_p12_properties(p12):
    info = load_p12_info(p12, P12_PW)
    assert info["self_signed"] is True and info["has_private_key"] is True
    assert info["common_name"] == "Jane Tester" and "O=ZeroFigure QA" in info["subject"]
    assert info["issuer"] == info["subject"]
    assert info["key_type"] == "RSA 2048" and info["signature_hash"] == "sha256"
    assert info["key_usage"] == ["digitalSignature", "nonRepudiation"]
    assert info["usable_for_signing"] is True and not info["expired"]
    assert len(info["sha256"]) == 64
    nb, na = dt.datetime.fromisoformat(info["not_before"]), dt.datetime.fromisoformat(info["not_after"])
    assert 29 <= (na - nb).days <= 31
    cert = pkcs12.load_pkcs12(p12.read_bytes(), P12_PW.encode()).cert.certificate
    ku = cert.extensions.get_extension_for_class(x509.KeyUsage)
    assert ku.critical and ku.value.digital_signature and ku.value.content_commitment
    assert not ku.value.key_cert_sign
    assert cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False
    assert isinstance(cert.signature_hash_algorithm, hashes.SHA256)


def test_create_self_signed_default_rsa3072_and_no_overwrite(tmp_path):
    first = create_self_signed_p12(tmp_path / "a.pfx", "Default Key", "pw-123456")
    assert first["key_type"] == "RSA 3072"
    second = create_self_signed_p12(tmp_path / "a.pfx", "Default Key", "pw-123456", days=10)
    assert Path(second["path"]) != Path(first["path"]) and Path(first["path"]).exists()
    assert load_p12_info(first["path"], "pw-123456")["sha256"] == first["sha256"]


def test_create_self_signed_invalid_params(tmp_path):
    for kwargs in ({"common_name": "", "password": "x"}, {"common_name": "A", "password": ""},
                   {"common_name": "A", "password": "x", "days": 0}):
        with pytest.raises(OperationError):
            create_self_signed_p12(tmp_path / "x.p12", **kwargs)
    with pytest.raises(OperationError):
        create_self_signed_p12(tmp_path / "x.txt", "A", "x")


def test_load_p12_wrong_password(p12):
    with pytest.raises(OperationError) as ei:
        load_p12_info(p12, "definitely-wrong")
    assert ei.value.code == "bad_password" and "definitely-wrong" not in ei.value.message
    with pytest.raises(OperationError) as ei:
        load_p12_info(p12, "")
    assert ei.value.code == "needs_password"


# ----------------------------------------------------------------------------------- sign + verify
def test_sign_visible_and_verify(text_pdf, out_dir, p12):
    before = sha(text_pdf)
    out = out_dir / "signed.pdf"
    r = sign(text_pdf, out, p12, appearance={"visible": True, "page": 0, "rect": [72, 650, 300, 730],
                                             "text": "Approved for release", "show_date": True})
    assert r["status"] == "warning", r["message"]  # only because the signer is self-signed
    assert sha(text_pdf) == before
    st = statuses(r)
    assert st["New signature intact and valid"] == "pass"
    assert st["Signature covers the whole file"] == "pass"
    assert st["Incremental update (original revision preserved)"] == "pass"
    assert st["Visible appearance"] == "pass"
    assert st["Signer trusted"] == "warn"
    d = r["details"]
    assert d["field_name"] == "Signature1" and d["signer"] == "Jane Tester" and d["existing_signatures"] == 0
    assert d["subfilter"] == "ETSI.CAdES.detached" and d["md_algorithm"] == "sha256"
    assert d["box_pdf"] == [72.0, 112.0, 300.0, 192.0]  # 842-pt page: y flipped
    assert out.read_bytes()[: text_pdf.stat().st_size] == text_pdf.read_bytes()  # incremental

    doc = pymupdf.open(out)
    widgets = [w for w in doc[0].widgets() if w.field_name == "Signature1"]
    assert len(widgets) == 1 and widgets[0].field_type_string == "Signature"
    assert pymupdf.Rect(widgets[0].rect) == pymupdf.Rect(72, 650, 300, 730)
    assert doc.xref_get_key(widgets[0].xref, "AP/N")[0] == "xref"
    doc.close()

    v = run_inline("verify_signatures", {"input": str(out)})
    assert v["status"] == "warning"
    (s,) = v["details"]["signatures"]
    assert s["field"] == "Signature1" and s["signer"] == "Jane Tester"
    assert s["intact"] is True and s["valid"] is True and s["trusted"] is False
    assert s["coverage"] == "entire_file" and s["modified_after"] is False and s["docmdp_ok"] is True
    assert s["reason"] == "Approval" and s["location"] == "Berlin"
    assert s["signing_time"]
    c = s["certificate"]
    for key in ("subject", "issuer", "serial", "not_before", "not_after", "sha256", "self_signed", "key_usage"):
        assert key in c
    assert c["self_signed"] is True and c["key_usage"] == ["digitalSignature", "nonRepudiation"]
    assert any(UNTRUSTED_TEXT in w for w in s["warnings"])
    assert any("not trusted" in w for w in v["warnings"])


def test_verify_trusted_with_explicit_trust_root(text_pdf, out_dir, p12, cert_pem):
    out = out_dir / "signed.pdf"
    assert sign(text_pdf, out, p12)["status"] in ("success", "warning")
    v = run_inline("verify_signatures", {"input": str(out), "trust_roots": [str(cert_pem)]})
    (s,) = v["details"]["signatures"]
    assert s["intact"] and s["valid"] and s["trusted"]
    assert v["status"] == "success" and v["warnings"] == []


def test_sign_invisible_and_pkcs7(text_pdf, out_dir, p12):
    out = out_dir / "inv.pdf"
    r = sign(text_pdf, out, p12, subfilter="pkcs7", field_name="Approval")
    assert r["details"]["visible"] is False and r["details"]["subfilter"] == "adbe.pkcs7.detached"
    (s,) = verify_file(out)
    assert s["field"] == "Approval" and s["intact"] and s["valid"]
    assert s["subfilter"] == "/adbe.pkcs7.detached"
    w = [w for w in pymupdf.open(out)[0].widgets() if w.field_name == "Approval"][0]
    assert pymupdf.Rect(w.rect).is_empty


def test_sign_with_background_image(text_pdf, out_dir, p12, tmp_path):
    img = tmp_path / "logo.png"
    Image.new("RGB", (240, 120), (30, 90, 200)).save(img)
    r = sign(text_pdf, out_dir / "img.pdf", p12,
             appearance={"visible": True, "page": -1, "rect": [300, 700, 540, 800], "image_path": str(img),
                         "show_date": False})
    assert statuses(r)["Visible appearance"] == "pass" and r["details"]["page"] == 2


def test_tampering_is_detected(text_pdf, out_dir, p12):
    out = out_dir / "signed.pdf"
    sign(text_pdf, out, p12)
    data = bytearray(out.read_bytes())
    # flip one byte inside the first (compressed) content stream of the signed revision
    start = data.index(b"stream", 100) + 10
    data[start] ^= 0x55
    tampered = out_dir / "tampered.pdf"
    tampered.write_bytes(bytes(data))
    v = run_inline("verify_signatures", {"input": str(tampered)})
    (s,) = v["details"]["signatures"]
    assert s["intact"] is False and s["valid"] is False
    assert v["status"] == "warning" and statuses(v)["Signature 'Signature1'"] == "fail"
    assert any("broken" in w for w in s["warnings"])


def test_sign_twice_keeps_first_signature(text_pdf, out_dir, p12):
    """Signing an already signed PDF is allowed (incremental) and keeps the first signature valid."""
    one, two = out_dir / "one.pdf", out_dir / "two.pdf"
    sign(text_pdf, one, p12)
    r = sign(one, two, p12, appearance={"visible": True, "page": 1, "rect": [72, 72, 260, 140]})
    assert r["status"] == "warning" and r["details"]["existing_signatures"] == 1
    assert r["details"]["field_name"] == "Signature2"  # Signature1 is taken
    assert statuses(r)["Existing signatures still intact"] == "pass"
    sigs = {s["field"]: s for s in verify_file(two)}
    assert sigs["Signature1"]["intact"] and sigs["Signature1"]["valid"]
    assert sigs["Signature1"]["coverage"] == "entire_revision" and sigs["Signature1"]["modified_after"] is True
    assert sigs["Signature1"]["docmdp_ok"] is True
    assert sigs["Signature2"]["coverage"] == "entire_file"


def test_signed_document_guard_blocks_modifying_ops(text_pdf, out_dir, p12):
    signed = out_dir / "signed.pdf"
    sign(text_pdf, signed, p12)
    before = sha(signed)
    ops = {
        "protect": {"user_password": "Open-Sesame-2026!"},
        "redact": {"patterns": ["email"]},
        "metadata_clean": {"remove": {"info": True}},
    }
    for op, extra in ops.items():
        r = run_inline(op, {"input": str(signed), "output": str(out_dir / f"{op}.pdf"), **extra})
        assert r["status"] == "failed" and r["details"]["error_code"] == "signed_document", op
        r = run_inline(op, {"input": str(signed), "output": str(out_dir / f"{op}_ok.pdf"),
                            "allow_signature_invalidation": True, **extra})
        assert r["status"] in ("success", "warning"), (op, r["message"])
    assert sha(signed) == before
    # inspection-type ops are exempt
    assert run_inline("metadata_inspect", {"input": str(signed)})["status"] == "success"
    assert run_inline("redact_scan", {"input": str(signed), "patterns": ["email"]})["status"] == "success"


def test_sign_encrypted_input(encrypted_pdf, out_dir, p12):
    out = out_dir / "enc_signed.pdf"
    r = sign(encrypted_pdf, out, p12)
    assert r["status"] == "failed" and r["details"]["error_code"] == "needs_password"
    r = sign(encrypted_pdf, out, p12, password="secret123",
             appearance={"visible": True, "page": 0, "rect": [72, 600, 260, 680]})
    assert r["status"] == "warning", r["message"]
    assert r["details"]["encrypted"] is True
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(out)
    (s,) = verify_file(out, "secret123")
    assert s["intact"] and s["valid"]
    v = run_inline("verify_signatures", {"input": str(out)})
    assert v["details"]["error_code"] == "needs_password"
    blob = json.dumps(r)
    assert "secret123" not in blob and P12_PW not in blob


def test_sign_wrong_p12_password(text_pdf, out_dir, p12):
    r = sign(text_pdf, out_dir / "x.pdf", p12, p12_password="nope-nope")
    assert r["status"] == "failed" and r["details"]["error_code"] == "bad_password"
    assert "nope-nope" not in json.dumps(r)
    assert not list(out_dir.iterdir())


def test_sign_expired_certificate(text_pdf, out_dir, tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Old Signer")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=400))
            .not_valid_after(now - dt.timedelta(days=35)).sign(key, hashes.SHA256()))
    path = tmp_path / "old.p12"
    path.write_bytes(pkcs12.serialize_key_and_certificates(b"old", key, cert, None,
                                                           serialization.BestAvailableEncryption(b"pw")))
    assert load_p12_info(path, "pw")["usable_for_signing"] is False
    r = run_inline("sign", {"input": str(text_pdf), "output": str(out_dir / "o.pdf"), "p12_path": str(path),
                            "p12_password": "pw"})
    assert r["status"] == "failed" and r["details"]["error_code"] == "cert_expired"


def test_sign_invalid_appearance(text_pdf, out_dir, p12):
    for app in ({"visible": True, "page": 7, "rect": [0, 0, 100, 100]},
                {"visible": True, "page": 0, "rect": [0, 0, 5, 5]},
                {"visible": True, "page": 0, "rect": [5000, 5000, 6000, 6000]},
                {"visible": True, "page": 0, "rect": "big"}):
        r = sign(text_pdf, out_dir / "x.pdf", p12, appearance=app)
        assert r["status"] == "failed" and r["details"]["error_code"] == "invalid_params", app
    r = sign(text_pdf, out_dir / "x.pdf", p12, field_name="bad.name")
    assert r["details"]["error_code"] == "invalid_params"


def test_verify_unsigned(text_pdf):
    v = run_inline("verify_signatures", {"input": str(text_pdf)})
    assert v["status"] == "success" and v["details"]["signatures"] == []
    assert v["message"] == "No digital signatures found."


def test_display_rect_to_pdf_box_rotation_and_cropbox():
    doc = pymupdf.open()
    plain = doc.new_page(width=600, height=800)
    assert display_rect_to_pdf_box(plain, [100, 100, 200, 150]) == (100, 650, 200, 700)
    crop = doc.new_page(width=600, height=800)
    crop.set_cropbox(pymupdf.Rect(50, 50, 550, 750))
    assert display_rect_to_pdf_box(crop, [20, 20, 220, 100]) == (70, 650, 270, 730)
    rot = doc.new_page(width=600, height=800)
    rot.set_rotation(90)  # displayed as 800 x 600
    box = display_rect_to_pdf_box(rot, [500, 400, 750, 550])
    assert box == (400, 500, 550, 750)
    # round trip: PDF box -> MuPDF unrotated -> display equals the input
    r = pymupdf.Rect(box) * rot.transformation_matrix * rot.rotation_matrix
    assert pymupdf.Rect(r) == pymupdf.Rect(500, 400, 750, 550)
