"""Split a PDF into several files.

Methods: ``ranges`` ("1-3; 4-6"), ``every_n``, ``extract`` (one file with the selected pages),
``odd``, ``even``, ``each_page``, ``bookmarks`` (at level-N bookmark boundaries, named after the
bookmark titles) and ``max_size`` (greedy packing with the *actual* saved size measured for every
candidate part; every written part is verified to be <= ``max_bytes``).

Every part is built from only its own pages and saved with garbage collection; when the source
shares resource dictionaries between pages, unreferenced resources are additionally pruned per
page (QPDF), so parts never carry the whole document's images.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zerofigure.pdf_tools._common import (PageAssembler, copy_metadata, doc_to_bytes,
                                          format_name, get_password, needs_resource_pruning, open_input,
                                          plural, remap_toc, require_unsigned, safe_set_toc, write_validated)
from zerofigure.security.paths import (confine, ensure_disk_space, is_within, safe_filename, unique_path,
                                       validate_input_file, validate_output_path)
from zerofigure.utils.fmt import human_size
from zerofigure.utils.pages import format_page_list, parse_page_ranges, parse_range_groups
from zerofigure.utils.pdfio import file_size, mupdf
from zerofigure.workers.types import (FAIL, PASS, SUCCESS, WARN, WARNING, OperationError, OperationResult,
                                      TaskContext)

OP = "split"
METHODS = ("ranges", "every_n", "extract", "odd", "even", "each_page", "bookmarks", "max_size")
MIN_MAX_BYTES = 4096


@dataclass
class Part:
    indices: list[int]
    title: str = ""
    data: bytes | None = None       # pre-serialised bytes (max_size)
    oversize: bool = False


# ------------------------------------------------------------------------------------ planning
def _plan_simple(method: str, params: dict, n: int) -> list[Part]:
    if method == "ranges":
        spec = str(params.get("ranges") or "").strip()
        if not spec:
            raise OperationError("Enter the page ranges to split at, e.g. '1-3; 4-6'.", code="bad_range")
        groups = parse_range_groups(spec, n)
        return [Part(g, f"{format_page_list(g)}") for g in groups]
    if method == "every_n":
        try:
            k = int(params.get("n") or 0)
        except (TypeError, ValueError):
            k = 0
        if k < 1:
            raise OperationError("'Every N pages' needs N of at least 1.", code="invalid_input")
        return [Part(list(range(s, min(n, s + k))), f"{s + 1}-{min(n, s + k)}") for s in range(0, n, k)]
    if method == "extract":
        sel = parse_page_ranges(str(params.get("pages") or ""), n)
        return [Part(sel, "extract")]
    if method == "odd":
        return [Part(list(range(0, n, 2)), "odd")]
    if method == "even":
        if n < 2:
            raise OperationError("The document has no even pages.", code="bad_range")
        return [Part(list(range(1, n, 2)), "even")]
    if method == "each_page":
        return [Part([i], f"page{i + 1}") for i in range(n)]
    raise OperationError(f"Unknown split method '{method}'.", code="invalid_input")


def _plan_bookmarks(doc: Any, level: int) -> list[Part]:
    n = doc.page_count
    toc = doc.get_toc(simple=True)
    if not toc:
        raise OperationError("This PDF has no bookmarks to split by.", code="no_bookmarks")
    starts: dict[int, str] = {}
    for lvl, title, page in toc:
        if lvl <= level and 1 <= page <= n:
            # the last (usually deepest) bookmark starting on a page names the part
            starts[page - 1] = str(title or "").strip() or f"Section {len(starts) + 1}"
    if not starts:
        raise OperationError(f"No bookmarks at level {level} point to pages of this document.",
                             code="no_bookmarks")
    boundaries = sorted(starts)
    parts: list[Part] = []
    if boundaries[0] > 0:
        parts.append(Part(list(range(0, boundaries[0])), "Front matter"))
    for i, b in enumerate(boundaries):
        end = boundaries[i + 1] if i + 1 < len(boundaries) else n
        parts.append(Part(list(range(b, end)), starts[b]))
    return parts


# ------------------------------------------------------------------------------------ building
class PartBuilder:
    def __init__(self, src: Any, ctx: TaskContext, *, prune: bool):
        self.src = src
        self.ctx = ctx
        self.prune = prune
        self.pymupdf = mupdf()
        try:
            self.toc = src.get_toc(simple=False)
        except Exception:
            self.toc = []
        self.measurements = 0

    def build(self, indices: list[int]) -> Any:
        doc = self.pymupdf.open()
        asm = PageAssembler(doc, self.ctx)
        asm.add_pages(self.src, "src", indices)
        asm.finish()
        mapping: dict[int, int] = {}
        for pos, i in enumerate(indices):
            mapping.setdefault(i, pos)
        if self.toc:
            safe_set_toc(doc, remap_toc(self.toc, mapping))
        copy_metadata(self.src, doc)
        return doc

    def to_bytes(self, indices: list[int]) -> bytes:
        self.ctx.check()
        doc = self.build(indices)
        try:
            self.measurements += 1
            return doc_to_bytes(doc, prune=self.prune)
        finally:
            doc.close()


def _plan_max_size(builder: PartBuilder, n: int, max_bytes: int, ctx: TaskContext) -> list[Part]:
    """Greedy packing: largest contiguous run from ``start`` whose *serialised* size fits."""
    parts: list[Part] = []
    start = 0
    while start < n:
        ctx.check()
        ctx.progress(0.85 * start / n, None, f"Measuring from page {start + 1}")
        first = builder.to_bytes([start])
        if len(first) > max_bytes:
            parts.append(Part([start], f"page{start + 1}", first, oversize=True))
            start += 1
            continue
        lo, lo_data, hi = start, first, None        # lo: last end known to fit; hi: first end known not to fit
        while hi is None and lo < n - 1:
            count = lo - start + 1
            avg = max(1.0, len(lo_data) / count)
            target = int(max_bytes * 0.97 / avg)          # estimated pages that fit
            cand = min(n - 1, max(lo + 1, start + target - 1))
            data = builder.to_bytes(list(range(start, cand + 1)))
            if len(data) <= max_bytes:
                lo, lo_data = cand, data
            else:
                hi = cand
        if hi is not None:
            while hi - lo > 1:                             # binary search between fit / no-fit
                mid = (lo + hi) // 2
                data = builder.to_bytes(list(range(start, mid + 1)))
                if len(data) <= max_bytes:
                    lo, lo_data = mid, data
                else:
                    hi = mid
        parts.append(Part(list(range(start, lo + 1)), f"{start + 1}-{lo + 1}", lo_data))
        start = lo + 1
    return parts


# ------------------------------------------------------------------------------------ task
def task_split(params: dict, ctx: TaskContext) -> dict:
    src_path = validate_input_file(params.get("input"), kind="pdf")
    out_dir_raw = params.get("out_dir")
    if not out_dir_raw or not str(out_dir_raw).strip():
        raise OperationError("Choose a folder for the split files.", code="invalid_output")
    out_dir = Path(os.path.abspath(str(out_dir_raw)))
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise OperationError(f"Cannot create the output folder: {exc.strerror or exc}", code="invalid_output")
    method = str(params.get("method") or "ranges").strip().lower()
    if method not in METHODS:
        raise OperationError(f"Unknown split method '{method}'.", code="invalid_input")
    naming = params.get("naming") or ("{name}_{title}" if method == "bookmarks" else "{name}_part{n}")
    password = get_password(params)

    result = OperationResult(op=OP, inputs=[str(src_path)], input_size=file_size(src_path))
    ensure_disk_space(out_dir, result.input_size * 2)
    require_unsigned(src_path, password, params, "Splitting")
    ctx.stage("Planning", 0.0)
    doc = open_input(src_path, password, result.warnings)
    try:
        n = doc.page_count
        prune = needs_resource_pruning(doc)
        builder = PartBuilder(doc, ctx, prune=prune)
        max_bytes = None
        if method == "bookmarks":
            try:
                level = int(params.get("bookmark_level") or 1)
            except (TypeError, ValueError):
                level = 1
            parts = _plan_bookmarks(doc, max(1, level))
        elif method == "max_size":
            try:
                max_bytes = int(params.get("max_bytes") or 0)
            except (TypeError, ValueError):
                max_bytes = 0
            if max_bytes < MIN_MAX_BYTES:
                raise OperationError(f"The maximum part size must be at least {human_size(MIN_MAX_BYTES)}.",
                                     code="invalid_input")
            ctx.stage("Measuring part sizes", 0.0)
            parts = _plan_max_size(builder, n, max_bytes, ctx)
        else:
            parts = _plan_simple(method, params, n)
        parts = [p for p in parts if p.indices]
        if not parts:
            raise OperationError("The selection produced no pages to write.", code="bad_range")

        # ------------------------------------------------------------- write parts
        ctx.stage("Writing parts", 0.85 if method == "max_size" else 0.05)
        base = 0.85 if method == "max_size" else 0.05
        stem = src_path.stem
        parts_info = []
        oversize_pages = []
        total = len(parts)
        for k, part in enumerate(parts, start=1):
            ctx.check()
            ctx.progress(base + (1 - base) * (k - 1) / total, None, f"Part {k} of {total}")
            values = {"name": stem, "n": k, "start": part.indices[0] + 1, "end": part.indices[-1] + 1,
                      "title": part.title, "total": total}
            fname = format_name(str(naming), values).strip()
            if not fname or fname.lower() == ".pdf":
                fname = f"{stem}_part{k}"
            if fname.lower().endswith(".pdf"):
                fname = fname[:-4]
            fname = safe_filename(fname, default=f"{stem}_part{k}", max_len=150) + ".pdf"
            target = confine(out_dir, fname)
            if not is_within(target, out_dir):
                raise OperationError("Refusing to write outside the selected folder.", code="path_traversal")
            target = unique_path(validate_output_path(target, [str(src_path)]))
            if part.data is not None:
                of = write_validated(None, target, expected_pages=len(part.indices), data=part.data,
                                     label=part.title)
            else:
                pdoc = builder.build(part.indices)
                try:
                    of = write_validated(pdoc, target, expected_pages=len(part.indices), prune=prune,
                                         label=part.title)
                finally:
                    pdoc.close()
            result.outputs.append(of)
            info = {"path": of.path, "pages": format_page_list(part.indices), "count": len(part.indices),
                    "size": of.size, "title": part.title}
            if max_bytes is not None:
                ok = of.size <= max_bytes
                info["within_limit"] = ok
                if not ok:
                    if part.oversize:
                        oversize_pages.append(part.indices[0] + 1)
                    else:  # must never happen: measured bytes are what we wrote
                        result.add_check(f"Part {k} size", FAIL,
                                         f"{human_size(of.size)} exceeds the limit {human_size(max_bytes)}")
            parts_info.append(info)
    finally:
        doc.close()

    result.output_size = sum(o.size for o in result.outputs)
    if max_bytes is not None:
        within = sum(1 for p in parts_info if p.get("within_limit"))
        result.add_check("Part sizes", PASS if within == len(parts_info) else WARN,
                         f"{within} of {len(parts_info)} parts ≤ {human_size(max_bytes)} (actual file sizes)")
        if oversize_pages:
            result.warnings.append(
                f"{plural(len(oversize_pages), 'page')} ({', '.join(map(str, oversize_pages[:20]))}"
                f"{'…' if len(oversize_pages) > 20 else ''}) {'is' if len(oversize_pages) == 1 else 'are'} larger "
                f"than {human_size(max_bytes)} on {'its' if len(oversize_pages) == 1 else 'their'} own and "
                "could not be split further; compress them to get below the limit.")
    result.add_check("Parts re-opened", PASS, f"{plural(len(result.outputs), 'file')} validated")
    result.details = {"method": method, "parts": parts_info, "source_pages": n,
                      "resources_pruned": prune, "max_bytes": max_bytes,
                      "measurements": builder.measurements if method == "max_size" else 0}
    if result.verification_failed:
        result.status = WARNING
    else:
        result.status = WARNING if result.warnings else SUCCESS
    result.message = (f"Split '{src_path.name}' into {plural(len(result.outputs), 'file')} "
                      f"({human_size(result.output_size)} total).")
    ctx.progress(1.0, "Done")
    return result.to_dict()


__all__ = ["task_split", "METHODS"]
