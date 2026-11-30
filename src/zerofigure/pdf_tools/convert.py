"""Format conversion: images <-> PDF, PDF -> text, image extraction, office documents -> PDF.

Operations (see docs/CONTRACTS.md): ``images_to_pdf``, ``pdf_to_images``, ``pdf_to_text``,
``extract_images``, ``office_to_pdf``.  Helper used by OCR: :func:`images_to_document`.
"""
from __future__ import annotations

import hashlib
import io
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, TiffImagePlugin

from zerofigure.security.paths import (AtomicOutput, confine, long_path, safe_filename, unique_path,
                                       validate_input_file, validate_output_path)
from zerofigure.utils.pages import parse_page_ranges
from zerofigure.utils.pdfio import file_size, mupdf, open_pdf
from zerofigure.workers.types import (FAIL, INFO, PASS, SUCCESS, WARNING, OperationError,
                                      OperationResult, OutputFile, TaskContext)

IMAGE_EXTS = {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".tif", ".tiff", ".bmp", ".webp", ".gif"}
PAGE_SIZES = {  # points (portrait)
    "a4": (595.276, 841.890), "letter": (612.0, 792.0), "legal": (612.0, 1008.0),
    "a3": (841.890, 1190.551), "a5": (419.528, 595.276),
}
MAX_RENDER_PIXELS = 400_000_000   # refuse renders above ~400 megapixels
MAX_IMAGE_PIXELS = 400_000_000
DEFAULT_IMAGE_DPI = 96.0
MM = 72.0 / 25.4
OFFICE_EXTS = {".doc", ".docx", ".docm", ".dot", ".dotx", ".odt", ".ott", ".rtf", ".txt", ".wpd", ".wps",
               ".xls", ".xlsx", ".xlsm", ".xlsb", ".ods", ".ots", ".csv",
               ".ppt", ".pptx", ".pptm", ".pps", ".ppsx", ".odp", ".otp", ".odg", ".vsd", ".vsdx",
               ".pub", ".epub"}   # no .htm/.html/.xml: web formats are built around fetching remote content
OFFICE_TIMEOUT = 300.0
OFFICE_NOTICE = ("Converted with LibreOffice; layout and fonts may differ from the original application "
                 "(e.g. Microsoft Office). Please review the result.")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0


# ======================================================================================= helpers
def parse_color(value: Any, default: str | None = "#FFFFFF") -> tuple[int, int, int] | None:
    """``"#RRGGBB"`` / ``"#RGB"`` -> (r, g, b) 0..255. ``None`` -> default (may be ``None``)."""
    if value is None or value == "":
        if default is None:
            return None
        value = default
    if isinstance(value, (tuple, list)) and len(value) == 3:
        vals = [float(v) for v in value]
        if all(0 <= v <= 1 for v in vals):
            return tuple(int(round(v * 255)) for v in vals)  # type: ignore[return-value]
        return tuple(int(max(0, min(255, v))) for v in vals)  # type: ignore[return-value]
    s = str(value).strip()
    m = re.fullmatch(r"#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})", s)
    if not m:
        raise OperationError(f"'{s[:20]}' is not a valid colour (use #RRGGBB).", code="invalid_params")
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _fill_pattern(pattern: str, **fields: Any) -> str:
    def rep(m: re.Match) -> str:
        key = m.group(1)
        return str(fields[key]) if key in fields else m.group(0)
    return re.sub(r"\{(\w+)\}", rep, pattern)


def _check_render_size(page, dpi: float, *, what: str = "render") -> None:
    w_px = page.rect.width * dpi / 72.0
    h_px = page.rect.height * dpi / 72.0
    if w_px * h_px > MAX_RENDER_PIXELS:
        max_dpi = int(72.0 * math.sqrt(MAX_RENDER_PIXELS / max(1.0, page.rect.width * page.rect.height)))
        raise OperationError(
            f"Page {page.number + 1} would be {w_px * h_px / 1e6:,.0f} megapixels at {dpi:g} dpi, which is "
            f"more than this computer can safely {what}. Choose {max(1, max_dpi)} dpi or less.", code="too_large")


def _int_param(params: dict, key: str, default: int, lo: int, hi: int, label: str) -> int:
    v = params.get(key, default)
    if v is None or v == "":
        v = default
    try:
        v = int(v)
    except (TypeError, ValueError):
        raise OperationError(f"{label} must be a whole number.", code="invalid_params")
    if not lo <= v <= hi:
        raise OperationError(f"{label} must be between {lo} and {hi}.", code="invalid_params")
    return v


def _validate_out_dir(out_dir: Any) -> Path:
    if out_dir is None or str(out_dir).strip() == "" or "\x00" in str(out_dir):
        raise OperationError("No output folder was selected.", code="invalid_output")
    p = Path(str(out_dir))
    if not p.is_absolute():
        p = Path(os.path.abspath(p))
    windir = os.environ.get("WINDIR")
    if windir:
        from zerofigure.security.paths import is_within
        if is_within(p, windir):
            raise OperationError("Writing into the Windows system folder is not allowed.", code="invalid_output")
    try:
        os.makedirs(long_path(p), exist_ok=True)
    except OSError as exc:
        raise OperationError(f"Cannot create the output folder: {exc.strerror or exc}", code="invalid_output")
    if not os.path.isdir(long_path(p)):
        raise OperationError("The output location is not a folder.", code="invalid_output")
    return p


def _confined_unique(out_dir: Path, name: str) -> Path:
    return unique_path(confine(out_dir, name))


