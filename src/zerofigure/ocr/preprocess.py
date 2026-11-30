"""Image preprocessing for OCR (numpy + Pillow only).

All functions take and return Pillow images; nothing here touches the PDF.  Geometric
operations (deskew, orientation) return the affine matrix that maps coordinates of the
processed image back to the coordinates of the image they were applied to, so that word boxes
can be placed on the *original* page.

Affine matrices use the PDF/PyMuPDF row-vector convention ``(a, b, c, d, e, f)``::

    x' = a*x + c*y + e
    y' = b*x + d*y + f
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageFilter, ImageOps

Affine = tuple[float, float, float, float, float, float]
IDENTITY: Affine = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

MAX_SKEW_DEGREES = 10.0
_SKEW_ANALYSIS_SIDE = 1600      # long side of the down-scaled copy used for skew detection
_SKEW_MAX_POINTS = 250_000


# ------------------------------------------------------------------------------------------ affine
def affine_mul(m1: Affine, m2: Affine) -> Affine:
    """Matrix product ``m1 * m2`` (apply m1 first, then m2)."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (a1 * a2 + b1 * c2, a1 * b2 + b1 * d2,
            c1 * a2 + d1 * c2, c1 * b2 + d1 * d2,
            e1 * a2 + f1 * c2 + e2, e1 * b2 + f1 * d2 + f2)


def affine_apply(m: Affine, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def rotation_back_matrix(orig_size: tuple[int, int], new_size: tuple[int, int], angle: float) -> Affine:
    """Map coordinates of ``img.rotate(angle, expand=True)`` back to coordinates of ``img``.

    Pillow rotates counter-clockwise (as seen on screen, y axis pointing down) about the image
    centre; with ``expand=True`` the result is re-centred in the enlarged canvas.
    """
    rad = math.radians(angle)
    cs, sn = math.cos(rad), math.sin(rad)
    cox, coy = orig_size[0] / 2.0, orig_size[1] / 2.0
    cnx, cny = new_size[0] / 2.0, new_size[1] / 2.0
    # p_orig = c_orig + R^-1 (p_new - c_new) with R^-1 = [[cs, -sn], [sn, cs]] (column vectors)
    a, b, c, d = cs, sn, -sn, cs
    e = cox - (a * cnx + c * cny)
    f = coy - (b * cnx + d * cny)
    return (a, b, c, d, e, f)


# ------------------------------------------------------------------------------------- pixel ops
def to_gray(img: Image.Image) -> Image.Image:
    if img.mode == "L":
        return img
    if img.mode in ("RGBA", "LA", "P"):
        img = flatten_alpha(img)
    return img.convert("L")


def flatten_alpha(img: Image.Image, background=(255, 255, 255)) -> Image.Image:
    if img.mode == "P":
        img = img.convert("RGBA")
    if img.mode in ("RGBA", "LA"):
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, tuple(background) + (255,))
        bg.alpha_composite(rgba)
        return bg.convert("RGB")
    return img


def auto_contrast(img: Image.Image, cutoff: float = 1.0) -> Image.Image:
    if img.mode not in ("L", "RGB"):
        img = img.convert("RGB")
    return ImageOps.autocontrast(img, cutoff=cutoff)


def denoise(img: Image.Image, size: int = 3) -> Image.Image:
    return img.filter(ImageFilter.MedianFilter(size))


def otsu_threshold(gray: np.ndarray) -> int:
    """Otsu's threshold for an 8-bit grayscale array."""
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    total = hist.sum()
    if total == 0:
        return 128
    levels = np.arange(256, dtype=np.float64)
    w0 = np.cumsum(hist)
    w1 = total - w0
    sum0 = np.cumsum(hist * levels)
    mu_t = sum0[-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        mu0 = sum0 / w0
        mu1 = (mu_t - sum0) / w1
        between = w0 * w1 * (mu0 - mu1) ** 2
    between = np.nan_to_num(between, nan=0.0, posinf=0.0, neginf=0.0)
    return int(np.argmax(between))


def binarize(img: Image.Image) -> Image.Image:
    """Global Otsu binarisation -> 'L' image with values 0/255."""
    g = np.asarray(to_gray(img), dtype=np.uint8)
    t = otsu_threshold(g)
    out = np.where(g > t, 255, 0).astype(np.uint8)
    return Image.fromarray(out, "L")


# ------------------------------------------------------------------------------------------- skew
def _foreground_points(img: Image.Image) -> tuple[np.ndarray, np.ndarray, int, int] | None:
    g = to_gray(img)
    w, h = g.size
    scale = min(1.0, _SKEW_ANALYSIS_SIDE / float(max(w, h)))
    if scale < 1.0:
        g = g.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.BOX)
    arr = np.asarray(g, dtype=np.uint8)
    t = otsu_threshold(arr)
    fg = arr <= t
    frac = float(fg.mean())
    if frac > 0.5:  # light text on dark background
        fg = ~fg
        frac = 1.0 - frac
    if frac < 0.0005 or frac > 0.45:
        return None
    ys, xs = np.nonzero(fg)
    if xs.size < 200:
        return None
    if xs.size > _SKEW_MAX_POINTS:
        rng = np.random.default_rng(0)
        idx = rng.choice(xs.size, _SKEW_MAX_POINTS, replace=False)
        xs, ys = xs[idx], ys[idx]
    hh, ww = arr.shape
    return xs.astype(np.float64) - ww / 2.0, ys.astype(np.float64) - hh / 2.0, ww, hh


