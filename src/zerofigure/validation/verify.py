"""Quality-verification (QA) engine comparing an optimised PDF with its original.

``verify_documents`` returns a list of :class:`Check`.  Any ``FAIL`` means the output must not
be delivered.  For lossless processing the proof of losslessness is *exact* equality of the
extracted text and of the decoded pixel data of every drawn image (plus soft masks); rendered
SSIM is an additional visual check, never the proof.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

import numpy as np

from zerofigure.security.paths import long_path
from zerofigure.utils.pdfio import mupdf, open_pdf
from zerofigure.validation.ssim import ssim
from zerofigure.workers.types import FAIL, INFO, PASS, SKIP, WARN, Check, TaskContext

SSIM_WARN = 0.97
SSIM_FAIL = 0.85
SSIM_LOSSLESS = 0.999
_SUBSET = re.compile(r"^[A-Z]{6}\+")

LEVELS = {
    "quick": {"max_pages": 3, "dpis": (50,)},
    "standard": {"max_pages": 10, "dpis": (72,)},
    "thorough": {"max_pages": 200, "dpis": (72, 150)},
}


def _pages_for(level: str, n: int) -> list[int]:
    if n <= 0:
        return []
    if level == "quick":
        return sorted({0, n // 2, n - 1})
    cap = LEVELS.get(level, LEVELS["standard"])["max_pages"]
    if n <= cap:
        return list(range(n))
    return sorted({round(i * (n - 1) / (cap - 1)) for i in range(cap)})


def _page_list(pages: list[int], limit: int = 6) -> str:
    s = ", ".join(str(p + 1) for p in pages[:limit])
    return s + (f" (+{len(pages) - limit} more)" if len(pages) > limit else "")


def _r(v: float, nd: int = 1) -> float:
    return round(float(v), nd)


def _rect(r: Any, nd: int = 1) -> tuple:
    return tuple(_r(x, nd) for x in r)


# --------------------------------------------------------------------------- per-aspect helpers
def _image_sigs(doc: Any, page: Any, lossless: bool, cache: dict[int, Any]) -> list[tuple]:
    pymupdf = mupdf()
    info = page.get_image_info(hashes=lossless)
    if not lossless:
        return sorted((_rect(i["bbox"]), int(i["width"]), int(i["height"])) for i in info)
    smask_by_digest: dict[bytes, Any] = {}
    try:
        for item in page.get_images(full=True):
            xref, smask = item[0], item[1]
            if not smask:
                continue
            if xref not in cache:
                try:
                    cache[xref] = pymupdf.Pixmap(doc, xref).digest
                except Exception:
                    cache[xref] = None
            if smask not in cache:
                try:
                    cache[smask] = pymupdf.Pixmap(doc, smask).digest
                except Exception:
                    cache[smask] = None
            if cache[xref] is not None:
                smask_by_digest[cache[xref]] = cache[smask]
    except Exception:
        pass
    return sorted((int(i["width"]), int(i["height"]), bytes(i.get("digest") or b""),
                   smask_by_digest.get(i.get("digest"))) for i in info)


def _links(page: Any) -> list[tuple]:
    out = []
    for lk in page.get_links():
        to = lk.get("to")
        out.append((lk.get("kind"), _rect(lk.get("from", (0, 0, 0, 0))), lk.get("uri") or "",
                    lk.get("page", -1), lk.get("file") or "", lk.get("name") or "",
                    (_r(to.x), _r(to.y)) if to is not None and hasattr(to, "x") else None))
    return sorted(out, key=repr)


def _annots(page: Any) -> list[tuple]:
    out = []
    for a in page.annots() or []:
        info = a.info or {}
        out.append((a.type[1], _rect(a.rect), info.get("content", ""), info.get("title", "")))
    return sorted(out, key=repr)


def _widgets(page: Any) -> list[tuple]:
    out = []
    for w in page.widgets() or []:
        out.append((w.field_name or "", w.field_type_string or "", str(w.field_value)))
    return out


def _fonts(page: Any) -> tuple[set[str], set[str]]:
    emb, other = set(), set()
    for f in page.get_fonts(full=True):
        name = _SUBSET.sub("", str(f[3] or f[4] or ""))
        (emb if f[1] not in ("n/a", "") else other).add(name)
    return emb, other


def _used_font_names(page: Any) -> set[str]:
    names: set[str] = set()
    try:
        for block in page.get_text("dict").get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    names.add(_SUBSET.sub("", str(span.get("font", ""))))
    except Exception:
        pass
    return names


def _render(page: Any, dpi: int) -> np.ndarray:
    pymupdf = mupdf()
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False, annots=True)
    arr = np.frombuffer(pix.samples, dtype=np.uint8)
    return arr.reshape(pix.height, pix.stride)[:, : pix.width]


def _struct_summary(pdf: Any) -> dict[str, Any]:
    import pikepdf

    root = pdf.Root
    tree = root.get("/StructTreeRoot")
    mark = root.get("/MarkInfo")
    marked = bool(mark.get("/Marked")) if isinstance(mark, pikepdf.Dictionary) else False
    lang = str(root.get("/Lang")) if root.get("/Lang") is not None else ""
    elems = 0
    if isinstance(tree, pikepdf.Dictionary):
        stack, seen = [tree.get("/K")], set()
        while stack and elems < 500_000:
            k = stack.pop()
            if k is None:
                continue
            if isinstance(k, pikepdf.Array):
                stack.extend(list(k))
            elif isinstance(k, pikepdf.Dictionary):
                if k.is_indirect:
                    if k.objgen in seen:
                        continue
                    seen.add(k.objgen)
                if k.get("/S") is not None and k.get("/Type") in (None, pikepdf.Name.StructElem):
                    elems += 1
                    stack.append(k.get("/K"))
    return {"tagged": isinstance(tree, pikepdf.Dictionary), "marked": marked, "lang": lang, "elements": elems,
            "parent_tree": isinstance(tree, pikepdf.Dictionary) and tree.get("/ParentTree") is not None}


def _docinfo(pdf: Any) -> dict[str, str]:
    out = {}
    try:
        info = pdf.trailer.get("/Info")
        if info is not None:
            for k, v in info.items():
                try:
                    out[str(k)] = str(v)
                except Exception:
                    out[str(k)] = repr(v)
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------- main entry point
def verify_documents(original: str, output: str, *, mode: str, level: str, ctx: TaskContext | None,
                     password: str | None = None, expect_lossless: bool,
                     options: dict | None = None) -> list[Check]:
    """Compare ``output`` with ``original`` and return verification checks.

    ``options`` (optional, keyword-only extension): ``strip_metadata`` (metadata removal was
    requested), ``max_ssim_pages`` (override page cap).
    """
    import pikepdf

    pymupdf = mupdf()
    ctx = ctx or TaskContext.null()
    options = options or {}
    level = level if level in LEVELS else "standard"
    checks: list[Check] = []

    def add(name: str, status: str, detail: str = "") -> None:
        checks.append(Check(name, status, detail))

    # ---- structure ---------------------------------------------------------------
    ctx.progress(0.0, None, "Checking file structure")
    try:
        with pikepdf.open(long_path(output)) as opdf:
            problems = opdf.check_pdf_syntax()
            out_struct = _struct_summary(opdf)
            out_info = _docinfo(opdf)
            out_xmp = opdf.Root.get("/Metadata") is not None
    except Exception as exc:
        add("Structure", FAIL, f"The output cannot be parsed: {str(exc)[:160]}")
        return checks
    errors = [p for p in problems if p.startswith("ERROR")]
    if errors:
        add("Structure", FAIL, f"{len(errors)} structural error(s): {errors[0][:160]}")
        return checks
    try:
        out_doc = pymupdf.open(long_path(output), filetype="pdf")
    except Exception as exc:
        add("Structure", FAIL, f"The output cannot be opened for rendering: {str(exc)[:160]}")
        return checks
    try:
        orig_doc = open_pdf(original, password, validate=False)
    except Exception:
        out_doc.close()
        raise
    try:
        if out_doc.needs_pass:
            add("Structure", FAIL, "The output unexpectedly requires a password.")
            return checks
        if out_doc.is_repaired:
            add("Structure", FAIL, "The output needed repair to open - it is not well-formed.")
            return checks
        warn_list = [p for p in problems if not p.startswith("ERROR")]
        if warn_list:
            add("Structure", WARN, f"Valid, with {len(warn_list)} warning(s): {warn_list[0][:160]}")
        else:
            add("Structure", PASS, "Output parses cleanly with QPDF and MuPDF.")

        # ---- page count / geometry ---------------------------------------------------
        n = orig_doc.page_count
        if out_doc.page_count != n:
            add("Page count", FAIL, f"Original has {n} pages, output has {out_doc.page_count}.")
            return checks
        add("Page count", PASS, f"{n} page(s).")

        geo_bad, text_bad, img_bad, link_bad, annot_bad = [], [], [], [], []
        widgets_o, widgets_n = [], []
        fonts_o_emb, fonts_n_emb, fonts_o_other, fonts_n_other = set(), set(), set(), set()
        img_count_o = img_count_n = 0
        cache_o: dict[int, Any] = {}
        cache_n: dict[int, Any] = {}
        lossy_grow = []
        page_fonts_o: dict[int, set[str]] = {}
        for i in range(n):
            if i % 4 == 0:
                ctx.check()
                ctx.progress(0.05 + 0.55 * i / max(1, n), None, f"Comparing page {i + 1} of {n}")
            po, pn = orig_doc[i], out_doc[i]
            if (_rect(po.rect, 2) != _rect(pn.rect, 2) or po.rotation != pn.rotation
                    or _rect(po.mediabox, 2) != _rect(pn.mediabox, 2)
                    or _rect(po.cropbox, 2) != _rect(pn.cropbox, 2)):
                geo_bad.append(i)
            if po.get_text("text") != pn.get_text("text"):
                text_bad.append(i)
            so = _image_sigs(orig_doc, po, expect_lossless, cache_o)
            sn = _image_sigs(out_doc, pn, expect_lossless, cache_n)
            img_count_o += len(so)
            img_count_n += len(sn)
            if expect_lossless:
                if so != sn:
                    img_bad.append(i)
            else:
                if len(so) != len(sn) or [s[0] for s in so] != [s[0] for s in sn]:
                    img_bad.append(i)
                elif any(b[1] > a[1] or b[2] > a[2] for a, b in zip(so, sn)):
                    lossy_grow.append(i)
            if _links(po) != _links(pn):
                link_bad.append(i)
            if _annots(po) != _annots(pn):
                annot_bad.append(i)
            widgets_o.extend(_widgets(po))
            widgets_n.extend(_widgets(pn))
            eo, oo = _fonts(po)
            en, on = _fonts(pn)
            fonts_o_emb |= eo
            fonts_n_emb |= en
            fonts_o_other |= oo
            fonts_n_other |= on
            page_fonts_o[i] = eo | oo

        add("Page geometry", FAIL if geo_bad else PASS,
            f"Size or rotation changed on page(s) {_page_list(geo_bad)}." if geo_bad
            else "All page sizes, boxes and rotations are identical.")
        add("Text content", FAIL if text_bad else PASS,
            f"Extracted text differs on page(s) {_page_list(text_bad)}." if text_bad
            else "Extracted text is identical on every page.")
        if expect_lossless:
            add("Images", FAIL if img_bad else PASS,
                f"Decoded image data differs on page(s) {_page_list(img_bad)}." if img_bad
                else f"Decoded pixel data of all {img_count_o} drawn image(s) is bit-identical.")
        else:
            if img_bad:
                add("Images", FAIL, f"Image count or placement changed on page(s) {_page_list(img_bad)}.")
            elif lossy_grow:
                add("Images", FAIL, f"An image grew in resolution on page(s) {_page_list(lossy_grow)}.")
            else:
                add("Images", PASS, f"All {img_count_o} drawn image(s) present at the same positions "
                                    "(pixel data re-encoded).")
        add("Links", FAIL if link_bad else PASS,
            f"Links differ on page(s) {_page_list(link_bad)}." if link_bad else "All links are identical.")
        toc_o, toc_n = orig_doc.get_toc(simple=True), out_doc.get_toc(simple=True)
        if toc_o != toc_n:
            add("Bookmarks", FAIL, f"Bookmarks differ ({len(toc_o)} in original, {len(toc_n)} in output).")
        else:
            add("Bookmarks", PASS if toc_o else INFO,
                f"{len(toc_o)} bookmark(s) identical." if toc_o else "The document has no bookmarks.")
        add("Annotations", FAIL if annot_bad else PASS,
            f"Annotations differ on page(s) {_page_list(annot_bad)}." if annot_bad
            else "All annotations are identical.")
        if Counter(widgets_o) != Counter(widgets_n):
            add("Form fields", FAIL, f"Form fields differ ({len(widgets_o)} in original, {len(widgets_n)} in output).")
        else:
            add("Form fields", PASS if widgets_o else INFO,
                f"{len(widgets_o)} form field(s) with identical names and values." if widgets_o
                else "The document has no form fields.")

        # ---- fonts ------------------------------------------------------------------
        missing = (fonts_o_emb - fonts_n_emb) | (fonts_o_other - fonts_n_other)
        if missing:
            used: set[str] = set()
            for i, names in page_fonts_o.items():
                if names & missing:
                    used |= _used_font_names(orig_doc[i])
            if missing & used:
                add("Fonts", FAIL, "Font(s) used by text were removed: " + ", ".join(sorted(missing & used))[:200])
            else:
                add("Fonts", PASS, f"{len(fonts_n_emb)} embedded font(s) kept; {len(missing)} unused font "
                                   "reference(s) removed.")
        elif fonts_n_emb - fonts_o_emb:
            add("Fonts", WARN, "Output lists embedded fonts the original did not: "
                + ", ".join(sorted(fonts_n_emb - fonts_o_emb))[:200])
        else:
            add("Fonts", PASS if fonts_o_emb else INFO,
                f"All {len(fonts_o_emb)} embedded font(s) preserved." if fonts_o_emb
                else "No embedded fonts (standard fonts only).")

        # ---- accessibility & metadata (pikepdf view of the original) ------------------
        try:
            from zerofigure.utils.pdfio import open_pike

            with open_pike(original, password) as ipdf:
                in_struct = _struct_summary(ipdf)
                in_info = _docinfo(ipdf)
                in_xmp = ipdf.Root.get("/Metadata") is not None
        except Exception as exc:
            in_struct, in_info, in_xmp = None, {}, False
            add("Accessibility tags", SKIP, f"Original structure could not be read: {str(exc)[:120]}")
        if in_struct is not None:
            if not in_struct["tagged"] and not in_struct["marked"]:
                add("Accessibility tags", INFO, "The original is not a tagged PDF.")
            elif (in_struct["tagged"] != out_struct["tagged"] or in_struct["marked"] != out_struct["marked"]
                  or in_struct["lang"] != out_struct["lang"] or in_struct["elements"] != out_struct["elements"]
                  or in_struct["parent_tree"] != out_struct["parent_tree"]):
                add("Accessibility tags", FAIL,
                    f"Structure tree changed (elements {in_struct['elements']} → {out_struct['elements']}, "
                    f"tagged {in_struct['tagged']} → {out_struct['tagged']}).")
            else:
                add("Accessibility tags", PASS,
                    f"Structure tree preserved ({in_struct['elements']} element(s), MarkInfo and language kept).")
            if options.get("strip_metadata"):
                left = [k for k in out_info if k != "/Producer"]
                if left or out_xmp:
                    add("Metadata", FAIL, "Metadata removal was requested but metadata remains.")
                else:
                    add("Metadata", PASS, "Document information and XMP metadata removed as requested.")
            else:
                if in_info != out_info:
                    changed = sorted(set(in_info.items()) ^ set(out_info.items()))
                    add("Metadata", FAIL, f"Document information changed ({changed[0][0] if changed else ''}).")
                elif in_xmp != out_xmp:
                    add("Metadata", FAIL, "XMP metadata was lost.")
                else:
                    add("Metadata", PASS if (in_info or in_xmp) else INFO,
                        "Document information and XMP metadata preserved." if (in_info or in_xmp)
                        else "The document has no metadata.")

        # ---- rendered similarity -------------------------------------------------------
        pages = _pages_for(level, n)
        if options.get("max_ssim_pages"):
            pages = pages[: int(options["max_ssim_pages"])]
        dpis = LEVELS[level]["dpis"]
        scores: list[float] = []
        worst_page, identical = None, True
        total = len(pages) * len(dpis)
        k = 0
        for dpi in dpis:
            for i in pages:
                ctx.check()
                ctx.progress(0.62 + 0.38 * k / max(1, total), None, f"Rendering page {i + 1} at {dpi} dpi")
                k += 1
                a, b = _render(orig_doc[i], dpi), _render(out_doc[i], dpi)
                if a.shape != b.shape:
                    scores.append(0.0)
                    worst_page = i
                    identical = False
                    continue
                if not np.array_equal(a, b):
                    identical = False
                s = ssim(a, b)
                if not scores or s < min(scores):
                    worst_page = i
                scores.append(s)
        if scores:
            lo, mean = min(scores), float(np.mean(scores))
            where = f"{len(pages)} page(s) at {'/'.join(str(d) for d in dpis)} dpi"
            detail = f"min {lo:.4f}, mean {mean:.4f} over {where}"
            if identical:
                detail += "; renders are pixel-identical"
            elif worst_page is not None:
                detail += f"; lowest on page {worst_page + 1}"
            if expect_lossless:
                add("Visual similarity (SSIM)", FAIL if lo < SSIM_LOSSLESS else PASS, detail)
            elif lo < SSIM_FAIL:
                add("Visual similarity (SSIM)", FAIL, detail)
            elif lo < SSIM_WARN:
                add("Visual similarity (SSIM)", WARN, detail + " - visible differences are possible")
            else:
                add("Visual similarity (SSIM)", PASS, detail)
        ctx.progress(1.0)
        return checks
    finally:
        orig_doc.close()
        out_doc.close()


def summarize(checks: list[Check]) -> tuple[str, str]:
    """Return (worst status, one-line summary of the first problem)."""
    for status in (FAIL, WARN):
        for c in checks:
            if c.status == status:
                return status, f"{c.name}: {c.detail}"
    return PASS, "All checks passed."


__all__ = ["verify_documents", "summarize", "SSIM_WARN", "SSIM_FAIL", "SSIM_LOSSLESS"]
