"""Repair damaged PDFs without ever touching the original.

1. Diagnose: header/EOF/startxref sanity, QPDF open warnings and syntax check, MuPDF repair flag
   and warnings, page-object census (how many pages *should* exist) and a low-resolution render of
   every readable page of the original (detects damaged content streams/images).
2. Try strategies in order and keep the first complete result (else the best partial one):
   * ``qpdf``    – pikepdf/QPDF reconstructs the xref and rewrites the structure (streams untouched);
   * ``mupdf``   – MuPDF repair on open + full rewrite (garbage collection, content cleaning);
                   if MuPDF cannot open the original it works on the QPDF reconstruction
                   (reported as ``qpdf+mupdf``);
   * ``salvage`` – rebuild the page list from every page object QPDF can still find (including
                   pages orphaned by a broken page tree), keep the pages that render, and rasterise
                   pages whose objects cannot be copied as a last resort.
3. Every candidate is re-opened and every page rendered at low resolution; the report is honest:
   ``recovered``, ``partial``, ``pages_recovered``, ``issues``, ``method``.  If nothing is
   recoverable the status is ``failed`` and no output is written.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from zerofigure.pdf_tools._common import commit_file, get_password, pike_open, plural
from zerofigure.security.paths import (ensure_disk_space, long_path, strip_long_prefix, validate_output_path)
from zerofigure.utils.fmt import human_size
from zerofigure.utils.pdfio import mupdf
from zerofigure.workers.types import (FAIL, FAILED, INFO, PASS, SUCCESS, WARN, WARNING, Cancelled,
                                      OperationError, OperationResult, TaskContext)

OP = "repair"
_SCAN_LIMIT = 256 * 1024 * 1024    # bytes scanned for the raw census
_MAX_ISSUES = 40
_PAGE_OBJ = re.compile(rb"/Type\s*/Page(?![a-zA-Z])")
_OBJ = re.compile(rb"\d+\s+\d+\s+obj\b")
METHOD_LABEL = {"qpdf": "QPDF structure rebuild", "mupdf": "MuPDF repair and rewrite",
                "qpdf+mupdf": "QPDF reconstruction + MuPDF rewrite", "salvage": "page salvage"}


# ------------------------------------------------------------------------------------ helpers
def _validate_damaged_input(path: Any) -> Path:
    """Like validate_input_file but tolerant of a missing/misplaced header (we diagnose that)."""
    if path is None or str(path).strip() == "" or "\x00" in str(path):
        raise OperationError("No input file was provided.", code="invalid_input")
    p = Path(strip_long_prefix(os.fspath(path)))
    lp = long_path(p)
    if not os.path.exists(lp):
        raise OperationError(f"The file '{p.name}' could not be found.", code="not_found")
    if not os.path.isfile(lp):
        raise OperationError(f"'{p.name}' is not a regular file.", code="invalid_input")
    if os.path.getsize(lp) == 0:
        raise OperationError(f"'{p.name}' is empty (0 bytes) — there is nothing to recover.", code="empty_file")
    return p


def _add(issues: list[str], msg: str) -> None:
    msg = msg.strip()
    if msg and msg not in issues and len(issues) < _MAX_ISSUES:
        issues.append(msg)


class _Cleaner:
    """Removes file paths (input and scratch files) from library messages."""

    def __init__(self, src: Path):
        self.src = src
        self.extra: list[tuple[str, str]] = []

    def register(self, path: str, label: str) -> None:
        self.extra.append((path, label))

    def __call__(self, msg: Any, limit: int = 240) -> str:
        text = str(msg).strip()
        text = text.splitlines()[0] if text else ""
        pairs = [(long_path(self.src), self.src.name), (str(self.src), self.src.name)] + self.extra
        for path, label in pairs:
            for variant in (path, path.replace("\\", "\\\\"), path.replace("\\", "/")):
                if variant:
                    text = text.replace(f"'{variant}'", f"'{label}'").replace(variant, label)
        name = self.src.name
        if text.startswith(name):  # QPDF style "<file>: message" / "<file> (offset n): message"
            rest = text[len(name):]
            text = rest[1:].strip() if rest.startswith(":") else rest.strip()
        return text[:limit]


def _render_check(doc: Any, ctx: TaskContext | None, frac: tuple[float, float] | None) -> tuple[int, list, list]:
    """Render every page at low resolution. Returns (good, bad_pages, pages_with_errors)."""
    pymupdf = mupdf()
    pymupdf.TOOLS.mupdf_warnings(reset=True)  # forget messages emitted while opening
    good, bad, warn = 0, [], []
    n = doc.page_count
    for i in range(n):
        if ctx is not None:
            ctx.check()
            if frac is not None:
                a, b = frac
                ctx.progress(a + (b - a) * (i + 1) / max(1, n), None, f"Checking page {i + 1} of {n}")
        try:
            page = doc.load_page(i)
            scale = min(0.25, 200.0 / max(1.0, page.rect.width, page.rect.height))
            page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False)
            if pymupdf.TOOLS.mupdf_warnings(reset=True).strip():
                warn.append(i + 1)
            good += 1
        except Cancelled:
            raise
        except Exception:
            pymupdf.TOOLS.mupdf_warnings(reset=True)
            bad.append(i + 1)
    return good, bad, warn


# ------------------------------------------------------------------------------------ diagnosis
def _diagnose(path: Path, password: str | None, ctx: TaskContext, clean: _Cleaner) -> dict:
    issues: list[str] = []
    info: dict[str, Any] = {"raw_pages": 0, "qpdf_pages": None, "mupdf_pages": None, "objects": 0,
                            "has_pdf_data": True, "needs_password": False, "encrypted": False,
                            "damaged_pages": [], "unrenderable_pages": [], "structural_damage": False}

    def structural(msg: str) -> None:
        info["structural_damage"] = True
        _add(issues, msg)

    size = os.path.getsize(long_path(path))
    with open(long_path(path), "rb") as fh:
        data = fh.read(min(size, _SCAN_LIMIT))
    hdr = data.find(b"%PDF-")
    if hdr < 0:
        structural("No PDF header (%PDF-) found.")
    elif hdr > 0:
        structural(f"{hdr} bytes of junk before the PDF header.")
    complete_scan = size <= _SCAN_LIMIT
    tail = data[-2048:] if complete_scan else b""
    if complete_scan and b"%%EOF" not in tail:
        structural("The file is truncated or has trailing junk (no %%EOF marker at the end).")
    m = None
    for m in re.finditer(rb"startxref\s+(\d+)", tail):
        pass
    if m is not None:
        off = int(m.group(1)) + max(0, hdr)
        chunk = data[off: off + 32] if off < len(data) else b""
        if not (chunk.startswith(b"xref") or re.match(rb"\s*\d+\s+\d+\s+obj", chunk)):
            structural("The cross-reference table is broken (startxref points to an invalid offset).")
    elif complete_scan:
        structural("The cross-reference table location (startxref) is missing.")
    info["encrypt_marker"] = re.search(rb"/Encrypt(?![A-Za-z])", data) is not None
    info["raw_pages"] = len(_PAGE_OBJ.findall(data))
    info["objects"] = len(_OBJ.findall(data))
    if hdr < 0 and info["objects"] == 0:
        info["has_pdf_data"] = False
    del data
    ctx.check()
    ctx.progress(0.03, None, "QPDF analysis")

    import pikepdf
    try:
        with pike_open(long_path(path), password) as pdf:
            info["encrypted"] = bool(pdf.is_encrypted)
            for w in pdf.get_warnings():
                structural("QPDF: " + clean(w))
            try:
                info["qpdf_pages"] = len(pdf.pages)
            except Exception as exc:
                structural(f"QPDF: the page tree is unreadable ({clean(exc)}).")
            try:
                for w in pdf.check_pdf_syntax()[:12]:
                    w = clean(w)
                    if w.startswith(("WARNING: ", "ERROR: ")):
                        w = w.split(": ", 1)[1]
                    _add(issues, "QPDF check: " + clean(w))
            except Exception as exc:
                _add(issues, f"QPDF check failed: {clean(exc)}")
    except pikepdf.PasswordError:
        info["needs_password"] = True
    except Exception as exc:
        structural("QPDF cannot open the file: " + clean(exc))
    ctx.check()
    ctx.progress(0.06, None, "MuPDF analysis")

    pymupdf = mupdf()
    pymupdf.TOOLS.mupdf_warnings(reset=True)
    doc = None
    try:
        doc = pymupdf.open(long_path(path), filetype="pdf")
    except Exception as exc:
        structural(f"MuPDF cannot open the file: {clean(exc)}")
    if doc is not None:
        try:
            if doc.needs_pass:
                info["encrypted"] = True
                if not password or not doc.authenticate(password):
                    info["needs_password"] = True
            if doc.is_repaired:
                structural("MuPDF had to rebuild the cross-reference table (xref damaged).")
            for line in pymupdf.TOOLS.mupdf_warnings(reset=True).splitlines()[:8]:
                _add(issues, f"MuPDF: {clean(line)}")
            if not info["needs_password"]:
                info["mupdf_pages"] = doc.page_count
                good, bad, warn = _render_check(doc, ctx, (0.06, 0.12))
                info["damaged_pages"] = warn
                info["unrenderable_pages"] = bad
                if warn:
                    _add(issues, f"Damaged content (streams/images that fail to decode) on "
                                 f"{plural(len(warn), 'page')}: {', '.join(map(str, warn[:20]))}.")
                if bad:
                    _add(issues, f"{plural(len(bad), 'page')} cannot be rendered at all: "
                                 f"{', '.join(map(str, bad[:20]))}.")
        finally:
            doc.close()
    # an /Encrypt entry exists in the bytes, but neither parser found a usable encryption dictionary:
    # the encrypted strings/streams can then never be decrypted
    info["lost_encryption"] = bool(info["encrypt_marker"] and not info["encrypted"] and not info["needs_password"])
    if info["lost_encryption"]:
        _add(issues, "The file is encrypted, but its encryption dictionary is damaged or missing.")
    parsed = [c for c in (info["qpdf_pages"], info["mupdf_pages"]) if c]
    # The raw census can include deleted pages of earlier revisions, so it only counts when the
    # file is structurally damaged (then pages may have been lost from the page tree).
    counts = parsed + ([info["raw_pages"]] if info["structural_damage"] and info["raw_pages"] else [])
    info["expected_pages"] = max(counts) if counts else 0
    if info["structural_damage"] and parsed and info["raw_pages"] > max(parsed):
        _add(issues, f"The file contains {info['raw_pages']} page objects but only {max(parsed)} are reachable "
                     "from the page tree.")
    return {"issues": issues, **info}


# ------------------------------------------------------------------------------------ assessment
def _assess(path: str, password: str | None, ctx: TaskContext, frac: tuple[float, float], clean: _Cleaner) -> dict:
    pymupdf = mupdf()
    res = {"ok": False, "pages": 0, "good": 0, "bad": [], "warn_pages": [], "repaired": False, "error": None}
    try:
        doc = pymupdf.open(long_path(path), filetype="pdf")
    except Exception as exc:
        res["error"] = clean(exc)
        return res
    try:
        if doc.needs_pass and not (password and doc.authenticate(password)):
            res["error"] = "the result could not be opened with the password"
            return res
        res["repaired"] = bool(doc.is_repaired)
        res["pages"] = doc.page_count
        res["good"], res["bad"], res["warn_pages"] = _render_check(doc, ctx, frac)
        res["ok"] = res["pages"] > 0 and res["good"] > 0 and not res["repaired"]
        if res["repaired"]:
            res["error"] = "the rewritten file is still structurally damaged"
    except Cancelled:
        raise
    except Exception as exc:
        res["error"] = clean(exc)
    finally:
        doc.close()
    return res


# ------------------------------------------------------------------------------------ strategies
def _strategy_qpdf(src: Path, dst: str, password: str | None, ctx: TaskContext, state: dict) -> str:
    import pikepdf
    with pike_open(long_path(src), password, attempt_recovery=True) as pdf:
        if len(pdf.pages) == 0:
            raise OperationError("QPDF found no pages.", code="unrecoverable")
        if "/Size" not in pdf.trailer:   # synthesised trailers lack /Size; QPDFWriter only rewrites it if present
            pdf.trailer.Size = len(pdf.objects) + 1
        try:
            pdf.fix_dangling_references()
        except Exception:
            pass
        pdf.save(dst, encryption=bool(pdf.is_encrypted), stream_decode_level=pikepdf.StreamDecodeLevel.none,
                 object_stream_mode=pikepdf.ObjectStreamMode.preserve, fix_metadata_version=True)
    state["qpdf_file"] = dst
    return "qpdf"


def _open_mupdf_source(src: Path, password: str | None, state: dict) -> tuple[Any, str]:
    """Open the original with MuPDF, or the QPDF reconstruction if MuPDF cannot read the original."""
    pymupdf = mupdf()
    try:
        doc = pymupdf.open(long_path(src), filetype="pdf")
        via = "original"
    except Exception:
        q = state.get("qpdf_file")
        if not q or not os.path.exists(q):
            raise
        doc = pymupdf.open(q, filetype="pdf")
        via = "qpdf"
    if doc.needs_pass and not (password and doc.authenticate(password)):
        doc.close()
        raise OperationError("A password is required to repair this file.", code="needs_password")
    return doc, via


def _strategy_mupdf(src: Path, dst: str, password: str | None, ctx: TaskContext, state: dict) -> str:
    pymupdf = mupdf()
    doc, via = _open_mupdf_source(src, password, state)
    try:
        enc = pymupdf.PDF_ENCRYPT_KEEP if (doc.metadata or {}).get("encryption") else pymupdf.PDF_ENCRYPT_NONE
        doc.save(dst, garbage=3, clean=True, deflate=True, encryption=enc)
    finally:
        doc.close()
    return "mupdf" if via == "original" else "qpdf+mupdf"


def _census_rebuild(src: Path, dst: str, password: str | None, ctx: TaskContext, include_orphans: bool) -> int:
    """Build a new PDF from every page object QPDF can find (page tree order, then orphans)."""
    import pikepdf
    with pike_open(long_path(src), password, attempt_recovery=True) as pdf:
        tree = []
        try:
            tree = [p.obj for p in pdf.pages]
        except Exception:
            tree = []
        seen = {o.objgen for o in tree if o.is_indirect}
        orphans = []
        for obj in (pdf.objects if include_orphans else ()):
            ctx.check()
            try:
                if isinstance(obj, pikepdf.Dictionary) and obj.get("/Type") == pikepdf.Name.Page \
                        and obj.objgen not in seen and "/Contents" in obj:
                    orphans.append(obj)
            except Exception:
                continue
        if not tree and not orphans:
            return 0
        default_box = None
        for p in tree:
            try:
                default_box = pikepdf.Page(p).mediabox
                break
            except Exception:
                continue
        out = pikepdf.new()
        count = 0
        for obj in tree + orphans:
            try:
                page = pikepdf.Page(obj)
                try:
                    box = page.mediabox
                except Exception:
                    box = None
                out.pages.append(page)
                new = out.pages[-1]
                if box is None or "/MediaBox" not in new.obj:
                    new.obj.MediaBox = box if box is not None else (default_box or pikepdf.Array([0, 0, 612, 792]))
                if "/Resources" not in new.obj:
                    new.obj.Resources = pikepdf.Dictionary()
                count += 1
            except Exception:
                continue
        if count == 0:
            return 0
        out.save(dst)
        return count


def _strategy_salvage(src: Path, dst: str, password: str | None, ctx: TaskContext, state: dict) -> str:
    pymupdf = mupdf()
    stats = {"copied": 0, "rasterized": [], "lost": [], "orphans_found": 0}
    rebuilt = dst + ".census.pdf"
    doc = None
    try:
        found = _census_rebuild(src, rebuilt, password, ctx, bool(state.get("structural_damage")))
        if found:
            doc = pymupdf.open(rebuilt, filetype="pdf")
            stats["orphans_found"] = max(0, found - (state.get("qpdf_pages") or 0))
    except Cancelled:
        raise
    except Exception:
        doc = None
    if doc is None:
        doc, _ = _open_mupdf_source(src, password, state)
    out = pymupdf.open()
    try:
        n = doc.page_count
        for i in range(n):
            ctx.check()
            ctx.progress(None, None, f"Salvaging page {i + 1} of {n}")
            try:
                page = doc.load_page(i)
                page.get_pixmap(matrix=pymupdf.Matrix(0.2, 0.2), colorspace=pymupdf.csGRAY, alpha=False)
            except Cancelled:
                raise
            except Exception:
                stats["lost"].append(i + 1)
                continue
            try:
                out.insert_pdf(doc, from_page=i, to_page=i, links=True, annots=True, widgets=False, final=False)
                stats["copied"] += 1
            except Exception:
                try:  # last resort: keep the visible content as an image page
                    pix = page.get_pixmap(dpi=150, alpha=False)
                    np_ = out.new_page(width=page.rect.width, height=page.rect.height)
                    np_.insert_image(np_.rect, pixmap=pix)
                    stats["rasterized"].append(i + 1)
                except Exception:
                    stats["lost"].append(i + 1)
        if out.page_count == 0:
            raise OperationError("No page could be salvaged.", code="unrecoverable")
        out.save(dst, garbage=3, deflate=True)
    finally:
        out.close()
        doc.close()
        try:
            os.remove(rebuilt)
        except OSError:
            pass
    state["salvage"] = stats
    return "salvage"


STRATEGIES = (("qpdf", _strategy_qpdf), ("mupdf", _strategy_mupdf), ("salvage", _strategy_salvage))


# ------------------------------------------------------------------------------------ task
def task_repair(params: dict, ctx: TaskContext) -> dict:
    src = _validate_damaged_input(params.get("input"))
    out_path = validate_output_path(params.get("output"), [str(src)])
    password = get_password(params)
    size = os.path.getsize(long_path(src))
    ensure_disk_space(out_path.parent, size * 4)
    result = OperationResult(op=OP, inputs=[str(src)], input_size=size)
    clean = _Cleaner(src)
    clean.register(str(ctx.temp_dir()), "<temp>")

    ctx.stage("Diagnosing", 0.0)
    diag = _diagnose(src, password, ctx, clean)
    issues = diag["issues"]
    expected = diag["expected_pages"]
    details: dict[str, Any] = {"issues": issues, "recovered": False, "partial": False, "pages_recovered": 0,
                               "method": None, "expected_pages": expected, "attempts": []}
    if diag["needs_password"]:
        if password:
            raise OperationError(f"The password for '{src.name}' is incorrect.", code="bad_password")
        raise OperationError(f"'{src.name}' is password protected. Enter its password to repair it.",
                             code="needs_password")
    if diag["lost_encryption"]:
        result.status = FAILED
        result.message = (f"'{src.name}' is encrypted, but its encryption dictionary is damaged — the encrypted "
                          "content cannot be decrypted, so nothing usable can be recovered.")
        result.details = details
        result.add_check("Recovery", FAIL, "Encryption dictionary lost")
        return result.to_dict()
    if not diag["has_pdf_data"]:
        result.status = FAILED
        result.message = (f"'{src.name}' does not contain PDF data (no PDF header and no PDF objects were found); "
                          "there is nothing to recover.")
        result.details = details
        result.add_check("Recovery", FAIL, "No PDF structure found")
        return result.to_dict()

    state: dict[str, Any] = {"qpdf_pages": diag["qpdf_pages"], "structural_damage": diag["structural_damage"]}
    best: dict | None = None
    n_strat = len(STRATEGIES)
    for k, (name, fn) in enumerate(STRATEGIES):
        ctx.check()
        lo = 0.12 + 0.78 * k / n_strat
        hi = 0.12 + 0.78 * (k + 1) / n_strat
        ctx.stage(f"Trying {METHOD_LABEL[name]}", lo)
        tmp = str(ctx.temp_file(".pdf"))
        attempt: dict[str, Any] = {"method": name, "ok": False, "pages": 0, "good_pages": 0, "error": None}
        try:
            attempt["method"] = fn(src, tmp, password, ctx, state)
        except Cancelled:
            raise
        except OperationError as exc:
            if exc.code in ("needs_password", "bad_password"):
                raise
            attempt["error"] = clean(exc.message)
        except Exception as exc:
            attempt["error"] = clean(exc)
        if attempt["error"] is None and os.path.exists(tmp):
            a = _assess(tmp, password, ctx, ((lo + hi) / 2, hi), clean)
            attempt.update({"pages": a["pages"], "good_pages": a["good"], "bad_pages": a["bad"],
                            "warning_pages": a["warn_pages"], "ok": a["ok"], "error": a["error"]})
            if a["ok"]:
                score = (a["good"], -len(a["warn_pages"]), -k)
                if best is None or score > best["score"]:
                    best = {"method": attempt["method"], "path": tmp, "assess": a, "score": score}
                details["attempts"].append(attempt)
                if a["good"] == a["pages"] and a["pages"] >= expected and not a["warn_pages"]:
                    break  # complete recovery
                continue
        details["attempts"].append(attempt)

    if best is None:
        result.status = FAILED
        reasons = "; ".join(f"{METHOD_LABEL.get(a['method'], a['method'])}: {a['error'] or 'no usable pages'}"
                            for a in details["attempts"])
        result.message = (f"'{src.name}' could not be repaired — none of the recovery strategies produced a "
                          "usable document.")
        result.warnings.append(reasons[:700])
        result.details = details
        result.add_check("Recovery", FAIL, "No usable pages recovered")
        return result.to_dict()

    a = best["assess"]
    pages_ok = a["good"]
    total = max(expected, a["pages"])
    source_damage = sorted(set(diag["damaged_pages"]) | set(diag["unrenderable_pages"]))
    partial = pages_ok < total or bool(a["bad"]) or bool(a["warn_pages"]) or bool(source_damage)
    if a["bad"]:
        _add(issues, f"{plural(len(a['bad']), 'page')} of the result still fail to render: "
                     f"{', '.join(map(str, a['bad'][:20]))}.")
    if a["warn_pages"]:
        _add(issues, f"{plural(len(a['warn_pages']), 'page')} of the result render with errors: "
                     f"{', '.join(map(str, a['warn_pages'][:20]))}.")
    salv = state.get("salvage") if best["method"] == "salvage" else None
    if salv and salv.get("orphans_found"):
        _add(issues, f"{plural(salv['orphans_found'], 'page')} missing from the damaged page tree were recovered "
                     "and appended at the end (their original position is unknown).")
    if salv and salv.get("rasterized"):
        _add(issues, f"{plural(len(salv['rasterized']), 'page')} could only be recovered as images.")
    if pages_ok < total:
        _add(issues, f"Only {pages_ok} of {total} pages could be recovered.")
    details.update({"recovered": True, "partial": partial, "pages_recovered": pages_ok, "method": best["method"],
                    "damaged_content_pages": source_damage})
    if salv:
        details["salvage"] = salv

    ctx.stage("Writing output", 0.92)
    of = commit_file(best["path"], out_path, expected_pages=a["pages"], password=password, label="Repaired PDF")
    result.outputs.append(of)
    result.output_size = of.size
    result.add_check("Repaired file re-opened", PASS,
                     f"{plural(a['pages'], 'page')}, {human_size(of.size)}, no structural repair needed")
    result.add_check("Pages render", PASS if not (a["bad"] or a["warn_pages"]) else WARN,
                     f"{pages_ok} of {a['pages']} pages render" +
                     (f"; {len(a['warn_pages'])} with errors" if a["warn_pages"] else ""))
    if source_damage:
        result.add_check("Damaged content", WARN,
                         f"Content on {plural(len(source_damage), 'page')} was damaged in the original and may be "
                         "incomplete")
    if diag["encrypted"] and best["method"] == "salvage":
        result.warnings.append("The original was encrypted; the salvaged copy is not. Protect it again if needed.")
    result.add_check("Original untouched", INFO, "The original file was only read, never modified.")
    details["issues"] = issues
    result.details = details
    label = METHOD_LABEL.get(best["method"], best["method"])
    if not issues:
        result.status = SUCCESS
        result.message = f"No problems were detected; a clean copy was written ({label})."
    elif partial:
        result.status = WARNING
        if pages_ok < total:
            result.message = f"Partially recovered {pages_ok} of {total} pages using {label}. Check the result."
        else:
            result.message = (f"Recovered all {plural(pages_ok, 'page')} using {label}, but content on "
                              f"{plural(len(source_damage) or len(a['warn_pages']), 'page')} was damaged and may be "
                              "incomplete. Check the result.")
    else:
        result.status = SUCCESS
        result.message = f"Repaired with {label}: all {plural(pages_ok, 'page')} recovered."
    if result.warnings and result.status == SUCCESS:
        result.status = WARNING
    ctx.progress(1.0, "Done")
    return result.to_dict()