def _profile_score(xs: np.ndarray, ys: np.ndarray, angle_deg: float) -> float:
    rad = math.radians(angle_deg)
    r = ys * math.cos(rad) + xs * math.sin(rad)
    idx = np.round(r).astype(np.int64)
    idx -= idx.min()
    hist = np.bincount(idx, minlength=1).astype(np.float64)
    return float(np.dot(hist, hist))


def estimate_skew(img: Image.Image, max_angle: float = MAX_SKEW_DEGREES) -> float:
    """Estimate the text skew in degrees via a projection-profile search.

    Positive values mean the text lines rise to the right (counter-clockwise on screen).  The
    page is straightened with ``img.rotate(-skew)``.  Returns 0.0 when no reliable estimate is
    possible (blank pages, pictures, too little text).
    """
    pts = _foreground_points(img)
    if pts is None:
        return 0.0
    xs, ys, _w, _h = pts
    coarse = np.arange(-max_angle, max_angle + 1e-9, 0.5)
    scores = [_profile_score(xs, ys, a) for a in coarse]
    best_i = int(np.argmax(scores))
    best = float(coarse[best_i])
    fine = np.arange(best - 0.5, best + 0.5 + 1e-9, 0.05)
    fscores = [_profile_score(xs, ys, a) for a in fine]
    best = float(fine[int(np.argmax(fscores))])
    best_score = max(fscores)
    zero_score = _profile_score(xs, ys, 0.0)
    # Require a real improvement over "no skew" so noise/pictures do not cause rotations.
    if abs(best) < 0.1 or best_score < zero_score * 1.02:
        return 0.0
    if abs(best) >= max_angle - 0.05:
        return 0.0  # at the search boundary -> probably not text lines
    return round(best, 2)


def rotate_image(img: Image.Image, angle: float, fill: int | tuple = 255) -> tuple[Image.Image, Affine]:
    """Rotate counter-clockwise by ``angle`` degrees (expand canvas); returns image and back-matrix."""
    if abs(angle) < 1e-6:
        return img, IDENTITY
    if img.mode == "RGB" and isinstance(fill, int):
        fill = (fill, fill, fill)
    if angle % 90 == 0:
        out = img.rotate(angle, expand=True)
    else:
        out = img.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=fill)
    return out, rotation_back_matrix(img.size, out.size, angle)


# --------------------------------------------------------------------------------------- pipeline
@dataclass
class PreprocessOptions:
    grayscale: bool = True
    contrast: bool = True
    denoise: bool = False
    binarize: bool = False

    @classmethod
    def from_params(cls, d: dict | None) -> "PreprocessOptions":
        d = d or {}
        return cls(grayscale=bool(d.get("grayscale", True)), contrast=bool(d.get("contrast", True)),
                   denoise=bool(d.get("denoise", False)), binarize=bool(d.get("binarize", False)))


@dataclass
class Prepared:
    image: Image.Image
    applied: list[str] = field(default_factory=list)


def apply_filters(img: Image.Image, opts: PreprocessOptions) -> Prepared:
    """Photometric preprocessing (no geometry changes)."""
    applied: list[str] = []
    if img.mode not in ("L", "RGB"):
        img = flatten_alpha(img) if img.mode in ("RGBA", "LA", "P") else img.convert("RGB")
    if opts.grayscale or opts.binarize:
        if img.mode != "L":
            img = img.convert("L")
            applied.append("grayscale")
    if opts.contrast:
        img = auto_contrast(img)
        applied.append("contrast")
    if opts.denoise:
        img = denoise(img)
        applied.append("denoise")
    if opts.binarize:
        img = binarize(img)
        applied.append("binarize")
    return Prepared(img, applied)
