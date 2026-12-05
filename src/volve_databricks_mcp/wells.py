"""Per-well lookups: wellbore name matching, picks, perforations, and what data exists for a well."""

from __future__ import annotations

import re
from pathlib import Path

from .formats.common import clean

PICKS_FILE = "Geophysical_Interpretations/Wells/Well_picks_Volve_v1.dat"
PERFS_FILE = "Geophysical_Interpretations/Wells/Well_perforations_Volve.dat"
LOGS_BY_WELL = "Well_logs_pr_WELL"
WELLBORE_TECH = "Well_technical_data/WellWellbore"
DDR_XML = "Well_technical_data/Daily Drilling Report - XML Version"
WITSML = "WITSML Realtime drilling data"
PRODUCTION = "Production_data/Volve production data.xlsx"


def well_key(name: str) -> str:
    """Canonical key: 'NO 15/9-F-11 A', '15_9-F-11 A', 'F-11A', 'f11 a' -> 'F11A'; '15/9-19 BT2' -> '19BT2'."""
    s = name.upper().replace("$47$", "/").strip()
    s = re.sub(r"^(NO|NORWAY)[\s_-]+", "", s)
    s = re.sub(r"^.*?15[\s/_]*9[-_\s]+", "", s)  # drop the block prefix 15/9- (also 15_$47$_9-)
    return re.sub(r"[^A-Z0-9]", "", s)


def matches(candidate: str, query_key: str, include_sidetracks: bool = True) -> bool:
    k = well_key(candidate)
    if k == query_key:
        return True
    # 'F11' also matches sidetracks 'F11A', 'F11T2', but 'F1' must not match 'F10'.
    return include_sidetracks and k.startswith(query_key) and k[len(query_key):][:1].isalpha()


def slash_name(folder_name: str) -> str:
    """'15_9-F-11 A' -> '15/9-F-11 A' (naming used inside data files)."""
    return folder_name.replace("15_9", "15/9", 1)


def main_well_folder(wellbore_folder: str) -> str:
    """'15_9-F-11 A' -> '15_9-F-11' ; '15_9-19 BT2' -> '15_9-19'."""
    return wellbore_folder.split(" ")[0]


def parse_picks(path: Path, query_key: str) -> dict[str, list[dict]]:
    """Well picks per matching wellbore from the fixed-width picks file."""
    lines = path.read_text(errors="replace").splitlines()
    out: dict[str, list[dict]] = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("Well ") and matches(line[5:], query_key):
            name = line[5:].strip()
            header, dash = lines[i + 1], lines[i + 2]
            spans = [(m.start(), m.end()) for m in re.finditer(r"-+", dash)]
            cols = [header[a:b + 1].strip() for a, b in spans]
            rows = []
            j = i + 3
            while j < len(lines) and lines[j].strip() and not lines[j].startswith("Well "):
                vals = [lines[j][a:b + 1].strip() for a, b in spans]
                rec = dict(zip(cols, vals))
                rows.append({
                    "surface": rec.get("Surface name"),
                    "obs": rec.get("Obs#") or None,
                    "qualifier": rec.get("Qlf") or None,
                    "md": _num(rec.get("MD")),
                    "tvd": _num(rec.get("TVD")),
                    "tvdss": _num(rec.get("TVDSS")),
                    "twt": _num(rec.get("TWT")),
                })
                j += 1
            out[name] = [{k: v for k, v in r.items() if v not in (None, "")} for r in rows]
            i = j
        else:
            i += 1
    return out


def parse_perforations(path: Path, query_key: str) -> list[dict]:
    lines = [ln for ln in path.read_text(errors="replace").splitlines() if ln.strip()]
    header = lines[0]
    starts = [m.start() for m in re.finditer(r"\S+(?: \S+)*", header)]
    names = [m.group() for m in re.finditer(r"\S+(?: \S+)*", header)]
    bounds = list(zip(starts, starts[1:] + [None]))
    out = []
    for ln in lines[1:]:
        rec = {n: ln[a:b].strip() for n, (a, b) in zip(names, bounds)}
        if not matches(rec.get("Well name", ""), query_key):
            continue
        out.append({
            "well": rec.get("Well name"),
            "formation": rec.get("Top formation"),
            "top_md": _num(rec.get("Top MD")),
            "base_md": _num(rec.get("Base MD")),
            "top_tvdss": _num(rec.get("Top TVDSS")),
            "base_tvdss": _num(rec.get("Base TVDSS")),
            "type": rec.get("Perf type") or None,
            "date": rec.get("Perf date") or None,
            "status": rec.get("Current status") or None,
        })
    return [{k: v for k, v in r.items() if v not in (None, "")} for r in out]


def production_summary(df, query_key: str) -> list[dict]:
    """Per-wellbore production totals from the daily production sheet."""
    out = []
    for name, g in df.groupby("NPD_WELL_BORE_NAME"):
        if not matches(str(name), query_key):
            continue
        rec = {
            "wellbore": name,
            "well_type": ", ".join(sorted(g["WELL_TYPE"].dropna().astype(str).unique())),
            "first_date": clean(g["DATEPRD"].min()),
            "last_date": clean(g["DATEPRD"].max()),
            "days_reported": int(len(g)),
        }
        for col, label in (("BORE_OIL_VOL", "cum_oil_sm3"), ("BORE_GAS_VOL", "cum_gas_sm3"),
                           ("BORE_WAT_VOL", "cum_water_sm3"), ("BORE_WI_VOL", "cum_water_injected_sm3")):
            if col in g:
                total = g[col].sum(min_count=1)
                if total == total and total:  # not NaN, not zero
                    rec[label] = round(float(total), 1)
        out.append(rec)
    return out


def _num(v: str | None):
    if v is None or v == "":
        return None
    try:
        return float(v)
    except ValueError:
        return v