def _open_image(path: str | Path) -> Image.Image:
    name = Path(path).name
    try:
        im = Image.open(long_path(path))
    except Image.DecompressionBombError:
        raise OperationError(f"'{name}' is too large to convert safely.", code="too_large")
    except (OSError, ValueError, SyntaxError) as exc:
        raise OperationError(f"'{name}' is not a supported image ({str(exc)[:80]}).", code="invalid_image")
    w, h = im.size
    if w <= 0 or h <= 0 or w * h > MAX_IMAGE_PIXELS:
        im.close()
        raise OperationError(f"'{name}' has an unsupported size ({w}x{h} pixels).", code="too_large")
    return im


def _image_dpi(im: Image.Image, default: float, min_dpi: float = 20.0) -> tuple[float, float]:
    dpi = im.info.get("dpi")
    try:
        if dpi and len(dpi) == 2:
            dx, dy = float(dpi[0]), float(dpi[1])
            if min_dpi <= dx <= 4800 and min_dpi <= dy <= 4800:
                return dx, dy
    except (TypeError, ValueError):
        pass
    return default, default


def _to_8bit(im: Image.Image) -> Image.Image:
    """Normalise exotic modes (16-bit, float, CMYK, LAB...) to L / RGB / RGBA / LA / P / 1."""
    mode = im.mode
    if mode in ("1", "L", "RGB", "RGBA", "LA", "P"):
        return im
    if mode.startswith("I;16") or mode in ("I", "F"):
        import numpy as np
        arr = np.asarray(im, dtype=np.float64)
        if mode != "F":
            arr = arr / 257.0
        return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "L")
    if mode == "PA":
        return im.convert("RGBA")
    if mode in ("RGBX", "RGBa"):
        return im.convert("RGBA" if mode == "RGBa" else "RGB")
    if mode == "La":
        return im.convert("LA")
    return im.convert("RGB")


def _has_alpha(im: Image.Image) -> bool:
    if im.mode in ("RGBA", "LA"):
        return True
    return im.mode == "P" and "transparency" in im.info


def _flatten(im: Image.Image, bg: tuple[int, int, int]) -> Image.Image:
    gray_src = im.mode in ("LA", "L")
    rgba = im.convert("RGBA")
    base = Image.new("RGBA", rgba.size, bg + (255,))
    base.alpha_composite(rgba)
    out = base.convert("RGB")
    if gray_src and bg[0] == bg[1] == bg[2]:
        out = out.convert("L")
    return out


def _encode(im: Image.Image, jpeg_quality: int | None, lossy_source: bool) -> tuple[bytes, str]:
    buf = io.BytesIO()
    if im.mode == "1" or (jpeg_quality is None and not lossy_source):
        im.save(buf, format="PNG", compress_level=6)
        return buf.getvalue(), "png"
    q = jpeg_quality if jpeg_quality is not None else 92
    if im.mode not in ("L", "RGB"):
        im = im.convert("RGB")
    im.save(buf, format="JPEG", quality=int(q), optimize=True)
    return buf.getvalue(), "jpeg"


def _orientation(im: Image.Image) -> int:
    try:
        return int(im.getexif().get(0x0112, 1) or 1)
    except Exception:
        return 1


_EXIF_TO_INSERT_ROTATE = {1: 0, 3: 180, 6: 270, 8: 90}


def _page_geometry(img_w_pt: float, img_h_pt: float, page_size: str, orientation: str, margin: float):
    """Return (page_width, page_height, content rect tuple) in points."""
    key = (page_size or "fit").strip().lower()
    if key == "fit":
        pw, ph = img_w_pt + 2 * margin, img_h_pt + 2 * margin
    else:
        if key not in PAGE_SIZES:
            raise OperationError(f"Unknown page size '{page_size}'.", code="invalid_params")
        a, b = PAGE_SIZES[key]
        o = (orientation or "auto").lower()
        if o == "landscape" or (o == "auto" and img_w_pt > img_h_pt):
            pw, ph = b, a
        elif o in ("portrait", "auto"):
            pw, ph = a, b
        else:
            raise OperationError(f"Unknown orientation '{orientation}'.", code="invalid_params")
    content = (margin, margin, pw - margin, ph - margin)
    if content[2] - content[0] < 1 or content[3] - content[1] < 1:
        raise OperationError("The margins are larger than the page.", code="invalid_params")
    return pw, ph, content


def _place(content, iw: float, ih: float, fit: str):
    x0, y0, x1, y1 = content
    cw, ch = x1 - x0, y1 - y0
    if fit == "stretch":
        return content
    s = min(cw / iw, ch / ih) if fit == "contain" else max(cw / iw, ch / ih)
    w, h = iw * s, ih * s
    return (x0 + (cw - w) / 2, y0 + (ch - h) / 2, x0 + (cw + w) / 2, y0 + (ch + h) / 2)


