"""Target-size search.

Lossless optimisation runs first. If the target is still exceeded and lossy compression is
allowed, a ladder of (dpi, JPEG quality) candidates - best quality first, never below the
configured floors - is binary-searched (size is roughly monotonic along the ladder). The
highest-quality candidate that meets the target wins. Every candidate is actually built and
measured, so a returned "met" result is always real.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import Any

import pikepdf

from zerofigure.compression.images import ImageReport, Placements, collect_placements, optimise_images
from zerofigure.compression.lossless import dedupe_streams, save_pdf
from zerofigure.compression.modes import CompressionSettings, LadderStep, quality_ladder, target_settings
from zerofigure.compression.pdfutil import is_image
from zerofigure.utils.fmt import human_size
from zerofigure.utils.pdfio import file_size
from zerofigure.workers.types import TaskContext


@dataclass
class Candidate:
    path: str
    size: int
    step: LadderStep | None
    settings: CompressionSettings
    report: ImageReport | None


@dataclass
class TargetOutcome:
    chosen: Candidate
    met: bool
    reason: str
    attempts: list[dict[str, Any]] = field(default_factory=list)


def run_image_pass(base: str, dst: str, settings: CompressionSettings, ctx: TaskContext,
                   placements: Placements | None = None) -> tuple[str, ImageReport]:
    """Apply the image pass to ``base`` and save to ``dst``. Returns (path, report).

    When no image was replaced, ``base`` is returned unchanged (no new file written).
    """
    with pikepdf.open(base) as pdf:
        report = optimise_images(pdf, settings, ctx.scaled(0.0, 0.85), placements)
        if report.recompressed == 0:
            return base, report
        ctx.check()
        dedupe_streams(pdf, ctx)
        save_pdf(pdf, dst, settings, ctx=ctx.scaled(0.85, 1.0))
    return dst, report


def image_bytes(path: str) -> int:
    """Total raw bytes of all image streams in ``path`` (used to explain unreachable targets)."""
    total = 0
    with pikepdf.open(path) as pdf:
        for o in pdf.objects:
            if is_image(o):
                try:
                    total += len(o.read_raw_bytes())
                except Exception:
                    pass
    return total


def search_target(base: str, target_bytes: int, base_settings: CompressionSettings, ctx: TaskContext, *,
                  allow_lossy: bool = True, min_quality: int = 40, min_dpi: int = 72) -> TargetOutcome:
    base_size = file_size(base)
    base_cand = Candidate(base, base_size, None, base_settings, None)
    attempts: list[dict[str, Any]] = [{"step": "lossless", "size": base_size, "met": base_size <= target_bytes}]
    if base_size <= target_bytes:
        return TargetOutcome(base_cand, True, "Reached with lossless optimisation; no image quality was lost.",
                             attempts)
    if not allow_lossy:
        return TargetOutcome(base_cand, False,
                             f"Lossless optimisation reached {human_size(base_size)}; lossy image compression "
                             "was not allowed, so the target could not be met.", attempts)

    ladder = quality_ladder(min_quality, min_dpi)
    n_evals = 1 + max(1, math.ceil(math.log2(max(2, len(ladder)))))
    ctx.progress(0.0, None, "Measuring image placements")
    with pikepdf.open(base) as pdf:
        placements = collect_placements(pdf, ctx.scaled(0.0, 0.05))
    evals = [0]
    created: list[str] = []

    def evaluate(idx: int) -> Candidate:
        k = evals[0]
        evals[0] += 1
        span = 0.95 / n_evals
        sub = ctx.scaled(0.05 + span * min(k, n_evals - 1), 0.05 + span * min(k + 1, n_evals))
        step = ladder[idx]
        s = target_settings(step, base_settings)
        sub.progress(0.0, None, f"Trying {step.label()}")
        dst = str(ctx.temp_file(".pdf"))
        path, report = run_image_pass(base, dst, s, sub, placements)
        if path != base:
            created.append(path)
        size = file_size(path)
        cand = Candidate(path, size, step, s, report)
        attempts.append({"step": step.label(), "dpi": step.dpi, "quality": step.quality, "size": size,
                         "met": size <= target_bytes})
        return cand

    def discard(c: Candidate | None, keep: list[Candidate | None]) -> None:
        if c is None or c.path == base or any(k is not None and k.path == c.path for k in keep):
            return
        try:
            os.remove(c.path)
        except OSError:
            pass

    floor = evaluate(len(ladder) - 1)
    if floor.size > target_bytes:
        best = floor if floor.size < base_size else base_cand
        if floor.report is None or floor.report.recompressed == 0:
            non_image = max(0, base_size - image_bytes(base))
            if floor.report is not None and floor.report.total == 0:
                reason = (f"The document has no images that could be compressed; text, fonts and vector content "
                          f"occupy about {human_size(non_image)}.")
            else:
                reason = (f"None of the images could be reduced further within the limits "
                          f"(JPEG quality ≥ {ladder[-1].quality}, ≥ {ladder[-1].dpi} dpi); text, fonts and "
                          f"vector content occupy about {human_size(non_image)}.")
        else:
            non_image = max(0, floor.size - image_bytes(floor.path))
            if non_image >= target_bytes:
                reason = (f"Text, fonts and vector content alone occupy about {human_size(non_image)}, more than "
                          f"the {human_size(target_bytes)} target - even with images at the minimum permitted "
                          "quality the target cannot be reached without removing content.")
            else:
                reason = (f"Minimum quality limit reached ({ladder[-1].label()}): the smallest permitted result "
                          f"is {human_size(floor.size)}. Lower the minimum quality or resolution to go further.")
        if best is not floor:
            discard(floor, [])
        return TargetOutcome(best, False, reason, attempts)

    # Binary search for the best-quality rung (lowest index) meeting the target.
    best: Candidate = floor
    lo, hi = 0, len(ladder) - 2
    while lo <= hi:
        ctx.check()
        mid = (lo + hi) // 2
        cand = evaluate(mid)
        if cand.size <= target_bytes:
            discard(best, [cand])
            best = cand
            hi = mid - 1
        else:
            discard(cand, [best])
            lo = mid + 1
    ctx.progress(1.0)
    assert best.step is not None
    return TargetOutcome(best, True, f"Reached with {best.step.label()}.", attempts)
