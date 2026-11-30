"""Offline digital-signature verification (op ``verify_signatures``) with pyHanko.

Validation never touches the network: the validation context is built with
``allow_fetching=False`` and revocation checking in soft-fail mode (no OCSP/CRL download).
Trust anchors are the Windows "Trusted Root Certification Authorities" store (read locally via
``ssl.enum_certificates``, restricted to roots trusted for e-mail protection / client auth /
document signing) plus any certificates passed in ``trust_roots``. Self-signed or unknown
signers are reported as "integrity verified, signer identity not trusted".
"""
from __future__ import annotations

import contextlib
import functools
import logging
import os
import traceback
from typing import Any

from zerofigure.encryption.passwords import redact_secrets
from zerofigure.security.paths import long_path, validate_input_file
from zerofigure.signatures.certs import cert_info
from zerofigure.utils.pdfio import file_size
from zerofigure.workers.types import (FAIL, INFO, PASS, SUCCESS, WARN, WARNING, Cancelled, OperationError,
                                      OperationResult, TaskContext)

log = logging.getLogger("zerofigure.signatures")

_TRUST_PURPOSES = {
    "1.3.6.1.5.5.7.3.4",        # e-mail protection
    "1.3.6.1.5.5.7.3.2",        # client authentication
    "1.3.6.1.4.1.311.10.3.12",  # Microsoft document signing
    "1.2.840.113583.1.1.5",     # Adobe Authentic Documents Trust
}
UNTRUSTED_TEXT = "Integrity verified, signer identity not trusted"
_WEAK_HASHES = {"md5", "sha1"}


@contextlib.contextmanager
def _quiet_pyhanko():
    """pyHanko logs expected validation problems (e.g. self-signed) with tracebacks; keep logs clean."""
    loggers = [logging.getLogger(n) for n in ("pyhanko", "pyhanko_certvalidator")]
    levels = [lg.level for lg in loggers]
    for lg in loggers:
        lg.setLevel(logging.CRITICAL)
    try:
        yield
    finally:
        for lg, lvl in zip(loggers, levels):
            lg.setLevel(lvl)


@functools.lru_cache(maxsize=1)
def _system_roots() -> tuple:
    if os.name != "nt":
        return ()
    import ssl
    from asn1crypto import x509 as ax509
    roots = []
    try:
        entries = ssl.enum_certificates("ROOT")
    except Exception:
        return ()
    for der, enc, trust in entries:
        if enc != "x509_asn":
            continue
        if trust is True or (isinstance(trust, (set, frozenset)) and trust & _TRUST_PURPOSES):
            try:
                roots.append(ax509.Certificate.load(der))
            except Exception:
                continue
    return tuple(roots)


def _load_cert_file(path) -> list:
    from asn1crypto import pem
    from asn1crypto import x509 as ax509
    p = validate_input_file(path, kind="any")
    with open(long_path(p), "rb") as fh:
        data = fh.read(1024 * 1024)
    out = []
    if pem.detect(data):
        for _, _, der in pem.unarmor(data, multiple=True):
            out.append(ax509.Certificate.load(der))
    else:
        out.append(ax509.Certificate.load(data))
    return out


def _to_crypto(asn1_cert):
    from cryptography import x509
    return x509.load_der_x509_certificate(asn1_cert.dump())


def _str(v: Any, limit: int = 300) -> str | None:
    if v is None:
        return None
    try:
        s = str(v)
    except Exception:
        return None
    return "".join(ch for ch in s if ch >= " " or ch in "\t")[:limit]


def _coverage(level) -> str:
    name = getattr(level, "name", str(level))
    return {"ENTIRE_FILE": "entire_file", "ENTIRE_REVISION": "entire_revision"}.get(name, "partial")


