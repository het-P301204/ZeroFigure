"""Shared helpers for the PDF management tools (merge, split, organize, repair, pdfa, inspect, compare).

Everything here works on already-validated paths; callers are responsible for running
``validate_input_file`` / ``validate_output_path`` first.
"""
from __future__ import annotations

import io
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from zerofigure.security.paths import AtomicOutput, long_path
from zerofigure.utils.pdfio import count_signatures, mupdf, open_pdf
from zerofigure.workers.types import OperationError, OutputFile, TaskContext

# Save options used for every rewritten document: drop unreferenced objects, deflate
# uncompressed streams (lossless).  Already-compressed image streams are left untouched.
SAVE_KW: dict[str, Any] = {"garbage": 3, "deflate": True}

PAGE_SIZE_NAMES = {
    (595, 842): "A4", (842, 1191): "A3", (420, 595): "A5", (612, 792): "Letter", (612, 1008): "Legal",
    (792, 1224): "Tabloid", (499, 709): "B5", (709, 1001): "B4",
}


# ---------------------------------------------------------------------------- small helpers
def plural(n: int, word: str, plural_word: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural_word or word + 's')}"


def get_password(params: dict, key: str = "password") -> str | None:
    pw = params.get(key)
    return pw if isinstance(pw, str) and pw != "" else None


def short_exc(exc: BaseException, limit: int = 160) -> str:
    text = str(exc).strip()
    msg = text.splitlines()[0] if text else type(exc).__name__
    return msg[:limit]


def page_size_name(w: float, h: float) -> str | None:
    a, b = sorted((int(round(w)), int(round(h))))
    for (x, y), name in PAGE_SIZE_NAMES.items():
        if abs(a - x) <= 2 and abs(b - y) <= 2:
            return name
    return None


def require_unsigned(path: str | os.PathLike, password: str | None, params: dict, action: str) -> int:
    """Signed-document guard for modifying operations (see CONTRACTS)."""
    n = count_signatures(path, password)
    if n > 0 and not params.get("allow_signature_invalidation"):
        raise OperationError(
            f"This PDF is digitally signed ('{Path(path).name}' has {plural(n, 'signature')}). {action} would "
            "invalidate the signature, so ZeroFigure stopped. Allow signature invalidation to continue anyway.",
            code="signed_document")
    return n


def contiguous_runs(indices: Iterable[int]) -> list[list[int]]:
    """[0,1,2,5,5,6,3] -> [[0,1,2],[5],[5,6],[3]] (strictly ascending consecutive runs)."""
    runs: list[list[int]] = []
    for i in indices:
        if runs and i == runs[-1][-1] + 1:
            runs[-1].append(i)
        else:
            runs.append([i])
    return runs


# ---------------------------------------------------------------------------- page assembly
@dataclass
class _Origin:
    key: str | None      # source key, None for blank pages
    index: int           # 0-based page index in the source
    run: int             # id of the insert_pdf call that produced this page


