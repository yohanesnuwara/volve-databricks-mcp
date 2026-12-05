"""DLIS (RP66 v1) and LIS (LIS79) well-log files via dlisio."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from dlisio import common, dlis

from ..storage import VolveError
from .common import clean, numeric_stats, pick_rows

# Volve DLIS often contain latin-1 strings; be lenient with damaged files too.
common.set_encodings(["utf-8", "latin-1"])


def _handler() -> common.ErrorHandler:
    return common.ErrorHandler(critical=common.Actions.LOG_ERROR)


def _channel_info(ch) -> dict:
    info = {"name": ch.name, "units": clean(ch.units) or None, "long_name": clean(ch.long_name) or None}
    if ch.dimension and list(ch.dimension) != [1]:
        info["dimension"] = list(ch.dimension)
    return {k: v for k, v in info.items() if v is not None}


def _frame_info(fr, max_channels: int) -> dict:
    chans = list(fr.channels)
    info = {
        "name": fr.name,
        "index_type": clean(fr.index_type),
        "direction": clean(fr.direction),
        "spacing": clean(fr.spacing),
        "index_min": clean(fr.index_min),
        "index_max": clean(fr.index_max),
        "n_channels": len(chans),
        "channels": [_channel_info(c) for c in chans[:max_channels]],
    }
    if len(chans) > max_channels:
        info["channels_truncated"] = True
    return {k: v for k, v in info.items() if v not in (None, [])}


def _unique(items: list[dict]) -> list[dict]:
    seen, out = set(), []
    for it in items:
        key = repr(sorted(it.items()))
        if key not in seen:
            seen.add(key)
            out.append(it)
    return out


def _origin_info(o) -> dict:
    keys = ["well_name", "well_id", "field_name", "company", "producer_name", "product",
            "creation_time", "file_id", "run_nr", "descent_nr"]
    return {k: clean(getattr(o, k, None)) for k in keys if getattr(o, k, None) not in (None, "", [])}


def read_dlis(
    path: Path,
    frame: str | None = None,
    channels: list[str] | None = None,
    max_rows: int = 30,
    max_channels: int = 200,
    include_parameters: bool = True,
) -> dict:
    try:
        stream = dlis.load(str(path), error_handler=_handler())
    except Exception as exc:  # noqa: BLE001 - dlisio raises RuntimeError/OSError/etc.
        raise VolveError(f"dlisio could not open this DLIS file: {exc}") from exc

    with stream as files:
        out: dict = {"n_logical_files": len(files), "logical_files": []}
        for lf_i, lf in enumerate(files):
            lfd: dict = {
                "index": lf_i,
                "fileheader": clean(getattr(lf.fileheader, "id", None)) if lf.fileheader else None,
                "origins": _unique([_origin_info(o) for o in lf.origins]),
                "frames": [_frame_info(f, max_channels) for f in lf.frames],
                "tools": [
                    {"name": t.name, "description": clean(t.description) or None}
                    for t in lf.tools[:50]
                ],
            }
            if include_parameters and lf.parameters:
                params = []
                for p in lf.parameters[:120]:
                    try:
                        values = clean(p.values)
                    except Exception:  # noqa: BLE001 - malformed parameter values
                        values = None
                    if isinstance(values, list) and len(values) == 1:
                        values = values[0]
                    params.append({"name": p.name, "long_name": clean(p.long_name) or None, "values": values})
                lfd["parameters"] = params
                lfd["n_parameters"] = len(lf.parameters)

            if frame:
                match = [f for f in lf.frames if f.name.upper() == frame.upper()]
                if match:
                    lfd["data"] = _frame_data(match[0], channels, max_rows)
            out["logical_files"].append({k: v for k, v in lfd.items() if v not in (None, [])})

        if frame and not any("data" in lf for lf in out["logical_files"]):
            names = sorted({f["name"] for lf in out["logical_files"] for f in lf.get("frames", [])})
            raise VolveError(f"Frame {frame!r} not found. Available frames: {names}")
        return out


# Conventional "absent value" markers in Volve DLIS curves.
NULL_VALUES = (-999.25, -9999.25, -9999.0)


def _mask_nulls(col: np.ndarray) -> np.ndarray:
    if col.dtype.kind != "f":
        return col
    col = col.astype(np.float64, copy=True)
    col[np.isin(col, NULL_VALUES)] = np.nan
    return col


def _frame_data(fr, channels: list[str] | None, max_rows: int) -> dict:
    try:
        curves = fr.curves()
    except Exception as exc:  # noqa: BLE001
        raise VolveError(f"Could not read curves of frame {fr.name!r}: {exc}") from exc
    # dlisio prepends FRAMENO (a row counter); the frame's index is its first real channel.
    names = [n for n in curves.dtype.names if n != "FRAMENO"]
    if not names:
        raise VolveError(f"Frame {fr.name!r} has no channels.")
    index_name = names[0]
    if channels:
        lookup = {n.upper(): n for n in names}
        missing = [c for c in channels if c.upper() not in lookup]
        if missing:
            raise VolveError(f"Channels not in frame {fr.name!r}: {missing}. Available: {names}")
        wanted = [index_name] + [lookup[c.upper()] for c in channels if lookup[c.upper()] != index_name]
    else:
        wanted = names

    stats, cols = {}, {}
    for n in wanted:
        col = _mask_nulls(curves[n])
        if col.ndim == 1:
            cols[n] = col
            stats[n] = numeric_stats(col)
            if col.dtype.kind == "f":
                valid = np.flatnonzero(np.isfinite(col))
                if valid.size and n != index_name:
                    idx = curves[index_name]
                    stats[n]["index_range_with_data"] = [clean(idx[valid[0]]), clean(idx[valid[-1]])]
        else:
            stats[n] = {"shape_per_sample": list(col.shape[1:]), **numeric_stats(col.ravel())}

    # Prefer rows where the requested channels have data.
    data_cols = [c for n, c in cols.items() if n != index_name and c.dtype.kind == "f"]
    candidates = np.arange(len(curves))
    if data_cols:
        has_data = np.any([np.isfinite(c) for c in data_cols], axis=0)
        if has_data.any():
            candidates = np.flatnonzero(has_data)
    rows = candidates[pick_rows(candidates.size, max_rows)]
    sample = [{n: clean(c[i]) for n, c in cols.items()} for i in rows]
    out = {
        "frame": fr.name,
        "n_samples": int(len(curves)),
        "index_channel": index_name,
        "index_units": clean(fr.channels[0].units) if fr.channels else None,
        "null_values_masked": list(NULL_VALUES),
        "stats": stats,
        "sample_rows": sample,
    }
    if len(cols) < len(wanted):
        out["note"] = "array-valued channels (images, waveforms) are summarised in stats only"
    return out


def read_lis(path: Path, max_records: int = 50) -> dict:
    """Minimal LIS79 summary (header records and data format specs)."""
    from dlisio import lis

    try:
        stream = lis.load(str(path), error_handler=_handler())
    except Exception as exc:  # noqa: BLE001
        raise VolveError(f"dlisio could not open this LIS file: {exc}") from exc
    out = {"logical_files": []}
    with stream as files:
        for lf in files:
            entry: dict = {}
            try:
                hdr = lf.header()
                entry["header"] = {"name": clean(getattr(hdr, "file_name", None)),
                                   "date": clean(getattr(hdr, "date_of_generation", None))}
            except Exception:  # noqa: BLE001
                pass
            specs = []
            for spec in lf.data_format_specs()[:5]:
                specs.append([
                    {"mnemonic": clean(s.mnemonic), "units": clean(s.units)} for s in spec.specs
                ])
            entry["data_format_specs"] = specs
            entry["n_explicit_records"] = len(lf.explicits()[:max_records])
            out["logical_files"].append(entry)
    return out
