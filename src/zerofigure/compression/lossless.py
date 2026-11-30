"""Strict lossless structural optimisation with pikepdf / QPDF.

What this pass does (never touching decoded content):

* decodes streams that only use *generalized* filters (Flate, LZW, ASCIIHex, ASCII85,
  RunLength) and re-encodes them with Flate level 9 — for raster data also with PNG
  predictors — keeping the result only when it is smaller and decodes back identically;
* strips redundant ASCII wrappers in front of image codecs (DCT/JPX/JBIG2/CCITT data is
  never decoded);
* compresses uncompressed streams (QPDF ``compress_streams``);
* merges byte-identical image XObjects, embedded font files and ICC profiles;
* removes unreferenced page resources; QPDF writes only reachable objects;
* packs objects into compressed object streams; optional linearisation;
* optional metadata / thumbnail stripping (only when requested).

Text, vectors, fonts, image samples, annotations, links, outlines, structure tree, forms and
(unless stripping was requested) metadata are preserved.
"""
from __future__ import annotations

import hashlib
import zlib
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pikepdf

from zerofigure.compression.modes import CompressionSettings
from zerofigure.compression.pdfutil import (GENERALIZED, IMAGE_CODECS, as_filter_value, as_parms_value,
                                            clear_warnings, filters_of, int_or, is_image, parms_of,
                                            resolve_colorspace, stream_dict_key, take_warnings)
from zerofigure.workers.types import TaskContext

FLATE_LEVEL = 9
_SKIP_TYPES = {"/XRef", "/ObjStm", "/Metadata"}
_SAMPLE_BYTES = 1 << 20            # bytes used to choose between predictor / plain flate on big images
_PREDICTOR_ROW_CHUNK = 256


@dataclass
class StructureReport:
    streams_examined: int = 0
    streams_recompressed: int = 0
    bytes_saved_streams: int = 0
    duplicates_merged: int = 0
    thumbnails_removed: int = 0
    metadata_stripped: bool = False
    unused_resources_removed: bool = False
    input_damaged: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if k != "warnings"}


