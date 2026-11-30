"""Digital signing with pyHanko (op ``sign``).

* The PKCS#12 password is checked first (clear ``bad_password`` error), then the key is loaded
  with ``SimpleSigner.load_pkcs12``.
* Signing is always an **incremental update** written to a temporary file next to the output and
  committed only after the new signature has been validated (intact + cryptographically valid).
  Existing signatures stay valid (they cover their own revision) and are re-checked.
* Visible signatures: the appearance rectangle comes from the UI in page display space
  (PyMuPDF points, origin top-left, page rotation applied) and is converted to PDF user space
  (origin bottom-left, CropBox offset) for pyHanko.
* Encrypted inputs require the document password; the signed output stays encrypted.
* No timestamp server or revocation lookups are contacted (offline).
"""
from __future__ import annotations

import logging
import math
import os
import re
import traceback
from typing import Any

from zerofigure.encryption.passwords import redact_secrets
from zerofigure.security.paths import (AtomicOutput, ensure_disk_space, long_path, validate_input_file,
                                       validate_output_path)
from zerofigure.signatures.certs import load_p12_info
from zerofigure.utils.pdfio import count_signatures, file_size, mupdf, open_pike
from zerofigure.workers.types import (FAIL, INFO, PASS, SUCCESS, WARN, WARNING, Cancelled, Check,
                                      OperationError, OperationResult, OutputFile, TaskContext)

log = logging.getLogger("zerofigure.signatures")
OP = "sign"
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000


def _clean_text(value: Any, label: str, limit: int = 300) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise OperationError(f"The {label} must be text.", code="invalid_params")
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", value).strip()
    return value[:limit] or None


def _latin1(text: str) -> tuple[str, bool]:
    """The built-in appearance font only covers Latin-1; replace anything else."""
    out = "".join(ch if (" " <= ch <= "~" or "\xa0" <= ch <= "\xff" or ch == "\n") else "?" for ch in text)
    return out, out != text


def _field_name(value: Any) -> str:
    name = value if isinstance(value, str) and value.strip() else "Signature1"
    name = name.strip()
    if len(name) > 100 or not re.fullmatch(r"[^.\x00-\x1f()<>\[\]{}/%#]+", name):
        raise OperationError("The signature field name may not contain '.', brackets, slashes or control "
                             "characters (max 100 characters).", code="invalid_params")
    return name


def _existing_fields(pdf, pikepdf) -> dict[str, bool]:
    """{fully qualified field name: is_signed} for signature fields."""
    out: dict[str, bool] = {}
    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, pikepdf.Dictionary):
        return out
    stack = [(f, "") for f in (acro.get("/Fields") or [])]
    seen = 0
    while stack and seen < 20000:
        seen += 1
        f, prefix = stack.pop()
        if not isinstance(f, pikepdf.Dictionary):
            continue
        t = f.get("/T")
        name = (prefix + "." + str(t) if prefix else str(t)) if t is not None else prefix
        if f.get("/FT") == pikepdf.Name.Sig:
            out[name] = f.get("/V") is not None
        kids = f.get("/Kids")
        if isinstance(kids, pikepdf.Array):
            stack.extend((k, name) for k in kids)
    # any field name (not only signatures) blocks reuse
    return out


def _all_field_names(pdf, pikepdf) -> set[str]:
    names: set[str] = set()
    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, pikepdf.Dictionary):
        return names
    stack = [(f, "") for f in (acro.get("/Fields") or [])]
    seen = 0
    while stack and seen < 20000:
        seen += 1
        f, prefix = stack.pop()
        if not isinstance(f, pikepdf.Dictionary):
            continue
        t = f.get("/T")
        name = (prefix + "." + str(t) if prefix else str(t)) if t is not None else prefix
        if name:
            names.add(name)
        kids = f.get("/Kids")
        if isinstance(kids, pikepdf.Array):
            stack.extend((k, name) for k in kids)
    return names


