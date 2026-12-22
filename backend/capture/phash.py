"""Perceptual hashing for screen-change detection.

Implements the classic DCT pHash: resize → grayscale → 32x32 DCT → keep the
low-frequency 8x8 block → median threshold → 64-bit fingerprint. Comparing two
frames is then a Hamming distance, which is far cheaper than diffing pixels and
robust to small UI jitter (caret blinking, clock ticks).
"""

from __future__ import annotations

from typing import Any

import numpy as np
from PIL import Image

_HASH_SIZE = 32
_KEEP = 8


def _dct_matrix(size: int) -> np.ndarray:
    n = np.arange(size)
    matrix = np.cos(np.pi * (2 * n + 1)[:, None] * n[None, :] / (2 * size)) * np.sqrt(2.0 / size)
    matrix[0, :] *= 1.0 / np.sqrt(2.0)
    return matrix


_MATRIX: dict[int, np.ndarray] = {}
_MATRIX_T: dict[int, np.ndarray] = {}


def _matrices(size: int) -> tuple[np.ndarray, np.ndarray]:
    if size not in _MATRIX:
        matrix = _dct_matrix(size)
        _MATRIX[size] = matrix
        _MATRIX_T[size] = matrix.T
    return _MATRIX[size], _MATRIX_T[size]


def phash(image: Image.Image, hash_size: int = _HASH_SIZE) -> str:
    """Return the perceptual hash of ``image`` as a 16-character hex string."""
    grayscale = image.convert("L").resize((hash_size, hash_size), Image.Resampling.LANCZOS)
    pixels = np.asarray(grayscale, dtype=np.float64)
    matrix, matrix_t = _matrices(hash_size)
    coeffs = matrix @ pixels @ matrix_t
    low = coeffs[:_KEEP, :_KEEP].flatten()[1:]  # drop the DC term
    median = np.median(low)
    bits = (low > median).astype(np.uint8)
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    return f"{value:016x}"


def hamming_distance(hash_a: str, hash_b: str) -> int:
    """Hamming distance between two hex pHash strings."""
    if not hash_a or not hash_b:
        return 64
    try:
        xor = int(hash_a, 16) ^ int(hash_b, 16)
    except ValueError:
        return 64
    return bin(xor).count("1")


def changed(previous: str | None, current: str, threshold: int | None = None) -> bool:
    """True when the frame differs enough to be worth storing."""
    if not previous:
        return True
    from ..core.config import settings

    limit = int(threshold if threshold is not None else settings.capture_phash_distance)
    return hamming_distance(previous, current) >= limit


def describe(image: Image.Image) -> dict[str, Any]:
    return {"phash": phash(image), "size": list(image.size)}


