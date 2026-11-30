"""Structural similarity (SSIM, Wang et al. 2004) implemented with numpy only.

Uses a uniform ``win_size`` x ``win_size`` window (the scikit-image default of 7) computed
with integral images, sample-covariance normalisation and the usual constants
``K1 = 0.01``, ``K2 = 0.03``.  SSIM is a *perceptual* similarity score - it is used to
detect visible damage in lossy output, never as proof that output is lossless.
"""
from __future__ import annotations

import numpy as np


def _to_gray(a: np.ndarray) -> np.ndarray:
    if a.ndim == 3:
        if a.shape[2] == 1:
            return a[..., 0]
        if a.shape[2] >= 3:
            return a[..., 0] * 0.299 + a[..., 1] * 0.587 + a[..., 2] * 0.114
    if a.ndim != 2:
        raise ValueError("ssim() expects 2-D grayscale arrays")
    return a


def _box(x: np.ndarray, win: int) -> np.ndarray:
    """Mean over every win x win window ('valid' region) via an integral image."""
    s = np.zeros((x.shape[0] + 1, x.shape[1] + 1), dtype=np.float64)
    np.cumsum(np.cumsum(x, axis=0, dtype=np.float64), axis=1, out=s[1:, 1:])
    return (s[win:, win:] - s[:-win, win:] - s[win:, :-win] + s[:-win, :-win]) / float(win * win)


def ssim(a: np.ndarray, b: np.ndarray, *, data_range: float | None = None, win_size: int = 7) -> float:
    """Mean SSIM of two grayscale images of the same shape (1.0 = identical).

    ``data_range`` defaults to 255 for integer input or values above 1, else 1.0.
    """
    a = np.asarray(a)
    b = np.asarray(b)
    if a.shape != b.shape:
        raise ValueError(f"ssim() needs arrays of the same shape, got {a.shape} and {b.shape}")
    if a.size == 0:
        raise ValueError("ssim() needs non-empty arrays")
    if np.array_equal(a, b):
        return 1.0
    if data_range is None:
        if np.issubdtype(a.dtype, np.integer) or np.issubdtype(b.dtype, np.integer):
            data_range = 255.0 if max(int(a.max()), int(b.max())) > 1 else 1.0
        else:
            data_range = 255.0 if max(float(np.nanmax(a)), float(np.nanmax(b))) > 1.0 + 1e-9 else 1.0
    x = _to_gray(a.astype(np.float64)) / float(data_range)
    y = _to_gray(b.astype(np.float64)) / float(data_range)
    c1, c2 = 0.01 ** 2, 0.03 ** 2
    win = int(min(win_size, x.shape[0], x.shape[1]))
    if win < 2:
        mx, my = x.mean(), y.mean()
        vx, vy = x.var(), y.var()
        cxy = ((x - mx) * (y - my)).mean()
        return float(((2 * mx * my + c1) * (2 * cxy + c2)) / ((mx * mx + my * my + c1) * (vx + vy + c2)))
    ux, uy = _box(x, win), _box(y, win)
    uxx, uyy, uxy = _box(x * x, win), _box(y * y, win), _box(x * y, win)
    n = win * win
    cov_norm = n / (n - 1.0)
    vx = cov_norm * (uxx - ux * ux)
    vy = cov_norm * (uyy - uy * uy)
    vxy = cov_norm * (uxy - ux * uy)
    num = (2 * ux * uy + c1) * (2 * vxy + c2)
    den = (ux * ux + uy * uy + c1) * (vx + vy + c2)
    return float(np.clip((num / den).mean(), -1.0, 1.0))


__all__ = ["ssim"]
