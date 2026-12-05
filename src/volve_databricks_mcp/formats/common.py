"""Helpers shared by the format readers: JSON-safe values, decimation, column stats."""

from __future__ import annotations

import math
from typing import Any

import numpy as np


def clean(v: Any) -> Any:
    """Make a value JSON-friendly (NaN -> None, numpy scalars -> Python)."""
    if isinstance(v, (np.generic,)):
        v = v.item()
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return round(v, 6)
    if isinstance(v, bytes):
        return v.decode("latin-1", errors="replace")
    if isinstance(v, (list, tuple)):
        return [clean(x) for x in v]
    if isinstance(v, np.ndarray):
        return [clean(x) for x in v.tolist()]
    if hasattr(v, "isoformat"):
        try:
            return v.isoformat()
        except (TypeError, ValueError):
            return str(v)
    return v


def numeric_stats(values: np.ndarray) -> dict:
    arr = np.asarray(values)
    if arr.dtype.kind not in "fiu":
        return {"count": int(arr.size)}
    arr = arr.astype(np.float64)
    valid = arr[np.isfinite(arr)]
    if valid.size == 0:
        return {"count": 0}
    return {
        "count": int(valid.size),
        "min": clean(valid.min()),
        "max": clean(valid.max()),
        "mean": clean(valid.mean()),
        "std": clean(valid.std()),
    }


def pick_rows(n: int, max_rows: int, mode: str = "even") -> np.ndarray:
    """Row indices to show: `even` spreads them over the whole range, `head` takes the first."""
    if max_rows <= 0 or n == 0:
        return np.array([], dtype=int)
    if n <= max_rows:
        return np.arange(n)
    if mode == "head":
        return np.arange(max_rows)
    return np.unique(np.linspace(0, n - 1, max_rows).round().astype(int))


def truncate(text: str, max_chars: int) -> tuple[str, bool]:
    if max_chars > 0 and len(text) > max_chars:
        return text[:max_chars], True
    return text, False
