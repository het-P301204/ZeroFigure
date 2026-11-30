"""OCR: add an invisible, searchable text layer to scanned PDFs or images.

Pipeline per selected page

1. skip the page if it already has text (``skip_text_pages``);
2. render it with PyMuPDF at ``dpi`` (main thread - PyMuPDF is not thread-safe);
3. in a worker thread: photometric preprocessing, deskew (projection profile), Tesseract TSV
   recognition and - if the result looks poor and ``auto_rotate`` is on - orientation detection
   (OSD, ``--psm 0``) followed by a second recognition of the re-oriented image;
4. back in the main thread every word box is mapped back to the ORIGINAL page coordinates
   (undoing deskew rotation, OSD rotation, render scale, the page's /Rotate and CropBox offset)
   and written as invisible text (render mode 3) using a GlyphLessFont-style Type0 font, with
   ``Tz`` horizontal scaling so each word covers exactly its box.

The page itself is never re-rasterised: the text layer is added as a Form XObject on top of the
untouched page content, so the appearance is identical (verified by a render comparison).
"""
from __future__ import annotations

import io
import math
import os
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zerofigure.ocr import tesseract as tz
from zerofigure.ocr.tesseract import available_languages, tesseract_info  # noqa: F401  (public API)
from zerofigure.security.paths import (AtomicOutput, long_path, same_file, validate_input_file,
                                       validate_output_path)
from zerofigure.utils.pages import format_page_list, parse_page_ranges
from zerofigure.utils.pdfio import count_signatures, file_size, mupdf, open_pdf
from zerofigure.workers.types import (FAIL, INFO, PASS, SKIP, SUCCESS, WARN, WARNING, OperationError,
                                      OperationResult, OutputFile, TaskContext)

if TYPE_CHECKING:  # heavy modules are imported lazily so the UI can import this module cheaply
    from concurrent.futures import Future

    import numpy as np
    from PIL import Image

    from zerofigure.ocr import preprocess as pp

__all__ = ["task_ocr", "available_languages", "tesseract_info", "ocr_document"]
_IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

IMAGE_EXTS = {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".tif", ".tiff", ".bmp", ".webp", ".gif"}
MIN_DPI, MAX_DPI = 70, 600
MAX_RENDER_PIXELS = 400_000_000
LOW_CONFIDENCE_FOR_OSD = 70.0     # below this mean confidence we try orientation detection
LOW_CONFIDENCE_WARNING = 50.0
COMPARE_DPI = 36
MAX_COMPARE_PAGES = 6
FONT_NAME = "FzOcr"


# ===================================================================================== text layer
def _hex_utf16(text: str) -> tuple[str, int]:
    """Hex string of 2-byte codes (CID == Unicode BMP code point) and the number of codes."""
    codes = []
    for ch in text:
        cp = ord(ch)
        if cp > 0xFFFF or 0xD800 <= cp <= 0xDFFF:
            cp = 0xFFFD
        codes.append(f"{cp:04X}")
    return "".join(codes), len(codes)


def _to_unicode_cmap() -> bytes:
    head = ("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
            "/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n"
            "1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n")
    ranges = [f"<{h:02X}00> <{h:02X}FF> <{h:02X}00>" for h in range(256) if not 0xD8 <= h <= 0xDF]
    body = []
    for i in range(0, len(ranges), 100):  # max 100 entries per block
        chunk = ranges[i:i + 100]
        body.append(f"{len(chunk)} beginbfrange\n" + "\n".join(chunk) + "\nendbfrange\n")
    tail = "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n"
    return (head + "".join(body) + tail).encode("ascii")


def _glyphless_font_program() -> bytes | None:
    """Tesseract's GlyphLessFont (``pdf.ttf``, 572 bytes) if it is installed next to tessdata."""
    try:
        t = tz.find_tesseract()
        if t is not None:
            for d in t.tessdata_dirs:
                f = d / "pdf.ttf"
                if f.is_file() and f.stat().st_size < 64 * 1024:
                    return f.read_bytes()
    except OSError:
        pass
    return None


