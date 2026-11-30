"""Merge several PDFs (with optional page ranges) into one document.

* Page ranges per input (``"1-3,5"``; empty = all pages, duplicates/reordering allowed).
* Bookmarks of every source are preserved and re-based onto the merged page numbers;
  optionally one top-level bookmark per file is added and the file's own outline nested below.
* Links (internal GoTo links are re-targeted, external links kept), annotations and form fields
  are copied with PyMuPDF ``insert_pdf``.
* Optional "compress as well" (``zerofigure.compression.engine.compress_file``) and
  "protect as well" (``zerofigure.encryption.protect.apply_protection``) - compress first, then encrypt.
"""
from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Any

from zerofigure.pdf_tools._common import (PageAssembler, commit_file, copy_metadata, get_password, open_input,
                                          plural, remap_toc, require_unsigned, safe_set_toc, save_doc,
                                          short_exc, validate_pdf)
from zerofigure.security.paths import ensure_disk_space, validate_input_file, validate_output_path
from zerofigure.utils.fmt import human_size
from zerofigure.utils.pages import format_page_list, parse_page_ranges
from zerofigure.utils.pdfio import file_size, mupdf
from zerofigure.workers.types import (CANCELLED, FAILED, KEPT_ORIGINAL, PASS, SUCCESS, WARNING, Cancelled,
                                      OperationError, OperationResult, TaskContext)

OP = "merge"


def _lazy_compress():
    try:
        from zerofigure.compression.engine import compress_file  # type: ignore
        return compress_file
    except Exception:
        return None


def _lazy_protect():
    try:
        from zerofigure.encryption.protect import apply_protection  # type: ignore
        return apply_protection
    except Exception:
        return None


def _result_field(res: Any, name: str, default: Any = None) -> Any:
    if isinstance(res, dict):
        return res.get(name, default)
    return getattr(res, name, default)