@dataclass
class PageAssembler:
    """Build a new document from pages of one or more sources.

    Contiguous runs are inserted with a single ``insert_pdf`` call (keeps links/annotations/
    form fields, shares resources through MuPDF's graft map).  Internal GoTo links whose target
    page ended up in a different run (or that use named destinations, which ``insert_pdf`` drops)
    are re-created by :meth:`finish`.
    """
    out: Any
    ctx: TaskContext | None = None
    origins: list[_Origin] = field(default_factory=list)
    sources: dict[str, Any] = field(default_factory=dict)
    _run_id: int = 0
    _needs_relink: set = field(default_factory=set)

    def add_pages(self, src: Any, key: str, indices: list[int], on_page=None) -> None:
        self.sources[key] = src
        widgets = bool(getattr(src, "is_form_pdf", False))
        runs = contiguous_runs(indices)
        if len(runs) > 1 or self._has_named_links(src):
            self._needs_relink.add(key)
        done = 0
        for run in runs:
            if self.ctx is not None:
                self.ctx.check()
            self._run_id += 1
            self.out.insert_pdf(src, from_page=run[0], to_page=run[-1], links=True, annots=True,
                                widgets=widgets, final=False)
            self.origins.extend(_Origin(key, i, self._run_id) for i in run)
            done += len(run)
            if on_page is not None:
                on_page(done)

    def add_blank(self, width: float, height: float) -> None:
        self._run_id += 1
        self.out.new_page(width=float(width), height=float(height))
        self.origins.append(_Origin(None, -1, self._run_id))

    def first_position(self) -> dict[tuple[str, int], int]:
        pos: dict[tuple[str, int], int] = {}
        for j, o in enumerate(self.origins):
            if o.key is not None:
                pos.setdefault((o.key, o.index), j)
        return pos

    @staticmethod
    def _has_named_links(src: Any) -> bool:
        # cheap: only look when the catalog has named destinations
        try:
            cat = src.pdf_catalog()
            names = src.xref_get_key(cat, "Names")
            dests = src.xref_get_key(cat, "Dests")
            return names[0] != "null" or dests[0] != "null"
        except Exception:
            return False

    def finish(self) -> int:
        """Re-create cross-run internal links. Returns number of links re-created."""
        pymupdf = mupdf()
        try:
            self.out.Graftmaps = {}  # release graft maps (we inserted with final=False)
        except Exception:
            pass
        if not self._needs_relink:
            return 0
        pos = self.first_position()
        created = 0
        cache: dict[tuple[str, int], list] = {}
        for j, o in enumerate(self.origins):
            if o.key is None or o.key not in self._needs_relink:
                continue
            if self.ctx is not None and j % 20 == 0:
                self.ctx.check()
            src = self.sources[o.key]
            ck = (o.key, o.index)
            if ck not in cache:
                try:
                    cache[ck] = src[o.index].get_links()
                except Exception:
                    cache[ck] = []
            links = cache[ck]
            if not links:
                continue
            run_members = {x.index for x in self.origins if x.run == o.run and x.key == o.key}
            page = None
            for lnk in links:
                kind = lnk.get("kind")
                target = lnk.get("page", -1)
                if kind not in (pymupdf.LINK_GOTO, pymupdf.LINK_NAMED) or target is None or target < 0:
                    continue
                if kind == pymupdf.LINK_GOTO and target in run_members:
                    continue  # already copied by insert_pdf
                new_target = pos.get((o.key, target))
                if new_target is None:
                    continue
                new = {"kind": pymupdf.LINK_GOTO, "from": lnk["from"], "page": new_target,
                       "to": lnk.get("to") or pymupdf.Point(0, 0), "zoom": lnk.get("zoom", 0) or 0}
                if page is None:
                    page = self.out[j]
                try:
                    page.insert_link(new)
                    created += 1
                except Exception:
                    continue
        return created