# --------------------------------------------------------------------------- flate helpers
def png_predict(raw: bytes, width: int, height: int, colors: int, bpc: int) -> bytes | None:
    """Apply PNG predictors (adaptive per row, like libpng) to raw sample rows.

    Returns the filtered bytes (each row prefixed with its filter type) suitable for
    ``/FlateDecode`` with ``/DecodeParms << /Predictor 15 ... >>``, or None if the data does
    not match the declared geometry.
    """
    if width <= 0 or height <= 0 or colors <= 0 or bpc not in (1, 2, 4, 8, 16):
        return None
    row_bytes = (width * colors * bpc + 7) // 8
    if len(raw) != row_bytes * height:
        return None
    bpp = max(1, (colors * bpc) // 8)
    src = np.frombuffer(raw, dtype=np.uint8).reshape(height, row_bytes)
    out = np.empty((height, row_bytes + 1), dtype=np.uint8)
    for r0 in range(0, height, _PREDICTOR_ROW_CHUNK):
        r1 = min(height, r0 + _PREDICTOR_ROW_CHUNK)
        a = src[r0:r1].astype(np.int16)
        up = np.zeros_like(a)
        if r0 > 0:
            up[0] = src[r0 - 1]
        up[1:] = a[:-1]
        left = np.zeros_like(a)
        left[:, bpp:] = a[:, :-bpp]
        ul = np.zeros_like(a)
        ul[:, bpp:] = up[:, :-bpp]
        p = left + up - ul
        pa, pb, pc = np.abs(p - left), np.abs(p - up), np.abs(p - ul)
        paeth_pred = np.where((pa <= pb) & (pa <= pc), left, np.where(pb <= pc, up, ul))
        cands = np.stack([a, a - left, a - up, a - ((left + up) >> 1), a - paeth_pred]) & 0xFF
        signed = np.where(cands > 127, 256 - cands, cands).sum(axis=2, dtype=np.int64)
        choice = signed.argmin(axis=0)
        rows = np.arange(r1 - r0)
        out[r0:r1, 0] = choice.astype(np.uint8)
        out[r0:r1, 1:] = cands[choice, rows].astype(np.uint8)
    return out.tobytes()


def flate(data: bytes) -> bytes:
    return zlib.compress(data, FLATE_LEVEL)


def encode_flate_image(raw: bytes, width: int, height: int, colors: int, bpc: int) -> tuple[bytes, Any]:
    """Best lossless Flate encoding of raw image samples → (data, decode_parms or None)."""
    plain_sample = raw if len(raw) <= _SAMPLE_BYTES * 2 else raw[:_SAMPLE_BYTES]
    pred = png_predict(raw, width, height, colors, bpc)
    if pred is None:
        return flate(raw), None
    parms = pikepdf.Dictionary(Predictor=15, Colors=colors, BitsPerComponent=bpc, Columns=width)
    if len(raw) <= _SAMPLE_BYTES * 2:
        a, b = flate(raw), flate(pred)
        return (b, parms) if len(b) < len(a) else (a, None)
    # Large image: decide on a sample, then compress fully only the winner.
    ratio = len(plain_sample) / len(raw)
    pred_sample = pred[: int(len(pred) * ratio)]
    if len(zlib.compress(pred_sample, 6)) < len(zlib.compress(plain_sample, 6)):
        return flate(pred), parms
    return flate(raw), None


# --------------------------------------------------------------------------- per-stream recompression
def _peel_prefix(pdf: pikepdf.Pdf, obj: pikepdf.Stream, filters: list[str], parms: list[Any]) -> bool:
    """Remove leading generalized filters wrapped around an image codec if that saves bytes."""
    k = 0
    while k < len(filters) and filters[k] in GENERALIZED:
        k += 1
    if k == 0 or k == len(filters):
        return False
    rest = filters[k:]
    if any(f not in IMAGE_CODECS for f in rest):
        return False  # unknown or /Crypt filter — leave untouched
    raw = obj.read_raw_bytes()
    tmp = pikepdf.Stream(pdf, raw)
    tmp.Filter = as_filter_value(filters[:k])
    pv = as_parms_value(parms[:k])
    if pv is not None:
        tmp.DecodeParms = pv
    clear_warnings(pdf)
    try:
        inner = tmp.read_bytes(pikepdf.StreamDecodeLevel.specialized)
    except Exception:
        return False
    if take_warnings(pdf) or len(inner) >= len(raw):
        return False
    rest_parms = parms[k:]
    obj.write(inner, filter=as_filter_value(rest), decode_parms=as_parms_value(rest_parms), type_check=False)
    return True


def _image_geometry(obj: pikepdf.Stream) -> tuple[int, int, int, int] | None:
    w, h = int_or(obj.get("/Width")), int_or(obj.get("/Height"))
    if obj.get("/ImageMask") is True:
        return (w, h, 1, 1)
    bpc = int_or(obj.get("/BitsPerComponent"))
    _fam, comps, _ = resolve_colorspace(obj.get("/ColorSpace"))
    if not comps or w <= 0 or h <= 0:
        return None
    return (w, h, comps, bpc)


def recompress_stream(pdf: pikepdf.Pdf, obj: pikepdf.Stream) -> int:
    """Losslessly re-encode one stream if it gets smaller. Returns bytes saved."""
    if obj.get("/Type") in _SKIP_TYPES or "/F" in obj:
        return 0
    filters = filters_of(obj)
    if "" in filters:
        return 0
    parms = parms_of(obj, len(filters))
    if filters and any(f not in GENERALIZED for f in filters):
        before = len(obj.read_raw_bytes())
        if _peel_prefix(pdf, obj, filters, parms):
            return before - len(obj.read_raw_bytes())
        return 0
    raw = obj.read_raw_bytes()
    raw_len = len(raw)
    if filters:
        clear_warnings(pdf)
        try:
            decoded = obj.read_bytes(pikepdf.StreamDecodeLevel.specialized)
        except Exception:
            return 0
        if take_warnings(pdf):
            return 0  # damaged data: never re-encode what may be a partial decode
    else:
        decoded = raw
    best, best_parms = None, None
    geom = _image_geometry(obj) if is_image(obj) else None
    if geom is not None:
        best, best_parms = encode_flate_image(decoded, *geom)
    else:
        best = flate(decoded)
    if len(best) >= raw_len:
        return 0
    old_filter, old_parms, old_dp = obj.get("/Filter"), obj.get("/DecodeParms"), obj.get("/DP")
    obj.write(best, filter=pikepdf.Name.FlateDecode, decode_parms=best_parms, type_check=False)
    if old_dp is not None:
        del obj["/DP"]
    if best_parms is not None:
        # Verify the predictor encoding round-trips exactly before keeping it.
        ok = False
        try:
            ok = obj.read_bytes(pikepdf.StreamDecodeLevel.specialized) == decoded
        except Exception:
            ok = False
        if not ok:
            obj.write(raw, filter=old_filter, decode_parms=old_parms, type_check=False)
            if old_dp is not None:
                obj["/DP"] = old_dp
            return 0
    return raw_len - len(best)


def recompress_streams(pdf: pikepdf.Pdf, ctx: TaskContext, report: StructureReport) -> None:
    streams = [o for o in list(pdf.objects) if isinstance(o, pikepdf.Stream)]
    total = len(streams) or 1
    for i, obj in enumerate(streams):
        if i % 8 == 0:
            ctx.check()
            ctx.progress(i / total, None, f"Stream {i + 1} of {total}")
        report.streams_examined += 1
        try:
            saved = recompress_stream(pdf, obj)
        except (pikepdf.PdfError, ValueError, TypeError, zlib.error):
            saved = 0
        if saved > 0:
            report.streams_recompressed += 1
            report.bytes_saved_streams += saved
    ctx.progress(1.0, None, None)


# --------------------------------------------------------------------------- duplicates
def _dedupe_candidates(pdf: pikepdf.Pdf) -> list[pikepdf.Stream]:
    objs = list(pdf.objects)
    fontfiles: set[tuple[int, int]] = set()
    for o in objs:
        try:
            if isinstance(o, pikepdf.Dictionary) and o.get("/Type") == pikepdf.Name.FontDescriptor:
                for key in ("/FontFile", "/FontFile2", "/FontFile3"):
                    v = o.get(key)
                    if isinstance(v, pikepdf.Stream):
                        fontfiles.add(v.objgen)
        except Exception:
            continue
    out = []
    icc_keys = {"/Length", "/Filter", "/DecodeParms", "/N", "/Alternate", "/Range", "/Metadata", "/DL"}
    for o in objs:
        if not isinstance(o, pikepdf.Stream):
            continue
        try:
            if is_image(o) or o.objgen in fontfiles:
                out.append(o)
            elif "/N" in o and set(o.keys()) <= icc_keys:
                out.append(o)  # ICC profile
        except Exception:
            continue
    return out


def _repoint(pdf: pikepdf.Pdf, remap: dict[tuple[int, int], pikepdf.Object]) -> None:
    """Replace every reference to a key of ``remap`` by a reference to its value."""
    roots: list[Any] = [pdf.trailer]
    for o in list(pdf.objects):
        if isinstance(o, (pikepdf.Dictionary, pikepdf.Array, pikepdf.Stream)):
            roots.append(o)
    for root in roots:
        stack = [root]
        while stack:
            c = stack.pop()
            if isinstance(c, pikepdf.Array):
                for i in range(len(c)):
                    v = c[i]
                    if isinstance(v, pikepdf.Object):
                        if v.is_indirect:
                            if v.objgen in remap:
                                c[i] = remap[v.objgen]
                        elif isinstance(v, (pikepdf.Dictionary, pikepdf.Array)):
                            stack.append(v)
            else:  # Dictionary or Stream (dictionary part)
                for k in list(c.keys()):
                    v = c.get(k)
                    if isinstance(v, pikepdf.Object):
                        if v.is_indirect:
                            if v.objgen in remap:
                                c[k] = remap[v.objgen]
                        elif isinstance(v, (pikepdf.Dictionary, pikepdf.Array)):
                            stack.append(v)


def dedupe_streams(pdf: pikepdf.Pdf, ctx: TaskContext | None = None) -> int:
    """Merge byte-identical images, font files and ICC profiles. Returns objects merged."""
    merged = 0
    for _round in range(4):  # repeat: merging SMasks can make their parent images identical
        if ctx is not None:
            ctx.check()
        groups: dict[tuple[int, str], list[pikepdf.Stream]] = {}
        for o in _dedupe_candidates(pdf):
            try:
                # group by declared length + dictionary first; raw bytes are hashed only within groups
                groups.setdefault((int_or(o.get("/Length"), -1), stream_dict_key(o)), []).append(o)
            except Exception:
                continue
        remap: dict[tuple[int, int], pikepdf.Object] = {}
        for objs in groups.values():
            if len(objs) < 2:
                continue
            by_hash: dict[bytes, pikepdf.Stream] = {}
            for o in objs:
                h = hashlib.sha256(o.read_raw_bytes()).digest()
                keep = by_hash.get(h)
                if keep is None:
                    by_hash[h] = o
                else:
                    remap[o.objgen] = keep
        if not remap:
            break
        _repoint(pdf, remap)
        merged += len(remap)
    return merged


# --------------------------------------------------------------------------- metadata / thumbnails
def strip_metadata(pdf: pikepdf.Pdf) -> bool:
    changed = False
    if "/Info" in pdf.trailer:
        del pdf.trailer["/Info"]
        changed = True
    if "/Metadata" in pdf.Root:
        del pdf.Root["/Metadata"]
        changed = True
    return changed


def strip_thumbnails(pdf: pikepdf.Pdf) -> int:
    n = 0
    for page in pdf.pages:
        if "/Thumb" in page.obj:
            del page.obj["/Thumb"]
            n += 1
    return n


# --------------------------------------------------------------------------- save
def _version_tuple(v: str) -> tuple[int, int]:
    try:
        a, b = str(v).split(".")[:2]
        return int(a), int(b)
    except Exception:
        return (1, 7)


def pdfa_part(pdf: pikepdf.Pdf) -> int | None:
    """PDF/A part (1, 2, 3, 4) claimed in the XMP metadata, or None."""
    if "/Metadata" not in pdf.Root:
        return None
    try:
        status = pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False).pdfa_status
        return int(status[0]) if status and status[0].isdigit() else None
    except Exception:
        return None