def images_to_document(paths: list[str], ctx: TaskContext | None = None, *, page_size: str = "fit",
                       orientation: str = "auto", margin_mm: float = 0.0, background: Any = "#FFFFFF",
                       jpeg_quality: int | None = None, fit: str = "contain",
                       default_dpi: float = DEFAULT_IMAGE_DPI, min_dpi: float = 20.0) -> tuple[Any, dict]:
    """Build an in-memory PDF (PyMuPDF document) with one page per image / TIFF frame.

    ``default_dpi`` is used when an image has no (or an implausible, below ``min_dpi``) resolution.
    """
    pymupdf = mupdf()
    bg = parse_color(background, "#FFFFFF")
    assert bg is not None
    fit = (fit or "contain").lower()
    if fit not in ("contain", "cover", "stretch"):
        raise OperationError(f"Unknown fit mode '{fit}'.", code="invalid_params")
    try:
        margin = max(0.0, float(margin_mm or 0.0)) * MM
    except (TypeError, ValueError):
        raise OperationError("The margin must be a number.", code="invalid_params")
    if jpeg_quality is not None:
        jpeg_quality = int(jpeg_quality)
        if not 10 <= jpeg_quality <= 100:
            raise OperationError("JPEG quality must be between 10 and 100.", code="invalid_params")
    info = {"frames": 0, "jpeg_passthrough": 0, "reencoded": 0, "warnings": [], "per_input": []}
    doc = pymupdf.open()
    try:
        n = len(paths)
        for idx, path in enumerate(paths):
            if ctx is not None:
                ctx.check()
                ctx.progress(idx / max(1, n), "Adding images", Path(path).name)
            src = validate_input_file(path, kind="image")
            if src.suffix.lower() not in IMAGE_EXTS:
                raise OperationError(f"'{src.name}' is not a supported image type.", code="invalid_image")
            raw = None
            frames_added = 0
            with _open_image(src) as im:
                fmt = (im.format or "").upper()
                n_frames = int(getattr(im, "n_frames", 1) or 1)
                use_frames = range(n_frames) if fmt == "TIFF" else range(1)
                if n_frames > 1 and fmt != "TIFF":
                    info["warnings"].append(f"'{src.name}' is animated; only its first frame was used.")
                for fi in use_frames:
                    if ctx is not None:
                        ctx.check()
                    try:
                        im.seek(fi)
                        im.load()
                    except Exception as exc:
                        raise OperationError(f"'{src.name}' could not be decoded ({str(exc)[:80]}).",
                                             code="invalid_image")
                    dpi_x, dpi_y = _image_dpi(im, default_dpi, min_dpi)
                    orient = _orientation(im) if fmt in ("JPEG", "MPO", "TIFF", "WEBP", "PNG") else 1
                    passthrough = (fmt == "JPEG" and n_frames == 1 and jpeg_quality is None
                                   and im.mode in ("L", "RGB") and orient in _EXIF_TO_INSERT_ROTATE
                                   and fit != "cover")
                    rotate = 0
                    if passthrough:
                        if raw is None:
                            with open(long_path(src), "rb") as fh:
                                raw = fh.read()
                        stream = raw
                        rotate = _EXIF_TO_INSERT_ROTATE[orient]
                        w_px, h_px = im.size
                        if rotate in (90, 270):
                            w_px, h_px = h_px, w_px
                            dpi_x, dpi_y = dpi_y, dpi_x
                        frame = None
                        info["jpeg_passthrough"] += 1
                    else:
                        frame = im.copy()
                        if orient != 1:
                            frame = ImageOps.exif_transpose(frame) or frame
                            if orient in (5, 6, 7, 8):
                                dpi_x, dpi_y = dpi_y, dpi_x
                        frame = _to_8bit(frame)
                        if _has_alpha(frame):
                            frame = _flatten(frame, bg)
                        w_px, h_px = frame.size
                        stream = None
                    iw_pt, ih_pt = w_px / dpi_x * 72.0, h_px / dpi_y * 72.0
                    pw, ph, content = _page_geometry(iw_pt, ih_pt, page_size, orientation, margin)
                    if (page_size or "fit").lower() == "fit":
                        rect = content
                    else:
                        rect = _place(content, iw_pt, ih_pt, fit)
                    if frame is not None and fit == "cover" and (page_size or "fit").lower() != "fit":
                        # crop the image to the visible part of the content area
                        cx0, cy0, cx1, cy1 = content
                        rx0, ry0, rx1, ry1 = rect
                        sx, sy = w_px / (rx1 - rx0), h_px / (ry1 - ry0)
                        box = (int(round((cx0 - rx0) * sx)), int(round((cy0 - ry0) * sy)),
                               int(round((cx1 - rx0) * sx)), int(round((cy1 - ry0) * sy)))
                        box = (max(0, box[0]), max(0, box[1]), min(w_px, box[2]), min(h_px, box[3]))
                        frame = frame.crop(box)
                        rect = content
                    if frame is not None:
                        stream, _kind = _encode(frame, jpeg_quality, lossy_source=fmt in ("JPEG", "MPO"))
                        info["reencoded"] += 1
                        frame.close()
                    page = doc.new_page(width=pw, height=ph)
                    if bg != (255, 255, 255):
                        page.draw_rect(page.rect, color=None, fill=tuple(c / 255.0 for c in bg), width=0,
                                       overlay=False)
                    page.insert_image(pymupdf.Rect(*rect), stream=stream, keep_proportion=False, rotate=rotate)
                    info["frames"] += 1
                    frames_added += 1
            info["per_input"].append({"file": src.name, "pages": frames_added})
        if doc.page_count == 0:
            raise OperationError("No images could be added.", code="invalid_image")
        return doc, info
    except BaseException:
        doc.close()
        raise