def display_rect_to_pdf_box(page, rect) -> tuple[float, float, float, float]:
    """Convert a page-display rectangle (top-left origin, rotation applied) into PDF user space."""
    pymupdf = mupdf()
    r = pymupdf.Rect(rect) * page.derotation_matrix          # -> unrotated MuPDF page coordinates
    r.normalize()
    pdf_r = r * ~page.transformation_matrix                   # -> PDF user space (bottom-left origin)
    pdf_r.normalize()
    return (round(pdf_r.x0, 3), round(pdf_r.y0, 3), round(pdf_r.x1, 3), round(pdf_r.y1, 3))


def _parse_appearance(app: Any, doc) -> dict:
    """Validate the appearance parameter; returns a normalised dict."""
    pymupdf = mupdf()
    if app is None:
        return {"visible": False}
    if not isinstance(app, dict):
        raise OperationError("The signature appearance settings are invalid.", code="invalid_params")
    if not app.get("visible"):
        return {"visible": False}
    try:
        page_index = int(app.get("page", -1))
    except (TypeError, ValueError):
        raise OperationError("The signature page must be a number.", code="invalid_params") from None
    n = doc.page_count
    if page_index == -1:
        page_index = n - 1
    if not 0 <= page_index < n:
        raise OperationError(f"The signature page {page_index + 1} does not exist (the document has {n} pages).",
                             code="invalid_params")
    rect = app.get("rect")
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        raise OperationError("The signature rectangle must be [x0, y0, x1, y1].", code="invalid_params")
    try:
        vals = [float(v) for v in rect]
    except (TypeError, ValueError):
        raise OperationError("The signature rectangle contains a non-numeric value.", code="invalid_params") from None
    if not all(math.isfinite(v) for v in vals):
        raise OperationError("The signature rectangle contains an invalid number.", code="invalid_params")
    page = doc[page_index]
    r = pymupdf.Rect(*vals)
    r.normalize()
    r &= page.rect  # clamp to the visible page (display space)
    if r.is_empty or r.width < 10 or r.height < 10:
        raise OperationError("The signature rectangle must lie on the page and be at least 10 x 10 points.",
                             code="invalid_params")
    image_path = app.get("image_path") or None
    if image_path is not None:
        p = validate_input_file(image_path, kind="image")
        if os.path.getsize(long_path(p)) > MAX_IMAGE_BYTES:
            raise OperationError("The signature image is too large (max 20 MB).", code="invalid_input")
        image_path = str(p)
    return {
        "visible": True, "page": page_index, "rect_display": [r.x0, r.y0, r.x1, r.y1],
        "box": display_rect_to_pdf_box(page, r), "rotation": page.rotation,
        "text": _clean_text(app.get("text"), "signature text", 300),
        "show_date": bool(app.get("show_date", True)), "image_path": image_path,
    }


def _load_background(path: str):
    from PIL import Image
    from pyhanko.pdf_utils.images import PdfImage
    try:
        with Image.open(long_path(path)) as im:
            if im.width * im.height > MAX_IMAGE_PIXELS:
                raise OperationError("The signature image has too many pixels.", code="invalid_input")
            im.load()
            img = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
    except OperationError:
        raise
    except Exception as exc:
        raise OperationError(f"The signature image could not be read ({type(exc).__name__}).",
                             code="invalid_input") from None
    return PdfImage(img)


def _stamp_text(signer_name: str, app: dict, reason: str | None, location: str | None) -> tuple[str, bool]:
    lines = []
    if app.get("text"):
        lines.append(app["text"])
    lines.append(f"Digitally signed by {signer_name}")
    if app.get("show_date", True):
        lines.append("Date: %(ts)s")
    if reason:
        lines.append(f"Reason: {reason}")
    if location:
        lines.append(f"Location: {location}")
    text = "\n".join(lines)
    # escape '%' from user text (pyHanko interpolates %(name)s), keep our own %(ts)s placeholder
    text = text.replace("%", "%%").replace("%%(ts)s", "%(ts)s")
    return _latin1(text)