class TextLayer:
    """Builds invisible-text pages in a private PDF which are then overlaid onto target pages."""

    def __init__(self) -> None:
        self.pymupdf = mupdf()
        self.doc = self.pymupdf.open()
        self.font_xref = self._make_font()

    def _new_stream(self, data: bytes, extra: str = "") -> int:
        doc = self.doc
        x = doc.get_new_xref()
        doc.update_object(x, "<<" + extra + ">>")
        doc.update_stream(x, data, compress=True)
        return x

    def _make_font(self) -> int:
        doc = self.doc
        to_unicode = self._new_stream(_to_unicode_cmap())
        cid_to_gid = self._new_stream(b"\x00\x01" * 65536)  # every CID -> glyph 1
        program = _glyphless_font_program()
        font_file = ""
        if program:
            ff = self._new_stream(program, f"/Length1 {len(program)}")
            font_file = f"/FontFile2 {ff} 0 R"
        fd = doc.get_new_xref()
        doc.update_object(fd, "<</Type/FontDescriptor/FontName/GlyphLessFont/Flags 5/FontBBox[0 0 500 1000]"
                              f"/ItalicAngle 0/Ascent 1000/Descent 0/CapHeight 1000/StemV 80{font_file}>>")
        cid = doc.get_new_xref()
        doc.update_object(cid, "<</Type/Font/Subtype/CIDFontType2/BaseFont/GlyphLessFont"
                               "/CIDSystemInfo<</Registry(Adobe)/Ordering(Identity)/Supplement 0>>"
                               f"/FontDescriptor {fd} 0 R/DW 500/CIDToGIDMap {cid_to_gid} 0 R>>")
        t0 = doc.get_new_xref()
        doc.update_object(t0, "<</Type/Font/Subtype/Type0/BaseFont/GlyphLessFont/Encoding/Identity-H"
                              f"/DescendantFonts[{cid} 0 R]/ToUnicode {to_unicode} 0 R>>")
        return t0

    def add_page(self, width: float, height: float, lines: list[tz.OcrLine], m: pp.Affine) -> int | None:
        """Create a layer page (unrotated page size) for ``lines`` mapped with ``m``.

        ``m`` maps OCR-image pixel coordinates to unrotated page coordinates (y down, origin at the
        CropBox top-left - the PyMuPDF convention). Returns the layer page number.
        """
        ops = content_for_lines(lines, m, height)
        if not ops:
            return None
        page = self.doc.new_page(width=width, height=height)
        cx = self._new_stream(ops)
        self.doc.xref_set_key(page.xref, "Resources", f"<</Font<</{FONT_NAME} {self.font_xref} 0 R>>>>")
        self.doc.xref_set_key(page.xref, "Contents", f"{cx} 0 R")
        return page.number

    def close(self) -> None:
        try:
            self.doc.close()
        except Exception:
            pass


