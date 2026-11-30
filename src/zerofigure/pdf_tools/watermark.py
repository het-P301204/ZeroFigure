"""Watermarks, page numbers, headers and footers.

Everything a page receives is drawn on a private "layer" page laid out in the page's *visible*
orientation and then placed onto the target page as a Form XObject (``show_pdf_page`` with the
page's /Rotate), in the foreground or - for ``layer: "background"`` - beneath the existing
content.  Identical layers (same page size, no per-page fields) are stored once and re-used, so
a tiled watermark on 500 pages costs about as much as on one page.

Text fields: ``{n}``, ``{total}``, ``{date}``, ``{time}``, ``{filename}``, ``{title}``.
``{n}`` counts the *selected* pages starting at ``page_numbers.start`` (default 1) and ``{total}``
is the last such number, so with all pages selected they are the usual page number / page count.
"""
from __future__ import annotations

import datetime as _dt
import io
import math
import os
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps

from zerofigure.pdf_tools.convert import parse_color
from zerofigure.security.paths import (AtomicOutput, long_path, validate_input_file,
                                       validate_output_path)
from zerofigure.utils.pages import parse_page_ranges
from zerofigure.utils.pdfio import count_signatures, file_size, mupdf, open_pdf
from zerofigure.workers.types import (FAIL, INFO, PASS, SKIP, SUCCESS, WARN, WARNING, OperationError,
                                      OperationResult, OutputFile, TaskContext)

BASE14 = {"helv", "heit", "hebo", "hebi", "cour", "coit", "cobo", "cobi", "tiro", "tiit", "tibo", "tibi"}
FONT_ALIASES = {
    "helvetica": "helv", "helvetica-bold": "hebo", "helvetica-oblique": "heit", "helvetica-boldoblique": "hebi",
    "sans": "helv", "sans-serif": "helv", "arial": "helv",
    "times": "tiro", "times-roman": "tiro", "times-bold": "tibo", "times-italic": "tiit", "serif": "tiro",
    "courier": "cour", "courier-bold": "cobo", "monospace": "cour", "mono": "cour",
}
POSITIONS = {
    "center": ("middle", "center"), "middle-center": ("middle", "center"),
    "top-left": ("top", "left"), "top-center": ("top", "center"), "top-right": ("top", "right"),
    "middle-left": ("middle", "left"), "middle-right": ("middle", "right"),
    "bottom-left": ("bottom", "left"), "bottom-center": ("bottom", "center"), "bottom-right": ("bottom", "right"),
}
FIELD_RE = re.compile(r"\{(n|total|date|time|filename|title)\}")
FALLBACK_FONT_FILES = ["arial.ttf", "segoeui.ttf", "tahoma.ttf", "msyh.ttc", "msyh.ttf", "simsun.ttc",
                       "msgothic.ttc", "malgun.ttf", "nirmala.ttf", "ebrima.ttf", "seguisym.ttf"]
WATERMARK_MARGIN = 36.0
MAX_IMAGE_DPI = 300.0
MAX_TILES = 2000


# ===================================================================================== fonts
@dataclass
class FontRef:
    key: str                 # hashable identity
    resname: str             # PDF resource name used on layer pages
    file: str | None         # TrueType/OpenType file or None for base-14
    font: Any                # pymupdf.Font for measuring

    def width(self, text: str, size: float) -> float:
        try:
            return float(self.font.text_length(text, fontsize=size))
        except Exception:
            return 0.5 * size * len(text)