# ================================================================================ images -> PDF
def task_images_to_pdf(params: dict, ctx: TaskContext) -> dict:
    t0 = time.perf_counter()
    r = OperationResult(op="images_to_pdf")
    inputs = params.get("inputs") or []
    if isinstance(inputs, str):
        inputs = [inputs]
    inputs = [str(p.get("path") if isinstance(p, dict) else p) for p in inputs]
    if not inputs:
        raise OperationError("Add at least one image.", code="invalid_input")
    out = validate_output_path(params.get("output"), inputs, ext=".pdf")
    r.inputs = list(inputs)
    r.input_size = sum(file_size(p) for p in inputs)
    jq = params.get("jpeg_quality")
    doc, info = images_to_document(
        inputs, ctx.scaled(0.0, 0.85), page_size=params.get("page_size") or "fit",
        orientation=params.get("orientation") or "auto", margin_mm=params.get("margin_mm") or 0.0,
        background=params.get("background") or "#FFFFFF", jpeg_quality=None if jq in (None, "") else int(jq),
        fit=params.get("fit") or "contain")
    try:
        ctx.stage("Saving", 0.88)
        expected = doc.page_count
        with AtomicOutput(out) as ao:
            doc.save(ao.tmp_str, garbage=3, deflate=True)
            pymupdf = mupdf()
            with pymupdf.open(ao.tmp_str) as chk:
                if chk.page_count != expected:
                    r.add_check("Page count", FAIL, f"Expected {expected} pages, found {chk.page_count}.")
                else:
                    r.add_check("Page count", PASS, f"{expected} page(s) - one per image/frame.")
                missing = [i + 1 for i in range(chk.page_count) if not chk.get_page_images(i)]
                r.add_check("Images present", FAIL if missing else PASS,
                            f"Pages without image: {missing[:10]}" if missing else "Every page contains its image.")
            if r.verification_failed:
                r.status = "failed"
                r.message = "The PDF could not be verified; no file was written."
                return r.to_dict()
            final = ao.commit()
    finally:
        doc.close()
    size = file_size(final)
    r.outputs.append(OutputFile(str(final), size, "PDF", expected))
    r.output_size = size
    r.warnings.extend(info["warnings"])
    r.details = {"pages": expected, "images": len(inputs), "frames": info["frames"],
                 "jpeg_passthrough": info["jpeg_passthrough"], "reencoded": info["reencoded"],
                 "page_size": params.get("page_size") or "fit", "per_input": info["per_input"]}
    r.status = WARNING if r.warnings else SUCCESS
    r.message = f"Created a {expected}-page PDF from {len(inputs)} image{'s' if len(inputs) != 1 else ''}."
    r.duration = round(time.perf_counter() - t0, 3)
    ctx.progress(1.0, "Done", force=True)
    return r.to_dict()


# ================================================================================ PDF -> images
def task_pdf_to_images(params: dict, ctx: TaskContext) -> dict:
    t0 = time.perf_counter()
    pymupdf = mupdf()
    r = OperationResult(op="pdf_to_images")
    src = validate_input_file(params.get("input"), kind="pdf")
    out_dir = _validate_out_dir(params.get("out_dir"))
    fmt = str(params.get("format") or "png").lower().lstrip(".")
    fmt = {"jpeg": "jpg", "tif": "tiff"}.get(fmt, fmt)
    if fmt not in ("jpg", "png", "tiff"):
        raise OperationError(f"Unsupported image format '{fmt}'.", code="invalid_params")
    dpi = _int_param(params, "dpi", 150, 10, 2400, "Resolution (dpi)")
    quality = _int_param(params, "jpeg_quality", 90, 10, 100, "JPEG quality")
    multipage = bool(params.get("multipage_tiff")) and fmt == "tiff"
    bg = parse_color(params.get("background"), None)
    naming = str(params.get("naming") or "{name}_page{n}")
    r.inputs = [str(src)]
    r.input_size = file_size(src)
    doc = open_pdf(src, params.get("password") or None)
    written: list[Path] = []
    try:
        pages = parse_page_ranges(params.get("pages"), doc.page_count)
        for pno in pages:
            _check_render_size(doc[pno], dpi)
        zoom = dpi / 72.0
        pad = len(str(doc.page_count))
        alpha = bg is None and fmt in ("png", "tiff")
        mode_label = "transparent background" if alpha else "opaque"
        first_size = None
        if multipage:
            name = safe_filename(_fill_pattern(naming, name=src.stem, n="all", total=len(pages)) + ".tif")
            target = _confined_unique(out_dir, name)
            with AtomicOutput(target) as ao:
                with _TiffWriter(ao.tmp_str, new=True) as tf:
                    for k, pno in enumerate(pages):
                        ctx.check()
                        img = _render_page(doc[pno], zoom, alpha, bg)
                        first_size = first_size or img.size
                        img.save(tf, format="TIFF", compression="tiff_deflate", dpi=(dpi, dpi))
                        tf.newFrame()
                        img.close()
                        ctx.progress((k + 1) / len(pages), "Rendering pages", f"Page {pno + 1}")
                with Image.open(ao.tmp_str) as chk:
                    frames = getattr(chk, "n_frames", 1)
                if frames != len(pages):
                    raise OperationError(f"The TIFF file has {frames} frames instead of {len(pages)}.",
                                         code="verify_failed")
                final = ao.commit()
            written.append(final)
            r.outputs.append(OutputFile(str(final), file_size(final), f"{len(pages)}-page TIFF", len(pages)))
            r.add_check("Multipage TIFF", PASS, f"{len(pages)} frames at {dpi} dpi.")
        else:
            ext = {"jpg": ".jpg", "png": ".png", "tiff": ".tif"}[fmt]
            for k, pno in enumerate(pages):
                ctx.check()
                n_str = str(pno + 1).zfill(pad)
                stem = _fill_pattern(naming, name=src.stem, n=n_str, total=doc.page_count)
                if "{n}" not in naming and len(pages) > 1:
                    stem = f"{stem}_{n_str}"
                target = _confined_unique(out_dir, safe_filename(stem + ext))
                with AtomicOutput(target) as ao:
                    size = _write_page_image(doc[pno], ao.tmp_str, fmt, zoom, dpi, quality, alpha, bg)
                    first_size = first_size or size
                    with Image.open(ao.tmp_str) as chk:
                        chk.verify()
                    with Image.open(ao.tmp_str) as chk:
                        if chk.size != size:
                            raise OperationError("A rendered image could not be verified.", code="verify_failed")
                    final = ao.commit()
                written.append(final)
                r.outputs.append(OutputFile(str(final), file_size(final), f"Page {pno + 1}", 1))
                ctx.progress((k + 1) / len(pages), "Rendering pages", f"Page {pno + 1} of {len(pages)}")
            r.add_check("Images written", PASS, f"{len(written)} image(s) verified ({fmt.upper()}, {dpi} dpi).")
    except BaseException:
        _remove_files(written)  # failed or cancelled: do not leave a partial set behind
        raise
    finally:
        doc.close()
    r.output_size = sum(o.size for o in r.outputs)
    r.details = {"format": fmt, "dpi": dpi, "pages": [p + 1 for p in pages], "files": len(r.outputs),
                 "multipage_tiff": multipage, "width_px": first_size[0] if first_size else 0,
                 "height_px": first_size[1] if first_size else 0, "background": mode_label,
                 "out_dir": str(out_dir)}
    r.status = SUCCESS
    r.message = (f"Saved {len(pages)} page{'s' if len(pages) != 1 else ''} as "
                 f"{'one multipage TIFF' if multipage else f'{len(r.outputs)} {fmt.upper()} file(s)'} at {dpi} dpi.")
    r.duration = round(time.perf_counter() - t0, 3)
    ctx.progress(1.0, "Done", force=True)
    return r.to_dict()


