"""Compression modes and the settings actually used by the engine.

``CompressionSettings`` carries every ``custom`` field from docs/CONTRACTS.md plus a few
internal knobs (downsampling threshold, chroma subsampling, ...) that presets tune.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any

from zerofigure.workers.types import OperationError

MODES = ("lossless", "visually_lossless", "balanced", "maximum", "custom", "target")
COMPAT_LEVELS = ("keep", "1.4", "1.5", "1.6", "1.7", "2.0")
IMAGE_FORMATS = ("auto", "jpeg", "keep")
COLOR_MODES = ("preserve", "grayscale")

MIN_DPI = 36
MAX_DPI = 2400


@dataclass
class CompressionSettings:
    # --- fields from the CONTRACTS ``custom`` dict -------------------------------------
    image_dpi: int | None = None          # target resolution; None = never downsample
    jpeg_quality: int = 75                # 10..100
    color: str = "preserve"               # preserve | grayscale (images only)
    image_format: str = "keep"            # auto | jpeg | keep
    recompress_streams: bool = True       # decode generalized filters and re-encode with Flate 9
    object_streams: bool = True           # pack objects into compressed object streams
    remove_duplicates: bool = True        # merge byte-identical images / font files / ICC profiles
    remove_unused: bool = True            # drop unreferenced page resources (QPDF drops unreachable objects)
    strip_metadata: bool = False          # remove document Info dictionary and XMP metadata
    strip_thumbnails: bool = False        # remove embedded page thumbnails (/Thumb)
    subset_fonts: bool = False            # subset embedded fonts (guarded, custom mode only)
    compat_level: str = "keep"
    linearize: bool = False               # "fast web view"
    # --- internal knobs (not part of the contract) ------------------------------------
    mode: str = "custom"
    downsample_factor: float = 1.25       # only downsample when effective dpi > image_dpi * factor
    chroma_subsampling: int = 2           # Pillow: 0 = 4:4:4, 1 = 4:2:2, 2 = 4:2:0
    min_jpeg_gain: float = 0.10           # required relative saving to re-encode an existing JPEG at same size
    show_warning: bool = False            # UI should warn that quality will visibly drop

    @property
    def lossy(self) -> bool:
        """True if this configuration is allowed to change image samples."""
        return not (self.image_dpi is None and self.image_format == "keep" and self.color == "preserve")

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["lossy"] = self.lossy
        return d

    def with_(self, **kw: Any) -> "CompressionSettings":
        return replace(self, **kw)


_PRESETS: dict[str, CompressionSettings] = {
    # Strict lossless: never touches image samples, keeps thumbnails/metadata.
    "lossless": CompressionSettings(
        mode="lossless", image_dpi=None, jpeg_quality=100, color="preserve", image_format="keep",
        strip_thumbnails=False),
    # High quality: 300 dpi, only images well above it (>450 dpi) are downsampled; 4:4:4 chroma.
    "visually_lossless": CompressionSettings(
        mode="visually_lossless", image_dpi=300, jpeg_quality=90, image_format="auto",
        downsample_factor=1.5, chroma_subsampling=0, min_jpeg_gain=0.15, strip_thumbnails=True),
    "balanced": CompressionSettings(
        mode="balanced", image_dpi=150, jpeg_quality=75, image_format="auto",
        downsample_factor=1.3, chroma_subsampling=2, strip_thumbnails=True),
    "maximum": CompressionSettings(
        mode="maximum", image_dpi=100, jpeg_quality=50, image_format="auto",
        downsample_factor=1.1, chroma_subsampling=2, min_jpeg_gain=0.05, strip_thumbnails=True,
        show_warning=True),
}


def preset(mode: str) -> CompressionSettings:
    if mode not in _PRESETS:
        raise OperationError(f"Unknown compression mode '{mode}'.", code="bad_mode")
    return replace(_PRESETS[mode])


def _as_bool(v: Any, default: bool) -> bool:
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def settings_for(mode: str, custom: dict | None = None) -> CompressionSettings:
    """Return the settings for ``mode``.

    * preset modes ignore ``custom``;
    * ``custom`` starts from the *balanced* preset and overrides any given field;
    * ``target`` returns the lossless structural settings - the target search
      (:mod:`zerofigure.compression.target`) derives lossy candidates from them.
    """
    mode = (mode or "balanced").strip().lower()
    if mode in _PRESETS:
        return preset(mode)
    if mode == "target":
        s = preset("lossless")
        s.mode = "target"
        return s
    if mode != "custom":
        raise OperationError(f"Unknown compression mode '{mode}'.", code="bad_mode")

    c = dict(custom or {})
    s = preset("balanced")
    s.mode = "custom"
    s.downsample_factor = 1.2
    s.show_warning = False

    if "image_dpi" in c:
        dpi = c.get("image_dpi")
        if dpi in (None, "", 0, "none", "None"):
            s.image_dpi = None
        else:
            try:
                s.image_dpi = int(dpi)
            except (TypeError, ValueError):
                raise OperationError("Image resolution must be a whole number of dpi.", code="bad_settings")
            if not MIN_DPI <= s.image_dpi <= MAX_DPI:
                raise OperationError(f"Image resolution must be between {MIN_DPI} and {MAX_DPI} dpi.",
                                     code="bad_settings")
    if "jpeg_quality" in c and c["jpeg_quality"] is not None:
        try:
            q = int(c["jpeg_quality"])
        except (TypeError, ValueError):
            raise OperationError("JPEG quality must be a number between 10 and 100.", code="bad_settings")
        s.jpeg_quality = max(10, min(100, q))
    if "color" in c and c["color"] is not None:
        if c["color"] not in COLOR_MODES:
            raise OperationError(f"Unknown colour option '{c['color']}'.", code="bad_settings")
        s.color = c["color"]
    if "image_format" in c and c["image_format"] is not None:
        if c["image_format"] not in IMAGE_FORMATS:
            raise OperationError(f"Unknown image format '{c['image_format']}'.", code="bad_settings")
        s.image_format = c["image_format"]
    for key in ("recompress_streams", "object_streams", "remove_duplicates", "remove_unused",
                "strip_metadata", "strip_thumbnails", "subset_fonts", "linearize"):
        if key in c:
            setattr(s, key, _as_bool(c[key], getattr(s, key)))
    if "compat_level" in c and c["compat_level"] is not None:
        lvl = str(c["compat_level"])
        if lvl not in COMPAT_LEVELS:
            raise OperationError(f"Unknown PDF compatibility level '{lvl}'.", code="bad_settings")
        s.compat_level = lvl
    # High quality custom settings get 4:4:4 chroma.
    s.chroma_subsampling = 0 if s.jpeg_quality >= 88 else 2
    return s


@dataclass
class LadderStep:
    dpi: int
    quality: int

    def label(self) -> str:
        return f"JPEG quality {self.quality} at {self.dpi} dpi"


# Highest quality first. Size is roughly monotonic down the ladder.
_LADDER: list[tuple[int, int]] = [
    (300, 90), (300, 85), (250, 85), (220, 80), (200, 80), (180, 75), (150, 75), (150, 70),
    (135, 65), (120, 60), (110, 55), (100, 50), (96, 45), (90, 40), (85, 35), (80, 30),
    (75, 25), (72, 20), (60, 15), (50, 10),
]


def quality_ladder(min_quality: int = 40, min_dpi: int = 72) -> list[LadderStep]:
    """Candidate (dpi, quality) pairs, best first, never below the given floors.

    The floor itself (``min_dpi``, ``min_quality``) is always the last rung so the
    search can reach the smallest permitted result.
    """
    min_quality = max(10, min(100, int(min_quality)))
    min_dpi = max(MIN_DPI, min(MAX_DPI, int(min_dpi)))
    steps: list[LadderStep] = []
    for dpi, q in _LADDER:
        if dpi >= min_dpi and q >= min_quality:
            steps.append(LadderStep(dpi, q))
    floor = LadderStep(min_dpi, min_quality)
    if not steps or (steps[-1].dpi, steps[-1].quality) != (floor.dpi, floor.quality):
        # floor must not be "better" than an existing rung in both dimensions
        steps = [s for s in steps if not (s.dpi <= floor.dpi and s.quality <= floor.quality)]
        steps.append(floor)
    return steps


def target_settings(step: LadderStep, base: CompressionSettings) -> CompressionSettings:
    """Lossy settings for one rung of the target-size ladder."""
    return replace(base, mode="target", image_dpi=step.dpi, jpeg_quality=step.quality, image_format="auto",
                   downsample_factor=1.1, chroma_subsampling=0 if step.quality >= 88 else 2,
                   min_jpeg_gain=0.05, strip_thumbnails=True)


__all__ = ["CompressionSettings", "LadderStep", "MODES", "preset", "quality_ladder", "settings_for",
           "target_settings"]
