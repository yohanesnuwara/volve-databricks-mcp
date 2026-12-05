"""LAS (Log ASCII Standard) well-log files via lasio."""

from __future__ import annotations

import logging
from pathlib import Path

import lasio
import numpy as np

from ..storage import VolveError
from .common import clean, numeric_stats, pick_rows


logging.getLogger("lasio").setLevel(logging.WARNING)


def _section(items, limit: int | None = None) -> list[dict]:
    out = []
    for it in list(items)[: limit or None]:
        if it.value in ("", None) and not it.unit:
            continue  # skip empty header fields to keep output compact
        row = {"mnemonic": it.mnemonic, "value": clean(it.value)}
        if it.unit:
            row["unit"] = it.unit
        if it.descr:
            row["description"] = it.descr
        out.append(row)
    return out


def load(path: Path) -> lasio.LASFile:
    try:
        return lasio.read(str(path), ignore_header_errors=True)
    except Exception as first:  # noqa: BLE001 - lasio raises many types
        try:
            return lasio.read(str(path), ignore_header_errors=True, engine="normal", ignore_data_comments="#")
        except Exception:  # noqa: BLE001
            raise VolveError(f"lasio could not parse this LAS file: {first}") from first


def read_las(
    path: Path,
    curves: list[str] | None = None,
    depth_min: float | None = None,
    depth_max: float | None = None,
    max_rows: int = 30,
    include_params: bool = True,
) -> dict:
    las = load(path)
    index = np.asarray(las.index, dtype=float)
    index_name = las.curves[0].mnemonic if las.curves else "DEPTH"
    all_curves = [c.mnemonic for c in las.curves]

    mask = np.ones(index.size, dtype=bool)
    if depth_min is not None:
        mask &= index >= depth_min
    if depth_max is not None:
        mask &= index <= depth_max
    rows = np.flatnonzero(mask)

    wanted = all_curves
    if curves:
        lookup = {c.upper(): c for c in all_curves}
        missing = [c for c in curves if c.upper() not in lookup]
        if missing:
            raise VolveError(f"Curves not in file: {missing}. Available: {all_curves}")
        wanted = [index_name] + [lookup[c.upper()] for c in curves if lookup[c.upper()] != index_name]

    curve_info = []
    for c in las.curves:
        if c.mnemonic not in wanted and curves:
            continue
        data = np.asarray(c.data)[rows] if rows.size else np.asarray([])
        info = {"mnemonic": c.mnemonic, "unit": c.unit or None, "description": c.descr or None}
        info.update(numeric_stats(data))
        if data.dtype.kind in "fiu" and data.size:
            valid = np.flatnonzero(np.isfinite(data.astype(float)))
            if valid.size:
                info["first_valid_index"] = clean(index[rows][valid[0]])
                info["last_valid_index"] = clean(index[rows][valid[-1]])
        curve_info.append({k: v for k, v in info.items() if v is not None})

    shown = rows[pick_rows(rows.size, max_rows)]
    sample = [
        {name: clean(las[name][i]) for name in wanted}
        for i in shown
    ]

    out = {
        "las_version": clean(las.version["VERS"].value) if "VERS" in las.version else None,
        "wrapped": clean(las.version["WRAP"].value) if "WRAP" in las.version else None,
        "well": _section(las.well),
        "index": {
            "name": index_name,
            "unit": las.curves[0].unit if las.curves else None,
            "start": clean(index[0]) if index.size else None,
            "stop": clean(index[-1]) if index.size else None,
            "step": clean(np.median(np.diff(index))) if index.size > 1 else None,
            "n_samples": int(index.size),
            "n_samples_in_range": int(rows.size),
        },
        "curves": curve_info,
        "sample_rows": {
            "note": f"{len(sample)} of {rows.size} rows, evenly spaced over the selected range"
            if rows.size > len(sample) else f"all {rows.size} rows in range",
            "rows": sample,
        },
    }
    if include_params and len(las.params):
        out["parameters"] = _section(las.params, limit=80)
    if las.other:
        out["other_section"] = las.other[:2000]
    return out