# ---------------------------------------------------------------------------- outlines (TOC)
def remap_toc(toc_full: list, index_map: dict[int, int], level_shift: int = 0) -> list:
    """Re-base a ``get_toc(simple=False)`` outline onto a new page numbering.

    ``index_map`` maps 0-based source page -> 0-based destination page.  Entries pointing to
    pages that were not copied are dropped unless one of their descendants survives (then they
    point to that descendant's page).  Entries without a page destination (URI etc.) are kept.
    """
    n = len(toc_full)
    targets: list[int | None] = []
    for row in toc_full:
        page = row[2]
        if page is None or page < 1:
            dest = row[3] if len(row) > 3 and isinstance(row[3], dict) else {}
            # keep non-page actions (URI/launch); drop "no destination" entries only if leaf
            targets.append(-1 if dest.get("kind", 0) not in (0, 1) else None)
        else:
            new = index_map.get(page - 1)
            targets.append(new + 1 if new is not None else None)
    resolved = list(targets)
    for i in range(n):
        if resolved[i] is None:
            lvl = toc_full[i][0]
            j = i + 1
            while j < n and toc_full[j][0] > lvl:
                if targets[j] is not None and targets[j] > 0:
                    resolved[i] = targets[j]
                    break
                j += 1
    out = []
    for i, row in enumerate(toc_full):
        if resolved[i] is None:
            continue
        lvl, title = row[0] + level_shift, row[1]
        entry: list = [lvl, title, resolved[i]]
        src_dest = row[3] if len(row) > 3 and isinstance(row[3], dict) else None
        if resolved[i] > 0:
            dest = {"kind": 1}  # LINK_GOTO to the re-based page
            if src_dest:
                dest.update({k: src_dest[k] for k in ("to", "zoom", "color", "bold", "italic", "collapse")
                             if k in src_dest and src_dest[k] is not None})
                if targets[i] is None or src_dest.get("kind") not in (None, 0, 1):
                    dest.pop("to", None)  # re-pointed entry: default top-of-page target
                    dest.pop("zoom", None)
            entry.append(dest)
        elif src_dest:
            entry.append({k: v for k, v in src_dest.items() if k not in ("xref", "page")})
        out.append(entry)
    return normalize_toc_levels(out, base=level_shift)


def normalize_toc_levels(toc: list, base: int = 0) -> list:
    """Make levels valid for ``set_toc`` (start at ``base + 1``, never jump by more than one)."""
    prev = base
    for row in toc:
        lvl = max(base + 1, min(int(row[0]), prev + 1))
        row[0] = lvl
        prev = lvl
    return toc


def safe_set_toc(doc: Any, toc: list) -> bool:
    if not toc:
        return True
    try:
        doc.set_toc(normalize_toc_levels(toc))
        return True
    except Exception:
        # fall back to plain entries (drop styling / special targets)
        try:
            doc.set_toc([[r[0], r[1], max(1, r[2]) if r[2] > 0 else 1] for r in toc])
            return True
        except Exception:
            return False


def copy_metadata(src: Any, dst: Any, *, producer: str = "ZeroFigure") -> None:
    try:
        md = {k: v for k, v in (src.metadata or {}).items() if k not in ("format", "encryption") and v}
        md["producer"] = producer
        dst.set_metadata(md)
    except Exception:
        pass


# ---------------------------------------------------------------------------- saving / validation
def needs_resource_pruning(doc: Any) -> bool:
    """True if pages share (or inherit) resource dictionaries — then a page subset would drag
    every shared image/font along, so unreferenced resources must be removed per page."""
    seen: set[int] = set()
    try:
        for i in range(doc.page_count):
            kind, val = doc.xref_get_key(doc.page_xref(i), "Resources")
            if kind == "null":
                return True  # inherited from the page tree
            if kind == "xref":
                x = int(val.split()[0])
                if x in seen:
                    return True
                seen.add(x)
    except Exception:
        return True
    return False


def prune_unreferenced(data: bytes) -> bytes:
    """Remove resources not used by each page's content (QPDF), re-serialise compactly."""
    import pikepdf
    with pikepdf.open(io.BytesIO(data)) as pdf:
        pdf.remove_unreferenced_resources()
        bio = io.BytesIO()
        pdf.save(bio, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.preserve)
        return bio.getvalue()


def doc_to_bytes(doc: Any, *, prune: bool = False) -> bytes:
    data = doc.tobytes(**SAVE_KW)
    if prune:
        try:
            pruned = prune_unreferenced(data)
            if len(pruned) < len(data):
                data = pruned
        except Exception:
            pass
    return data


def save_doc(doc: Any, path: str | os.PathLike, *, prune: bool = False, **extra: Any) -> None:
    kw = dict(SAVE_KW)
    kw.update(extra)
    if prune:
        data = doc.tobytes(**kw)
        try:
            pruned = prune_unreferenced(data)
            if len(pruned) < len(data):
                data = pruned
        except Exception:
            pass
        with open(long_path(path), "wb") as fh:
            fh.write(data)
    else:
        doc.save(long_path(path), **kw)