class FontResolver:
    def __init__(self) -> None:
        self._cache: dict[str, FontRef] = {}
        self.warnings: list[str] = []
        self.uses_files = False

    def get(self, spec: Any, text_sample: str = "") -> FontRef:
        pymupdf = mupdf()
        name = str(spec or "helv").strip()
        low = name.lower()
        low = FONT_ALIASES.get(low, low)
        if low in BASE14:
            ref = self._base14(low)
            if text_sample and not _encodable_base14(text_sample):
                fb = self._fallback(text_sample)
                if fb is not None:
                    return fb
                self.warnings.append("Some characters cannot be shown with the selected font; choose a "
                                     "TrueType font that supports them.")
            return ref
        path = Path(name)
        if path.suffix.lower() in (".ttf", ".otf", ".ttc") or path.is_absolute():
            src = validate_input_file(path, kind="any")
            if src.suffix.lower() not in (".ttf", ".otf", ".ttc"):
                raise OperationError(f"'{src.name}' is not a TrueType/OpenType font.", code="invalid_params")
            return self._file(str(src))
        raise OperationError(f"Unknown font '{name[:40]}'. Use helv, tiro, cour or a .ttf file.",
                             code="invalid_params")

    def _base14(self, code: str) -> FontRef:
        if code not in self._cache:
            pymupdf = mupdf()
            self._cache[code] = FontRef(code, code, None, pymupdf.Font(code))
        return self._cache[code]

    def _file(self, path: str) -> FontRef:
        key = os.path.normcase(os.path.abspath(path))
        if key not in self._cache:
            pymupdf = mupdf()
            try:
                font = pymupdf.Font(fontfile=long_path(path))
            except Exception:
                raise OperationError(f"The font '{Path(path).name}' could not be loaded.", code="invalid_params")
            idx = sum(1 for r in self._cache.values() if r.file) + 1
            self._cache[key] = FontRef(key, f"ZfF{idx}", path, font)
            self.uses_files = True
        return self._cache[key]

    def _fallback(self, text: str) -> FontRef | None:
        pymupdf = mupdf()
        from zerofigure.utils.fonts import SANS, WIDE_COVERAGE, candidates
        needed = {ord(c) for c in text if not c.isspace()}
        # system fonts on Windows, macOS and Linux, Latin first, then wide-coverage fonts for other scripts
        for p in candidates(FALLBACK_FONT_FILES + SANS + WIDE_COVERAGE):
            try:
                f = pymupdf.Font(fontfile=str(p))
                if all(f.has_glyph(cp) for cp in needed):
                    return self._file(str(p))
            except Exception:
                continue
        return None


def _encodable_base14(text: str) -> bool:
    try:
        text.replace("\n", "").encode("cp1252")
        return True
    except UnicodeEncodeError:
        return False


# ===================================================================================== specs
def _float(d: dict, key: str, default: float, lo: float, hi: float, label: str) -> float:
    v = d.get(key, default)
    if v is None or v == "":
        v = default
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise OperationError(f"{label} must be a number.", code="invalid_params")
    if not (lo <= v <= hi) or math.isnan(v):
        raise OperationError(f"{label} must be between {lo:g} and {hi:g}.", code="invalid_params")
    return v


def _rgb(value: Any, default: str) -> tuple[float, float, float]:
    c = parse_color(value, default)
    assert c is not None
    return (c[0] / 255.0, c[1] / 255.0, c[2] / 255.0)


def _position(d: dict, default: str) -> str:
    pos = str(d.get("position") or default).strip().lower().replace("_", "-").replace(" ", "-")
    if pos == "middle":
        pos = "center"
    if pos != "custom" and pos not in POSITIONS:
        raise OperationError(f"Unknown position '{pos[:30]}'.", code="invalid_params")
    return pos


@dataclass
class TextMark:
    template: str
    font_spec: Any
    size: float
    color: tuple[float, float, float]
    opacity: float
    rotation: float
    position: str
    x: float
    y: float
    background: bool
    tile: bool
    gap: float
    margin: float


@dataclass
class ImageMark:
    path: str
    scale: float
    opacity: float
    rotation: float
    position: str
    x: float
    y: float
    background: bool
    tile: bool
    gap: float
    margin: float


@dataclass
class LineMark:
    """A single unrotated line: page numbers, header/footer cells."""
    template: str
    font_spec: Any
    size: float
    color: tuple[float, float, float]
    position: str
    margin: float


@dataclass
class Spec:
    text: TextMark | None = None
    image: ImageMark | None = None
    lines: list[LineMark] = field(default_factory=list)
    start: int = 1
    has_page_numbers: bool = False

    @property
    def empty(self) -> bool:
        return self.text is None and self.image is None and not self.lines


