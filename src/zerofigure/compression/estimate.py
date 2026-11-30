"""Fast, honest size estimates for the ``analyze_compression`` operation.

Estimates are built from real measurements on samples rather than rules of thumb:

* lossless: generalized-filter and uncompressed streams are re-encoded (Flate 9, with PNG
  predictors for raster data) on byte samples and extrapolated; object-stream packing is
  estimated per uncompressed object;
* lossy modes: the actual image pipeline (same code as compression) runs in memory on the
  largest images (covering most image bytes) and the savings are extrapolated to the rest.

``confidence`` is "medium" when the measured sample covers most of the bytes concerned and
"low" otherwise (or when the lossy part dominates and depends on image content).
"""
from __future__ import annotations

import time
import zlib
from typing import Any

import pikepdf

from zerofigure.compression.images import (ImageEntry, _Skip, collect_placements, inventory, mask_targets,
                                           process_image)
from zerofigure.compression.lossless import encode_flate_image
from zerofigure.compression.modes import preset
from zerofigure.compression.pdfutil import GENERALIZED, filters_of, int_or, is_image, resolve_colorspace
from zerofigure.security.paths import validate_input_file
from zerofigure.utils.fmt import human_size, percent_saved
from zerofigure.utils.pdfio import count_signatures, file_size, open_pike
from zerofigure.workers.types import SUCCESS, OperationResult, TaskContext

_STREAM_SAMPLE_BUDGET = 6 << 20     # bytes of non-image stream data actually re-encoded
_IMAGE_ROWS_SAMPLE = 48             # rows per block for lossless image sampling
_LOSSY_TIME_BUDGET = 5.0            # seconds per mode for in-memory image trials
_LOSSY_MAX_IMAGES = 150
_OBJ_OVERHEAD = 28                  # approx. bytes saved per object moved into an object stream


