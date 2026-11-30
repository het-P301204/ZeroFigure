"""Organize pages: reorder, rotate (additive), duplicate, delete (= omit), insert blank pages and
pages from other PDFs (each with its own password).

The main input is re-arranged in place in memory (``Document.select``), which keeps
document-level objects (outline, attachments, layers, form defaults) and the annotations/links of
moved pages; duplicates are real page copies (``fullcopy_page``) so rotating one copy does not
rotate the other.  Pages from other PDFs are grafted with ``insert_pdf`` (links, annotations,
form fields).  The original is never modified: the result is written to a new file.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from zerofigure.pdf_tools._common import (commit_file, copy_metadata, get_password, open_input, plural,
                                          require_unsigned, save_doc, validate_pdf)
from zerofigure.security.paths import ensure_disk_space, validate_input_file, validate_output_path
from zerofigure.utils.fmt import human_size
from zerofigure.utils.pdfio import file_size, mupdf
from zerofigure.workers.types import PASS, SUCCESS, WARNING, OperationError, OperationResult, TaskContext

OP = "organize"
MAX_DIM = 14400.0  # PDF user-space limit (200 in)
DEFAULT_SIZE = (595.0, 842.0)


def _norm_key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _parse_entries(raw: Any, main_path: str) -> list[dict]:
    if not isinstance(raw, list) or not raw:
        raise OperationError("The page list is empty - the result would have no pages.", code="invalid_input")
    main_key = _norm_key(main_path)
    entries = []
    for pos, e in enumerate(raw, start=1):
        if not isinstance(e, dict):
            raise OperationError(f"Page entry {pos} is invalid.", code="invalid_input")
        try:
            rot = int(e.get("rotate") or 0)
        except (TypeError, ValueError):
            raise OperationError(f"Page entry {pos} has an invalid rotation.", code="invalid_input")
        if rot % 90 != 0:
            raise OperationError(f"Page entry {pos}: rotation must be a multiple of 90°.", code="invalid_input")
        rot %= 360
        if e.get("blank"):
            w, h = e.get("width"), e.get("height")
            for v in (w, h):
                if v is not None and not (isinstance(v, (int, float)) and 1 <= float(v) <= MAX_DIM):
                    raise OperationError(f"Page entry {pos}: blank page size must be between 1 and {int(MAX_DIM)} points.",
                                         code="invalid_input")
            entries.append({"kind": "blank", "rotate": rot, "width": w, "height": h})
            continue
        src = str(e.get("src") or "")
        try:
            idx = int(e.get("index"))
        except (TypeError, ValueError):
            raise OperationError(f"Page entry {pos} has no valid page index.", code="invalid_input")
        if idx < 0:
            raise OperationError(f"Page entry {pos} has a negative page index.", code="invalid_input")
        if src == "" or _norm_key(src) == main_key:
            entries.append({"kind": "main", "index": idx, "rotate": rot})
        else:
            entries.append({"kind": "foreign", "src": src, "key": _norm_key(src), "index": idx, "rotate": rot})
    return entries


def task_organize(params: dict, ctx: TaskContext) -> dict:
    main_path = validate_input_file(params.get("input"), kind="pdf")
    entries = _parse_entries(params.get("pages"), str(main_path))
    passwords = params.get("passwords") or {}
    if not isinstance(passwords, dict):
        passwords = {}
    pw_by_key = {_norm_key(k): v for k, v in passwords.items() if isinstance(k, str) and isinstance(v, str) and v}
    main_pw = get_password(params) or pw_by_key.get(_norm_key(str(main_path)))

    foreign_paths: dict[str, str] = {}
    for e in entries:
        if e["kind"] == "foreign":
            validate_input_file(e["src"], kind="pdf")
            foreign_paths.setdefault(e["key"], e["src"])
    inputs = [str(main_path)] + list(foreign_paths.values())
    out_path = validate_output_path(params.get("output"), inputs)

    result = OperationResult(op=OP, inputs=inputs)
    result.input_size = sum(file_size(p) for p in inputs)
    ensure_disk_space(out_path.parent, result.input_size * 2)
    ctx.stage("Checking files", 0.0)
    require_unsigned(main_path, main_pw, params, "Re-organizing pages")
    for key, p in foreign_paths.items():
        require_unsigned(p, pw_by_key.get(key), params, "Re-organizing pages")

    pymupdf = mupdf()
    doc = open_input(main_path, main_pw, result.warnings)
    others: dict[str, Any] = {}
    main_was_encrypted = bool((doc.metadata or {}).get("encryption"))
    try:
        n_main = doc.page_count
        for key, p in foreign_paths.items():
            ctx.check()
            others[key] = open_input(p, pw_by_key.get(key), result.warnings)
        for pos, e in enumerate(entries, start=1):
            limit = n_main if e["kind"] == "main" else (others[e["key"]].page_count if e["kind"] == "foreign" else None)
            if limit is not None and e["index"] >= limit:
                name = main_path.name if e["kind"] == "main" else Path(e["src"]).name
                raise OperationError(f"Page entry {pos} refers to page {e['index'] + 1} of '{name}', which has only "
                                     f"{plural(limit, 'page')}.", code="bad_range")

        # 1) keep the main pages in order of first appearance (no duplicates: select() would share
        #    the page object between both positions)
        main_order = [e["index"] for e in entries if e["kind"] == "main"]
        uniq = list(dict.fromkeys(main_order))
        # rotation is additive to each page's *original* rotation; remember it before re-arranging
        # (duplicates are copied from an already re-rotated page)
        base_rot = {i: doc[i].rotation for i in uniq}
        deleted = n_main - len(uniq)
        ctx.stage("Arranging pages", 0.05)
        if uniq:
            if uniq != list(range(n_main)):
                doc.select(uniq)
            work = doc
        else:
            work = pymupdf.open()
            copy_metadata(doc, work)
        # 2) walk the requested sequence and insert duplicates / blanks / foreign pages in place
        first_pos: dict[int, int] = {}
        stats = {"rotated": 0, "blank": 0, "inserted": 0, "duplicated": 0}
        total = len(entries)
        pos = 0
        i = 0
        while i < total:
            ctx.check()
            ctx.progress(0.05 + 0.7 * i / total, None, f"Page {i + 1} of {total}")
            e = entries[i]
            step = 1
            if e["kind"] == "main":
                if e["index"] in first_pos:
                    work.fullcopy_page(first_pos[e["index"]], to=pos if pos < work.page_count else -1)
                    stats["duplicated"] += 1
                else:
                    first_pos[e["index"]] = pos
            elif e["kind"] == "blank":
                if e["width"] and e["height"]:
                    w, h = float(e["width"]), float(e["height"])
                elif pos > 0:
                    r = work[pos - 1].rect
                    w, h = r.width, r.height
                elif work.page_count:
                    r = work[0].rect
                    w, h = r.width, r.height
                else:
                    w, h = DEFAULT_SIZE
                work.new_page(pno=pos if pos < work.page_count else -1, width=w, height=h)
                stats["blank"] += 1
            else:
                # group consecutive pages of the same foreign file into one insert (keeps their links)
                src = others[e["key"]]
                j = i
                while (j + 1 < total and entries[j + 1]["kind"] == "foreign" and entries[j + 1]["key"] == e["key"]
                       and entries[j + 1]["index"] == entries[j]["index"] + 1):
                    j += 1
                step = j - i + 1
                work.insert_pdf(src, from_page=e["index"], to_page=entries[j]["index"],
                                start_at=pos if pos < work.page_count else -1,
                                links=True, annots=True, widgets=bool(src.is_form_pdf))
                stats["inserted"] += step
            # rotation (additive to the source page's original rotation) for every page placed in this step
            for k in range(step):
                ent = entries[i + k]
                if ent["kind"] == "main":
                    base = base_rot[ent["index"]]
                elif ent["kind"] == "foreign":
                    base = others[ent["key"]][ent["index"]].rotation
                else:
                    base = 0
                page = work[pos + k]
                target = (base + ent["rotate"]) % 360
                if page.rotation != target:
                    page.set_rotation(target)
                if ent["rotate"]:
                    stats["rotated"] += 1
            pos += step
            i += step
        expected = len(entries)
        if work.page_count != expected:
            raise OperationError(f"Internal error: arranged {work.page_count} pages, expected {expected}.",
                                 code="internal")
        ctx.stage("Saving", 0.8)
        tmp = ctx.temp_file(".pdf")
        keep_enc = main_was_encrypted and work is doc
        save_doc(work, tmp, encryption=(pymupdf.PDF_ENCRYPT_KEEP if keep_enc else pymupdf.PDF_ENCRYPT_NONE))
        if work is not doc:
            work.close()
    finally:
        doc.close()
        for o in others.values():
            try:
                o.close()
            except Exception:
                pass
    validate_pdf(tmp, expected_pages=expected, password=main_pw if keep_enc else None)
    ctx.stage("Writing output", 0.92)
    of = commit_file(tmp, out_path, expected_pages=expected, password=main_pw if keep_enc else None,
                     label="Organized PDF")
    result.outputs.append(of)
    result.output_size = of.size
    result.add_check("Output validated", PASS, f"{plural(expected, 'page')}, {human_size(of.size)}")
    if keep_enc:
        result.add_check("Encryption kept", PASS, "The output keeps the original's encryption and passwords")
    elif main_was_encrypted:
        result.warnings.append("The original was password-protected; the result is not encrypted.")
    result.details = {"pages": expected, "source_pages": n_main, "deleted": deleted, **stats,
                      "encrypted": keep_enc}
    parts = [f"{plural(expected, 'page')}"]
    if deleted:
        parts.append(f"{deleted} removed")
    if stats["rotated"]:
        parts.append(f"{stats['rotated']} rotated")
    if stats["duplicated"]:
        parts.append(f"{stats['duplicated']} duplicated")
    if stats["blank"]:
        parts.append(f"{stats['blank']} blank")
    if stats["inserted"]:
        parts.append(f"{stats['inserted']} from other files")
    result.message = "Organized document saved: " + ", ".join(parts) + "."
    result.status = WARNING if result.warnings else SUCCESS
    ctx.progress(1.0, "Done")
    return result.to_dict()