def parse_spec(params: dict) -> Spec:
    spec = Spec()
    t = params.get("text")
    if isinstance(t, dict) and str(t.get("text") or "").strip():
        spec.text = TextMark(
            template=str(t["text"]).replace("\r\n", "\n")[:2000],
            font_spec=t.get("font") or "helv",
            size=_float(t, "size", 48.0, 1.0, 1000.0, "Watermark text size"),
            color=_rgb(t.get("color"), "#808080"),
            opacity=_float(t, "opacity", 0.3, 0.0, 1.0, "Watermark opacity"),
            rotation=_float(t, "rotation", 45.0, -3600.0, 3600.0, "Watermark rotation") % 360.0,
            position=_position(t, "center"),
            x=_float(t, "x", 0.5, -1.0, 2.0, "Horizontal position"),
            y=_float(t, "y", 0.5, -1.0, 2.0, "Vertical position"),
            background=str(t.get("layer") or "foreground").lower() == "background",
            tile=bool(t.get("tile")),
            gap=_float(t, "tile_gap", 60.0, 0.0, 5000.0, "Tile gap"),
            margin=_float(t, "margin", WATERMARK_MARGIN, 0.0, 2000.0, "Margin"))
    im = params.get("image")
    if isinstance(im, dict) and im.get("path"):
        src = validate_input_file(im["path"], kind="image")
        spec.image = ImageMark(
            path=str(src),
            scale=_float(im, "scale", 0.3, 0.01, 1.0, "Image scale"),
            opacity=_float(im, "opacity", 0.3, 0.0, 1.0, "Image opacity"),
            rotation=_float(im, "rotation", 0.0, -3600.0, 3600.0, "Image rotation") % 360.0,
            position=_position(im, "center"),
            x=_float(im, "x", 0.5, -1.0, 2.0, "Horizontal position"),
            y=_float(im, "y", 0.5, -1.0, 2.0, "Vertical position"),
            background=str(im.get("layer") or "foreground").lower() == "background",
            tile=bool(im.get("tile")),
            gap=_float(im, "tile_gap", 60.0, 0.0, 5000.0, "Tile gap"),
            margin=_float(im, "margin", WATERMARK_MARGIN, 0.0, 2000.0, "Margin"))
    pn = params.get("page_numbers")
    if isinstance(pn, dict):
        try:
            spec.start = int(pn.get("start", 1) if pn.get("start", 1) not in (None, "") else 1)
        except (TypeError, ValueError):
            raise OperationError("The first page number must be a whole number.", code="invalid_params")
        fmt = str(pn.get("format") or "Page {n} of {total}")
        spec.lines.append(LineMark(fmt[:500], pn.get("font") or "helv",
                                   _float(pn, "size", 10.0, 2.0, 200.0, "Page number size"),
                                   _rgb(pn.get("color"), "#000000"), _position(pn, "bottom-center"),
                                   _float(pn, "margin", 28.0, 0.0, 1000.0, "Page number margin")))
        spec.has_page_numbers = True
    for kind in ("header", "footer"):
        hf = params.get(kind)
        if not isinstance(hf, dict):
            continue
        vpos = "top" if kind == "header" else "bottom"
        size = _float(hf, "size", 10.0, 2.0, 200.0, f"{kind.title()} size")
        color = _rgb(hf.get("color"), "#000000")
        margin = _float(hf, "margin", 28.0, 0.0, 1000.0, f"{kind.title()} margin")
        for cell in ("left", "center", "right"):
            txt = str(hf.get(cell) or "")
            if txt.strip():
                spec.lines.append(LineMark(txt.replace("\r\n", " ").replace("\n", " ")[:500], hf.get("font") or "helv",
                                           size, color, f"{vpos}-{cell}", margin))
    return spec


def resolve_fields(template: str, fields: dict) -> str:
    return FIELD_RE.sub(lambda m: str(fields.get(m.group(1), m.group(0))), template)


def _uses_page_fields(template: str) -> bool:
    return "{n}" in template or "{total}" in template


# ===================================================================================== geometry
def _anchor(position: str, x: float, y: float, w: float, h: float, bw: float, bh: float,
            margin: float) -> tuple[float, float]:
    if position == "custom":
        return x * w, y * h
    v, hpos = POSITIONS[position]
    cx = margin + bw / 2 if hpos == "left" else (w - margin - bw / 2 if hpos == "right" else w / 2)
    cy = margin + bh / 2 if v == "top" else (h - margin - bh / 2 if v == "bottom" else h / 2)
    return cx, cy


def _rotated_bbox(bw: float, bh: float, deg: float) -> tuple[float, float]:
    r = math.radians(deg)
    c, s = abs(math.cos(r)), abs(math.sin(r))
    return bw * c + bh * s, bw * s + bh * c


def _tile_centers(w: float, h: float, bw: float, bh: float, gap: float) -> list[tuple[float, float]]:
    sx, sy = max(1.0, bw + gap), max(1.0, bh + gap)
    nx = int(math.ceil((w / 2 + bw / 2) / sx)) + 1
    ny = int(math.ceil((h / 2 + bh / 2) / sy)) + 1
    out = []
    for j in range(-ny, ny + 1):
        cy = h / 2 + j * sy
        for i in range(-nx, nx + 1):
            cx = w / 2 + i * sx
            if cx + bw / 2 <= 0 or cx - bw / 2 >= w or cy + bh / 2 <= 0 or cy - bh / 2 >= h:
                continue
            out.append((cx, cy))
    if len(out) > MAX_TILES:
        raise OperationError("The tile pattern is too dense; increase the size or the gap.", code="invalid_params")
    return out