def validate_pdf(path: str | os.PathLike, *, expected_pages: int | None = None,
                 password: str | None = None) -> int:
    """Re-open a written PDF and check it is structurally sound. Returns the page count."""
    pymupdf = mupdf()
    try:
        doc = pymupdf.open(long_path(path), filetype="pdf")
    except Exception as exc:
        raise OperationError(f"The output could not be re-opened for validation ({short_exc(exc)}).",
                             code="validation_failed")
    try:
        if doc.needs_pass:
            if not password or not doc.authenticate(password):
                raise OperationError("The output could not be opened with the expected password.",
                                     code="validation_failed")
        if doc.is_repaired:
            raise OperationError("The written file has structural errors (validation failed).",
                                 code="validation_failed")
        n = doc.page_count
        if expected_pages is not None and n != expected_pages:
            raise OperationError(f"The output has {n} pages instead of the expected {expected_pages}.",
                                 code="validation_failed")
        if n:
            doc.load_page(0)
            doc.load_page(n - 1)
        return n
    finally:
        doc.close()


def write_validated(doc: Any, final_path: str | os.PathLike, *, expected_pages: int, prune: bool = False,
                    label: str = "", data: bytes | None = None) -> OutputFile:
    """Save ``doc`` (or pre-serialised ``data``) atomically to ``final_path`` after validation."""
    with AtomicOutput(final_path) as ao:
        if data is not None:
            with open(ao.tmp_str, "wb") as fh:
                fh.write(data)
        else:
            save_doc(doc, ao.tmp_str, prune=prune)
        n = validate_pdf(ao.tmp_str, expected_pages=expected_pages)
        final = ao.commit()
    return OutputFile(path=str(final), size=os.path.getsize(long_path(final)), label=label, pages=n)


def commit_file(src_file: str | os.PathLike, final_path: str | os.PathLike, *, expected_pages: int | None,
                password: str | None = None, label: str = "") -> OutputFile:
    """Copy an already-written scratch file to its final location atomically, validating first."""
    with AtomicOutput(final_path) as ao:
        shutil.copyfile(long_path(src_file), ao.tmp_str)
        n = validate_pdf(ao.tmp_str, expected_pages=expected_pages, password=password)
        final = ao.commit()
    return OutputFile(path=str(final), size=os.path.getsize(long_path(final)), label=label, pages=n)


def open_input(path: str | os.PathLike, password: str | None, warnings: list[str] | None = None) -> Any:
    """``open_pdf`` plus a warning when MuPDF had to repair the file while reading it."""
    doc = open_pdf(path, password)
    if warnings is not None and getattr(doc, "is_repaired", False):
        warnings.append(f"'{Path(path).name}' is damaged; it was repaired while reading. "
                        "Check the result (or run Repair PDF first).")
    return doc


# ---------------------------------------------------------------------------- naming
_PLACEHOLDER = re.compile(r"\{(name|n|start|end|title|total)(?::(0?\d{1,2}))?\}")


def format_name(pattern: str, values: dict[str, Any]) -> str:
    """Expand ``{name} {n} {start} {end} {title} {total}`` (``{n:03}`` zero-pads numbers).

    Deliberately not ``str.format`` (no attribute access on user-supplied patterns).
    """
    def repl(m: re.Match) -> str:
        key, spec = m.group(1), m.group(2)
        val = values.get(key, "")
        if spec and isinstance(val, int):
            return str(val).zfill(int(spec))
        return str(val)
    return _PLACEHOLDER.sub(repl, pattern or "")


def pike_open(path: str | os.PathLike, password: str | None = None, **kw: Any) -> Any:
    """pikepdf.open without the 'password provided but not needed' UserWarning."""
    import warnings

    import pikepdf
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="A password was provided")
        return pikepdf.open(path, password=password or "", **kw)
