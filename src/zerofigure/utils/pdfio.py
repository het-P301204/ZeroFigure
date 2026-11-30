"""Safe opening and saving of PDF documents shared by all modules.

PyMuPDF (``pymupdf``) is used for rendering/content operations and pikepdf (QPDF) for
structural work.  Both are imported lazily so lightweight modules stay importable.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from zerofigure.security.paths import long_path, validate_input_file
from zerofigure.workers.types import OperationError

_MUPDF_CONFIGURED = False


def mupdf():
    """Import pymupdf with safe global configuration (no JS, quiet warnings)."""
    global _MUPDF_CONFIGURED
    import pymupdf  # noqa: WPS433

    if not _MUPDF_CONFIGURED:
        try:
            pymupdf.TOOLS.mupdf_display_errors(False)
            pymupdf.TOOLS.mupdf_display_warnings(False)
        except Exception:
            pass
        try:
            # Store cache bound so huge documents cannot exhaust memory through the glyph/image cache.
            pymupdf.TOOLS.store_maxsize = 256 * 1024 * 1024  # type: ignore[attr-defined]
        except Exception:
            pass
        _MUPDF_CONFIGURED = True
    return pymupdf


def open_pdf(path: str | os.PathLike, password: str | None = None, *, validate: bool = True) -> Any:
    """Open a PDF with PyMuPDF and authenticate if needed.

    Raises OperationError with code ``needs_password`` / ``bad_password`` / ``not_pdf`` / ``damaged``.
    PDF JavaScript is never executed by PyMuPDF; we additionally never call any JS APIs.
    """
    if validate:
        validate_input_file(path, kind="pdf")
    pymupdf = mupdf()
    name = Path(path).name
    try:
        doc = pymupdf.open(long_path(path), filetype="pdf")
    except Exception as exc:  # pymupdf.FileDataError etc.
        raise OperationError(f"'{name}' could not be opened as a PDF ({_short(exc)}).", code="damaged",
                             hint="Try Repair PDF.")
    if doc.needs_pass:
        if not password:
            doc.close()
            raise OperationError(f"'{name}' is password protected. Enter its password to continue.",
                                 code="needs_password")
        if not doc.authenticate(password):
            doc.close()
            raise OperationError(f"The password for '{name}' is incorrect.", code="bad_password")
    if doc.page_count == 0:
        doc.close()
        raise OperationError(f"'{name}' contains no pages.", code="empty_pdf")
    return doc


def open_pike(path: str | os.PathLike, password: str | None = None, *, allow_overwriting_input: bool = False):
    """Open with pikepdf (QPDF). Raises OperationError like :func:`open_pdf`."""
    import pikepdf

    name = Path(path).name
    try:
        return pikepdf.open(long_path(path), password=password or "",
                            allow_overwriting_input=allow_overwriting_input)
    except pikepdf.PasswordError:
        if password:
            raise OperationError(f"The password for '{name}' is incorrect.", code="bad_password")
        raise OperationError(f"'{name}' is password protected. Enter its password to continue.",
                             code="needs_password")
    except pikepdf.PdfError as exc:
        raise OperationError(f"'{name}' could not be parsed ({_short(exc)}).", code="damaged",
                             hint="Try Repair PDF.")


def is_encrypted(path: str | os.PathLike) -> bool:
    """True for any encrypted PDF, including owner-password-only (restrictions without an open
    password), which PyMuPDF reports as unencrypted after its automatic empty-password login."""
    import pikepdf
    try:
        with pikepdf.open(long_path(path)) as pdf:
            return bool(pdf.is_encrypted)
    except pikepdf.PasswordError:
        return True
    except Exception:
        return False


def page_count(path: str | os.PathLike, password: str | None = None) -> int:
    doc = open_pdf(path, password)
    try:
        return doc.page_count
    finally:
        doc.close()


def count_signatures(path: str | os.PathLike, password: str | None = None) -> int:
    """Number of signed signature fields. Cheap check used before modifying a document."""
    try:
        import pikepdf
        with open_pike(path, password) as pdf:
            acro = pdf.Root.get("/AcroForm")
            if acro is None:
                return 0
            count = 0
            stack = list(acro.get("/Fields", []))
            seen = 0
            while stack and seen < 20000:
                seen += 1
                f = stack.pop()
                try:
                    if f.get("/FT") == pikepdf.Name.Sig and f.get("/V") is not None:
                        count += 1
                    kids = f.get("/Kids")
                    if kids is not None:
                        stack.extend(kids)
                except Exception:
                    continue
            return count
    except OperationError:
        raise
    except Exception:
        return 0


def file_size(path: str | os.PathLike) -> int:
    try:
        return os.path.getsize(long_path(path))
    except OSError:
        return 0


def _short(exc: BaseException, limit: int = 160) -> str:
    msg = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return msg[:limit]