# ===================================================================================== drawing
@dataclass
class _TextBlock:
    lines: list[str]
    widths: list[float]
    font: FontRef
    size: float

    @property
    def width(self) -> float:
        return max(self.widths) if self.widths else 0.0

    @property
    def height(self) -> float:
        asc, desc = self.font.font.ascender, self.font.font.descender
        return self.size * 1.2 * (len(self.lines) - 1) + self.size * (asc - desc)


def _block(text: str, font: FontRef, size: float) -> _TextBlock:
    lines = text.split("\n")
    return _TextBlock(lines, [font.width(ln, size) for ln in lines], font, size)


def _draw_block(shape, block: _TextBlock, cx: float, cy: float, deg: float, color, opacity: float) -> None:
    pymupdf = mupdf()
    asc = block.font.font.ascender
    rad = math.radians(deg)
    cs, sn = math.cos(rad), math.sin(rad)
    for i, (ln, w) in enumerate(zip(block.lines, block.widths)):
        if not ln.strip():
            continue
        lx = -w / 2
        ly = -block.height / 2 + block.size * asc + i * block.size * 1.2
        px = cx + lx * cs + ly * sn
        py = cy - lx * sn + ly * cs
        kwargs: dict[str, Any] = {"fontsize": block.size, "fontname": block.font.resname, "color": color,
                                  "fill_opacity": opacity, "stroke_opacity": opacity}
        if block.font.file:
            kwargs["fontfile"] = block.font.file
        if deg % 360:
            kwargs["morph"] = (pymupdf.Point(px, py), pymupdf.Matrix(deg))
        shape.insert_text(pymupdf.Point(px, py), ln, **kwargs)


_BASE_CACHE: "OrderedDict[tuple, tuple[Image.Image, bytes | None, bool]]" = OrderedDict()
_BASE_CACHE_MAX = 4
_BASE_LOCK = threading.Lock()


