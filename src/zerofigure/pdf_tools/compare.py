"""Compare two PDFs: page count/size, per-page text diff, per-page visual SSIM with optional
difference-highlight PNGs, and a structural comparison (fonts, images, annotations, bookmarks, links).

"Visually similar" (SSIM of rendered pages) and "content identical" (same extracted text and same
structure) are reported separately - a recompressed copy is usually visually similar but not
byte-identical, while re-typeset text can look alike yet differ in content.
"""
from __future__ import annotations

import difflib
import hashlib
import os
import re
from pathlib import Path
from typing import Any

import numpy as np

from zerofigure.pdf_tools._common import plural
from zerofigure.security.paths import confine, long_path, unique_path, validate_input_file
from zerofigure.utils.pdfio import file_size, mupdf, open_pdf
from zerofigure.workers.types import INFO, PASS, SUCCESS, WARN, WARNING, OperationError, OperationResult, TaskContext

OP = "compare"
MAX_DIFF_OPS = 40
MAX_DIFF_TEXT = 200
VISUAL_IDENTICAL = 0.999
VISUAL_SIMILAR = 0.98
_SUBSET = re.compile(r"^[A-Z]{6}\+")


# ---------------------------------------------------------------------------------------- SSIM
def _box_mean(x: np.ndarray, r: int) -> np.ndarray:
    """Mean over (2r+1)^2 windows for every pixel whose window lies fully inside (valid region)."""
    k = 2 * r + 1
    c = np.cumsum(np.cumsum(np.pad(x, ((1, 0), (1, 0))), axis=0), axis=1)
    s = c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]
    return s / float(k * k)


def ssim(a: np.ndarray, b: np.ndarray, data_range: float = 255.0, radius: int = 3) -> float:
    """Mean structural similarity (Wang et al. 2004) with a uniform 7x7 window, grayscale arrays."""
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    if a.shape != b.shape:
        raise ValueError("SSIM needs arrays of the same shape")
    if min(a.shape) < 2 * radius + 1:
        return 1.0 if np.array_equal(a, b) else float(1.0 - np.abs(a - b).mean() / data_range)
    c1 = (0.01 * data_range) ** 2
    c2 = (0.03 * data_range) ** 2
    n = (2 * radius + 1) ** 2
    cov_norm = n / (n - 1.0)  # sample covariance like scikit-image
    mu_a, mu_b = _box_mean(a, radius), _box_mean(b, radius)
    vaa = cov_norm * (_box_mean(a * a, radius) - mu_a * mu_a)
    vbb = cov_norm * (_box_mean(b * b, radius) - mu_b * mu_b)
    vab = cov_norm * (_box_mean(a * b, radius) - mu_a * mu_b)
    num = (2 * mu_a * mu_b + c1) * (2 * vab + c2)
    den = (mu_a * mu_a + mu_b * mu_b + c1) * (vaa + vbb + c2)
    return float(np.clip((num / den).mean(), -1.0, 1.0))


# ---------------------------------------------------------------------------------------- helpers
def _render_gray(page: Any, dpi: int) -> np.ndarray:
    pymupdf = mupdf()
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, : pix.width].copy()


def _resize(arr: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    from PIL import Image
    img = Image.fromarray(arr)
    return np.asarray(img.resize((shape[1], shape[0]), Image.BILINEAR))


def _write_diff_png(a: np.ndarray, b: np.ndarray, path: Path) -> int:
    """Faded page A with differing pixels (|A-B| > 32, slightly dilated) in red. Returns #pixels."""
    from PIL import Image
    diff = np.abs(a.astype(np.int16) - b.astype(np.int16)) > 32
    count = int(diff.sum())
    mask = diff.copy()
    for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1)):
        mask |= np.roll(np.roll(diff, dy, axis=0), dx, axis=1)
    base = (a.astype(np.float32) * 0.35 + 255 * 0.65).astype(np.uint8)
    rgb = np.stack([base, base, base], axis=-1)
    rgb[mask] = (230, 30, 30)
    Image.fromarray(rgb, "RGB").save(long_path(path), "PNG", optimize=False)
    return count


def _norm_text(t: str) -> str:
    return " ".join(t.split())