def save_pdf(pdf: pikepdf.Pdf, path: str, settings: CompressionSettings, *, linearize: bool = False,
             ctx: TaskContext | None = None) -> None:
    """Serialise with QPDF using the structural settings (never re-encodes existing streams).

    PDF/A-1 files (based on PDF 1.4) keep classic xref tables: no object streams, version 1.4.
    """
    osm = pikepdf.ObjectStreamMode.generate if settings.object_streams else pikepdf.ObjectStreamMode.disable
    kwargs: dict[str, Any] = {}
    part = pdfa_part(pdf)
    if part is not None:
        kwargs["fix_metadata_version"] = False
        if part == 1:
            osm = pikepdf.ObjectStreamMode.disable
            kwargs["force_version"] = "1.4"
    compat = settings.compat_level
    if compat and compat != "keep" and part != 1:
        if _version_tuple(compat) < (1, 5):
            osm = pikepdf.ObjectStreamMode.disable
        if _version_tuple(compat) < _version_tuple(pdf.pdf_version):
            kwargs["force_version"] = compat
        else:
            kwargs["min_version"] = compat
        if part is not None and _version_tuple(compat) > (1, 7):
            kwargs.pop("min_version", None)  # PDF/A-2/3 are based on PDF 1.7

    def _progress(pct: int) -> None:
        if ctx is not None:
            ctx.progress(pct / 100.0)

    if "/Size" not in pdf.trailer:
        # A trailer reconstructed from a damaged file may lack /Size; QPDF only writes the (recomputed)
        # /Size when the key exists, and an xref stream without /Size is unreadable.
        pdf.trailer.Size = 0
    pikepdf.settings.set_flate_compression_level(FLATE_LEVEL)
    try:
        pdf.save(path, compress_streams=True, stream_decode_level=pikepdf.StreamDecodeLevel.none,
                 recompress_flate=False, object_stream_mode=osm, linearize=linearize, encryption=False,
                 preserve_pdfa=True, progress=_progress if ctx is not None else None, **kwargs)
    finally:
        pikepdf.settings.set_flate_compression_level(-1)