def _load_base(path: str, max_width: int | None) -> tuple[Image.Image, bytes | None, bool]:
    """Decode a watermark image once: (RGBA image, original JPEG bytes if usable as-is, opaque?).

    ``max_width`` limits the decoded width (JPEG DCT scaling + thumbnail), which keeps live previews
    fast even for 20-megapixel photos.  Results are kept in a small process-wide LRU cache.
    """
    from zerofigure.pdf_tools.convert import _open_image
    try:
        st = os.stat(long_path(path))
        stamp = (st.st_size, st.st_mtime_ns)
    except OSError:
        stamp = (0, 0)
    key = (os.path.normcase(os.path.abspath(path)), stamp, max_width)
    with _BASE_LOCK:
        hit = _BASE_CACHE.get(key)
        if hit is not None:
            _BASE_CACHE.move_to_end(key)
            return hit
    with _open_image(path) as im:
        fmt = (im.format or "").upper()
        orient = _orientation(im)
        try:
            im.seek(0)
            if max_width and fmt == "JPEG" and im.size[0] > 2 * max_width:
                w, h = im.size
                im.draft(im.mode, (max_width, max(1, h * max_width // w)))
            im.load()
        except Exception as exc:
            raise OperationError(f"The watermark image could not be decoded ({str(exc)[:80]}).",
                                 code="invalid_image")
        full_size = im.size
        base = ImageOps.exif_transpose(im) or im
        if max_width and base.size[0] > max_width:
            base = base.copy()
            base.thumbnail((max_width, 10 ** 6), Image.Resampling.BILINEAR, reducing_gap=2.0)
        base = base.convert("RGBA")
        raw = None
        if max_width is None and fmt == "JPEG" and im.mode in ("L", "RGB") and orient == 1 and base.size == full_size:
            with open(long_path(path), "rb") as fh:
                raw = fh.read()
    opaque = bool(base.getchannel("A").getextrema()[0] == 255)
    value = (base, raw, opaque)
    with _BASE_LOCK:
        _BASE_CACHE[key] = value
        while len(_BASE_CACHE) > _BASE_CACHE_MAX:
            _BASE_CACHE.popitem(last=False)
    return value


class _ImageCache:
    """Prepared (scaled, rotated, alpha-adjusted) watermark images keyed by geometry.

    ``max_dpi`` caps the effective resolution of the placed image (300 dpi for output files, the
    screen resolution for previews); ``max_width`` limits decoding for previews.
    """

    def __init__(self, mark: ImageMark, *, max_dpi: float = MAX_IMAGE_DPI, max_width: int | None = None,
                 png_level: int = 6) -> None:
        self.mark = mark
        self.max_dpi = max_dpi
        self.png_level = png_level
        self.base, self.raw, self.opaque = _load_base(mark.path, max_width)
        self._cache: dict[tuple, tuple[bytes, float, float]] = {}

    def get(self, target_w_pt: float) -> tuple[bytes, float, float]:
        """Return (image bytes, width_pt, height_pt) of the rotated image's bounding box."""
        m = self.mark
        bw, bh = self.base.size
        need_px = max(8, int(round(target_w_pt / 72.0 * self.max_dpi)))
        key = (min(need_px, bw), round(m.rotation, 3), round(m.opacity, 3))
        if key not in self._cache:
            img = self.base
            if bw > need_px:
                img = img.resize((need_px, max(1, int(round(bh * need_px / bw)))), Image.Resampling.LANCZOS)
            px_w = img.size[0]
            pt_per_px = target_w_pt / px_w
            simple = m.rotation % 360 == 0 and m.opacity >= 0.999
            if simple and self.raw is not None and img is self.base:
                data = self.raw
            else:
                if m.opacity < 0.999:
                    a = np.asarray(img.getchannel("A"), dtype=np.float32) * m.opacity
                    img = img.copy()
                    img.putalpha(Image.fromarray(np.clip(a + 0.5, 0, 255).astype(np.uint8), "L"))
                if m.rotation % 360:
                    img = img.rotate(m.rotation, resample=Image.Resampling.BICUBIC, expand=True,
                                     fillcolor=(0, 0, 0, 0))
                buf = io.BytesIO()
                if self.opaque and simple:
                    img.convert("RGB").save(buf, "PNG", compress_level=self.png_level)
                else:
                    img.save(buf, "PNG", compress_level=self.png_level)
                data = buf.getvalue()
            self._cache[key] = (data, img.size[0] * pt_per_px, img.size[1] * pt_per_px)
        return self._cache[key]


def _orientation(im: Image.Image) -> int:
    try:
        return int(im.getexif().get(0x0112, 1) or 1)
    except Exception:
        return 1


# ===================================================================================== engine
@dataclass
class _PlanEntry:
    pno: int
    fg: int | None
    bg: int | None
    tiles: int = 0
    texts: list[str] = field(default_factory=list)


class Watermarker:
    """Builds layer pages for target pages and applies them."""

    def __init__(self, spec: Spec, *, image_dpi: float = MAX_IMAGE_DPI, image_max_width: int | None = None,
                 png_level: int = 6) -> None:
        self.spec = spec
        self.pymupdf = mupdf()
        self.layer = self.pymupdf.open()
        self.fonts = FontResolver()
        self.images = (_ImageCache(spec.image, max_dpi=image_dpi, max_width=image_max_width, png_level=png_level)
                       if spec.image else None)
        self._pages: dict[tuple, int] = {}
        self.stats = {"layer_pages": 0, "reused": 0}

    def close(self) -> None:
        try:
            self.layer.close()
        except Exception:
            pass

    # ------------------------------------------------------------------------------ planning
    def plan_page(self, pno: int, w: float, h: float, fields: dict) -> _PlanEntry:
        fg_items: list[tuple] = []
        bg_items: list[tuple] = []
        texts: list[str] = []
        tiles = 0
        s = self.spec
        if s.image is not None:
            m = s.image
            data, iw, ih = self.images.get(m.scale * w)  # type: ignore[union-attr]
            centers = (_tile_centers(w, h, iw, ih, m.gap) if m.tile
                       else [_anchor(m.position, m.x, m.y, w, h, iw, ih, m.margin)])
            tiles += len(centers) if m.tile else 0
            item = ("image", id(data), tuple((round(cx, 2), round(cy, 2)) for cx, cy in centers),
                    round(iw, 3), round(ih, 3))
            (bg_items if m.background else fg_items).append(item + (data,))
        if s.text is not None:
            m = s.text
            text = resolve_fields(m.template, fields)
            font = self.fonts.get(m.font_spec, text)
            block = _block(text, font, m.size)
            bw, bh = _rotated_bbox(block.width, block.height, m.rotation)
            centers = (_tile_centers(w, h, bw, bh, m.gap) if m.tile
                       else [_anchor(m.position, m.x, m.y, w, h, bw, bh, m.margin)])
            tiles += len(centers) if m.tile else 0
            item = ("text", text, font.key, m.size, m.color, m.opacity, m.rotation,
                    tuple((round(cx, 2), round(cy, 2)) for cx, cy in centers))
            (bg_items if m.background else fg_items).append(item)
            texts.append(text)
        for ln in s.lines:
            text = resolve_fields(ln.template, fields)
            if not text.strip():
                continue
            font = self.fonts.get(ln.font_spec, text)
            block = _block(text, font, ln.size)
            cx, cy = _anchor(ln.position, 0.5, 0.5, w, h, block.width, block.height, ln.margin)
            fg_items.append(("text", text, font.key, ln.size, ln.color, 1.0, 0.0, ((round(cx, 2), round(cy, 2)),)))
            texts.append(text)
        fg = self._layer_page(w, h, fg_items) if fg_items else None
        bg = self._layer_page(w, h, bg_items) if bg_items else None
        return _PlanEntry(pno, fg, bg, tiles, texts)

    def _layer_page(self, w: float, h: float, items: list[tuple]) -> int:
        key = (round(w, 2), round(h, 2), tuple(it[:-1] if it[0] == "image" else it for it in items))
        if key in self._pages:
            self.stats["reused"] += 1
            return self._pages[key]
        pymupdf = self.pymupdf
        page = self.layer.new_page(width=w, height=h)
        shape = None
        for it in items:
            if it[0] == "image":
                _, _id, centers, iw, ih, data = it
                for cx, cy in centers:
                    page.insert_image(pymupdf.Rect(cx - iw / 2, cy - ih / 2, cx + iw / 2, cy + ih / 2),
                                      stream=data, keep_proportion=False)
            else:
                _, text, font_key, size, color, opacity, rotation, centers = it
                font = self.fonts._cache[font_key]
                block = _block(text, font, size)
                if shape is None:
                    shape = page.new_shape()
                for cx, cy in centers:
                    _draw_block(shape, block, cx, cy, rotation, color, opacity)
        if shape is not None:
            shape.commit(overlay=True)
        self._pages[key] = page.number
        self.stats["layer_pages"] += 1
        return page.number

    # ------------------------------------------------------------------------------ applying
    def finalize_fonts(self) -> None:
        if self.fonts.uses_files:
            try:
                self.layer.subset_fonts()
            except Exception:
                pass  # full fonts stay embedded; output is merely larger

    def apply(self, doc, entry: _PlanEntry) -> None:
        from zerofigure.ocr.engine import overlay_rect
        page = doc[entry.pno]
        rect = overlay_rect(page)
        rot = page.rotation % 360
        if entry.bg is not None:
            page.show_pdf_page(rect, self.layer, entry.bg, overlay=False, keep_proportion=False, rotate=rot)
        if entry.fg is not None:
            page.show_pdf_page(rect, self.layer, entry.fg, overlay=True, keep_proportion=False, rotate=rot)


def _fields_base(src: Path, doc) -> dict:
    now = _dt.datetime.now()
    title = ""
    try:
        title = (doc.metadata or {}).get("title") or ""
    except Exception:
        title = ""
    return {"date": now.strftime("%Y-%m-%d"), "time": now.strftime("%H:%M"), "filename": src.name,
            "title": title.strip() or src.stem}


def _page_fields(base: dict, k: int, n_selected: int, start: int) -> dict:
    f = dict(base)
    f["n"] = start + k
    f["total"] = start - 1 + n_selected
    return f


def _covered_by_image(page) -> bool:
    try:
        area = abs(page.rect)
        for info in page.get_image_info():
            r = mupdf().Rect(info["bbox"]) & page.rect
            if area and abs(r) >= 0.9 * area:
                return True
    except Exception:
        pass
    return False


# ===================================================================================== task
def task_watermark(params: dict, ctx: TaskContext) -> dict:
    t0 = time.perf_counter()
    pymupdf = mupdf()
    r = OperationResult(op="watermark")
    src = validate_input_file(params.get("input"), kind="pdf")
    out = validate_output_path(params.get("output"), [str(src)], ext=".pdf")
    password = params.get("password") or None
    spec = parse_spec(params)
    if spec.empty:
        raise OperationError("Nothing to add: enter watermark text, choose an image, or enable page numbers, "
                             "a header or a footer.", code="invalid_params")
    r.inputs = [str(src)]
    r.input_size = file_size(src)
    doc = open_pdf(src, password)
    wm: Watermarker | None = None
    try:
        was_encrypted = bool((doc.metadata or {}).get("encryption"))
        if count_signatures(src, password) > 0 and not params.get("allow_signature_invalidation"):
            raise OperationError("This PDF is digitally signed. Adding a watermark would invalidate the "
                                 "signature. Enable 'allow signature invalidation' to continue anyway.",
                                 code="signed_document")
        n_pages = doc.page_count
        selected = parse_page_ranges(params.get("pages"), n_pages)
        seen: set[int] = set()
        selected = [p for p in selected if not (p in seen or seen.add(p))]
        base = _fields_base(src, doc)
        wm = Watermarker(spec)
        plan: list[_PlanEntry] = []
        ctx.stage("Preparing", 0.0)
        for k, pno in enumerate(selected):
            ctx.check()
            page = doc[pno]
            fields = _page_fields(base, k, len(selected), spec.start)
            plan.append(wm.plan_page(pno, page.rect.width, page.rect.height, fields))
            ctx.progress(0.3 * (k + 1) / len(selected), "Preparing", f"Page {pno + 1}")
        wm.finalize_fonts()
        hidden: list[int] = []
        for k, entry in enumerate(plan):
            ctx.check()
            if entry.bg is not None and _covered_by_image(doc[entry.pno]):
                hidden.append(entry.pno + 1)
            wm.apply(doc, entry)
            ctx.progress(0.3 + 0.55 * (k + 1) / len(plan), "Applying", f"Page {entry.pno + 1}")
        ctx.stage("Saving", 0.87)
        with AtomicOutput(out) as ao:
            kw: dict[str, Any] = {"garbage": 1, "deflate": True}
            if was_encrypted:
                kw["encryption"] = pymupdf.PDF_ENCRYPT_KEEP
            doc.save(ao.tmp_str, **kw)
            ctx.stage("Verifying", 0.92)
            _verify(r, ao.tmp_str, src, password, n_pages, plan, selected, spec)
            if r.verification_failed:
                r.status = "failed"
                r.message = "The watermarked PDF failed verification; no file was written."
                return r.to_dict()
            final = ao.commit()
        size = file_size(final)
        r.outputs.append(OutputFile(str(final), size, "Watermarked PDF", n_pages))
        r.output_size = size
        r.warnings.extend(dict.fromkeys(wm.fonts.warnings))
        if hidden:
            r.warnings.append(f"The background watermark may be hidden by full-page images on page(s) "
                              f"{', '.join(map(str, hidden[:15]))}{'…' if len(hidden) > 15 else ''}.")
        if (spec.text and spec.text.opacity <= 0.0) or (spec.image and spec.image.opacity <= 0.0):
            r.warnings.append("The watermark opacity is 0, so it is invisible.")
        if was_encrypted:
            r.add_check("Password protection", INFO, "The output keeps the original password protection.")
        r.details = {
            "pages": [p + 1 for p in selected],
            "pages_marked": len(selected),
            "elements": [k for k, v in (("text", spec.text), ("image", spec.image)) if v]
            + (["page_numbers"] if spec.has_page_numbers else [])
            + [k for k in ("header", "footer") if isinstance(params.get(k), dict)
               and any(str(params[k].get(c) or "").strip() for c in ("left", "center", "right"))],
            "tiles_per_page": plan[0].tiles if plan else 0,
            "layer": {"text": ("background" if spec.text.background else "foreground") if spec.text else None,
                      "image": ("background" if spec.image.background else "foreground") if spec.image else None},
            "opacity": {"text": spec.text.opacity if spec.text else None,
                        "image": spec.image.opacity if spec.image else None},
            "shared_layers": wm.stats["layer_pages"],
            "encryption_preserved": was_encrypted,
            "sample_text": plan[0].texts if plan else [],
        }
        r.status = WARNING if r.warnings else SUCCESS
        r.message = f"Added to {len(selected)} of {n_pages} page{'s' if n_pages != 1 else ''}."
        r.duration = round(time.perf_counter() - t0, 3)
        ctx.progress(1.0, "Done", force=True)
        return r.to_dict()
    finally:
        if wm is not None:
            wm.close()
        doc.close()


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " ")).strip()


def _gray(page, dpi: int = 30) -> np.ndarray:
    pymupdf = mupdf()
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).astype(np.int16)


