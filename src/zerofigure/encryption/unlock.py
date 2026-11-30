"""Remove password protection from a PDF *when the password is known*.

The supplied password (user/open password or owner/permissions password) is verified first.
There is deliberately no password recovery, guessing or brute-force of any kind: a wrong
password fails immediately with ``OperationError(code="bad_password")``.

For documents that open without a password but carry permission restrictions (owner-only
protection), the owner password is required — ZeroFigure does not strip restrictions from
documents whose owner password the user does not know.
"""
from __future__ import annotations

import logging
import traceback

from zerofigure.encryption.passwords import redact_secrets
from zerofigure.encryption.protect import permissions_from_pike
from zerofigure.security.paths import (AtomicOutput, ensure_disk_space, long_path, validate_input_file,
                                       validate_output_path)
from zerofigure.utils.pdfio import count_signatures, file_size, mupdf
from zerofigure.workers.types import (FAIL, PASS, SUCCESS, WARNING, Cancelled, Check, OperationError,
                                      OperationResult, OutputFile, TaskContext)

log = logging.getLogger("zerofigure.encryption")
OP = "unlock"


def _describe(enc) -> str:
    method = getattr(enc.stream_method, "name", str(enc.stream_method))
    names = {"aesv3": "AES-256", "aes": "AES-128", "rc4": "RC4", "none": "none", "identity": "none"}
    algo = names.get(method, method)
    bits = f" {enc.bits}-bit" if algo == "RC4" else ""
    return f"{algo}{bits} (V{enc.V}/R{enc.R})"


def _verify_password(path, password: str):
    """Open with pikepdf and return (pdf, password_type). Raises OperationError."""
    import pikepdf

    lp = long_path(path)
    name = path.name
    # Does it open without a password?
    try:
        probe = pikepdf.open(lp)
    except pikepdf.PasswordError:
        probe = None
    except pikepdf.PdfError as exc:
        raise OperationError(f"'{name}' could not be parsed ({type(exc).__name__}).", code="damaged",
                             hint="Try Repair PDF.")
    if probe is not None:
        if not probe.is_encrypted:
            probe.close()
            raise OperationError(f"'{name}' is not password protected — there is nothing to unlock.",
                                 code="not_encrypted")
        probe.close()
        if not password:
            raise OperationError(
                f"'{name}' opens without a password but has permission restrictions. Enter its "
                "permissions (owner) password to remove them.", code="needs_password")
        try:
            pdf = pikepdf.open(lp, password=password)
        except pikepdf.PasswordError:
            raise OperationError(f"The password for '{name}' is incorrect.", code="bad_password") from None
        if not pdf.owner_password_matched:
            pdf.close()
            raise OperationError(f"The password for '{name}' is incorrect.", code="bad_password")
        return pdf, "owner"
    if not password:
        raise OperationError(f"'{name}' is password protected. Enter its password to continue.",
                             code="needs_password")
    try:
        pdf = pikepdf.open(lp, password=password)
    except pikepdf.PasswordError:
        raise OperationError(f"The password for '{name}' is incorrect.", code="bad_password") from None
    if pdf.owner_password_matched:
        kind = "owner"
    elif pdf.user_password_matched:
        kind = "user"
    else:  # pragma: no cover - qpdf raises PasswordError in this case
        pdf.close()
        raise OperationError(f"The password for '{name}' is incorrect.", code="bad_password")
    return pdf, kind


def _verify_output(path: str, expected_pages: int) -> list[Check]:
    import pikepdf

    checks: list[Check] = []
    try:
        with pikepdf.open(long_path(path)) as pdf:
            enc = pdf.is_encrypted
            pages = len(pdf.pages)
        checks.append(Check("Opens without a password", PASS if not enc else FAIL,
                            "No encryption dictionary remains." if not enc else "Output is still encrypted."))
        checks.append(Check("Page count", PASS if pages == expected_pages else FAIL,
                            f"{pages} of {expected_pages} pages"))
    except pikepdf.PasswordError:
        checks.append(Check("Opens without a password", FAIL, "The output still requires a password."))
    pymupdf = mupdf()
    try:
        doc = pymupdf.open(long_path(path), filetype="pdf")
        try:
            ok = (not doc.needs_pass) and doc.page_count == expected_pages
            if ok:
                doc[0].get_text("text")
            checks.append(Check("Second engine (MuPDF) check", PASS if ok else FAIL,
                                f"needs password: {bool(doc.needs_pass)}; pages: {doc.page_count}"))
        finally:
            doc.close()
    except Exception as exc:  # pragma: no cover - defensive
        checks.append(Check("Second engine (MuPDF) check", FAIL, type(exc).__name__))
    return checks


def task_unlock(params: dict, ctx: TaskContext) -> dict:
    inp = validate_input_file(params.get("input"), kind="pdf")
    out = validate_output_path(params.get("output"), [str(inp)])
    password = params.get("password") or ""
    if not isinstance(password, str):
        raise OperationError("The password must be text.", code="invalid_params")

    result = OperationResult(op=OP, inputs=[str(inp)], input_size=file_size(inp))
    try:
        ctx.stage("Verifying password", 0.05)
        pdf, kind = _verify_password(inp, password)
        try:
            ctx.check()
            pages = len(pdf.pages)
            method = _describe(pdf.encryption)
            previous = permissions_from_pike(pdf.allow)
            sigs = count_signatures(inp, password)
            ensure_disk_space(out.parent, file_size(inp) * 2)
            ctx.stage("Writing unencrypted copy", 0.3)
            with AtomicOutput(out) as ao:
                def _progress(pct: int) -> None:
                    ctx.progress(0.3 + 0.5 * min(1.0, pct / 100.0))
                pdf.save(ao.tmp_str, encryption=False, progress=_progress)
                pdf.close()
                ctx.check()
                ctx.stage("Verifying output", 0.85)
                checks = _verify_output(ao.tmp_str, pages)
                if any(c.status == FAIL for c in checks):
                    failed = "; ".join(c.name for c in checks if c.status == FAIL)
                    raise OperationError(f"The unlocked file did not pass verification ({failed}).",
                                         code="verification_failed")
                final = ao.commit()
        finally:
            try:
                pdf.close()
            except Exception:
                pass
    except (OperationError, Cancelled, MemoryError):
        raise
    except Exception as exc:
        text = redact_secrets(str(exc).strip().splitlines()[0] if str(exc).strip() else "", password)[:200]
        log.error("Unexpected %s in unlock: %s\n%s", type(exc).__name__, text,
                  "".join(traceback.format_tb(exc.__traceback__, limit=12)))
        raise OperationError(f"Unlocking failed unexpectedly ({type(exc).__name__}: {text}).",
                             code="internal") from None

    result.checks.extend(checks)
    size = file_size(final)
    result.outputs.append(OutputFile(str(final), size, "Unlocked PDF", pages))
    result.output_size = size
    result.details.update({
        "was_encrypted": True,
        "password_type": kind,
        "removed_encryption": method,
        "previous_permissions": previous,
        "signatures": sigs,
    })
    result.status = SUCCESS
    result.message = "Password protection removed; the copy opens without a password."
    if sigs:
        result.status = WARNING
        result.warnings.append(f"The document had {sigs} digital signature(s). The decrypted copy is a "
                               "rewritten file, so those signatures no longer validate in it.")
    if kind == "user" and not all(previous.values()):
        result.details["note"] = ("Opened with the open password; the copy no longer carries the "
                                  "previous permission restrictions.")
    return result.to_dict()
