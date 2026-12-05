"""Offline tests for the catalog, workflow matching and well-name / picks / perforation parsing."""

from __future__ import annotations

import pandas as pd
import pytest

from volve_databricks_mcp import catalog, wells


# --------------------------------------------------------------------------- catalog
@pytest.mark.parametrize(
    "question, expected_first",
    [
        ("where can I find reservoir models?", "eclipse_model"),
        ("where are the well reports", "well_reports"),
        ("formation tops for F-14", "well_tops"),
        ("deviation survey / well trajectory", "well_trajectories"),
        ("PVT fluid properties", "fluids_lab"),
        ("daily production rates", "production"),
        ("velocity model for depth conversion", "velocity_models"),
    ],
)
def test_catalog_answers_where_questions(question, expected_first):
    hits = catalog.search_sections(question)
    assert hits and hits[0][1].id == expected_first


def test_reservoir_model_question_also_finds_rms():
    ids = [s.id for _, s in catalog.search_sections("where can I find reservoir models?")]
    assert ids[:2] == ["eclipse_model", "rms_geomodel"]


@pytest.mark.parametrize(
    "text, wf",
    [
        ("if i want to make a reservoir model from scratch, what data do i need?", "reservoir_model"),
        ("reservoir_model", "reservoir_model"),
        ("decline curve analysis", "production_analysis"),
        ("seismic interpretation and well tie", "seismic_interpretation"),
        ("4D time-lapse", "4d_seismic"),
    ],
)
def test_workflow_matching(text, wf):
    assert catalog.match_workflow(text).id == wf


def test_unknown_workflow_returns_none():
    assert catalog.match_workflow("bake a cake") is None


def test_workflow_sections_exist_and_render():
    for w in catalog.WORKFLOWS:
        d = w.to_dict()
        assert d["steps"] and all(s["where_in_volve"] for s in d["steps"])


def test_section_ids_unique():
    ids = [s.id for s in catalog.SECTIONS]
    assert len(ids) == len(set(ids))


# --------------------------------------------------------------------------- well names
@pytest.mark.parametrize(
    "name, key",
    [
        ("NO 15/9-F-11 A", "F11A"),
        ("15_9-F-11 A", "F11A"),
        ("f-11a", "F11A"),
        ("Norway-NA-15_$47$_9-F-1 C", "F1C"),
        ("15/9-19 BT2", "19BT2"),
        ("15_9_F_14", "F14"),  # daily drilling report file stem
    ],
)
def test_well_key(name, key):
    assert wells.well_key(name) == key


def test_sidetrack_matching():
    q = wells.well_key("F-1")
    names = ["15_9-F-1", "15_9-F-1 A", "15_9-F-1 C", "15_9-F-10", "15_9-F-11"]
    assert [n for n in names if wells.matches(n, q)] == ["15_9-F-1", "15_9-F-1 A", "15_9-F-1 C"]
    assert [n for n in names if wells.matches(n, q, include_sidetracks=False)] == ["15_9-F-1"]


PICKS = """\
# Qlf column

Well NO 15/9-F-14
  Well name                Surface name                             Obs#  Qlf MD       TVD      TVDSS    TWT      Dip    Azi    Easting   Northing  Intrp
  ------------------------ ---------------------------------------- ----- --- -------- -------- -------- -------- ------ ------ --------- --------- -----
  NO 15/9-F-14             Seabed                                   1         146.00   146.00   -91.10   95.33                  435052.4  6478562.3 STAT
  NO 15/9-F-14             Hugin Fm. VOLVE Top                      1         3000.60  2860.00  -2805.10                        435370.0  6478800.0 STAT

Well NO 15/9-F-15
  Well name                Surface name                             Obs#  Qlf MD       TVD      TVDSS    TWT      Dip    Azi    Easting   Northing  Intrp
  ------------------------ ---------------------------------------- ----- --- -------- -------- -------- -------- ------ ------ --------- --------- -----
  NO 15/9-F-15             Seabed                                   1         145.00   145.00   -90.10                        435000.0  6478500.0 STAT
"""


def test_parse_picks(tmp_path):
    p = tmp_path / "picks.dat"
    p.write_text(PICKS)
    out = wells.parse_picks(p, wells.well_key("F-14"))
    assert list(out) == ["NO 15/9-F-14"]
    assert out["NO 15/9-F-14"][1] == {"surface": "Hugin Fm. VOLVE Top", "obs": "1", "md": 3000.6,
                                      "tvd": 2860.0, "tvdss": -2805.1}


PERFS = (
    "Row      Well name                 Top formation                  Perf obs#      Compl obs#     Top MD         Base MD        Top TVDSS      Perf type\n"
    "1        NO 15/9-F-14              Hugin Fm. VOLVE                1                             3005.00        3020.20        -2807.28       GUN\n"
    "2        NO 15/9-F-12              Hugin Fm. VOLVE                1                             3100.00        3110.00        -2900.00       GUN\n"
)


def test_parse_perforations(tmp_path):
    p = tmp_path / "perfs.dat"
    p.write_text(PERFS)
    out = wells.parse_perforations(p, wells.well_key("15/9-F-14"))
    assert out == [{"well": "NO 15/9-F-14", "formation": "Hugin Fm. VOLVE", "top_md": 3005.0,
                    "base_md": 3020.2, "top_tvdss": -2807.28, "type": "GUN"}]


def test_production_summary():
    df = pd.DataFrame({
        "NPD_WELL_BORE_NAME": ["15/9-F-14", "15/9-F-14", "15/9-F-4"],
        "WELL_TYPE": ["OP", "OP", "WI"],
        "DATEPRD": pd.to_datetime(["2008-02-12", "2008-02-13", "2008-03-01"]),
        "BORE_OIL_VOL": [100.0, 50.0, None],
        "BORE_GAS_VOL": [1000.0, 500.0, None],
        "BORE_WAT_VOL": [0.0, 0.0, None],
        "BORE_WI_VOL": [None, None, 800.0],
    })
    (f14,) = wells.production_summary(df, "F14")
    assert f14["cum_oil_sm3"] == 150.0 and f14["days_reported"] == 2 and "cum_water_sm3" not in f14
    (f4,) = wells.production_summary(df, "F4")
    assert f4["cum_water_injected_sm3"] == 800.0 and f4["well_type"] == "WI"