def _text_diff(ta: str, tb: str) -> tuple[float, list[tuple[str, str]], bool]:
    if _norm_text(ta) == _norm_text(tb):
        return 1.0, [], True
    wa, wb = ta.split(), tb.split()
    if len(wa) + len(wb) <= 20000:
        ratio = difflib.SequenceMatcher(None, wa, wb, autojunk=False).ratio()
    else:
        ratio = difflib.SequenceMatcher(None, wa, wb).quick_ratio()
    la = [ln.strip() for ln in ta.splitlines() if ln.strip()]
    lb = [ln.strip() for ln in tb.splitlines() if ln.strip()]
    ops: list[tuple[str, str]] = []
    total = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, la, lb, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        for ln in la[i1:i2]:
            total += 1
            if len(ops) < MAX_DIFF_OPS:
                ops.append(("-", ln[:MAX_DIFF_TEXT]))
        for ln in lb[j1:j2]:
            total += 1
            if len(ops) < MAX_DIFF_OPS:
                ops.append(("+", ln[:MAX_DIFF_TEXT]))
    if total > len(ops):
        ops.append(("…", f"{total - len(ops)} more changed lines not shown"))
    return round(ratio, 4), ops, False


def _structure(doc: Any, max_pages: int) -> dict:
    pymupdf = mupdf()
    fonts: set[str] = set()
    images: set[int] = set()
    annots = 0
    links: list[tuple] = []
    for i in range(doc.page_count):
        for f in doc.get_page_fonts(i):
            fonts.add(_SUBSET.sub("", f[3] or ""))
        for im in doc.get_page_images(i):
            images.add(im[0])
        page = doc.load_page(i)
        annots += sum(1 for _x, t, _id in page.annot_xrefs() if t != pymupdf.PDF_ANNOT_LINK)
        if i < max_pages:
            for lnk in page.get_links():
                links.append((i, lnk.get("kind"), lnk.get("uri") or lnk.get("file") or lnk.get("page")))
    toc = [(lvl, title, page) for lvl, title, page in doc.get_toc(simple=True)]
    return {"fonts": sorted(f for f in fonts if f), "images": len(images), "annots": annots, "toc": toc,
            "links": links}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(long_path(path), "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _int_param(params: dict, key: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(params.get(key) if params.get(key) is not None else default)
    except (TypeError, ValueError):
        raise OperationError(f"'{key}' must be a whole number.", code="invalid_input")
    return max(lo, min(hi, v))


# ---------------------------------------------------------------------------------------- task
def task_compare(params: dict, ctx: TaskContext) -> dict:
    pa = validate_input_file(params.get("a"), kind="pdf")
    pb = validate_input_file(params.get("b"), kind="pdf")
    dpi = _int_param(params, "dpi", 72, 18, 300)
    max_pages = _int_param(params, "max_pages", 50, 1, 5000)
    diff_dir = params.get("diff_dir") or None
    if diff_dir:
        diff_dir = Path(os.path.abspath(str(diff_dir)))
        try:
            diff_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise OperationError(f"Cannot create the folder for difference images: {exc.strerror or exc}",
                                 code="invalid_output")
    result = OperationResult(op=OP, inputs=[str(pa), str(pb)], input_size=file_size(pa) + file_size(pb))
    ctx.stage("Opening documents", 0.0)
    da = open_pdf(pa, params.get("password_a") or None)
    db = None
    try:
        db = open_pdf(pb, params.get("password_b") or None)
        na, nb = da.page_count, db.page_count
        sizes = [file_size(pa), file_size(pb)]
        same_bytes = sizes[0] == sizes[1] and _sha256(pa) == _sha256(pb)
        n = max(na, nb)
        compared = min(n, max_pages)
        if n > max_pages:
            result.warnings.append(f"Only the first {max_pages} of {n} pages were compared.")
        text_pages, visual_pages = [], []
        text_identical = na == nb
        size_mismatch = []
        min_ssim = 1.0
        diff_pages_visual = []
        stem = f"{pa.stem}_vs_{pb.stem}"
        for i in range(compared):
            ctx.check()
            ctx.progress(0.05 + 0.8 * i / max(1, compared), "Comparing pages", f"Page {i + 1} of {compared}")
            page_a = da.load_page(i) if i < na else None
            page_b = db.load_page(i) if i < nb else None
            ta = page_a.get_text("text") if page_a is not None else ""
            tb = page_b.get_text("text") if page_b is not None else ""
            ratio, ops, same = _text_diff(ta, tb)
            if page_a is None or page_b is None:
                same = False
                ratio = 0.0 if (ta or tb) else ratio
            if not same:
                text_identical = False
            text_pages.append({"page": i + 1, "ratio": ratio, "identical": same, "diff": ops})
            entry: dict[str, Any] = {"page": i + 1, "ssim": None, "diff_png": None}
            if page_a is not None and page_b is not None:
                ra, rb = page_a.rect, page_b.rect
                if abs(ra.width - rb.width) > 1 or abs(ra.height - rb.height) > 1:
                    size_mismatch.append(i + 1)
                ga = _render_gray(page_a, dpi)
                gb = _render_gray(page_b, dpi)
                if gb.shape != ga.shape:
                    gb = _resize(gb, ga.shape)
                score = ssim(ga, gb)
                entry["ssim"] = round(score, 5)
                min_ssim = min(min_ssim, score)
                differs = score < 0.99999 or not np.array_equal(ga, gb)
                if differs and score < VISUAL_IDENTICAL:
                    diff_pages_visual.append(i + 1)
                if differs and diff_dir is not None:
                    target = unique_path(confine(diff_dir, f"{stem}_page{i + 1}.png"))
                    px = _write_diff_png(ga, gb, target)
                    if px:
                        entry["diff_png"] = str(target)
                        entry["changed_pixels"] = px
                    else:
                        try:
                            os.remove(long_path(target))
                        except OSError:
                            pass
            else:
                min_ssim = 0.0
                diff_pages_visual.append(i + 1)
            visual_pages.append(entry)

        ctx.progress(0.88, "Comparing structure")
        sa, sb = _structure(da, max_pages), _structure(db, max_pages)
    finally:
        da.close()
        if db is not None:
            db.close()

    bookmarks_equal = sa["toc"] == sb["toc"]
    links_equal = sa["links"] == sb["links"]
    structure = {"fonts_a": sa["fonts"], "fonts_b": sb["fonts"], "images_a": sa["images"], "images_b": sb["images"],
                 "annots_a": sa["annots"], "annots_b": sb["annots"], "bookmarks_equal": bookmarks_equal,
                 "links_equal": links_equal, "fonts_equal": sa["fonts"] == sb["fonts"]}
    structure_equal = (bookmarks_equal and links_equal and sa["fonts"] == sb["fonts"]
                       and sa["annots"] == sb["annots"] and sa["images"] == sb["images"])
    text_changed = [p["page"] for p in text_pages if not p["identical"]]
    visually_identical = na == nb and not diff_pages_visual and min_ssim >= VISUAL_IDENTICAL
    visually_similar = na == nb and min_ssim >= VISUAL_SIMILAR
    content_identical = text_identical and na == nb

    if same_bytes:
        verdict = "Byte-identical files."
    elif content_identical and visually_identical:
        verdict = ("Content identical and visually indistinguishable at "
                   f"{dpi} dpi (the files differ only internally" +
                   ("" if structure_equal else ", with structural differences") + ").")
    elif content_identical and visually_similar:
        verdict = (f"Content identical (same text); visually similar but not identical (lowest SSIM "
                   f"{min_ssim:.4f}) - typical of recompressed images.")
    elif content_identical:
        verdict = (f"Same text, but visible differences on {plural(len(diff_pages_visual), 'page')} "
                   f"(lowest SSIM {min_ssim:.3f}).")
    elif visually_similar:
        verdict = (f"Visually similar (lowest SSIM {min_ssim:.4f}) but the text content differs on "
                   f"{plural(len(text_changed), 'page')}.")
    else:
        parts = []
        if na != nb:
            parts.append(f"page count {na} vs {nb}")
        if text_changed:
            parts.append(f"text differs on {plural(len(text_changed), 'page')}")
        if diff_pages_visual:
            parts.append(f"visual differences on {plural(len(diff_pages_visual), 'page')}")
        verdict = "Different: " + ", ".join(parts) + "."

    result.details = {
        "pages": [na, nb], "sizes": sizes,
        "text": {"identical": content_identical, "pages": text_pages, "changed_pages": text_changed},
        "visual": {"pages": visual_pages, "min_ssim": round(min_ssim, 5), "similar": visually_similar,
                   "identical": visually_identical, "dpi": dpi, "changed_pages": diff_pages_visual},
        "structure": structure, "identical_bytes": same_bytes, "verdict": verdict,
        "compared_pages": compared, "page_size_mismatch": size_mismatch,
    }
    result.add_check("Text comparison", PASS if content_identical else INFO,
                     "Identical" if content_identical else f"Differs on {plural(len(text_changed), 'page')}")
    result.add_check("Visual comparison", PASS if visually_similar else INFO, f"Lowest SSIM {min_ssim:.4f} at {dpi} dpi")
    result.add_check("Structure", PASS if structure_equal else INFO,
                     "Same fonts, images, annotations, bookmarks and links" if structure_equal else "Differences found")
    if size_mismatch:
        result.add_check("Page sizes", WARN, f"Different page sizes on {plural(len(size_mismatch), 'page')}")
    result.status = WARNING if result.warnings else SUCCESS
    result.message = verdict
    ctx.progress(1.0, "Done")
    return result.to_dict()