def _verify(r: OperationResult, path: str, src: Path, password: str | None, n_pages: int,
            plan: list[_PlanEntry], selected: list[int], spec: Spec) -> None:
    pymupdf = mupdf()
    try:
        out = pymupdf.open(long_path(path), filetype="pdf")
        if out.needs_pass and not out.authenticate(password or ""):
            r.add_check("Output opens", FAIL, "The output could not be opened with the original password.")
            return
    except Exception as exc:
        r.add_check("Output opens", FAIL, f"The output could not be opened: {str(exc)[:120]}")
        return
    orig = None
    try:
        r.add_check("Output opens", PASS, "The watermarked PDF opens correctly.")
        if out.page_count != n_pages:
            r.add_check("Page count", FAIL, f"Expected {n_pages} pages, found {out.page_count}.")
            return
        r.add_check("Page count", PASS, f"{n_pages} page(s), unchanged.")
        # text elements are present (checked on up to 50 pages)
        missing = []
        checked = 0
        for entry in plan[:50]:
            if not entry.texts:
                continue
            have = _norm(out[entry.pno].get_text("text"))
            have_ns = have.replace(" ", "")
            for t in entry.texts:
                want = _norm(t)
                if want and want not in have and want.replace(" ", "") not in have_ns:
                    missing.append(entry.pno + 1)
                    break
            checked += 1
        if checked:
            if missing:
                r.add_check("Text added", WARN, f"Added text could not be found by text extraction on page(s) "
                                               f"{missing[:10]} (unusual fonts or rotation).")
            else:
                r.add_check("Text added", PASS, f"Added text is present on {checked} checked page(s).")
        orig = open_pdf(src, password)
        # selected pages changed visibly, unselected pages untouched
        sel = set(selected)
        changed = 0
        sample_sel = selected[:: max(1, len(selected) // 3)][:3]
        for pno in sample_sel:
            if float(np.abs(_gray(out[pno]) - _gray(orig[pno])).max()) > 0:
                changed += 1
        if changed:
            r.add_check("Watermark visible", PASS, f"{changed} of {len(sample_sel)} sampled page(s) changed.")
        else:
            r.add_check("Watermark visible", WARN, "No visible change was detected on the sampled pages "
                                                   "(opacity 0, or hidden behind page content).")
        others = [p for p in range(n_pages) if p not in sel]
        if others:
            sample = others[:: max(1, len(others) // 3)][:3]
            same = all(np.array_equal(_gray(out[p]), _gray(orig[p])) for p in sample)
            r.add_check("Other pages unchanged", PASS if same else FAIL,
                        f"{len(sample)} unselected page(s) render identically." if same
                        else "Pages outside the selection were changed.")
        else:
            r.add_check("Other pages unchanged", SKIP, "All pages were selected.")
        r.add_check("Original untouched", INFO, "The original file was not modified.")
    finally:
        if orig is not None:
            orig.close()
        out.close()


# ===================================================================================== preview
def render_preview(input: str, page_index: int, params: dict, width_px: int, password: str | None = None) -> bytes:
    """Render one page with the watermark applied (in memory only) and return PNG bytes."""
    pymupdf = mupdf()
    src = validate_input_file(input, kind="pdf")
    try:
        width_px = int(width_px)
    except (TypeError, ValueError):
        width_px = 600
    width_px = max(16, min(4000, width_px))
    doc = open_pdf(src, password)
    tmp = None
    wm = None
    try:
        n = doc.page_count
        if not 0 <= int(page_index) < n:
            raise OperationError(f"Page {int(page_index) + 1} does not exist.", code="bad_range")
        page_index = int(page_index)
        tmp = pymupdf.open()
        tmp.insert_pdf(doc, from_page=page_index, to_page=page_index, annots=True, links=False)
        spec = parse_spec(params or {})
        try:
            selected = parse_page_ranges((params or {}).get("pages"), n)
        except OperationError:
            selected = []
        if not spec.empty and page_index in selected:
            k = selected.index(page_index)
            fields = _page_fields(_fields_base(src, doc), k, len(dict.fromkeys(selected)), spec.start)
            page = tmp[0]
            # previews only need screen resolution: decode/scale the watermark image accordingly
            preview_dpi = max(48.0, min(MAX_IMAGE_DPI, 72.0 * width_px / max(1.0, page.rect.width) * 1.25))
            max_w = None
            if spec.image is not None:
                max_w = int(math.ceil(spec.image.scale * max(page.rect.width, page.rect.height) / 72.0 * preview_dpi))
            wm = Watermarker(spec, image_dpi=preview_dpi, image_max_width=max(16, max_w or 16), png_level=1)
            entry = wm.plan_page(0, page.rect.width, page.rect.height, fields)
            wm.apply(tmp, entry)
        page = tmp[0]
        zoom = width_px / max(1.0, page.rect.width)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes("png")
    finally:
        if wm is not None:
            wm.close()
        if tmp is not None:
            tmp.close()
        doc.close()