def _report(sig, roots: list, ctx: TaskContext | None) -> dict:
    from pyhanko.sign import validation
    from pyhanko.sign.validation.settings import KeyUsageConstraints
    from pyhanko_certvalidator import ValidationContext

    entry: dict[str, Any] = {
        "field": _str(getattr(sig, "field_name", "")) or "",
        "signer": "", "signing_time": None, "intact": False, "valid": False, "trusted": False,
        "coverage": "partial", "modified_after": True, "docmdp_ok": None, "reason": None,
        "location": None, "contact": None, "certificate": {}, "warnings": [],
        "md_algorithm": None, "modification_level": None, "subfilter": None,
    }
    warnings: list[str] = entry["warnings"]
    try:
        sobj = sig.sig_object
        entry["reason"] = _str(sobj.get("/Reason"))
        entry["location"] = _str(sobj.get("/Location"))
        entry["contact"] = _str(sobj.get("/ContactInfo"))
        entry["subfilter"] = _str(sobj.get("/SubFilter"))
    except Exception:
        pass
    cert = None
    try:
        cert = _to_crypto(sig.signer_cert)
        entry["certificate"] = cert_info(cert)
        entry["signer"] = entry["certificate"]["common_name"] or entry["certificate"]["subject"]
    except Exception:
        warnings.append("The signer certificate could not be read.")
    try:
        ts = sig.self_reported_timestamp
        if ts is not None:
            entry["signing_time"] = ts.isoformat()
    except Exception:
        pass
    try:
        vc = ValidationContext(allow_fetching=False, trust_roots=list(roots), revocation_mode="soft-fail")
        kuc = KeyUsageConstraints(key_usage={"digital_signature", "non_repudiation"}, match_all_key_usages=False)
        with _quiet_pyhanko():
            status = validation.validate_pdf_signature(sig, signer_validation_context=vc, key_usage_settings=kuc)
    except Cancelled:
        raise
    except Exception as exc:
        warnings.append(f"The signature could not be validated ({type(exc).__name__}).")
        log.warning("Signature validation error: %s", type(exc).__name__)
        return entry
    entry["intact"] = bool(status.intact)
    # "valid": the signature validates for *this* document (signature value OK and digest intact).
    entry["signature_value_ok"] = bool(status.valid)
    entry["valid"] = bool(status.valid and status.intact)
    entry["trusted"] = bool(status.trusted)
    entry["coverage"] = _coverage(status.coverage)
    entry["modified_after"] = entry["coverage"] != "entire_file"
    entry["docmdp_ok"] = None if status.docmdp_ok is None else bool(status.docmdp_ok)
    entry["modification_level"] = getattr(status.modification_level, "name", None)
    entry["md_algorithm"] = _str(getattr(status, "md_algorithm", None))
    try:
        if status.signer_reported_dt is not None:
            entry["signing_time"] = status.signer_reported_dt.isoformat()
    except Exception:
        pass

    if not entry["intact"]:
        warnings.append("The signed content was changed after signing: the signature is broken.")
    elif not entry["valid"]:
        warnings.append("The cryptographic signature value is invalid.")
    elif not entry["trusted"]:
        why = ("self-signed certificate" if entry["certificate"].get("self_signed")
               else "the issuing certificate authority is not in the trusted list")
        warnings.append(f"{UNTRUSTED_TEXT} ({why}).")
    if entry["coverage"] == "partial":
        warnings.append("The signature does not cover the complete signed revision.")
    if entry["modified_after"] and entry["intact"]:
        if entry["docmdp_ok"] is False:
            warnings.append("The document was modified after signing in a way the signer did not permit.")
        else:
            warnings.append("The document has later revisions (for example form filling or further "
                            "signatures); the signed revision itself is intact.")
    if entry["md_algorithm"] and entry["md_algorithm"].lower() in _WEAK_HASHES:
        warnings.append(f"The signature uses the weak hash algorithm {entry['md_algorithm'].upper()}.")
    if cert is not None and entry["signing_time"]:
        try:
            import datetime as _dt
            t = _dt.datetime.fromisoformat(entry["signing_time"])
            if t.tzinfo is None:
                t = t.replace(tzinfo=_dt.timezone.utc)
            if t < cert.not_valid_before_utc or t > cert.not_valid_after_utc:
                warnings.append("The claimed signing time is outside the certificate's validity period.")
        except Exception:
            pass
    return entry