def content_for_lines(lines: list[tz.OcrLine], m: pp.Affine, page_height: float) -> bytes:
    from zerofigure.ocr import preprocess as pp
    out: list[str] = []
    for line in lines:
        words = line.words
        if not words:
            continue
        heights = sorted(w.height for w in words)
        hmed = heights[len(heights) // 2]
        use_line_box = line.height <= 1.6 * hmed
        for i, w in enumerate(words):
            if use_line_box:
                top, bottom = line.top, line.top + line.height
            else:
                top, bottom = w.top, w.top + w.height
            h_px = max(1, bottom - top)
            ox, oy = pp.affine_apply(m, w.left, bottom)
            ux, uy = pp.affine_apply(m, w.left + 100.0, bottom)
            dx, dy = (ux - ox) / 100.0, (uy - oy) / 100.0
            s = math.hypot(dx, dy)
            if s <= 0:
                continue
            cs, sn = dx / s, -dy / s           # text direction in PDF space (y up)
            fs = h_px * s
            if fs < 0.5:
                continue
            hx, n = _hex_utf16(w.text)
            if n == 0:
                continue
            width_pt = max(w.width, 1) * s
            tzv = 100.0 * width_pt / (n * 0.5 * fs)
            out.append(f"/{FONT_NAME} {fs:.2f} Tf {tzv:.2f} Tz {cs:.5f} {sn:.5f} {-sn:.5f} {cs:.5f} "
                       f"{ox:.2f} {page_height - oy:.2f} Tm <{hx}> Tj")
            if i + 1 < len(words):
                gap_pt = max(0.0, (words[i + 1].left - (w.left + w.width)) * s)
                gap_tz = max(1.0, 100.0 * gap_pt / (0.5 * fs))
                out.append(f"{gap_tz:.2f} Tz <0020> Tj")
    if not out:
        return b""
    return ("BT\n3 Tr\n" + "\n".join(out) + "\nET\n").encode("ascii")


def overlay_rect(page) -> Any:
    """Target rectangle for ``show_pdf_page`` covering the page's CropBox in *unrotated* space.

    PyMuPDF's ``transformation_matrix`` ignores the CropBox offset on rotated pages; computing the
    rectangle from the CropBox in PDF coordinates makes the overlay land correctly in all cases.
    """
    pymupdf = mupdf()
    w, h = page.cropbox.width, page.cropbox.height
    cbp = page.cropbox_position
    mbh = page.mediabox_size.y
    pdf_rect = pymupdf.Rect(cbp.x, mbh - cbp.y - h, cbp.x + w, mbh - cbp.y)
    return pdf_rect * page.transformation_matrix


# ======================================================================================= helpers
def _matrix_tuple(m) -> pp.Affine:
    return (m.a, m.b, m.c, m.d, m.e, m.f)


@dataclass
class PageResult:
    pno: int
    lines: list[tz.OcrLine] = field(default_factory=list)
    back: pp.Affine = _IDENTITY          # OCR image px -> rendered pixmap px
    skew: float = 0.0
    rotation: int = 0
    words: int = 0
    mean_conf: float = 0.0
    seconds: float = 0.0
    error: str | None = None
    osd_failed: bool = False


def _looks_vertical(lines: list[tz.OcrLine]) -> bool:
    """True when most multi-letter words are taller than wide, i.e. the text runs vertically.

    Tesseract can read 90°-rotated text without being told, but then reports tall, narrow word
    boxes; a horizontal text layer built from those would be useless for selection, so such pages
    go through orientation detection.
    """
    tall = wide = 0
    for ln in lines:
        for w in ln.words:
            if len(w.text) < 3:
                continue
            if w.height > 1.2 * w.width:
                tall += 1
            else:
                wide += 1
    return tall >= 3 and tall > 2 * wide


def _stats(lines: list[tz.OcrLine]) -> tuple[int, float, float]:
    """(word count, mean confidence, score). Vertical text is penalised so upright wins."""
    confs = [w.conf for ln in lines for w in ln.words]
    if not confs:
        return 0, 0.0, 0.0
    score = float(sum(confs)) * (0.25 if _looks_vertical(lines) else 1.0)
    return len(confs), float(sum(confs) / len(confs)), score


@dataclass
class _JobConfig:
    tess: tz.Tesseract
    tessdata: str               # CLI-safe tessdata folder
    langs: list[str]
    dpi: int
    opts: pp.PreprocessOptions
    deskew: bool
    auto_rotate: bool
    work_dir: Path
    work_dir_cli: str | None    # CLI-safe spelling of work_dir; None -> pipe images via stdin/stdout


class _TempImage:
    """The image handed to Tesseract: a temp PNG with a generated name, or PNG bytes (pipe mode)."""

    def __init__(self, img: Image.Image, cfg: _JobConfig) -> None:
        self.path: Path | None = None
        self.arg: str | bytes
        self.out_base: str | None = None
        if cfg.work_dir_cli is not None:
            name = f"ocr-{uuid.uuid4().hex}"
            self.path = cfg.work_dir / f"{name}.png"
            img.save(self.path, format="PNG", compress_level=1, dpi=(cfg.dpi, cfg.dpi))
            self.arg = os.path.join(cfg.work_dir_cli, f"{name}.png")
            self.out_base = os.path.join(cfg.work_dir_cli, name)
        else:
            buf = io.BytesIO()
            img.save(buf, format="PNG", compress_level=1, dpi=(cfg.dpi, cfg.dpi))
            self.arg = buf.getvalue()

    def __enter__(self) -> "_TempImage":
        return self

    def __exit__(self, *exc) -> None:
        if self.path is not None:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass


def _recognize(img: Image.Image, cfg: _JobConfig) -> list[tz.OcrLine]:
    with _TempImage(img, cfg) as ti:
        return tz.recognize(cfg.tess, ti.arg, ti.out_base, cfg.tessdata, cfg.langs, cfg.dpi)


def _process_image(pno: int, img: Image.Image, cfg: _JobConfig) -> PageResult:
    """Worker-thread part: preprocessing, deskew, OCR, optional OSD retry."""
    from zerofigure.ocr import preprocess as pp
    t0 = time.perf_counter()
    res = PageResult(pno=pno)
    try:
        prep = pp.apply_filters(img, cfg.opts).image
        del img
        skew = pp.estimate_skew(prep) if cfg.deskew else 0.0
        work, back = pp.rotate_image(prep, -skew) if skew else (prep, pp.IDENTITY)
        lines = _recognize(work, cfg)
        del work
        n, mean, score = _stats(lines)
        rotation = 0
        if cfg.auto_rotate and (n == 0 or mean < LOW_CONFIDENCE_FOR_OSD or _looks_vertical(lines)):
            with _TempImage(prep, cfg) as ti:
                osd = tz.detect_orientation(cfg.tess, ti.arg, cfg.tessdata, cfg.dpi)
            if osd is None:
                res.osd_failed = True
            elif osd[0] != 0 and osd[1] >= tz.ROTATE_CONFIDENCE_THRESHOLD:
                upright, rback = pp.rotate_image(prep, -osd[0])  # OSD gives clockwise degrees
                skew2 = pp.estimate_skew(upright) if cfg.deskew else 0.0
                work2, back2 = pp.rotate_image(upright, -skew2) if skew2 else (upright, pp.IDENTITY)
                lines2 = _recognize(work2, cfg)
                n2, mean2, score2 = _stats(lines2)
                if score2 > score:
                    lines, back, skew, rotation = lines2, pp.affine_mul(back2, rback), skew2, osd[0]
                    n, mean = n2, mean2
        res.lines, res.back, res.skew, res.rotation = lines, back, skew, rotation
        res.words, res.mean_conf = n, mean
    except OperationError as exc:
        res.error = exc.message
    except Exception as exc:  # unexpected per-page failure: report, keep going
        res.error = f"{type(exc).__name__}: {str(exc)[:160]}"
    res.seconds = time.perf_counter() - t0
    return res


def _page_text(lines: list[tz.OcrLine]) -> str:
    parts: list[str] = []
    prev_block = None
    for ln in lines:
        key = (ln.block, ln.par)
        if prev_block is not None and key != prev_block:
            parts.append("")
        parts.append(" ".join(w.text for w in ln.words))
        prev_block = key
    return "\n".join(parts).strip()


def _has_text(page) -> bool:
    try:
        return bool(page.get_text("text").strip())
    except Exception:
        return False


def _render_gray(page, dpi: float) -> np.ndarray:
    import numpy as np
    pymupdf = mupdf()
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy()


def _check_pixels(page, dpi: int) -> None:
    w_px = page.rect.width * dpi / 72.0
    h_px = page.rect.height * dpi / 72.0
    if w_px * h_px > MAX_RENDER_PIXELS:
        max_dpi = int(72.0 * math.sqrt(MAX_RENDER_PIXELS / max(1.0, page.rect.width * page.rect.height)))
        raise OperationError(f"Page {page.number + 1} is too large to process at {dpi} dpi "
                             f"({w_px * h_px / 1e6:.0f} megapixels). Use {max(MIN_DPI, max_dpi)} dpi or less.",
                             code="too_large")


def _worker_count(n_pages: int) -> int:
    from zerofigure.app.performance import in_lite_worker
    if in_lite_worker():
        return 1          # Lite mode: one Tesseract at a time
    cpu = os.cpu_count() or 2
    return max(1, min(4, max(1, cpu // 2), n_pages))


# ====================================================================================== the task
def task_ocr(params: dict, ctx: TaskContext) -> dict:
    return ocr_document(params, ctx).to_dict()


def ocr_document(params: dict, ctx: TaskContext) -> OperationResult:
    from concurrent.futures import ThreadPoolExecutor

    import numpy as np
    from PIL import Image

    from zerofigure.ocr import preprocess as pp
    t_start = time.perf_counter()
    pymupdf = mupdf()
    result = OperationResult(op="ocr")
    inp = params.get("input")
    password = params.get("password") or None
    is_image = Path(str(inp or "")).suffix.lower() in IMAGE_EXTS
    src = validate_input_file(inp, kind="image" if is_image else "pdf")
    out_path = validate_output_path(params.get("output"), [str(src)], ext=".pdf")
    txt_path = None
    if params.get("text_output"):
        txt_path = validate_output_path(params["text_output"], [str(src), str(out_path)], ext=".txt")
        if same_file(txt_path, out_path):
            raise OperationError("The text output must be a different file.", code="invalid_output")
    result.inputs = [str(src)]
    result.input_size = file_size(src)

    tess = tz.require_tesseract()
    langs = tz.validate_languages(params.get("languages"), tess)
    try:
        dpi = int(params.get("dpi") or 300)
    except (TypeError, ValueError):
        raise OperationError("The OCR resolution must be a number.", code="invalid_params")
    if not MIN_DPI <= dpi <= MAX_DPI:
        raise OperationError(f"The OCR resolution must be between {MIN_DPI} and {MAX_DPI} dpi.",
                             code="invalid_params")
    deskew = bool(params.get("deskew", True))
    auto_rotate = bool(params.get("auto_rotate", True))
    opts = pp.PreprocessOptions.from_params(params.get("preprocess"))
    skip_text = bool(params.get("skip_text_pages", True))

    ctx.stage("Opening document", 0.0)
    was_encrypted = False
    if is_image:
        from zerofigure.pdf_tools.convert import images_to_document
        # Scans normally carry their resolution; 72/96 dpi or none (phone photos, screenshots) is
        # treated as "native pixels at the OCR resolution" so the image is not upsampled needlessly.
        doc, _info = images_to_document([str(src)], ctx=None, default_dpi=float(dpi), min_dpi=150.0)
    else:
        doc = open_pdf(src, password)
        was_encrypted = bool(doc.metadata.get("encryption")) if doc.metadata else False
        if count_signatures(src, password) > 0 and not params.get("allow_signature_invalidation"):
            doc.close()
            raise OperationError("This PDF is digitally signed. Adding a text layer would invalidate the "
                                 "signature. Enable 'allow signature invalidation' to continue anyway.",
                                 code="signed_document")
    layer: TextLayer | None = None
    executor: ThreadPoolExecutor | None = None
    try:
        n_pages = doc.page_count
        selected = sorted(set(parse_page_ranges(params.get("pages"), n_pages)))
        for pno in selected:
            _check_pixels(doc[pno], dpi)

        if auto_rotate and not tz.has_osd(tess):
            auto_rotate = False
            result.warnings.append("Automatic rotation is unavailable (osd.traineddata is not installed).")
        need = list(langs) + (["osd"] if auto_rotate else [])
        work_dir = ctx.temp_dir()
        tessdata = tz.tessdata_arg(tz.prepare_tessdata(tess, need, work_dir))
        cfg = _JobConfig(tess, tessdata, langs, dpi, opts, deskew, auto_rotate, work_dir,
                         tz.cli_safe_path(work_dir))

        # pages to compare before/after (appearance must not change)
        sample = set(selected[:: max(1, len(selected) // MAX_COMPARE_PAGES)][:MAX_COMPARE_PAGES])
        before: dict[int, np.ndarray] = {}
        skipped: list[int] = []
        to_process: list[int] = []
        for pno in selected:
            if skip_text and _has_text(doc[pno]):
                skipped.append(pno)
            else:
                to_process.append(pno)

        layer = TextLayer()
        page_results: dict[int, PageResult] = {}
        page_texts: dict[int, str] = {}
        total = max(1, len(to_process))
        done = 0
        zoom = dpi / 72.0
        workers = _worker_count(len(to_process))
        executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="zf-ocr")
        pending: deque[tuple[int, Future]] = deque()

        def finalize(pno: int, fut: Future) -> None:
            nonlocal done
            while not fut.done():
                ctx.check()
                try:
                    fut.result(timeout=0.1)
                except Exception:
                    pass
            res: PageResult = fut.result()
            page_results[pno] = res
            done += 1
            if res.error is None and res.lines:
                page = doc[pno]
                m = pp.affine_mul(res.back, (1.0 / zoom, 0.0, 0.0, 1.0 / zoom, 0.0, 0.0))
                m = pp.affine_mul(m, _matrix_tuple(page.derotation_matrix))
                lp = layer.add_page(page.cropbox.width, page.cropbox.height, res.lines, m)
                if lp is not None:
                    page.show_pdf_page(overlay_rect(page), layer.doc, lp, overlay=True,
                                       rotate=0, keep_proportion=False)
                page_texts[pno] = _page_text(res.lines)
            ctx.progress(0.05 + 0.85 * done / total, "Recognising text",
                         f"Page {pno + 1}: {res.words} words")

        ctx.stage("Recognising text", 0.05)
        for k, pno in enumerate(to_process):
            ctx.check()
            page = doc[pno]
            if pno in sample:
                before[pno] = _render_gray(page, COMPARE_DPI)
            cs = pymupdf.csGRAY if (opts.grayscale or opts.binarize) else pymupdf.csRGB
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=cs, alpha=False, annots=False)
            img = Image.frombytes("L" if pix.n == 1 else "RGB", (pix.width, pix.height), pix.samples)
            del pix
            pending.append((pno, executor.submit(_process_image, pno, img, cfg)))
            del img
            while len(pending) > workers:
                finalize(*pending.popleft())
        while pending:
            finalize(*pending.popleft())
        executor.shutdown(wait=True)
        executor = None

        for pno in skipped:
            if pno in sample:
                before[pno] = _render_gray(doc[pno], COMPARE_DPI)

        failed = [r for r in page_results.values() if r.error]
        ok_results = [r for r in page_results.values() if not r.error]
        if to_process and not ok_results:
            raise OperationError(f"OCR failed on every page: {failed[0].error}", code="ocr_failed")

        # ------------------------------------------------------------------------------ save
        ctx.stage("Saving", 0.9)
        with AtomicOutput(out_path) as ao:
            save_kw: dict[str, Any] = {"garbage": 1, "deflate": True}
            if was_encrypted:
                save_kw["encryption"] = pymupdf.PDF_ENCRYPT_KEEP
            doc.save(ao.tmp_str, **save_kw)
            ctx.stage("Verifying", 0.94)
            _verify(result, ao.tmp_str, password if was_encrypted else None, n_pages, page_results,
                    before, ctx)
            if result.verification_failed:
                result.status = "failed"
                result.message = "OCR output failed verification; no file was written."
                return result
            final = ao.commit()
        out_size = file_size(final)
        result.outputs.append(OutputFile(str(final), out_size, "Searchable PDF", n_pages))
        result.output_size = out_size

        # ------------------------------------------------------------------------- text file
        if txt_path is not None:
            chunks = []
            for pno in selected:
                if pno in page_texts:
                    chunks.append(page_texts[pno])
                elif pno in skipped:
                    chunks.append(doc[pno].get_text("text", sort=True).strip())
                else:
                    chunks.append("")
            text = "\n\f".join(chunks) + "\n"
            with AtomicOutput(txt_path) as ta:
                with open(ta.tmp_str, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(text)
                with open(ta.tmp_str, "r", encoding="utf-8", newline="\n") as fh:
                    if fh.read() != text:
                        raise OperationError("The text file could not be verified.", code="verify_failed")
                tfinal = ta.commit()
            result.outputs.append(OutputFile(str(tfinal), file_size(tfinal), "Recognised text", None))

        # --------------------------------------------------------------------------- details
        per_page = []
        for pno in to_process:
            r = page_results.get(pno)
            if r is None:
                continue
            entry = {"page": pno + 1, "words": r.words, "mean_confidence": round(r.mean_conf, 1),
                     "rotation": r.rotation, "skew": round(r.skew, 2), "seconds": round(r.seconds, 2)}
            if r.error:
                entry["error"] = r.error
            per_page.append(entry)
        total_words = sum(r.words for r in ok_results)
        mean_conf = (sum(r.mean_conf * r.words for r in ok_results) / total_words) if total_words else 0.0
        result.details = {
            "pages_processed": len(ok_results),
            "pages_skipped": len(skipped),
            "skipped_pages": [p + 1 for p in skipped],
            "failed_pages": [r.pno + 1 for r in failed],
            "per_page": per_page,
            "mean_confidence": round(mean_conf, 1),
            "words": total_words,
            "languages": langs,
            "dpi": dpi,
            "deskew": deskew,
            "auto_rotate": auto_rotate,
            "preprocess": {"grayscale": opts.grayscale, "contrast": opts.contrast, "denoise": opts.denoise,
                           "binarize": opts.binarize},
            "engine": {"name": "tesseract", "version": tess.version},
            "threads": workers,
            "encryption_preserved": was_encrypted,
            "source": "image" if is_image else "pdf",
        }

        # ---------------------------------------------------------------- status & warnings
        if failed:
            result.warnings.append(f"OCR failed on page(s) {format_page_list([r.pno for r in failed])}: "
                                   f"{failed[0].error}")
        empty = [r.pno for r in ok_results if r.words == 0]
        if empty:
            result.warnings.append(f"No text was recognised on page(s) {format_page_list(empty)}.")
        rotated = [r.pno for r in ok_results if r.rotation]
        if rotated:
            result.warnings.append(f"Page(s) {format_page_list(rotated)} appear to be rotated; the text layer "
                                   "follows the page. Use Organize to turn them upright.")
        if total_words and mean_conf < LOW_CONFIDENCE_WARNING:
            result.warnings.append(f"Recognition confidence is low ({mean_conf:.0f}%). Check the language "
                                   "selection or try a higher resolution.")
        if not to_process:
            result.warnings.append("All selected pages already contain text; no OCR was necessary.")
        if was_encrypted:
            result.add_check("Password protection", INFO, "The output keeps the original password protection.")
        result.status = WARNING if (failed or empty or not to_process or
                                    (total_words and mean_conf < LOW_CONFIDENCE_WARNING)) else SUCCESS
        if to_process:
            result.message = (f"Recognised {total_words:,} words on {len(ok_results)} page"
                              f"{'s' if len(ok_results) != 1 else ''} (mean confidence {mean_conf:.0f}%).")
        else:
            result.message = "No pages needed OCR; the document already contains text."
        if skipped and to_process:
            result.message += f" {len(skipped)} page{'s' if len(skipped) != 1 else ''} already had text."
        ctx.progress(1.0, "Done", force=True)
        result.duration = round(time.perf_counter() - t_start, 3)
        return result
    finally:
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
        if layer is not None:
            layer.close()
        doc.close()


def _verify(result: OperationResult, path: str, password: str | None, n_pages: int,
            page_results: dict[int, PageResult], before: dict[int, np.ndarray], ctx: TaskContext) -> None:
    import numpy as np
    pymupdf = mupdf()
    try:
        out = pymupdf.open(long_path(path), filetype="pdf")
        if out.needs_pass and not out.authenticate(password or ""):
            result.add_check("Output opens", FAIL, "The output could not be opened with the original password.")
            out.close()
            return
    except Exception as exc:
        result.add_check("Output opens", FAIL, f"The output could not be opened: {str(exc)[:120]}")
        return
    try:
        result.add_check("Output opens", PASS, "The searchable PDF opens correctly.")
        if out.page_count == n_pages:
            result.add_check("Page count", PASS, f"{n_pages} page(s), unchanged.")
        else:
            result.add_check("Page count", FAIL, f"Expected {n_pages} pages, found {out.page_count}.")
            return
        # text layer present and extractable
        expected = found = 0
        for pno, r in page_results.items():
            ctx.check()
            if r.error or not r.words:
                continue
            want = [w.text for ln in r.lines for w in ln.words]
            have = {w[4] for w in out[pno].get_text("words")}
            expected += len(want)
            found += sum(1 for w in want if w in have)
        if expected:
            ratio = found / expected
            status = PASS if ratio >= 0.95 else (WARN if ratio >= 0.6 else FAIL)
            result.add_check("Text layer", status, f"{found} of {expected} recognised words are searchable "
                                                   f"in the output ({ratio:.0%}).")
        else:
            result.add_check("Text layer", SKIP, "No words were recognised, so no text layer was added.")
        # appearance unchanged
        worst = 0.0
        compared = 0
        for pno, ref in before.items():
            ctx.check()
            img = _render_gray(out[pno], COMPARE_DPI)
            if img.shape != ref.shape:
                worst = 255.0
                break
            diff = float(np.abs(img.astype(np.int16) - ref.astype(np.int16)).mean())
            worst = max(worst, diff)
            compared += 1
        if compared == 0 and not before:
            result.add_check("Appearance unchanged", SKIP, "No pages were compared.")
        elif worst <= 0.5:
            result.add_check("Appearance unchanged", PASS,
                             f"{compared} page(s) render identically to the original (invisible text layer).")
        else:
            result.add_check("Appearance unchanged", FAIL,
                             f"Rendered pages differ from the original (mean difference {worst:.2f}).")
        result.add_check("Original untouched", INFO, "The original file was not modified.")
    finally:
        out.close()