class _TiffWriter(TiffImagePlugin.AppendingTiffWriter):
    """Streams frames into a multipage TIFF (one page in memory at a time).

    ``close()`` is made idempotent: the base class is an ``io.BytesIO`` whose finaliser would call
    ``close()`` a second time on an already closed file.
    """

    _zf_closed = False

    def close(self) -> None:  # type: ignore[override]
        if self._zf_closed:
            return
        self._zf_closed = True
        super().close()


def _render_page(page, zoom: float, alpha: bool, bg: tuple[int, int, int] | None) -> Image.Image:
    pymupdf = mupdf()
    need_alpha = alpha or (bg is not None and bg != (255, 255, 255))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csRGB, alpha=need_alpha)
    mode = "RGBA" if pix.alpha else "RGB"
    img = Image.frombytes(mode, (pix.width, pix.height), pix.samples)
    del pix
    if need_alpha and not alpha:
        img = _flatten(img, bg)  # type: ignore[arg-type]
        if img.mode == "L":
            img = img.convert("RGB")
    return img


def _write_page_image(page, path: str, fmt: str, zoom: float, dpi: int, quality: int, alpha: bool,
                      bg: tuple[int, int, int] | None) -> tuple[int, int]:
    img = _render_page(page, zoom, alpha and fmt != "jpg", bg)
    try:
        if fmt == "jpg":
            if img.mode != "RGB":
                img = _flatten(img, bg or (255, 255, 255)).convert("RGB")
            img.save(path, format="JPEG", quality=quality, dpi=(dpi, dpi), optimize=True)
        elif fmt == "png":
            img.save(path, format="PNG", dpi=(dpi, dpi), compress_level=6)
        else:
            img.save(path, format="TIFF", compression="tiff_deflate", dpi=(dpi, dpi))
        return img.size
    finally:
        img.close()


def _remove_files(paths: list[Path]) -> None:
    for p in paths:
        try:
            os.remove(long_path(p))
        except OSError:
            pass


# ================================================================================== PDF -> text
def _layout_text(page) -> str:
    """Approximate the visual layout on a character grid (like ``pdftotext -layout``)."""
    words = page.get_text("words", sort=True)
    if not words:
        return ""
    widths = [(w[2] - w[0]) / max(1, len(w[4])) for w in words if w[2] > w[0]]
    cw = max(1.0, statistics.median(widths) if widths else 5.0)
    heights = [w[3] - w[1] for w in words if w[3] > w[1]]
    lh = max(1.0, statistics.median(heights) if heights else 10.0)
    left = min(w[0] for w in words)
    rows: list[dict] = []
    for w in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        yc = (w[1] + w[3]) / 2
        if rows and abs(yc - rows[-1]["yc"]) <= 0.45 * lh:
            row = rows[-1]
            row["words"].append(w)
            row["top"] = min(row["top"], w[1])
            row["bottom"] = max(row["bottom"], w[3])
        else:
            rows.append({"yc": yc, "top": w[1], "bottom": w[3], "words": [w]})
    out: list[str] = []
    prev_bottom = None
    for row in rows:
        if prev_bottom is not None:
            gap = row["top"] - prev_bottom
            blanks = int(min(3, max(0, gap / lh - 0.6)))
            out.extend([""] * blanks)
        line = ""
        prev_x1 = None
        row_words = sorted(row["words"], key=lambda w: w[0])
        rw = [(w[2] - w[0]) / max(1, len(w[4])) for w in row_words if w[2] > w[0]]
        row_cw = max(cw, statistics.median(rw) if rw else cw)  # larger fonts -> wider characters
        for w in row_words:
            col = int(round((w[0] - left) / cw))
            if not line:
                line = " " * max(0, col)
            elif prev_x1 is not None and w[0] - prev_x1 <= 1.6 * row_cw:
                line += " "                                      # ordinary word space
            else:
                line += " " * max(2, col - len(line))            # column gap: keep alignment
            line += w[4]
            prev_x1 = w[2]
        out.append(line.rstrip())
        prev_bottom = row["bottom"]
    return "\n".join(out)