def verify_file(path, password: str | None = None, *, trust_roots: list | None = None,
                use_system_trust: bool = True, ctx: TaskContext | None = None) -> list[dict]:
    """Validate every embedded signature of ``path`` offline. Returns a list of report dicts."""
    from pyhanko.pdf_utils.reader import PdfFileReader

    roots: list = list(_system_roots()) if use_system_trust else []
    for item in trust_roots or []:
        if isinstance(item, (str, os.PathLike)):
            roots.extend(_load_cert_file(item))
        else:
            roots.append(item)
    name = os.path.basename(str(path))
    reports: list[dict] = []
    with open(long_path(path), "rb") as fh:
        try:
            with _quiet_pyhanko():
                reader = PdfFileReader(fh, strict=False)
        except Exception as exc:
            raise OperationError(f"'{name}' could not be read by the signature validator "
                                 f"({type(exc).__name__}).", code="damaged", hint="Try Repair PDF.") from None
        if reader.encrypted:
            if not password:
                raise OperationError(f"'{name}' is password protected. Enter its password to continue.",
                                     code="needs_password")
            try:
                res = reader.decrypt(password)
                failed = getattr(getattr(res, "status", None), "name", "") == "FAILED"
            except Exception:
                failed = True
            if failed:
                raise OperationError(f"The password for '{name}' is incorrect.", code="bad_password")
        sigs = list(reader.embedded_signatures)
        for i, sig in enumerate(sigs):
            if ctx is not None:
                ctx.check()
                ctx.progress(i / max(1, len(sigs)), "Validating signatures", f"Signature {i + 1} of {len(sigs)}")
            reports.append(_report(sig, roots, ctx))
    return reports


def task_verify_signatures(params: dict, ctx: TaskContext) -> dict:
    inp = validate_input_file(params.get("input"), kind="pdf")
    password = params.get("password") or None
    result = OperationResult(op="verify_signatures", inputs=[str(inp)], input_size=file_size(inp))
    extra_roots = params.get("trust_roots") or []
    if not isinstance(extra_roots, list):
        raise OperationError("trust_roots must be a list of certificate files.", code="invalid_params")
    try:
        ctx.stage("Validating signatures", 0.0)
        reports = verify_file(inp, password, trust_roots=extra_roots,
                              use_system_trust=bool(params.get("use_system_trust", True)), ctx=ctx)
        ctx.progress(1.0)
    except (OperationError, Cancelled, MemoryError):
        raise
    except Exception as exc:
        text = redact_secrets(str(exc).splitlines()[0] if str(exc) else "", password)[:200]
        log.error("Unexpected %s in verify_signatures: %s\n%s", type(exc).__name__, text,
                  "".join(traceback.format_tb(exc.__traceback__, limit=12)))
        raise OperationError(f"Signature verification failed unexpectedly ({type(exc).__name__}).",
                             code="internal") from None

    result.details["signatures"] = reports
    result.details["count"] = len(reports)
    result.details["offline"] = True
    if not reports:
        result.status = SUCCESS
        result.message = "No digital signatures found."
        return result.to_dict()
    intact = sum(1 for r in reports if r["intact"] and r["valid"])
    trusted = sum(1 for r in reports if r["trusted"])
    for r in reports:
        label = f"Signature '{r['field'] or '?'}'"
        if not (r["intact"] and r["valid"]):
            result.add_check(label, FAIL, r["warnings"][0] if r["warnings"] else "Signature broken.")
        elif not r["trusted"]:
            result.add_check(label, WARN, f"{UNTRUSTED_TEXT}.")
        else:
            result.add_check(label, PASS, "Intact, valid and trusted.")
        if r["modified_after"] and r["intact"]:
            result.add_check(f"{label} later changes", WARN if r["docmdp_ok"] is False else INFO,
                             r["modification_level"] or "")
        for w in r["warnings"]:
            if w not in result.warnings:
                result.warnings.append(w)
    result.status = SUCCESS if (intact == len(reports) and trusted == len(reports)
                                and not any(r["docmdp_ok"] is False for r in reports)) else WARNING
    result.message = (f"{len(reports)} signature(s): {intact} intact and valid, "
                      f"{len(reports) - intact} broken; {trusted} from a trusted signer.")
    return result.to_dict()
