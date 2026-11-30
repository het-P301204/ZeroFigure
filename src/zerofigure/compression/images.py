"""Lossy image optimisation (downsampling and JPEG re-encoding) with per-image control.

Rules:

* effective resolution comes from where an image is actually drawn (page content, nested
  form XObjects and annotation appearances). For an image placed several times, the
  *largest* placement (= lowest effective dpi) decides, so visible detail is never
  under-sampled. Images whose placement cannot be determined are never downsampled.
* photographic images may be re-encoded as JPEG; line art / few-colour images, 1/2/4-bit
  images, stencil masks, JBIG2/CCITT/JPX images and images with colour-key masks or
  non-default /Decode arrays stay lossless (line art may be Flate-downsampled).
* Indexed / Separation / DeviceN / Lab images are not converted (unsafe without colour management).
* a stream is replaced ONLY when the new encoding is smaller.
* soft masks (alpha) are resampled together with their parent and kept lossless (Flate).
"""
from __future__ import annotations

import hashlib
import io
import math
import warnings
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pikepdf
from PIL import Image, ImageChops, JpegImagePlugin

from zerofigure.compression.lossless import encode_flate_image
from zerofigure.compression.modes import CompressionSettings
from zerofigure.compression.pdfutil import (DCT, GENERALIZED, clear_warnings, filters_of, int_or, is_image,
                                            resolve_colorspace, take_warnings)
from zerofigure.workers.types import TaskContext

Matrix = tuple[float, float, float, float, float, float]
IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
MAX_PIXELS = 150_000_000          # larger images are left untouched (memory safety)
MIN_IMAGE_BYTES = 2048            # tiny images: re-encoding overhead dominates
_SAFE_FAMILIES = {"DeviceGray", "DeviceRGB", "DeviceCMYK", "ICCBased", "CalRGB", "CalGray"}
_MAX_FORM_DEPTH = 12


# =========================================================================== placements
def mat_mul(m1: Matrix, m2: Matrix) -> Matrix:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (a1 * a2 + b1 * c2, a1 * b2 + b1 * d2,
            c1 * a2 + d1 * c2, c1 * b2 + d1 * d2,
            e1 * a2 + f1 * c2 + e2, e1 * b2 + f1 * d2 + f2)


def _matrix(v: Any) -> Matrix | None:
    try:
        vals = tuple(float(x) for x in v)
        return vals if len(vals) == 6 else None  # type: ignore[return-value]
    except Exception:
        return None


@dataclass
class Placements:
    """Effective resolution per image object (objgen → lowest dpi over all placements)."""
    dpi: dict[tuple[int, int], float] = field(default_factory=dict)
    count: Counter = field(default_factory=Counter)
    unknown: set[tuple[int, int]] = field(default_factory=set)
    pages_parsed: int = 0
    pages_failed: int = 0

    def effective_dpi(self, objgen: tuple[int, int]) -> float | None:
        if objgen in self.unknown:
            return None
        return self.dpi.get(objgen)


def _inherited(page_obj: Any, key: str) -> Any:
    node, depth = page_obj, 0
    while node is not None and depth < 64:
        v = node.get(key)
        if v is not None:
            return v
        node = node.get("/Parent")
        depth += 1
    return None


def _mark_unknown(resources: Any, pl: Placements, depth: int = 0) -> None:
    if resources is None or depth > _MAX_FORM_DEPTH:
        return
    try:
        xobjs = resources.get("/XObject")
        if xobjs is None:
            return
        for _name, x in xobjs.items():
            if not isinstance(x, pikepdf.Stream):
                continue
            if is_image(x):
                pl.unknown.add(x.objgen)
            elif x.get("/Subtype") == pikepdf.Name.Form:
                _mark_unknown(x.get("/Resources"), pl, depth + 1)
    except Exception:
        pass


