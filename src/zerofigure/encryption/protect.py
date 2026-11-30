"""Password protection (AES-256, PDF 2.0 security handler revision 6).

``task_protect`` (op ``protect``) and the in-process API :func:`apply_protection` used by the
compress/merge "protect as well" options.

Security notes
--------------
* Only AES-256 (V5/R6) is produced; RC4 and AES-128 are never written.
* An empty owner password is replaced by a random 32-character password that is never
  returned, logged or stored.
* The *open* (user) password is real cryptographic protection. Permission flags (print, copy,
  edit ...) are only advisory: they are honoured by readers that choose to enforce them.
* Passwords never appear in messages, details, warnings, logs or exception text.
"""
from __future__ import annotations

import logging
import os
import secrets
import traceback
from typing import Any

from zerofigure.encryption.passwords import generate_password, password_strength, redact_secrets
from zerofigure.security.paths import (AtomicOutput, ensure_disk_space, long_path, validate_input_file,
                                       validate_output_path)
from zerofigure.utils.pdfio import count_signatures, file_size, mupdf, open_pike
from zerofigure.workers.types import (FAIL, PASS, SUCCESS, WARNING, Cancelled, Check, OperationError,
                                      OperationResult, OutputFile, TaskContext)

log = logging.getLogger("zerofigure.encryption")

OP = "protect"
PERMISSION_KEYS = ("print", "print_high", "copy", "modify", "annotate", "forms", "assemble", "accessibility")
MAX_PASSWORD_BYTES = 127  # AES-256 (R6) uses at most the first 127 UTF-8 bytes of a password

PERMISSIONS_NOTICE = (
    "Permission restrictions (printing, copying, editing, ...) are enforced only by PDF readers that "
    "choose to respect them; they are not strong access control and can be removed by other tools. "
    "Only the open password actually encrypts the content against unauthorised reading.")

ENCRYPTION_LABEL = "AES-256 (PDF 2.0 standard security handler, V5/R6)"


# ---------------------------------------------------------------------------------------- helpers
def normalize_permissions(perms: Any) -> dict[str, bool]:
    """Validate the ``permissions`` parameter. Missing keys default to *allowed*."""
    if perms is None:
        perms = {}
    if not isinstance(perms, dict):
        raise OperationError("The permission settings are invalid.", code="invalid_params")
    unknown = [k for k in perms if k not in PERMISSION_KEYS]
    if unknown:
        raise OperationError(f"Unknown permission setting: {', '.join(sorted(map(str, unknown)))[:80]}.",
                             code="invalid_params")
    out = {k: bool(perms.get(k, True)) for k in PERMISSION_KEYS}
    if not out["print"]:
        out["print_high"] = False  # high-quality printing implies printing
    return out


def _to_pike_permissions(perms: dict[str, bool]):
    import pikepdf
    return pikepdf.Permissions(
        accessibility=perms["accessibility"], extract=perms["copy"],
        modify_annotation=perms["annotate"], modify_assembly=perms["assemble"],
        modify_form=perms["forms"], modify_other=perms["modify"],
        print_lowres=perms["print"], print_highres=perms["print_high"])


def permissions_from_pike(allow) -> dict[str, bool]:
    return {
        "print": bool(allow.print_lowres),
        "print_high": bool(allow.print_highres),
        "copy": bool(allow.extract),
        "modify": bool(allow.modify_other),
        "annotate": bool(allow.modify_annotation),
        "forms": bool(allow.modify_form),
        "assemble": bool(allow.modify_assembly),
        "accessibility": bool(allow.accessibility),
    }