def task_sign(params: dict, ctx: TaskContext) -> dict:
    import pikepdf
    from pyhanko import stamp
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import fields, signers
    from pyhanko.sign.fields import SigSeedSubFilter

    pymupdf = mupdf()
    inp = validate_input_file(params.get("input"), kind="pdf")
    out = validate_output_path(params.get("output"), [str(inp)])
    p12_password = params.get("p12_password") or ""
    if not isinstance(p12_password, str):
        raise OperationError("The certificate password must be text.", code="invalid_params")
    password = params.get("password") or None
    secrets_all = (p12_password, password)
    field_name = _field_name(params.get("field_name"))
    reason = _clean_text(params.get("reason"), "reason")
    location = _clean_text(params.get("location"), "location")
    contact = _clean_text(params.get("contact"), "contact information")
    sub = str(params.get("subfilter") or "pades").lower()
    if sub in ("pades", "etsi.cades.detached"):
        subfilter = SigSeedSubFilter.PADES
    elif sub in ("pkcs7", "adbe.pkcs7.detached"):
        subfilter = SigSeedSubFilter.ADOBE_PKCS7_DETACHED
    else:
        raise OperationError("The signature format must be 'pades' or 'pkcs7'.", code="invalid_params")

    result = OperationResult(op=OP, inputs=[str(inp)], input_size=file_size(inp))
    warnings: list[str] = []
    try:
        ctx.stage("Loading certificate", 0.02)
        info = load_p12_info(params.get("p12_path"), p12_password)  # verifies the password
        if not info["has_private_key"]:
            raise OperationError("The certificate file contains no private key, so it cannot sign.",
                                 code="bad_certificate")
        if info["expired"]:
            raise OperationError("The signing certificate has expired.", code="cert_expired")
        if info["not_yet_valid"]:
            raise OperationError("The signing certificate is not valid yet.", code="cert_not_yet_valid")
        if info["key_usage"] and not ({"digitalSignature", "nonRepudiation"} & set(info["key_usage"])):
            raise OperationError("The certificate's key usage does not permit digital signatures.",
                                 code="cert_unusable")
        signer = signers.SimpleSigner.load_pkcs12(long_path(info["path"]),
                                                  passphrase=p12_password.encode("utf-8") if p12_password else None)
        if signer is None:
            raise OperationError("The signing key could not be loaded from the certificate file.",
                                 code="bad_certificate")
        ctx.check()

        ctx.stage("Preparing document", 0.1)
        with open_pike(inp, password) as pdf:
            encrypted = bool(pdf.is_encrypted)
            n_pages = len(pdf.pages)
            sig_fields = _existing_fields(pdf, pikepdf)
            all_names = _all_field_names(pdf, pikepdf)
            enc_obj = pdf.trailer.get("/Encrypt") if encrypted else None
            direct_encrypt = bool(encrypted and enc_obj is not None and not enc_obj.is_indirect)
        existing = count_signatures(inp, password)
        use_existing_field = False
        if field_name in sig_fields:
            if sig_fields[field_name]:
                base = re.sub(r"\d+$", "", field_name) or "Signature"
                k = 2
                while f"{base}{k}" in all_names:
                    k += 1
                warnings.append(f"The field '{field_name}' is already signed; the new signature uses "
                                f"'{base}{k}'.")
                field_name = f"{base}{k}"
            else:
                use_existing_field = True
        elif field_name in all_names:
            raise OperationError(f"A form field named '{field_name}' already exists and is not a signature "
                                 "field. Choose another name.", code="invalid_params")

        doc = pymupdf.open(long_path(inp), filetype="pdf")
        try:
            if doc.needs_pass and not doc.authenticate(password or ""):
                raise OperationError("The document password is incorrect.", code="bad_password")
            app = _parse_appearance(params.get("appearance"), doc)
        finally:
            doc.close()
        if use_existing_field and app["visible"]:
            warnings.append("An empty signature field with this name already exists; its own position was used.")

        source = str(inp)
        normalized = False
        if direct_encrypt:
            # pyHanko cannot update files whose /Encrypt dictionary is a direct object. Without existing
            # signatures we can safely normalise the file first (same encryption, full rewrite).
            if existing:
                raise OperationError("This encrypted and already signed PDF uses a structure the signer cannot "
                                     "update without invalidating existing signatures.", code="unsupported")
            tmp = ctx.temp_file(".pdf")
            with open_pike(inp, password) as pdf:
                pdf.save(str(tmp), encryption=True)
            source, normalized = str(tmp), True

        stamp_style = None
        stamp_note = False
        if app["visible"]:
            signer_name = info["common_name"] or info["subject"]
            text, replaced = _stamp_text(signer_name, app, reason, location)
            stamp_note = replaced
            bg = _load_background(app["image_path"]) if app.get("image_path") else None
            stamp_style = stamp.TextStampStyle(stamp_text=text, background=bg, border_width=1,
                                               background_opacity=0.35 if bg is not None else 0.6,
                                               timestamp_format="%Y-%m-%d %H:%M:%S %Z")
        if stamp_note:
            warnings.append("Characters outside the Latin-1 range in the visible signature text were replaced "
                            "with '?' (the built-in appearance font cannot show them).")
        if app["visible"] and app.get("rotation"):
            warnings.append("The page is rotated; the visible signature text is drawn in the page's "
                            "unrotated orientation.")
        meta = signers.PdfSignatureMetadata(field_name=field_name, reason=reason, location=location,
                                            contact_info=contact, md_algorithm="sha256", subfilter=subfilter)
        field_spec = None
        if not use_existing_field:
            if app["visible"]:
                field_spec = fields.SigFieldSpec(sig_field_name=field_name, on_page=app["page"], box=app["box"])
            else:
                field_spec = fields.SigFieldSpec(sig_field_name=field_name)
        pdf_signer = signers.PdfSigner(meta, signer, stamp_style=stamp_style, new_field_spec=field_spec)

        ensure_disk_space(out.parent, file_size(source) + 4 * 1024 * 1024)
        ctx.stage("Signing", 0.35)
        with AtomicOutput(out) as ao:
            with open(long_path(source), "rb") as fh_in, open(ao.tmp_str, "wb") as fh_out:
                writer = IncrementalPdfFileWriter(fh_in, strict=False)
                if encrypted:
                    auth = writer.encrypt(password or "")
                    if getattr(getattr(auth, "status", None), "name", "") == "FAILED":
                        raise OperationError("The document password is incorrect.", code="bad_password")
                pdf_signer.sign_pdf(writer, output=fh_out)
            ctx.check()
            ctx.stage("Verifying signature", 0.7)
            checks, new_report = _verify_signed(ao.tmp_str, source, password, field_name, app, existing,
                                                normalized, ctx)
            if any(c.status == FAIL for c in checks):
                failed = "; ".join(f"{c.name}: {c.detail}" for c in checks if c.status == FAIL)
                raise OperationError(f"The signed file did not pass verification ({failed[:300]}).",
                                     code="verification_failed")
            final = ao.commit()
    except (OperationError, Cancelled, MemoryError):
        raise
    except Exception as exc:
        text = redact_secrets(str(exc).strip().splitlines()[0] if str(exc).strip() else "", *secrets_all)[:200]
        log.error("Unexpected %s in sign: %s\n%s", type(exc).__name__, text,
                  "".join(traceback.format_tb(exc.__traceback__, limit=12)))
        raise OperationError(f"Signing failed unexpectedly ({type(exc).__name__}: {text}).",
                             code="internal") from None

    result.checks.extend(checks)
    size = file_size(final)
    result.outputs.append(OutputFile(str(final), size, "Signed PDF", n_pages))
    result.output_size = size
    if not new_report.get("trusted"):
        warnings.append("The signature is intact and valid, but other readers will not trust the signer "
                        "unless they trust this certificate"
                        + (" (it is self-signed)." if info["self_signed"] else "."))
    if normalized:
        warnings.append("The encrypted file was re-saved once before signing (same encryption) because its "
                        "structure could not be updated incrementally.")
    result.warnings.extend(warnings)
    result.details.update({
        "field_name": field_name,
        "signer": info["common_name"] or info["subject"],
        "certificate": {k: info[k] for k in ("subject", "issuer", "serial", "not_before", "not_after", "sha256",
                                             "self_signed", "key_usage")},
        "subfilter": "ETSI.CAdES.detached" if subfilter == SigSeedSubFilter.PADES else "adbe.pkcs7.detached",
        "md_algorithm": "sha256",
        "visible": app["visible"],
        "page": app.get("page"),
        "box_pdf": list(app["box"]) if app["visible"] else None,
        "existing_signatures": existing,
        "incremental": not normalized,
        "signing_time": new_report.get("signing_time"),
        "trusted": bool(new_report.get("trusted")),
        "encrypted": encrypted,
    })
    result.status = SUCCESS if not result.warnings else WARNING
    result.message = (f"Signed as '{field_name}'" + (" (visible)" if app["visible"] else "")
                      + "; signature verified intact and valid.")
    return result.to_dict()