def _walk(content: Any, resources: Any, ctm: Matrix, pl: Placements, depth: int,
          visiting: set[tuple[int, int]]) -> bool:
    try:
        instructions = pikepdf.parse_content_stream(content, "q Q cm Do")
    except Exception:
        _mark_unknown(resources, pl)
        return False
    xobjs = resources.get("/XObject") if resources is not None else None
    stack: list[Matrix] = []
    for ins in instructions:
        op = str(ins.operator)
        if op == "q":
            stack.append(ctm)
        elif op == "Q":
            if stack:
                ctm = stack.pop()
        elif op == "cm":
            m = _matrix(ins.operands)
            if m is not None:
                ctm = mat_mul(m, ctm)
        elif op == "Do" and xobjs is not None and ins.operands:
            try:
                x = xobjs.get(ins.operands[0])
            except Exception:
                x = None
            if not isinstance(x, pikepdf.Stream):
                continue
            if is_image(x):
                _record(x, ctm, pl)
            elif x.get("/Subtype") == pikepdf.Name.Form and depth < _MAX_FORM_DEPTH:
                if x.objgen in visiting:
                    continue
                fm = _matrix(x.get("/Matrix", IDENTITY)) or IDENTITY
                res = x.get("/Resources")
                visiting.add(x.objgen)
                _walk(x, res if res is not None else resources, mat_mul(fm, ctm), pl, depth + 1, visiting)
                visiting.discard(x.objgen)
    return True


def _record(img: pikepdf.Stream, ctm: Matrix, pl: Placements) -> None:
    w, h = int_or(img.get("/Width")), int_or(img.get("/Height"))
    len_x = math.hypot(ctm[0], ctm[1])
    len_y = math.hypot(ctm[2], ctm[3])
    if w <= 0 or h <= 0 or len_x < 0.01 or len_y < 0.01:
        return
    dpi = min(w / (len_x / 72.0), h / (len_y / 72.0))
    og = img.objgen
    pl.count[og] += 1
    prev = pl.dpi.get(og)
    pl.dpi[og] = dpi if prev is None else min(prev, dpi)


def _annotation_matrix(annot: Any, form: pikepdf.Stream) -> Matrix | None:
    """Matrix A from PDF 32000-1 §12.5.5 mapping the appearance BBox onto the annotation Rect."""
    try:
        rect = [float(v) for v in annot.get("/Rect")]
        bbox = [float(v) for v in form.get("/BBox")]
    except Exception:
        return None
    fm = _matrix(form.get("/Matrix", IDENTITY)) or IDENTITY
    xs, ys = [], []
    for (x, y) in ((bbox[0], bbox[1]), (bbox[2], bbox[1]), (bbox[0], bbox[3]), (bbox[2], bbox[3])):
        xs.append(fm[0] * x + fm[2] * y + fm[4])
        ys.append(fm[1] * x + fm[3] * y + fm[5])
    bw, bh = max(xs) - min(xs), max(ys) - min(ys)
    rx0, rx1 = sorted((rect[0], rect[2]))
    ry0, ry1 = sorted((rect[1], rect[3]))
    if bw <= 0 or bh <= 0:
        return None
    sx, sy = (rx1 - rx0) / bw, (ry1 - ry0) / bh
    return (sx, 0.0, 0.0, sy, rx0 - min(xs) * sx, ry0 - min(ys) * sy)


def collect_placements(pdf: pikepdf.Pdf, ctx: TaskContext | None = None) -> Placements:
    pl = Placements()
    n = len(pdf.pages)
    for i, page in enumerate(pdf.pages):
        if ctx is not None and i % 4 == 0:
            ctx.check()
            ctx.progress(i / max(1, n), None, f"Measuring image resolution, page {i + 1} of {n}")
        po = page.obj
        try:
            uu = float(po.get("/UserUnit", 1.0))
        except Exception:
            uu = 1.0
        base: Matrix = (uu, 0.0, 0.0, uu, 0.0, 0.0)
        res = _inherited(po, "/Resources")
        ok = _walk(page, res, base, pl, 0, set())
        pl.pages_parsed += 1
        if not ok:
            pl.pages_failed += 1
        annots = po.get("/Annots")
        if annots is None:
            continue
        try:
            for annot in annots:
                ap = annot.get("/AP") if isinstance(annot, pikepdf.Dictionary) else None
                if ap is None:
                    continue
                normal = ap.get("/N")
                forms = []
                if isinstance(normal, pikepdf.Stream):
                    forms.append(normal)
                elif isinstance(normal, pikepdf.Dictionary):
                    forms.extend(v for v in normal.values() if isinstance(v, pikepdf.Stream))
                for form in forms:
                    a = _annotation_matrix(annot, form)
                    fres = form.get("/Resources")
                    if a is None:
                        _mark_unknown(fres, pl)
                        continue
                    fm = _matrix(form.get("/Matrix", IDENTITY)) or IDENTITY
                    _walk(form, fres, mat_mul(fm, mat_mul(a, base)), pl, 1, {form.objgen})
        except Exception:
            continue
    return pl