def _lossless_image_ratio(pdf: pikepdf.Pdf, obj: pikepdf.Stream) -> float:
    """Estimated (lossless size / current size) for one image, measured on row blocks."""
    filters = filters_of(obj)
    if any(f not in GENERALIZED for f in filters) or "" in filters:
        return 1.0
    raw_len = len(obj.read_raw_bytes())
    if raw_len < 4096:
        return 1.0
    try:
        data = obj.read_bytes(pikepdf.StreamDecodeLevel.specialized)
    except Exception:
        return 1.0
    w, h = int_or(obj.get("/Width")), int_or(obj.get("/Height"))
    bpc = 1 if obj.get("/ImageMask") is True else int_or(obj.get("/BitsPerComponent"), 8)
    _f, comps, _ = resolve_colorspace(obj.get("/ColorSpace"))
    comps = 1 if obj.get("/ImageMask") is True else comps
    if not comps or w <= 0 or h <= 0:
        sample = data[: 1 << 20]
        if not sample:
            return 1.0
        return min(1.0, (len(zlib.compress(sample, 9)) / len(sample)) * len(data) / raw_len)
    row = (w * comps * bpc + 7) // 8
    if row * h != len(data):
        return 1.0
    blocks = max(1, min(8, h // _IMAGE_ROWS_SAMPLE))
    sample_rows, enc = 0, 0
    for b in range(blocks):
        r0 = (h * b) // blocks
        r1 = min(h, r0 + _IMAGE_ROWS_SAMPLE)
        chunk = data[r0 * row: r1 * row]
        out, _p = encode_flate_image(chunk, w, r1 - r0, comps, bpc)
        enc += len(out)
        sample_rows += r1 - r0
    est = enc * h / max(1, sample_rows)
    return min(1.0, est / raw_len)


def _lossless_stream_savings(pdf: pikepdf.Pdf, ctx: TaskContext) -> tuple[int, float]:
    """Estimated bytes saved on non-image streams, and the sampled fraction of those bytes."""
    streams = []
    for o in list(pdf.objects):
        if isinstance(o, pikepdf.Stream) and not is_image(o) and o.get("/Type") not in ("/XRef", "/ObjStm", "/Metadata"):
            f = filters_of(o)
            if all(x in GENERALIZED for x in f) and "" not in f:
                streams.append(o)
    total = sum(int_or(o.get("/Length")) for o in streams)
    if total == 0:
        return 0, 1.0
    streams.sort(key=lambda o: -int_or(o.get("/Length")))
    budget, sampled, saved = _STREAM_SAMPLE_BUDGET, 0, 0
    for i, o in enumerate(streams):
        if budget <= 0:
            break
        if i % 16 == 0:
            ctx.check()
        try:
            raw = o.read_raw_bytes()
            data = o.read_bytes(pikepdf.StreamDecodeLevel.specialized) if filters_of(o) else raw
        except Exception:
            continue
        new = len(zlib.compress(data, 9))
        saved += max(0, len(raw) - new)
        sampled += len(raw)
        budget -= len(raw)
    frac = sampled / total
    est = int(saved / frac) if frac > 0 else 0
    return est, frac


def _lossy_trials(path: str, password: str | None, mode: str, entries: list[ImageEntry],
                  lossless_size: dict[tuple[int, int], int], ctx: TaskContext) -> tuple[int, float]:
    """Run the real image pipeline in memory on the biggest images. Returns (est. bytes saved
    relative to the lossless estimate, fraction of image bytes measured)."""
    settings = preset(mode)
    eligible = sorted(entries, key=lambda e: -e.raw_len)
    total = sum(e.raw_len for e in eligible) or 1
    measured, saved, t0 = 0, 0, time.monotonic()
    cache: dict[bytes, tuple] = {}
    pdf = open_pike(path, password)
    try:
        for i, e in enumerate(eligible[:_LOSSY_MAX_IMAGES]):
            if time.monotonic() - t0 > _LOSSY_TIME_BUDGET:
                break
            ctx.check()
            obj = pdf.get_object(e.objgen)
            base = lossless_size.get(e.objgen, e.raw_len)
            try:
                replaced, _down = process_image(pdf, obj, e.eff_dpi, settings, cache)
                new = len(obj.read_raw_bytes()) if replaced else base
            except _Skip:
                new = base
            except Exception:
                new = base
            saved += max(0, base - min(new, base))
            measured += e.raw_len
    finally:
        pdf.close()
    frac = measured / total
    if frac <= 0:
        return 0, 0.0
    return int(saved / frac), frac


def analyze(params: dict, ctx: TaskContext) -> OperationResult:
    src = params.get("input")
    password = params.get("password") or None
    validate_input_file(src)
    size = file_size(src)
    result = OperationResult(op="analyze_compression", inputs=[str(src)], input_size=size)
    ctx.stage("Analysing document", 0.0)
    signatures = count_signatures(src, password)
    pdf = open_pike(src, password)
    try:
        pages = len(pdf.pages)
        placements = collect_placements(pdf, ctx.scaled(0.0, 0.15))
        entries = inventory(pdf, placements)
        masks = mask_targets(pdf)
        mask_bytes = 0
        for og in masks:
            try:
                mask_bytes += len(pdf.get_object(og).read_raw_bytes())
            except Exception:
                pass
        img_bytes = sum(e.raw_len for e in entries) + mask_bytes
        dpis = [e.eff_dpi for e in entries if e.eff_dpi]
        jpeg = sum(1 for e in entries if e.codec == "jpeg")
        flate = sum(1 for e in entries if e.codec in ("flate", "raw"))
        fonts, font_bytes, seen_ff = 0, 0, set()
        objects, in_objstm = 0, 0
        for o in list(pdf.objects):
            objects += 1
            try:
                if isinstance(o, pikepdf.Dictionary) and o.get("/Type") == pikepdf.Name.Font:
                    fonts += 1
                elif isinstance(o, pikepdf.Dictionary) and o.get("/Type") == pikepdf.Name.FontDescriptor:
                    for k in ("/FontFile", "/FontFile2", "/FontFile3"):
                        ff = o.get(k)
                        if isinstance(ff, pikepdf.Stream) and ff.objgen not in seen_ff:
                            seen_ff.add(ff.objgen)
                            font_bytes += len(ff.read_raw_bytes())
                elif isinstance(o, pikepdf.Stream) and o.get("/Type") == pikepdf.Name.ObjStm:
                    in_objstm += int_or(o.get("/N"))
            except Exception:
                continue
        tagged = pdf.Root.get("/StructTreeRoot") is not None
        has_forms = pdf.Root.get("/AcroForm") is not None
        ctx.progress(0.2, None, "Estimating lossless savings")

        # ---- lossless estimate
        stream_saved, stream_frac = _lossless_stream_savings(pdf, ctx)
        lossless_img: dict[tuple[int, int], int] = {}
        img_saved = 0
        t0 = time.monotonic()
        measured_img = 0
        for e in sorted(entries, key=lambda e: -e.raw_len):
            ctx.check()
            if time.monotonic() - t0 > 6.0:
                break
            ratio = _lossless_image_ratio(pdf, pdf.get_object(e.objgen))
            lossless_img[e.objgen] = int(e.raw_len * ratio)
            img_saved += e.raw_len - lossless_img[e.objgen]
            measured_img += e.raw_len
        loose = max(0, objects - in_objstm)
        overhead_saved = int(loose * _OBJ_OVERHEAD)
        lossless_bytes = max(1, size - stream_saved - img_saved - overhead_saved)
        img_total = sum(e.raw_len for e in entries)
        lossless_conf = "medium" if stream_frac >= 0.6 and (img_total == 0 or measured_img >= 0.7 * img_total) else "low"
    finally:
        pdf.close()

    estimates: dict[str, dict[str, Any]] = {"lossless": {"bytes": int(min(size, lossless_bytes)),
                                                         "confidence": lossless_conf}}
    ctx.progress(0.45, None, "Estimating image savings")
    for k, mode in enumerate(("visually_lossless", "balanced", "maximum")):
        sub = ctx.scaled(0.45 + 0.18 * k, 0.45 + 0.18 * (k + 1))
        if entries:
            saved, frac = _lossy_trials(src, password, mode, entries, lossless_img, sub)
        else:
            saved, frac = 0, 1.0
        est = max(1, min(size, lossless_bytes - saved))
        conf = "medium" if frac >= 0.8 and lossless_conf == "medium" else "low"
        estimates[mode] = {"bytes": int(est), "confidence": conf}

    # ---- recommendation
    reasons: list[str] = []
    max_dpi = max(dpis) if dpis else None
    avg_dpi = sum(dpis) / len(dpis) if dpis else None
    img_share = img_bytes / size if size else 0.0
    ll_pct = percent_saved(size, estimates["lossless"]["bytes"])
    bal_pct = percent_saved(size, estimates["balanced"]["bytes"])
    vl_pct = percent_saved(size, estimates["visually_lossless"]["bytes"])
    if not entries or img_share < 0.25 or bal_pct - ll_pct < 5.0:
        rec = "lossless"
        if not entries:
            reasons.append("The document contains no raster images; lossless optimisation keeps it identical.")
        elif img_share < 0.25:
            reasons.append(f"Images are only {img_share * 100:.0f}% of the file; most of it is text, fonts and "
                           "vector graphics, which lossless optimisation handles without any change.")
        else:
            reasons.append("Lossy image compression would save little beyond lossless optimisation.")
    elif max_dpi is not None and max_dpi > 225:
        rec = "balanced"
        reasons.append(f"Images are up to {max_dpi:.0f} dpi; balanced mode would downsample them to 150 dpi "
                       f"(estimated {bal_pct:.0f}% smaller).")
    else:
        rec = "visually_lossless"
        if max_dpi is not None:
            reasons.append(f"Images are at most {max_dpi:.0f} dpi; visually lossless re-encoding keeps them sharp "
                           f"(estimated {vl_pct:.0f}% smaller).")
        else:
            reasons.append(f"Images can be re-encoded efficiently (estimated {vl_pct:.0f}% smaller).")
    if ll_pct >= 10:
        reasons.append(f"Lossless optimisation alone is estimated to save {ll_pct:.0f}% "
                       "(uncompressed or weakly compressed data).")
    if flate and rec != "lossless":
        reasons.append(f"{flate} image(s) are stored losslessly (Flate); photographic ones compress far better as JPEG.")
    if signatures:
        reasons.append("This PDF is digitally signed; any compression will invalidate the signature(s).")
    if tagged:
        reasons.append("The document is tagged for accessibility; tags are preserved in every mode.")
    if has_forms:
        reasons.append("Form fields and their values are preserved.")

    result.status = SUCCESS
    result.details = {
        "pages": pages, "size": size,
        "images": {"count": len(entries), "total_bytes": int(img_bytes),
                   "max_dpi": round(max_dpi, 1) if max_dpi else None,
                   "avg_dpi": round(avg_dpi, 1) if avg_dpi else None,
                   "jpeg": jpeg, "flate": flate, "other": len(entries) - jpeg - flate},
        "fonts": {"count": fonts, "embedded_bytes": int(font_bytes)},
        "estimates": estimates, "recommended_mode": rec, "reasons": reasons,
    }
    result.message = (f"{pages} page(s), {human_size(size)}; recommended: {rec.replace('_', ' ')} "
                      f"(≈{human_size(estimates[rec]['bytes'])}).")
    ctx.progress(1.0)
    return result