def task_merge(params: dict, ctx: TaskContext) -> dict:
    items = params.get("inputs") or []
    if not isinstance(items, list) or not items:
        raise OperationError("Add the PDF files you want to merge.", code="invalid_input")
    norm: list[dict] = []
    for it in items:
        if isinstance(it, (str, os.PathLike)):
            it = {"path": str(it)}
        if not isinstance(it, dict) or not it.get("path"):
            raise OperationError("Every merge entry needs a file path.", code="invalid_input")
        validate_input_file(it["path"], kind="pdf")
        norm.append(it)
    input_paths = [str(it["path"]) for it in norm]
    out_path = validate_output_path(params.get("output"), input_paths)
    keep_bookmarks = bool(params.get("keep_bookmarks", True))
    file_bookmarks = bool(params.get("file_bookmarks", True))
    compress = params.get("compress") or None
    protect = params.get("protect") or None

    compress_file = apply_protection = None
    if compress:
        compress_file = _lazy_compress()
        if compress_file is None:
            raise OperationError("The compression engine is not available in this build, so 'compress as "
                                 "well' cannot be applied.", code="unavailable")
    if protect:
        apply_protection = _lazy_protect()
        if apply_protection is None:
            raise OperationError("The encryption module is not available in this build, so 'protect as "
                                 "well' cannot be applied.", code="unavailable")
        if not (protect.get("user_password") or protect.get("owner_password")):
            raise OperationError("Protection was requested but no password was given.", code="invalid_input")

    ctx.stage("Checking files", 0.0)
    result = OperationResult(op=OP, inputs=input_paths)
    result.input_size = sum(file_size(p) for p in dict.fromkeys(input_paths))
    ensure_disk_space(out_path.parent, result.input_size * (3 if compress else 2))
    for it in norm:
        ctx.check()
        require_unsigned(it["path"], get_password(it), params, "Merging")

    pymupdf = mupdf()
    out = pymupdf.open()
    asm = PageAssembler(out, ctx)
    toc: list = []
    opened: list = []
    encrypted_inputs: list[str] = []
    per_file: list[dict] = []
    # weights for progress (merging = 0..0.6 when post-processing, else 0..0.85)
    merge_span = 0.55 if (compress or protect) else 0.85
    try:
        docs = []
        total_sel = 0
        for k, it in enumerate(norm):
            ctx.check()
            doc = open_input(it["path"], get_password(it), result.warnings)
            opened.append(doc)
            sel = parse_page_ranges(str(it.get("pages") or ""), doc.page_count)
            docs.append((doc, sel))
            total_sel += len(sel)
            if (doc.metadata or {}).get("encryption"):  # NB: never touch needs_pass after authenticate()
                encrypted_inputs.append(Path(it["path"]).name)
        done_before = 0
        for k, (it, (doc, sel)) in enumerate(zip(norm, docs)):
            name = Path(it["path"]).name
            ctx.progress(merge_span * done_before / max(1, total_sel), "Merging", name)
            start = out.page_count

            def on_page(n: int, _base=done_before, _name=name) -> None:
                ctx.progress(merge_span * (_base + n) / max(1, total_sel), None, _name)

            asm.add_pages(doc, f"{k}", sel, on_page=on_page)
            done_before += len(sel)
            mapping: dict[int, int] = {}
            for pos, src_idx in enumerate(sel):
                mapping.setdefault(src_idx, start + pos)
            sub = []
            if keep_bookmarks:
                try:
                    sub = remap_toc(doc.get_toc(simple=False), mapping, level_shift=1 if file_bookmarks else 0)
                except Exception:
                    sub = []
                    result.warnings.append(f"The bookmarks of '{name}' could not be read and were skipped.")
            if file_bookmarks:
                title = Path(it["path"]).stem
                if it.get("pages") and len(sel) != doc.page_count:
                    title += f" (pages {format_page_list(sel)})"
                toc.append([1, title, start + 1])
            toc.extend(sub)
            per_file.append({"file": name, "pages": len(sel), "range": format_page_list(sel),
                             "bookmarks": len(sub)})
            if k == 0:
                copy_metadata(doc, out)
        relinked = asm.finish()
        if toc and not safe_set_toc(out, toc):
            result.warnings.append("Bookmarks could not be written to the merged file.")
        expected_pages = out.page_count
        if expected_pages == 0:
            raise OperationError("The selection contains no pages.", code="bad_range")

        ctx.stage("Saving", merge_span)
        merged_tmp = ctx.temp_file(".pdf")
        save_doc(out, merged_tmp)
    finally:
        out.close()
        for d in opened:
            try:
                d.close()
            except Exception:
                pass
    validate_pdf(merged_tmp, expected_pages=expected_pages)
    result.add_check("Merged document re-opened", PASS, f"{plural(expected_pages, 'page')}")
    current = merged_tmp
    details: dict[str, Any] = {"files": per_file, "pages": expected_pages, "bookmarks": len(toc),
                               "links_relinked": relinked, "compressed": False, "protected": False}

    # ---------------------------------------------------------------- optional compress
    if compress and compress_file is not None:
        ctx.stage("Compressing", merge_span)
        cparams = dict(compress)
        cparams.pop("protect", None)
        cparams.pop("output", None)
        cparams["input"] = str(current)
        ctmp = ctx.temp_file(".pdf")
        cparams["output"] = str(ctmp)
        cparams.setdefault("mode", "balanced")
        span_end = 0.85 if protect else 0.93
        try:
            cres = compress_file(cparams, ctx.scaled(merge_span, span_end))
        except Cancelled:
            raise
        except OperationError as exc:
            cres = None
            result.warnings.append(f"Compression was skipped: {exc.message}")
        if cres is not None:
            cstatus = _result_field(cres, "status")
            outs = _result_field(cres, "outputs") or []
            cpath = None
            if outs:
                o0 = outs[0]
                cpath = o0.get("path") if isinstance(o0, dict) else getattr(o0, "path", None)
            cpath = cpath or str(ctmp)
            if cstatus == CANCELLED:
                raise Cancelled()
            if cstatus in (SUCCESS, WARNING) and os.path.exists(cpath):
                validate_pdf(cpath, expected_pages=expected_pages)
                details["compressed"] = True
                details["compression"] = {"before": file_size(current), "after": file_size(cpath),
                                          "mode": cparams.get("mode")}
                result.add_check("Compression", PASS,
                                 f"{human_size(file_size(current))} → {human_size(file_size(cpath))}")
                for w in _result_field(cres, "warnings") or []:
                    result.warnings.append(f"Compression: {w}")
                current = Path(cpath)
            elif cstatus == KEPT_ORIGINAL:
                result.add_check("Compression", PASS, "Compression would not reduce the size; kept the merged file.")
            else:
                msg = _result_field(cres, "message") or "verification failed"
                result.warnings.append(f"Compression was not applied ({msg}); the merged file is uncompressed.")

    # ---------------------------------------------------------------- optional protect
    open_pw = None
    if protect and apply_protection is not None:
        ctx.stage("Encrypting", 0.86)
        user_pw = protect.get("user_password") or ""
        owner_pw = protect.get("owner_password") or ""
        if not owner_pw:
            owner_pw = secrets.token_urlsafe(24)
        ptmp = ctx.temp_file(".pdf")
        apply_protection(str(current), str(ptmp), user_pw, owner_pw, dict(protect.get("permissions") or {}))
        open_pw = user_pw or owner_pw
        validate_pdf(ptmp, expected_pages=expected_pages, password=open_pw)
        if user_pw:
            check_doc = mupdf().open(str(ptmp))
            try:
                needs = bool(check_doc.needs_pass)
            finally:
                check_doc.close()
            if not needs:
                raise OperationError("Encryption could not be verified (the output opens without a password).",
                                     code="validation_failed")
        details["protected"] = True
        result.add_check("Encryption", PASS, "Output requires the password" if user_pw
                         else "Permissions restricted with an owner password")
        current = ptmp
    elif encrypted_inputs:
        result.warnings.append(
            f"{', '.join(encrypted_inputs)} {'was' if len(encrypted_inputs) == 1 else 'were'} password-protected; "
            "the merged file is not encrypted. Use 'protect as well' to encrypt it.")

    # ---------------------------------------------------------------- commit
    ctx.stage("Writing output", 0.95)
    of = commit_file(current, out_path, expected_pages=expected_pages, password=open_pw,
                     label="Merged PDF")
    result.outputs.append(of)
    result.output_size = of.size
    result.add_check("Output validated", PASS, f"{plural(of.pages or 0, 'page')}, {human_size(of.size)}")
    result.details = details
    result.status = WARNING if result.warnings else SUCCESS
    extra = []
    if details["compressed"]:
        extra.append("compressed")
    if details["protected"]:
        extra.append("encrypted")
    result.message = (f"Merged {plural(len(norm), 'file')} into {plural(expected_pages, 'page')} "
                      f"({human_size(of.size)})" + (f", {' and '.join(extra)}" if extra else "") + ".")
    ctx.progress(1.0, "Done")
    return result.to_dict()