# =========================================================================== image inventory
@dataclass
class ImageEntry:
    objgen: tuple[int, int]
    width: int
    height: int
    bpc: int
    filters: list[str]
    family: str
    comps: int | None
    raw_len: int
    smask: tuple[int, int] | None
    smask_len: int
    eff_dpi: float | None
    image_mask: bool

    @property
    def codec(self) -> str:
        spec = [f for f in self.filters if f not in GENERALIZED]
        if not spec:
            return "flate" if self.filters else "raw"
        return {"/DCTDecode": "jpeg", "/DCT": "jpeg", "/JPXDecode": "jpx", "/JBIG2Decode": "jbig2",
                "/CCITTFaxDecode": "ccitt", "/CCF": "ccitt"}.get(spec[-1], "other")


def mask_targets(pdf: pikepdf.Pdf) -> set[tuple[int, int]]:
    """objgens used as /SMask or stencil /Mask by some image (processed with their parent)."""
    out: set[tuple[int, int]] = set()
    for o in list(pdf.objects):
        if not is_image(o):
            continue
        for key in ("/SMask", "/Mask"):
            v = o.get(key)
            if isinstance(v, pikepdf.Stream):
                out.add(v.objgen)
    return out


def _stream_len(o: pikepdf.Stream) -> int:
    n = int_or(o.get("/Length"), -1)
    return n if n >= 0 else len(o.read_raw_bytes())


def inventory(pdf: pikepdf.Pdf, placements: Placements) -> list[ImageEntry]:
    masks = mask_targets(pdf)
    entries = []
    for o in list(pdf.objects):
        if not is_image(o) or o.objgen in masks:
            continue
        try:
            fam, comps, _ = resolve_colorspace(o.get("/ColorSpace"))
            sm = o.get("/SMask")
            smask = sm.objgen if isinstance(sm, pikepdf.Stream) else None
            smask_len = int_or(sm.get("/Length")) if isinstance(sm, pikepdf.Stream) else 0
            entries.append(ImageEntry(
                objgen=o.objgen, width=int_or(o.get("/Width")), height=int_or(o.get("/Height")),
                bpc=int_or(o.get("/BitsPerComponent"), 1), filters=filters_of(o), family=fam, comps=comps,
                raw_len=_stream_len(o), smask=smask, smask_len=smask_len,
                eff_dpi=placements.effective_dpi(o.objgen), image_mask=o.get("/ImageMask") is True))
        except Exception:
            continue
    return entries


# =========================================================================== codec helpers
def estimate_jpeg_quality(im: Image.Image) -> int | None:
    """Approximate libjpeg quality from the luminance quantisation table."""
    q = getattr(im, "quantization", None)
    if not q or 0 not in q:
        return None
    std = [16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56,
           14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113,
           92, 49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99]
    table = list(q[0])
    if len(table) != 64:
        return None
    # Tables may be stored in zigzag order - the ratio of sums is order independent.
    scale = 100.0 * sum(table) / sum(std)
    if scale <= 0:
        return 100
    quality = (200.0 - scale) / 2.0 if scale <= 100 else 5000.0 / scale
    return int(max(1, min(100, round(quality))))


def jpeg_sampling(im: Image.Image) -> int:
    try:
        return int(JpegImagePlugin.get_sampling(im))
    except Exception:
        return -1


def encode_jpeg(im: Image.Image, quality: int, subsampling: int) -> bytes | None:
    """JPEG-encode ``im`` (L/RGB/CMYK, true sample values) for a /DCTDecode stream."""
    buf = io.BytesIO()
    if im.mode == "CMYK":
        # Pillow writes an Adobe APP14 marker for CMYK; PDF viewers (Acrobat, MuPDF) then treat
        # the samples as inverted (Adobe convention), so store inverted values.
        ImageChops.invert(im).save(buf, "JPEG", quality=quality, optimize=True, subsampling=0)
        data = buf.getvalue()
        if b"Adobe" not in data[:4096]:
            return None
        return data
    kwargs: dict[str, Any] = {"quality": quality, "optimize": True}
    if im.mode == "RGB":
        kwargs["subsampling"] = max(0, min(2, subsampling))
    im.save(buf, "JPEG", **kwargs)
    return buf.getvalue()


def is_photographic(im: Image.Image) -> bool:
    """Heuristic: many distinct colours not dominated by a few flat ones → photo-like."""
    t = im if im.mode in ("L", "RGB") else im.convert("RGB")
    t = t.copy()
    t.thumbnail((128, 128), Image.NEAREST)
    a = np.asarray(t)
    if a.ndim == 3:
        flat = (a[..., 0].astype(np.uint32) << 16) | (a[..., 1].astype(np.uint32) << 8) | a[..., 2]
    else:
        flat = a.astype(np.uint32)
    _vals, counts = np.unique(flat.ravel(), return_counts=True)
    if len(counts) <= 64:
        return False
    top = np.sort(counts)[::-1][:8].sum() / flat.size
    return top < 0.6


