"""Tabular files (CSV/TSV/delimited text, Excel) via pandas."""

from __future__ import annotations

import functools
from pathlib import Path

import pandas as pd

from ..storage import VolveError
from .common import clean

EXCEL = {".xlsx", ".xlsm", ".xls"}


def _read_frame(path: Path, sheet: str | int | None, sep: str | None, skip_rows: int) -> tuple[pd.DataFrame, dict]:
    st = path.stat()
    df, meta = _read_frame_cached(str(path), st.st_mtime_ns, st.st_size, sheet, sep, skip_rows)
    return df, dict(meta)


@functools.lru_cache(maxsize=8)
def _read_frame_cached(path_str: str, _mtime: int, _size: int, sheet, sep, skip_rows: int):
    """Parsing xlsx is slow (~10 s for the production workbook); keep recent frames in memory."""
    df, meta = _parse(Path(path_str), sheet, sep, skip_rows)
    df.columns = [str(c) for c in df.columns]
    return df, meta


def _parse(path: Path, sheet: str | int | None, sep: str | None, skip_rows: int) -> tuple[pd.DataFrame, dict]:
    meta: dict = {}
    ext = path.suffix.lower()
    if ext in EXCEL:
        try:
            xl = pd.ExcelFile(path)
        except Exception as exc:  # noqa: BLE001
            raise VolveError(f"Could not open workbook: {exc}") from exc
        meta["sheets"] = xl.sheet_names
        target = sheet if sheet is not None else xl.sheet_names[0]
        if isinstance(target, str) and target not in xl.sheet_names:
            raise VolveError(f"Sheet {target!r} not found. Sheets: {xl.sheet_names}")
        meta["sheet"] = target
        return xl.parse(target, skiprows=skip_rows or None), meta
    try:
        df = pd.read_csv(
            path,
            sep=sep,  # None -> sniff the delimiter
            engine="python",
            skiprows=skip_rows or None,
            encoding_errors="replace",
            on_bad_lines="warn",
        )
    except Exception as exc:  # noqa: BLE001
        raise VolveError(f"Could not parse as a delimited table: {exc}. Try read_text instead.") from exc
    return df, meta


def read_table(
    path: Path,
    sheet: str | int | None = None,
    columns: list[str] | None = None,
    filter_column: str | None = None,
    filter_value: str | None = None,
    max_rows: int = 30,
    row_offset: int = 0,
    sep: str | None = None,
    skip_rows: int = 0,
    describe: bool = True,
) -> dict:
    df, meta = _read_frame(path, sheet, sep, skip_rows)
    total = len(df)

    if filter_column:
        if filter_column not in df.columns:
            raise VolveError(f"Column {filter_column!r} not found. Columns: {list(df.columns)}")
        col = df[filter_column]
        needle = "" if filter_value is None else str(filter_value)
        exact = col.astype(str).str.strip().str.casefold() == needle.strip().casefold()
        df = df[exact] if exact.any() else df[col.astype(str).str.contains(needle, case=False, regex=False, na=False)]
        meta["filter"] = {"column": filter_column, "value": filter_value, "matched_rows": len(df),
                          "mode": "exact" if exact.any() else "contains"}

    if columns:
        missing = [c for c in columns if c not in df.columns]
        if missing:
            raise VolveError(f"Columns not found: {missing}. Columns: {list(df.columns)}")
        view = df[columns]
    else:
        view = df

    out = {
        **meta,
        "n_rows": total,
        "n_columns": len(df.columns),
        "columns": [{"name": c, "dtype": str(df[c].dtype), "non_null": int(df[c].notna().sum())} for c in df.columns],
    }
    if describe and len(view):
        num = view.select_dtypes("number")
        if not num.empty:
            desc = num.describe().T[["count", "mean", "std", "min", "max"]]
            out["numeric_summary"] = {
                c: {k: clean(v) for k, v in row.items()} for c, row in desc.iterrows()
            }
        cats = view.select_dtypes(exclude="number")
        if not cats.empty:
            out["text_columns"] = {
                c: {"unique": int(cats[c].nunique()),
                    "top_values": {str(k): int(v) for k, v in cats[c].value_counts().head(8).items()}}
                for c in cats.columns[:30]
            }
    page = view.iloc[row_offset: row_offset + max_rows]
    out["rows"] = {
        "offset": row_offset,
        "returned": len(page),
        "of": len(view),
        "data": [{k: clean(v) for k, v in rec.items()} for rec in page.to_dict(orient="records")],
    }
    return out