# --------------------------------------------------------------------------- driver
def optimise_structure(pdf: pikepdf.Pdf, settings: CompressionSettings, ctx: TaskContext) -> StructureReport:
    report = StructureReport()
    if settings.strip_metadata:
        if pdfa_part(pdf) is not None:
            report.warnings.append("Removing the metadata also removes the PDF/A identification; the result is no "
                                   "longer a PDF/A file.")
        if "/StructTreeRoot" in pdf.Root:
            report.warnings.append("Removing XMP metadata may affect PDF/UA (accessibility) conformance.")
        report.metadata_stripped = strip_metadata(pdf)
    if settings.strip_thumbnails:
        report.thumbnails_removed = strip_thumbnails(pdf)
    if settings.remove_unused:
        try:
            pdf.remove_unreferenced_resources()
            report.unused_resources_removed = True
        except Exception:
            report.warnings.append("Unused resources could not be analysed; they were kept.")
    ctx.check()
    if settings.recompress_streams:
        recompress_streams(pdf, ctx.scaled(0.0, 0.9), report)
    if settings.remove_duplicates:
        ctx.progress(0.92, None, "Merging duplicate images and fonts")
        report.duplicates_merged = dedupe_streams(pdf, ctx)
    ctx.progress(1.0)
    return report


def run_lossless(src: str, dst: str, settings: CompressionSettings, ctx: TaskContext,
                 password: str | None = None) -> StructureReport:
    """Open ``src``, optimise its structure losslessly and save the result to ``dst``."""
    from zerofigure.utils.pdfio import open_pike

    pdf = open_pike(src, password)
    try:
        open_warnings = take_warnings(pdf)
        try:
            n_pages = len(pdf.pages)
        except Exception:
            n_pages = 0
        if n_pages == 0:
            from zerofigure.workers.types import OperationError
            raise OperationError("The PDF's page tree could not be read; the file is damaged.", code="damaged",
                                 hint="Try Repair PDF first.")
        report = optimise_structure(pdf, settings, ctx.scaled(0.0, 0.85))
        if open_warnings:
            report.input_damaged = True
            report.warnings.append("The input file has structural damage that was repaired while reading it.")
        ctx.check()
        ctx.progress(0.86, None, "Saving optimised structure")
        save_pdf(pdf, dst, settings, ctx=ctx.scaled(0.86, 1.0))
    finally:
        pdf.close()
    # The structural result must re-open cleanly before anything is built on it.
    try:
        with pikepdf.open(dst) as check:
            ok = len(check.pages) == n_pages
    except pikepdf.PdfError:
        ok = False
    if not ok:
        from zerofigure.workers.types import OperationError
        raise OperationError("The optimised structure could not be re-read; the input appears to be damaged.",
                             code="damaged", hint="Try Repair PDF first.")
    return report