# =========================================================================== processing
@dataclass
class ImageReport:
    total: int = 0
    recompressed: int = 0
    downsampled: int = 0
    skipped: int = 0
    grayscale: int = 0
    bytes_before: int = 0
    bytes_after: int = 0
    reasons: Counter = field(default_factory=Counter)
    max_dpi: float | None = None

    def counts(self) -> dict[str, int]:
        return {"total": self.total, "recompressed": self.recompressed, "downsampled": self.downsampled,
                "skipped": self.skipped}


class _Skip(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _decode_samples(pdf: pikepdf.Pdf, obj: pikepdf.Stream, w: int, h: int, comps: int, bpc: int) -> Image.Image:
    clear_warnings(pdf)
    try:
        data = obj.read_bytes(pikepdf.StreamDecodeLevel.specialized)
    except Exception:
        raise _Skip("undecodable")
    if take_warnings(pdf):
        raise _Skip("damaged stream")
    if bpc == 16:
        if len(data) != w * h * comps * 2:
            raise _Skip("size mismatch")
        arr = (np.frombuffer(data, dtype=">u2") >> 8).astype(np.uint8)
    else:
        if len(data) != w * h * comps:
            raise _Skip("size mismatch")
        arr = np.frombuffer(data, dtype=np.uint8)
    mode = {1: "L", 3: "RGB", 4: "CMYK"}[comps]
    if comps == 1:
        return Image.fromarray(arr.reshape(h, w), "L")
    return Image.frombuffer(mode, (w, h), arr.tobytes(), "raw", mode, 0, 1)


def _jpeg_bytes(pdf: pikepdf.Pdf, obj: pikepdf.Stream, filters: list[str]) -> bytes:
    if len(filters) == 1:
        return obj.read_raw_bytes()
    # Generalized filters wrapped around the DCT data: decode just those.
    tmp = pikepdf.Stream(pdf, obj.read_raw_bytes())
    tmp.Filter = pikepdf.Array([pikepdf.Name(f) for f in filters[:-1]])
    dp = obj.get("/DecodeParms")
    if isinstance(dp, pikepdf.Array):
        tmp.DecodeParms = pikepdf.Array(list(dp)[:-1])
    clear_warnings(pdf)
    try:
        data = tmp.read_bytes(pikepdf.StreamDecodeLevel.specialized)
    except Exception:
        raise _Skip("undecodable")
    if take_warnings(pdf):
        raise _Skip("damaged stream")
    return data


def _open_jpeg(data: bytes, w: int, h: int, comps: int, draft_size: tuple[int, int] | None) -> Image.Image:
    try:
        im = Image.open(io.BytesIO(data))
        if im.format != "JPEG" or im.size != (w, h):
            raise _Skip("jpeg header mismatch")
        expected = {1: "L", 3: "RGB", 4: "CMYK"}[comps]
        if im.mode != expected:
            raise _Skip("jpeg colour mismatch")
        if draft_size is not None:
            im.draft(im.mode, draft_size)
        im.load()
    except _Skip:
        raise
    except Exception:
        raise _Skip("undecodable jpeg")
    if im.mode == "CMYK" and "adobe" in im.info:
        im = ImageChops.invert(im)  # Adobe convention: stored inverted
    return im


def _default_decode(decode: Any, comps: int) -> bool:
    if decode is None:
        return True
    try:
        vals = [float(v) for v in decode]
    except Exception:
        return False
    return vals == [0.0, 1.0] * comps


def _resize(im: Image.Image, size: tuple[int, int]) -> Image.Image:
    if im.size == size:
        return im
    return im.resize(size, Image.LANCZOS, reducing_gap=3.0)


def _process_smask(pdf: pikepdf.Pdf, sm: pikepdf.Stream, pw: int, ph: int, nw: int, nh: int) -> bool:
    """Resample a parent's soft mask to match its new size (lossless Flate). True if replaced."""
    sw, sh = int_or(sm.get("/Width")), int_or(sm.get("/Height"))
    if (sw, sh) == (nw, nh) or sw <= 0 or sh <= 0:
        return False
    if int_or(sm.get("/BitsPerComponent")) != 8 or "/Matte" in sm or "/Decode" in sm:
        return False
    fam, comps, _ = resolve_colorspace(sm.get("/ColorSpace", pikepdf.Name.DeviceGray))
    if comps != 1 or fam not in ("DeviceGray", ""):
        return False
    filters = filters_of(sm)
    if any(f not in GENERALIZED for f in filters):
        return False
    im = _decode_samples(pdf, sm, sw, sh, 1, 8)
    tw = max(1, round(sw * nw / pw)) if (sw, sh) != (pw, ph) else nw
    th = max(1, round(sh * nh / ph)) if (sw, sh) != (pw, ph) else nh
    small = _resize(im, (tw, th))
    data, parms = encode_flate_image(small.tobytes(), tw, th, 1, 8)
    if len(data) >= len(sm.read_raw_bytes()):
        return False
    sm.write(data, filter=pikepdf.Name.FlateDecode, decode_parms=parms, type_check=False)
    sm.Width, sm.Height, sm.BitsPerComponent = tw, th, 8
    if "/DL" in sm:
        del sm["/DL"]
    return True


def process_image(pdf: pikepdf.Pdf, obj: pikepdf.Stream, eff_dpi: float | None, settings: CompressionSettings,
                  cache: dict[bytes, tuple]) -> tuple[bool, bool]:
    """Optimise one image XObject. Returns (replaced, downsampled); raises _Skip(reason)."""
    w, h = int_or(obj.get("/Width")), int_or(obj.get("/Height"))
    if w <= 0 or h <= 0:
        raise _Skip("invalid size")
    if obj.get("/ImageMask") is True:
        raise _Skip("stencil mask")
    filters = filters_of(obj)
    if "" in filters or "/F" in obj:
        raise _Skip("unsupported filter")
    codecs = [f for f in filters if f not in GENERALIZED]
    if codecs and (len(codecs) > 1 or codecs[0] not in DCT or filters[-1] not in DCT):
        raise _Skip("bilevel/JPEG2000 codec" if codecs else "unsupported filter")
    is_dct = bool(codecs)
    bpc = int_or(obj.get("/BitsPerComponent"))
    if bpc not in (8, 16) or (is_dct and bpc != 8):
        raise _Skip("low bit depth (line art)")
    fam, comps, _ = resolve_colorspace(obj.get("/ColorSpace"))
    if fam not in _SAFE_FAMILIES or comps not in (1, 3, 4):
        raise _Skip("colour space kept (indexed/spot/Lab)")
    if not _default_decode(obj.get("/Decode"), comps):
        raise _Skip("custom decode array")
    if isinstance(obj.get("/Mask"), pikepdf.Array):
        raise _Skip("colour-key mask")
    sm = obj.get("/SMask")
    if isinstance(sm, pikepdf.Stream) and "/Matte" in sm:
        raise _Skip("pre-multiplied soft mask")
    raw_len = len(obj.read_raw_bytes())
    if raw_len < MIN_IMAGE_BYTES:
        raise _Skip("tiny")
    if w * h > MAX_PIXELS:
        raise _Skip("too large")

    # --- what would we do?
    nw, nh = w, h
    if settings.image_dpi and eff_dpi and eff_dpi > settings.image_dpi * settings.downsample_factor:
        s = settings.image_dpi / eff_dpi
        nw, nh = max(1, round(w * s)), max(1, round(h * s))
    downsample = (nw, nh) != (w, h) and nw <= w and nh <= h
    if not downsample:
        nw, nh = w, h
    to_gray = settings.color == "grayscale" and comps in (3, 4)
    if not downsample and not to_gray and settings.image_format == "keep":
        raise _Skip("within resolution limit")

    # --- decode
    orig_quality, orig_sampling = None, -1
    if is_dct:
        data = _jpeg_bytes(pdf, obj, filters)
        draft = (nw, nh) if downsample and nw * 2 <= w and nh * 2 <= h else None
        try:
            with Image.open(io.BytesIO(data)) as probe:
                orig_quality = estimate_jpeg_quality(probe)
                orig_sampling = jpeg_sampling(probe)
        except Exception:
            raise _Skip("undecodable jpeg")
        if (not downsample and not to_gray and orig_quality is not None
                and orig_quality <= settings.jpeg_quality + 2):
            raise _Skip("already compressed")
        im = _open_jpeg(data, w, h, comps, draft)
    else:
        im = _decode_samples(pdf, obj, w, h, comps, bpc)

    # --- choose encoding
    if settings.image_format == "jpeg":
        target = "jpeg"
    elif settings.image_format == "keep":
        target = "jpeg" if is_dct else "flate"
    else:
        target = "jpeg" if (is_dct or is_photographic(im)) else "flate"
    if target == "flate" and not downsample and not to_gray and bpc == 8:
        raise _Skip("line art kept lossless")

    # --- transform
    im = _resize(im, (nw, nh))
    if to_gray:
        im = (im.convert("RGB") if im.mode == "CMYK" else im).convert("L")
    out_comps = {"L": 1, "RGB": 3, "CMYK": 4}[im.mode]

    # Collision-resistant: a crafted file must not be able to make two different images share a cache slot.
    key = hashlib.blake2b(im.tobytes(), digest_size=32).digest() + repr((im.size, im.mode, target, settings.jpeg_quality,
                                                      settings.chroma_subsampling)).encode()
    cached = cache.get(key)
    if cached is not None:
        new_data, filt, parms = cached
    else:
        if target == "jpeg":
            sub = settings.chroma_subsampling
            if orig_sampling >= 0:
                sub = max(sub, orig_sampling)
            new_data = encode_jpeg(im, settings.jpeg_quality, sub)
            filt, parms = pikepdf.Name.DCTDecode, None
            if new_data is None:  # CMYK JPEG not representable safely → lossless
                new_data, parms = encode_flate_image(im.tobytes(), nw, nh, out_comps, 8)
                filt = pikepdf.Name.FlateDecode
        else:
            new_data, parms = encode_flate_image(im.tobytes(), nw, nh, out_comps, 8)
            filt = pikepdf.Name.FlateDecode
        cache[key] = (new_data, filt, parms)

    limit = raw_len
    if is_dct and not downsample and not to_gray:
        limit = int(raw_len * (1.0 - settings.min_jpeg_gain))  # avoid generation loss for tiny gains
    if len(new_data) >= limit:
        raise _Skip("not smaller")

    # --- replace (dictionary keys other than geometry/encoding are preserved)
    obj.write(new_data, filter=filt, decode_parms=parms, type_check=False)
    obj.Width, obj.Height, obj.BitsPerComponent = nw, nh, 8
    for k in ("/DL", "/DP"):
        if k in obj:
            del obj[k]
    if to_gray:
        obj.ColorSpace = pikepdf.Name.DeviceGray
        if "/Decode" in obj:
            del obj["/Decode"]
    if downsample and isinstance(sm, pikepdf.Stream):
        try:
            _process_smask(pdf, sm, w, h, nw, nh)
        except _Skip:
            pass
    return True, downsample


def optimise_images(pdf: pikepdf.Pdf, settings: CompressionSettings, ctx: TaskContext,
                    placements: Placements | None = None) -> ImageReport:
    report = ImageReport()
    if placements is None:
        placements = collect_placements(pdf, ctx.scaled(0.0, 0.1))
        ctx = ctx.scaled(0.1, 1.0)
    entries = inventory(pdf, placements)
    report.total = len(entries)
    dpis = [e.eff_dpi for e in entries if e.eff_dpi]
    report.max_dpi = max(dpis) if dpis else None
    total_bytes = sum(e.raw_len for e in entries) or 1
    done_bytes = 0
    cache: dict[bytes, tuple] = {}
    for i, e in enumerate(entries):
        ctx.check()
        ctx.progress(done_bytes / total_bytes, None, f"Image {i + 1} of {len(entries)}")
        obj = pdf.get_object(e.objgen)
        report.bytes_before += e.raw_len
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", Image.DecompressionBombWarning)
                replaced, down = process_image(pdf, obj, e.eff_dpi, settings, cache)
        except _Skip as s:
            report.skipped += 1
            report.reasons[s.reason] += 1
            report.bytes_after += e.raw_len
        except (MemoryError, Image.DecompressionBombError):
            report.skipped += 1
            report.reasons["too large"] += 1
            report.bytes_after += e.raw_len
        except (pikepdf.PdfError, OSError, ValueError, KeyError, TypeError) as exc:  # decoder problems
            report.skipped += 1
            report.reasons[f"error: {type(exc).__name__}"] += 1
            report.bytes_after += e.raw_len
        else:
            report.recompressed += int(replaced)
            report.downsampled += int(down)
            if settings.color == "grayscale" and e.comps in (3, 4):
                report.grayscale += 1
            report.bytes_after += len(obj.read_raw_bytes())
        done_bytes += e.raw_len
    ctx.progress(1.0)
    return report