def _check_password(pw: Any, label: str) -> str:
    if pw is None:
        return ""
    if not isinstance(pw, str):
        raise OperationError(f"The {label} must be text.", code="invalid_params")
    if "\x00" in pw:
        raise OperationError(f"The {label} contains an invalid character.", code="invalid_params")
    if len(pw.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise OperationError(f"The {label} is too long (AES-256 PDF passwords are limited to "
                             f"{MAX_PASSWORD_BYTES} bytes).", code="invalid_params")
    return pw


def _wrong_password(user: str, owner: str) -> str:
    """A password guaranteed to differ from both real passwords."""
    while True:
        cand = "zf-wrong-" + secrets.token_urlsafe(18)
        if cand not in (user, owner):
            return cand


def _internal_error(exc: BaseException, *secret_values: str | None) -> OperationError:
    """Turn an unexpected exception into a user-facing error without leaking secrets."""
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    text = redact_secrets(text, *secret_values)[:200]
    log.error("Unexpected %s in %s: %s\n%s", type(exc).__name__, OP, text,
              "".join(traceback.format_tb(exc.__traceback__, limit=12)))
    return OperationError(f"Encryption failed unexpectedly ({type(exc).__name__}: {text}).", code="internal")


# ---------------------------------------------------------------------------------------- core
def _encrypt(src: str, dst: str, user: str, owner: str, perms: dict[str, bool], src_password: str | None,
             ctx: TaskContext | None) -> int:
    """Write an AES-256 encrypted copy of ``src`` to ``dst``. Returns the page count."""
    import pikepdf

    with open_pike(src, src_password) as pdf:
        pages = len(pdf.pages)
        if ctx is not None:
            ctx.check()
        total = max(1, len(pdf.objects))

        def _progress(pct: int) -> None:
            if ctx is not None:
                ctx.progress(min(1.0, pct / 100.0) * 0.8, None, None)

        enc = pikepdf.Encryption(owner=owner, user=user, R=6, aes=True, metadata=True,
                                 allow=_to_pike_permissions(perms))
        pdf.save(long_path(dst), encryption=enc, progress=_progress if total > 50 else None)
    return pages


def verify_protection(path: str, user: str, owner: str, perms: dict[str, bool],
                      expected_pages: int | None = None) -> list[Check]:
    """Re-open an encrypted output and verify passwords, algorithm and permissions."""
    import pikepdf

    checks: list[Check] = []
    lp = long_path(path)
    # 1) without any password
    try:
        with pikepdf.open(lp) as pdf:
            opened_plain = True
            plain_encrypted = pdf.is_encrypted
    except pikepdf.PasswordError:
        opened_plain = False
        plain_encrypted = True
    if user:
        checks.append(Check("Requires the open password", PASS if not opened_plain else FAIL,
                            "The file cannot be opened without the password." if not opened_plain
                            else "The file opened without a password."))
    else:
        checks.append(Check("Opens without a password (permissions only)",
                            PASS if (opened_plain and plain_encrypted) else FAIL,
                            "No open password was requested; the file is encrypted with an empty user "
                            "password." if opened_plain and plain_encrypted else
                            "Unexpected encryption state."))
    # 2) a wrong password must be rejected
    try:
        with pikepdf.open(lp, password=_wrong_password(user, owner)):
            wrong_ok = True
    except pikepdf.PasswordError:
        wrong_ok = False
    checks.append(Check("Wrong password rejected", PASS if not wrong_ok else FAIL,
                        "A wrong password does not open the file." if not wrong_ok
                        else "A wrong password was accepted."))
    # 3) user password opens it; algorithm + permissions as requested
    try:
        with pikepdf.open(lp, password=user) as pdf:
            if user:
                checks.append(Check("Opens with the open password",
                                    PASS if pdf.user_password_matched else FAIL, ""))
            e = pdf.encryption
            method = getattr(e.stream_method, "name", str(e.stream_method))
            aes256 = (e.R == 6 and e.V == 5 and e.bits == 256 and method == "aesv3"
                      and getattr(e.string_method, "name", "") == "aesv3")
            checks.append(Check("AES-256 encryption (V5/R6)", PASS if aes256 else FAIL,
                                f"V={e.V} R={e.R} bits={e.bits} method={method}"))
            actual = permissions_from_pike(pdf.allow)
            mismatch = [k for k in PERMISSION_KEYS if actual[k] != perms[k]]
            checks.append(Check("Permissions recorded", PASS if not mismatch else FAIL,
                                "Permission flags match the request." if not mismatch
                                else "Mismatched: " + ", ".join(mismatch)))
            pages = len(pdf.pages)
            if expected_pages is not None:
                checks.append(Check("Page count", PASS if pages == expected_pages else FAIL,
                                    f"{pages} of {expected_pages} pages"))
    except pikepdf.PasswordError:
        checks.append(Check("Opens with the open password", FAIL, "The password did not open the output."))
    # 4) owner password opens it with owner rights
    try:
        with pikepdf.open(lp, password=owner) as pdf:
            ok = bool(pdf.owner_password_matched)
    except pikepdf.PasswordError:
        ok = False
    checks.append(Check("Owner password works", PASS if ok else FAIL,
                        "The permissions password unlocks owner rights." if ok else "Owner password rejected."))
    # 5) independent engine (MuPDF) agrees
    pymupdf = mupdf()
    try:
        doc = pymupdf.open(lp, filetype="pdf")
        try:
            needs = bool(doc.needs_pass)
            auth = doc.authenticate(user) if needs else 1
            readable = auth > 0 and doc.page_count > 0
            if readable:
                doc[0].get_text("text")  # decrypts and parses the first page
            ok = readable and (needs == bool(user))
            checks.append(Check("Second engine (MuPDF) check", PASS if ok else FAIL,
                                f"needs password: {needs}; pages: {doc.page_count}"))
        finally:
            doc.close()
    except Exception as exc:  # pragma: no cover - defensive
        checks.append(Check("Second engine (MuPDF) check", FAIL, type(exc).__name__))
    return checks


def apply_protection(src: str, dst: str, user_password: str, owner_password: str,
                     permissions: dict, *, src_password: str | None = None,
                     ctx: TaskContext | None = None) -> None:
    """AES-256 encrypt ``src`` into ``dst`` and verify the result.

    ``dst`` is a plain path (callers handle atomicity). An empty ``owner_password`` is replaced by
    a random one that is not returned. Raises :class:`OperationError` (never containing a
    password) on failure; ``dst`` is removed if verification fails.
    """
    _protect_core(src, dst, user_password, owner_password, permissions, src_password=src_password, ctx=ctx)


def _protect_core(src: str, dst: str, user_password: Any, owner_password: Any, permissions: Any, *,
                  src_password: str | None, ctx: TaskContext | None) -> tuple[list[Check], dict]:
    user = _check_password(user_password, "open password")
    owner_given = _check_password(owner_password, "permissions password")
    owner = owner_given or generate_password(32)
    requested = normalize_permissions(permissions)
    # PDF 2.0 / AES-256 (R6): bit 10 (accessibility extraction) is deprecated and must always be
    # treated as set, so qpdf always writes it. Record the effective value instead of failing.
    perms = dict(requested, accessibility=True)
    try:
        pages = _encrypt(str(src), str(dst), user, owner, perms, src_password, ctx)
        if ctx is not None:
            ctx.check()
            ctx.progress(0.85, "Verifying encryption")
        checks = verify_protection(str(dst), user, owner, perms, pages)
    except (OperationError, Cancelled, MemoryError):
        _remove_quietly(dst)
        raise
    except Exception as exc:
        _remove_quietly(dst)
        raise _internal_error(exc, user, owner, src_password) from None
    if any(c.status == FAIL for c in checks):
        _remove_quietly(dst)
        failed = "; ".join(c.name for c in checks if c.status == FAIL)
        raise OperationError(f"The encrypted file did not pass verification ({failed}).",
                             code="verification_failed")
    info = {"pages": pages, "owner_password_generated": not bool(owner_given),
            "permissions": perms, "owner_equals_user": bool(user) and user == owner,
            "accessibility_forced": not requested["accessibility"]}
    return checks, info


def _remove_quietly(path: str | os.PathLike) -> None:
    try:
        if os.path.exists(long_path(path)):
            os.remove(long_path(path))
    except OSError:
        pass


# ---------------------------------------------------------------------------------------- task
def _result_status(res: Any) -> tuple[str, list, str]:
    if isinstance(res, OperationResult):
        return res.status, [o.path if hasattr(o, "path") else o.get("path") for o in res.outputs], res.message
    if isinstance(res, dict):
        outs = [o.get("path") if isinstance(o, dict) else getattr(o, "path", None) for o in res.get("outputs", [])]
        return res.get("status", ""), outs, res.get("message", "")
    return "", [], ""


def task_protect(params: dict, ctx: TaskContext) -> dict:
    inp = validate_input_file(params.get("input"), kind="pdf")
    out = validate_output_path(params.get("output"), [str(inp)])
    src_password = params.get("password") or None
    if src_password is not None and not isinstance(src_password, str):
        raise OperationError("The document password must be text.", code="invalid_params")
    user = _check_password(params.get("user_password"), "open password")
    owner_given = _check_password(params.get("owner_password"), "permissions password")
    perms = normalize_permissions(params.get("permissions"))
    compress = params.get("compress")
    if compress is not None and not isinstance(compress, dict):
        raise OperationError("The compression settings are invalid.", code="invalid_params")

    result = OperationResult(op=OP, inputs=[str(inp)], input_size=file_size(inp))
    secrets_all = (user, owner_given, src_password)
    try:
        ctx.stage("Checking document", 0.02)
        with open_pike(inp, src_password) as pdf:
            src_pages = len(pdf.pages)
            was_encrypted = pdf.is_encrypted
        ctx.check()
        sigs = count_signatures(inp, src_password)
        if sigs > 0 and not params.get("allow_signature_invalidation"):
            raise OperationError(
                "This PDF is digitally signed. Encrypting it rewrites the file and invalidates the "
                f"{sigs} existing signature(s). Enable 'allow signature invalidation' to continue.",
                code="signed_document")

        source = str(inp)
        source_password = src_password
        compressed = False
        if compress:
            ctx.stage("Compressing", 0.05)
            try:
                from zerofigure.compression.engine import compress_file  # lazy: optional module
            except ImportError:
                compress_file = None
                result.warnings.append("Compression is not available in this build; the file was "
                                       "encrypted without compressing it.")
            if compress_file is not None:
                tmp_c = ctx.temp_file(".pdf")
                cparams = dict(compress)
                cparams.pop("protect", None)
                cparams.update({"input": str(inp), "output": str(tmp_c)})
                if src_password:
                    cparams["password"] = src_password
                cres = compress_file(cparams, ctx.scaled(0.05, 0.55))
                status, outs, cmsg = _result_status(cres)
                produced = next((o for o in outs if o and os.path.exists(long_path(o))), None)
                if status in (SUCCESS, WARNING) and produced:
                    source, source_password, compressed = produced, None, True
                    result.details["compression"] = {"status": status, "size": file_size(produced)}
                elif status == "kept_original":
                    result.details["compression"] = {"status": status, "size": file_size(inp)}
                    result.warnings.append("Compression would not reduce the size; the original content "
                                           "was encrypted unchanged.")
                else:
                    result.details["compression"] = {"status": status or "failed"}
                    result.warnings.append("Compression did not succeed ("
                                           + redact_secrets(str(cmsg or "unknown reason"), *secrets_all)[:160]
                                           + "); the file was encrypted without compressing it.")
        ctx.check()
        ensure_disk_space(out.parent, file_size(source) * 2)
        ctx.stage("Encrypting (AES-256)", 0.6)
        with AtomicOutput(out) as ao:
            checks, info = _protect_core(source, ao.tmp_str, user, owner_given, perms,
                                         src_password=source_password, ctx=ctx.scaled(0.6, 0.98))
            if info["pages"] != src_pages:
                raise OperationError(f"The protected file has {info['pages']} pages instead of {src_pages}.",
                                     code="verification_failed")
            ctx.check()
            final = ao.commit()
    except (OperationError, Cancelled, MemoryError):
        raise
    except Exception as exc:
        raise _internal_error(exc, *secrets_all) from None

    result.checks.extend(checks)
    size = file_size(final)
    result.outputs.append(OutputFile(str(final), size, "Protected PDF", info["pages"]))
    result.output_size = size

    if not user:
        result.warnings.append("No open password was set: anyone can open and read this PDF. Only "
                               "reader-enforced permission restrictions apply.")
        if all(info["permissions"].values()):
            result.warnings.append("No restrictions were selected either, so the protection has "
                                   "practically no effect.")
    else:
        strength = password_strength(user)
        if strength["score"] <= 1:
            result.warnings.append(f"The open password is {strength['label'].lower()}; it could be "
                                   "guessed by an offline attack. Consider a longer password.")
    if info["owner_equals_user"]:
        result.warnings.append("The open and permissions passwords are identical, so anyone who can "
                               "open the file also has full owner rights (restrictions are ineffective).")
    if info["accessibility_forced"]:
        result.warnings.append("AES-256 (PDF 2.0) always allows text extraction for accessibility tools "
                               "such as screen readers; that restriction cannot be applied.")
    if was_encrypted:
        result.details["previous_encryption_replaced"] = True

    result.details.update({
        "encryption": ENCRYPTION_LABEL,
        "algorithm": "AES-256",
        "revision": 6,
        "user_password_set": bool(user),
        "owner_password_generated": info["owner_password_generated"],
        "permissions": info["permissions"],
        "compressed": compressed,
        "notice": PERMISSIONS_NOTICE,
    })
    restricted = [k for k, v in info["permissions"].items() if not v]
    result.status = (WARNING if (not user and not restricted) or info["owner_equals_user"]
                     else SUCCESS)
    if user:
        result.message = "Encrypted with AES-256; the password is required to open the file."
    else:
        result.message = ("Encrypted with AES-256 (no open password; "
                          + (f"{len(restricted)} permission(s) restricted)." if restricted else "no restrictions)."))
    return result.to_dict()