def task_pdf_to_text(params: dict, ctx: TaskContext) -> dict:
    t0 = time.perf_counter()
    r = OperationResult(op="pdf_to_text")
    src = validate_input_file(params.get("input"), kind="pdf")
    out = validate_output_path(params.get("output"), [str(src)], ext=".txt")
    layout = bool(params.get("layout"))
    separators = bool(params.get("page_separators", True))
    r.inputs = [str(src)]
    r.input_size = file_size(src)
    doc = open_pdf(src, params.get("password") or None)
    try:
        pages = parse_page_ranges(params.get("pages"), doc.page_count)
        chunks: list[str] = []
        empty: list[int] = []
        for k, pno in enumerate(pages):
            ctx.check()
            page = doc[pno]
            text = _layout_text(page) if layout else page.get_text("text", sort=True)
            text = text.replace("\r\n", "\n").rstrip()
            if not text.strip():
                empty.append(pno + 1)
            if separators:
                chunks.append(f"----- Page {pno + 1} -----\n{text}".rstrip())
            else:
                chunks.append(text)
            ctx.progress((k + 1) / len(pages), "Extracting text", f"Page {pno + 1}")
    finally:
        doc.close()
    if len(empty) == len(pages):
        raise OperationError("No extractable text was found. The document is probably scanned; run OCR first.",
                             code="no_text", hint="Use the OCR tool to make the document searchable.")
    content = ("\n\n" if separators else "\n\n").join(chunks) + "\n"
    with AtomicOutput(out) as ao:
        with open(ao.tmp_str, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        with open(ao.tmp_str, "r", encoding="utf-8", newline="\n") as fh:
            ok = fh.read() == content
        r.add_check("Text file", PASS if ok else FAIL,
                    "UTF-8 text written and verified." if ok else "The text file could not be verified.")
        if not ok:
            r.status = "failed"
            r.message = "The text file could not be verified."
            return r.to_dict()
        final = ao.commit()
    size = file_size(final)
    r.outputs.append(OutputFile(str(final), size, "Text", len(pages)))
    r.output_size = size
    n_chars = sum(len(c) for c in chunks)
    r.details = {"pages": len(pages), "characters": n_chars, "words": len(content.split()),
                 "empty_pages": empty, "layout": layout, "page_separators": separators, "encoding": "utf-8"}
    if empty:
        r.warnings.append(f"{len(empty)} page(s) have no extractable text (scanned?): "
                          f"{', '.join(map(str, empty[:20]))}{'…' if len(empty) > 20 else ''}. Run OCR first.")
    r.status = WARNING if empty else SUCCESS
    r.message = f"Extracted {n_chars:,} characters from {len(pages)} page{'s' if len(pages) != 1 else ''}."
    r.duration = round(time.perf_counter() - t0, 3)
    ctx.progress(1.0, "Done", force=True)
    return r.to_dict()


# ============================================================================= extract images
_EXT_MAP = {"jpeg": "jpg", "jpg": "jpg", "png": "png", "jpx": "jp2", "jp2": "jp2", "tiff": "tif", "tif": "tif",
            "bmp": "bmp", "gif": "gif", "pnm": "pnm", "pam": "pam"}


def _pixmap_png(doc, xref: int, smask: int) -> tuple[bytes, int, int]:
    pymupdf = mupdf()
    pix = pymupdf.Pixmap(doc, xref)
    if smask:
        try:
            mask = pymupdf.Pixmap(doc, smask)
            if pix.alpha:
                pix = pymupdf.Pixmap(pix, 0)
            if pix.colorspace is not None and pix.colorspace.n >= 4:
                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            pix = pymupdf.Pixmap(pix, mask)
        except Exception:
            pass
    if pix.colorspace is not None and pix.colorspace.n not in (1, 3):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    elif pix.colorspace is None and not pix.alpha and pix.n == 1:
        pass  # stencil/bilevel masks are written as grayscale
    data = pix.tobytes("png")
    return data, pix.width, pix.height


def task_extract_images(params: dict, ctx: TaskContext) -> dict:
    t0 = time.perf_counter()
    r = OperationResult(op="extract_images")
    src = validate_input_file(params.get("input"), kind="pdf")
    out_dir = _validate_out_dir(params.get("out_dir"))
    min_w = _int_param(params, "min_width", 32, 0, 100000, "Minimum width")
    min_h = _int_param(params, "min_height", 32, 0, 100000, "Minimum height")
    dedupe = bool(params.get("dedupe", True))
    fmt = str(params.get("format") or "original").lower()
    if fmt not in ("original", "png"):
        raise OperationError(f"Unknown image format option '{fmt}'.", code="invalid_params")
    r.inputs = [str(src)]
    r.input_size = file_size(src)
    doc = open_pdf(src, params.get("password") or None)
    stats = {"found": 0, "extracted": 0, "duplicates_skipped": 0, "too_small": 0, "converted": 0, "failed": 0}
    by_format: dict[str, int] = {}
    seen_xrefs: dict[int, str] = {}
    seen_digests: set[str] = set()
    written: list[Path] = []
    try:
        pages = parse_page_ranges(params.get("pages"), doc.page_count)
        for k, pno in enumerate(pages):
            ctx.check()
            ctx.progress(k / len(pages), "Extracting images", f"Page {pno + 1}")
            imgs = doc.get_page_images(pno, full=True)
            for idx, item in enumerate(imgs, start=1):
                ctx.check()
                xref, smask, w, h = item[0], item[1], item[2], item[3]
                stats["found"] += 1
                if w < min_w or h < min_h:
                    stats["too_small"] += 1
                    continue
                if dedupe and xref in seen_xrefs:
                    stats["duplicates_skipped"] += 1
                    continue
                try:
                    data, ext, converted = _extract_one(doc, xref, smask, fmt)
                except Exception:
                    stats["failed"] += 1
                    continue
                digest = hashlib.sha256(data).hexdigest()
                seen_xrefs[xref] = digest
                if dedupe:
                    if digest in seen_digests:
                        stats["duplicates_skipped"] += 1
                        continue
                    seen_digests.add(digest)
                name = safe_filename(f"{src.stem}_p{pno + 1}_img{idx}.{ext}")
                target = _confined_unique(out_dir, name)
                with AtomicOutput(target) as ao:
                    with open(ao.tmp_str, "wb") as fh:
                        fh.write(data)
                    _verify_image_file(ao.tmp_str, ext, len(data))
                    final = ao.commit()
                written.append(final)
                stats["extracted"] += 1
                stats["converted"] += int(converted)
                by_format[ext] = by_format.get(ext, 0) + 1
                r.outputs.append(OutputFile(str(final), len(data), f"Page {pno + 1} image {idx} ({w}x{h})", None))
        ctx.progress(1.0, "Extracting images", force=True)
    except BaseException:
        _remove_files(written)
        raise
    finally:
        doc.close()
    r.output_size = sum(o.size for o in r.outputs)
    r.details = {**stats, "by_format": by_format, "pages": len(pages), "dedupe": dedupe, "format": fmt,
                 "min_width": min_w, "min_height": min_h, "out_dir": str(out_dir)}
    if stats["failed"]:
        r.warnings.append(f"{stats['failed']} image(s) could not be decoded and were skipped.")
    r.add_check("Images written", PASS if r.outputs else INFO,
                f"{len(r.outputs)} image file(s) written and verified." if r.outputs else "No images were written.")
    if not r.outputs:
        r.status = WARNING
        r.message = ("No images were found." if stats["found"] == 0 else
                     "No images matched the size filter." if stats["too_small"] else "No images were extracted.")
    else:
        r.status = WARNING if stats["failed"] else SUCCESS
        r.message = (f"Extracted {stats['extracted']} image{'s' if stats['extracted'] != 1 else ''}"
                     + (f" ({stats['duplicates_skipped']} duplicate{'s' if stats['duplicates_skipped'] != 1 else ''} "
                        "skipped)" if stats["duplicates_skipped"] else "") + ".")
    r.duration = round(time.perf_counter() - t0, 3)
    return r.to_dict()


def _extract_one(doc, xref: int, smask: int, fmt: str) -> tuple[bytes, str, bool]:
    """Return (bytes, extension, converted?) for one image xref."""
    if fmt == "original":
        info = doc.extract_image(xref)
        if info and info.get("image"):
            ext = _EXT_MAP.get(str(info.get("ext", "")).lower())
            has_mask = bool(smask or info.get("smask"))
            cs_n = int(info.get("colorspace") or 0)
            if ext and not has_mask and not (ext == "png" and cs_n not in (1, 3)):
                return info["image"], ext, False
            smask = smask or int(info.get("smask") or 0)
    data, _w, _h = _pixmap_png(doc, xref, smask)
    return data, "png", fmt == "original"


def _verify_image_file(path: str, ext: str, expected_size: int) -> None:
    if os.path.getsize(path) != expected_size:
        raise OperationError("An extracted image could not be written completely.", code="verify_failed")
    if ext in ("jpg", "png", "tif", "bmp", "gif", "jp2"):
        try:
            with Image.open(path) as im:
                im.verify()
        except Exception:
            if ext != "jp2":  # Pillow may lack JPEG 2000 support; size check above suffices
                raise OperationError("An extracted image is not readable.", code="verify_failed")


# ============================================================================== office -> PDF
def find_office_converter() -> str | None:
    """Locate LibreOffice's ``soffice.exe`` (Program Files, then PATH). ``None`` if not installed."""
    roots = []
    for env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        v = os.environ.get(env)
        if v and v not in roots:
            roots.append(v)
    for default in (r"C:\Program Files", r"C:\Program Files (x86)"):
        if default not in roots:
            roots.append(default)
    candidates: list[Path] = []
    for root in roots:
        base = Path(root)
        candidates.append(base / "LibreOffice" / "program" / "soffice.exe")
        try:
            for d in sorted(base.glob("LibreOffice*"), reverse=True):
                candidates.append(d / "program" / "soffice.exe")
        except OSError:
            pass
        candidates.append(base / "OpenOffice 4" / "program" / "soffice.exe")
    if sys.platform == "darwin":
        for app in (Path("/Applications"), Path.home() / "Applications"):
            candidates.append(app / "LibreOffice.app" / "Contents" / "MacOS" / "soffice")
            candidates.append(app / "OpenOffice.app" / "Contents" / "MacOS" / "soffice")
    # trusted install folders only: an 'soffice.bat' planted next to a document must never run
    from zerofigure.security.executables import first_trusted, trusted_which
    return first_trusted(candidates) or trusted_which("soffice.exe", "soffice")


def _office_command(exe: str, input_path: Path, outdir: Path, profile_dir: Path) -> list[str]:
    return [exe, "--headless", "--invisible", "--norestore", "--nolockcheck", "--nodefault",
            "--nofirststartwizard", f"-env:UserInstallation={profile_dir.resolve().as_uri()}",
            "--convert-to", "pdf", "--outdir", str(outdir), str(input_path)]


# A fresh, locked-down LibreOffice profile for every conversion: macros off, untrusted linked
# content blocked, and all internet traffic sent to a dead local proxy, so a crafted document
# cannot phone home (revealing that it was opened) or pull remote files into the PDF.
_OFFICE_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema"
 xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetProxyType" oor:op="fuse"><value>1</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPProxyName" oor:op="fuse"><value>127.0.0.1</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPProxyPort" oor:op="fuse"><value>9</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPSProxyName" oor:op="fuse"><value>127.0.0.1</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPSProxyPort" oor:op="fuse"><value>9</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetFTPProxyName" oor:op="fuse"><value>127.0.0.1</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetFTPProxyPort" oor:op="fuse"><value>9</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetNoProxy" oor:op="fuse"><value></value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="FirstRun" oor:op="fuse"><value>false</value></prop></item>
</oor:items>
"""


def _seed_office_profile(profile: Path) -> None:
    user = profile / "user"
    user.mkdir(parents=True, exist_ok=True)
    (user / "registrymodifications.xcu").write_text(_OFFICE_PROFILE, encoding="utf-8")


def _kill_tree(proc: subprocess.Popen) -> None:
    """soffice.exe is a launcher for soffice.bin; stop the whole process tree, not just the launcher."""
    try:
        if os.name == "nt":
            taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
            subprocess.run([taskkill, "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=20,
                           creationflags=_CREATE_NO_WINDOW)
        else:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        pass
    try:
        proc.kill()
        proc.wait(10)
    except Exception:
        pass


def task_office_to_pdf(params: dict, ctx: TaskContext) -> dict:
    t0 = time.perf_counter()
    pymupdf = mupdf()
    r = OperationResult(op="office_to_pdf")
    src = validate_input_file(params.get("input"), kind="any")
    if src.suffix.lower() not in OFFICE_EXTS:
        raise OperationError(f"'{src.suffix or src.name}' files cannot be converted to PDF.",
                             code="unsupported_format")
    out = validate_output_path(params.get("output"), [str(src)], ext=".pdf")
    r.inputs = [str(src)]
    r.input_size = file_size(src)
    exe = find_office_converter()
    if not exe:
        raise OperationError("No office converter was found. Install LibreOffice (free) to convert Word, Excel "
                             "and PowerPoint documents.", code="no_converter",
                             hint="Download LibreOffice from libreoffice.org and install it, then try again.")
    work = ctx.temp_dir() / f"office-{uuid.uuid4().hex[:8]}"
    in_dir, out_dir_tmp, profile = work / "in", work / "out", work / "profile"
    for d in (in_dir, out_dir_tmp, profile):
        d.mkdir(parents=True, exist_ok=True)
    # Work on a private copy with a generated name: the user's file name never reaches the command line
    # and LibreOffice cannot touch (lock/modify) the original.
    staged = in_dir / f"document{src.suffix.lower()}"
    shutil.copyfile(long_path(src), staged)
    ctx.check()
    ctx.progress(None, "Converting with LibreOffice", src.name)
    cmd = _office_command(exe, staged, out_dir_tmp, profile)
    from zerofigure.security.executables import child_env
    env = child_env()      # system library paths, no Python/Qt variables of the frozen app
    for k in ("http_proxy", "https_proxy", "ftp_proxy", "HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY"):
        env[k] = "http://127.0.0.1:9"
    _seed_office_profile(profile)
    try:
        proc = subprocess.Popen(cmd, shell=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW, env=env, cwd=str(work),
                                start_new_session=(os.name != "nt"))
    except OSError as exc:
        raise OperationError(f"LibreOffice could not be started ({exc.strerror or exc}).", code="no_converter")
    try:
        _out, _err = proc.communicate(timeout=OFFICE_TIMEOUT)
        proc.stderr_bytes = _err  # type: ignore[attr-defined]
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        raise OperationError(f"The conversion took longer than {int(OFFICE_TIMEOUT)} seconds and was stopped.",
                             code="timeout")
    ctx.check()
    produced = out_dir_tmp / "document.pdf"
    if not produced.exists():
        pdfs = list(out_dir_tmp.glob("*.pdf"))
        produced = pdfs[0] if pdfs else produced
    if not produced.exists() or produced.stat().st_size == 0:
        err = (getattr(proc, "stderr_bytes", b"") or b"").decode("utf-8", "replace").strip().splitlines()
        detail = err[0][:160] if err else f"exit code {proc.returncode}"
        raise OperationError(f"LibreOffice could not convert '{src.name}' ({detail}).", code="conversion_failed")
    ctx.progress(0.85, "Verifying")
    with AtomicOutput(out) as ao:
        shutil.copyfile(produced, ao.tmp_str)
        try:
            with pymupdf.open(ao.tmp_str, filetype="pdf") as chk:
                pages = chk.page_count
        except Exception:
            pages = 0
        if pages <= 0:
            r.add_check("PDF valid", FAIL, "The converter produced an unreadable PDF.")
            r.status = "failed"
            r.message = "The converted file is not a valid PDF; nothing was written."
            return r.to_dict()
        r.add_check("PDF valid", PASS, f"The converted PDF opens and has {pages} page(s).")
        final = ao.commit()
    size = file_size(final)
    r.outputs.append(OutputFile(str(final), size, "PDF", pages))
    r.output_size = size
    r.details = {"converter": exe, "pages": pages, "notice": OFFICE_NOTICE, "source_format": src.suffix.lower()}
    r.warnings.append(OFFICE_NOTICE)
    r.status = SUCCESS
    r.message = f"Converted '{src.name}' to a {pages}-page PDF."
    r.duration = round(time.perf_counter() - t0, 3)
    ctx.progress(1.0, "Done", force=True)
    return r.to_dict()