def _verify_signed(path: str, source: str, password: str | None, field_name: str, app: dict, existing: int,
                   normalized: bool, ctx: TaskContext) -> tuple[list[Check], dict]:
    from zerofigure.signatures.verify import verify_file

    checks: list[Check] = []
    reports = verify_file(path, password, ctx=ctx.scaled(0.7, 0.95))
    mine = [r for r in reports if r["field"] == field_name]
    new = mine[-1] if mine else {}
    checks.append(Check("New signature present", PASS if new else FAIL, field_name))
    if new:
        ok = new["intact"] and new["valid"]
        checks.append(Check("New signature intact and valid", PASS if ok else FAIL,
                            "Digest and signature value verified." if ok else "; ".join(new["warnings"])[:200]))
        checks.append(Check("Signature covers the whole file", PASS if new["coverage"] == "entire_file" else FAIL,
                            new["coverage"]))
        checks.append(Check("Signer trusted", PASS if new["trusted"] else WARN,
                            "Chains to a trusted root." if new["trusted"] else
                            "Integrity verified, signer identity not trusted."))
    others = [r for r in reports if r is not new]
    if existing:
        broken = [r["field"] for r in others if not (r["intact"] and r["valid"])]
        checks.append(Check("Existing signatures still intact", PASS if not broken else FAIL,
                            f"{len(others)} earlier signature(s) re-validated" if not broken
                            else "Broken: " + ", ".join(broken)))
    # incremental update: the original bytes are an unchanged prefix of the output
    try:
        src_size = os.path.getsize(long_path(source))
        with open(long_path(source), "rb") as a, open(long_path(path), "rb") as b:
            same = True
            remaining = src_size
            while remaining > 0:
                n = min(remaining, 4 * 1024 * 1024)
                if a.read(n) != b.read(n):
                    same = False
                    break
                remaining -= n
        checks.append(Check("Incremental update (original revision preserved)", PASS if same else FAIL,
                            "Re-saved encrypted copy was signed incrementally." if normalized else
                            "The original bytes are unchanged at the start of the signed file."))
    except OSError as exc:
        checks.append(Check("Incremental update (original revision preserved)", WARN, type(exc).__name__))
    if app.get("visible"):
        pymupdf = mupdf()
        doc = pymupdf.open(long_path(path), filetype="pdf")
        try:
            if doc.needs_pass:
                doc.authenticate(password or "")
            page = doc[app["page"]]
            found = None
            for w in page.widgets() or []:
                if w.field_name == field_name:
                    found = w
                    break
            ok = False
            detail = "Signature widget not found on the page."
            if found is not None:
                ap = doc.xref_get_key(found.xref, "AP/N")
                expected = pymupdf.Rect(app["rect_display"]) * page.derotation_matrix
                ok = ap[0] == "xref" and _close(found.rect, expected)
                detail = (f"Widget on page {app['page'] + 1} with an appearance stream." if ok
                          else "Widget position or appearance does not match.")
            checks.append(Check("Visible appearance", PASS if ok else FAIL, detail))
        finally:
            doc.close()
    return checks, new


def _close(a, b, tol: float = 1.5) -> bool:
    b = b if not b.is_empty else b
    b.normalize()
    return all(abs(x - y) <= tol for x, y in zip(tuple(a), tuple(b)))
