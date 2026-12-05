"""Offline tests: no Databricks access needed. Remote files are simulated from bytes in memory."""

from __future__ import annotations

import io
import struct
import zipfile
from pathlib import Path

import numpy as np
import pytest

from volve_databricks_mcp.config import Settings
from volve_databricks_mcp.formats import archive, las, segy, tables, text
from volve_databricks_mcp.storage import RemoteFile, VolveError, VolveStore

ROOT = "/Volumes/cat/schema/vol"


def make_settings(tmp_path: Path) -> Settings:
    return Settings(host="https://example", profile=None, root=ROOT, cache_dir=tmp_path,
                    max_download_mb=10, index_ttl_hours=1, max_workers=4)


class FakeStore:
    """Stands in for VolveStore.read_range, serving bytes from memory."""

    def __init__(self, data: bytes):
        self.data = data
        self.requests = 0

    def read_range(self, path: str, start: int, length: int) -> bytes:
        self.requests += 1
        return self.data[start:start + length]


def remote(data: bytes) -> RemoteFile:
    return RemoteFile(FakeStore(data), "x", len(data))


# --------------------------------------------------------------------------- paths
@pytest.mark.parametrize(
    "given, expected",
    [
        ("", ROOT),
        ("/", ROOT),
        ("Well_logs", f"{ROOT}/Well_logs"),
        ("Well_logs/a/../b", f"{ROOT}/Well_logs/b"),
        (f"{ROOT}/Seismic/x.segy", f"{ROOT}/Seismic/x.segy"),
        (f"dbfs:{ROOT}/Seismic", f"{ROOT}/Seismic"),
        ("15_9-F-11 A/x&y.las", f"{ROOT}/15_9-F-11 A/x&y.las"),
    ],
)
def test_paths_resolve_inside_root(tmp_path, given, expected):
    assert VolveStore(make_settings(tmp_path)).to_abs(given) == expected


@pytest.mark.parametrize("bad", ["..", "../other", "a/../../x", "/Volumes/cat/schema/other/x", f"{ROOT}x/y"])
def test_paths_cannot_escape_root(tmp_path, bad):
    with pytest.raises(VolveError):
        VolveStore(make_settings(tmp_path)).to_abs(bad)


# --------------------------------------------------------------------------- remote file
def test_remote_file_reads_and_seeks():
    data = bytes(range(256)) * 20000  # ~5 MB, spans several cache blocks
    f = remote(data)
    assert f.read_at(10, 5) == data[10:15]
    f.seek(RemoteFile.BLOCK - 3)
    assert f.read(10) == data[RemoteFile.BLOCK - 3: RemoteFile.BLOCK + 7]
    f.seek(-4, io.SEEK_END)
    assert f.read() == data[-4:]


# --------------------------------------------------------------------------- SEG-Y
def test_ibm_float_conversion():
    raw = np.array([0x42640000, 0xC276A000, 0x00000000], dtype=np.uint32)
    assert segy._ibm_to_float(raw).tolist() == [100.0, -118.625, 0.0]


def build_segy(grid: dict[int, list[int]], ns: int = 10, dt_us: int = 4000) -> bytes:
    """Big-endian IEEE SEG-Y, inline-sorted; amplitude = inline + crossline / 1000."""
    text_hdr = ("C01 SYNTHETIC TEST CUBE".ljust(80) * 40).encode("cp037")
    binhdr = bytearray(400)
    struct.pack_into(">h", binhdr, 16, dt_us)
    struct.pack_into(">h", binhdr, 20, ns)
    struct.pack_into(">h", binhdr, 24, 5)  # IEEE float
    struct.pack_into(">h", binhdr, 54, 1)  # meters
    out = bytearray(text_hdr + binhdr)
    for il, xls in grid.items():
        for xl in xls:
            th = bytearray(240)
            struct.pack_into(">h", th, 70, -100)  # coordinate scalar
            struct.pack_into(">h", th, 108, 4)  # delay
            struct.pack_into(">h", th, 114, ns)
            struct.pack_into(">h", th, 116, dt_us)
            struct.pack_into(">i", th, 180, 4000000 + xl * 100)  # cdp_x * 100
            struct.pack_into(">i", th, 184, 65000000 + il * 100)
            struct.pack_into(">i", th, 188, il)
            struct.pack_into(">i", th, 192, xl)
            out += th + np.full(ns, il + xl / 1000, dtype=">f4").tobytes()
    return bytes(out)


IRREGULAR = {100: [10, 11, 12, 13, 14], 101: [11, 12, 13], 102: [10, 11, 12, 13, 14, 15]}


def test_segy_headers_and_geometry():
    sg = segy.SegyFile(remote(build_segy(IRREGULAR)))
    assert sg.n_traces == 14 and sg.ns == 10 and sg.dt_us == 4000
    assert sg.text_header[0].startswith("C01 SYNTHETIC")
    assert sg.summary()["sample_format"].startswith("5 ")
    geo = sg.geometry()
    assert geo["sorting"].startswith("inline")
    assert geo["inline_range"] == [100, 102]
    assert geo["first_trace"]["cdp_x"] == 40010.0


@pytest.mark.parametrize("il, xl, idx", [(100, 10, 0), (101, 11, 5), (101, 13, 7), (102, 15, 13)])
def test_segy_locate_irregular_cube(il, xl, idx):
    sg = segy.SegyFile(remote(build_segy(IRREGULAR)))
    assert sg.locate(il, xl) == idx
    hdr, data = sg.read_trace(idx)
    assert (hdr["inline"], hdr["crossline"]) == (il, xl)
    assert np.allclose(data, il + xl / 1000)


@pytest.mark.parametrize("il, xl", [(101, 10), (99, 12), (103, 10)])
def test_segy_locate_missing_trace(il, xl):
    sg = segy.SegyFile(remote(build_segy(IRREGULAR)))
    with pytest.raises(VolveError):
        sg.locate(il, xl)


def test_segy_locate_large_cube_uses_kary_search():
    grid = {il: list(range(1, 400)) for il in range(1000, 1060)}  # 23 940 traces > one bulk read
    sg = segy.SegyFile(remote(build_segy(grid, ns=200)))
    assert sg.locate(1031, 77) == 31 * 399 + 76


def test_trace_payload_time_axis_uses_delay():
    sg = segy.SegyFile(remote(build_segy(IRREGULAR)))
    hdr, data = sg.read_trace(0)
    p = segy.trace_payload(hdr, data, sg.dt_us, max_samples=5)
    assert p["time_or_depth"][0] == 4 and p["time_or_depth"][1] == 12


# --------------------------------------------------------------------------- text
def test_read_text_and_grep():
    body = "\n".join(f"line {i} {'DEPTH' if i % 50 == 0 else 'x'}" for i in range(1, 501)).encode()
    out = text.read_text(remote(body), start_line=3, max_lines=2)
    assert out["text"] == "line 3 x\nline 4 x" and out["next_start_line"] == 5
    g = text.grep(remote(body), "depth", context=1)
    assert g["n_matches"] == 10
    assert g["matches"][0]["line"] == 50 and g["matches"][0]["before"] == ["line 49 x"]
    assert g["matches"][0]["after"] == ["line 51 x"]


def test_binary_is_refused_by_text_reader():
    with pytest.raises(VolveError):
        text.read_text(remote(b"\x00\x01\x02" * 100))


# --------------------------------------------------------------------------- LAS
LAS = """~VERSION INFORMATION
 VERS.   2.0 : CWLS LAS VERSION 2.0
 WRAP.   NO  : ONE LINE PER DEPTH STEP
~WELL INFORMATION
 STRT.M   1000.0 : START
 STOP.M   1002.0 : STOP
 STEP.M   0.5    : STEP
 NULL.    -999.25 : NULL VALUE
 WELL.    15/9-F-11 A : WELL
 FLD .    VOLVE : FIELD
~CURVE INFORMATION
 DEPT.M     : DEPTH
 GR  .gAPI  : GAMMA RAY
 PHIF.v/v   : POROSITY
~A
1000.0  50.0  0.20
1000.5  60.0  -999.25
1001.0  70.0  0.22
1001.5  80.0  0.24
1002.0  90.0  0.26
"""


def test_read_las(tmp_path):
    p = tmp_path / "w.las"
    p.write_text(LAS)
    out = las.read_las(p, curves=["phif"], depth_min=1000.5, max_rows=10)
    assert {"mnemonic": "WELL", "value": "15/9-F-11 A", "description": "WELL"} in out["well"]
    assert out["index"]["n_samples"] == 5 and out["index"]["n_samples_in_range"] == 4
    phif = next(c for c in out["curves"] if c["mnemonic"] == "PHIF")
    assert phif["count"] == 3 and phif["min"] == 0.22  # null masked, range applied
    assert [r["PHIF"] for r in out["sample_rows"]["rows"]] == [None, 0.22, 0.24, 0.26]
    with pytest.raises(VolveError):
        las.read_las(p, curves=["NOPE"])


# --------------------------------------------------------------------------- tables
def test_read_table_filter_and_paging(tmp_path):
    p = tmp_path / "prod.csv"
    p.write_text("WELL;OIL\n15/9-F-14;10\n15/9-F-12;20\n15/9-F-14;30\n")
    out = tables.read_table(p, filter_column="WELL", filter_value="15/9-f-14", max_rows=1, row_offset=1)
    assert out["filter"]["matched_rows"] == 2 and out["filter"]["mode"] == "exact"
    assert out["rows"]["data"] == [{"WELL": "15/9-F-14", "OIL": 30}]
    assert out["numeric_summary"]["OIL"]["mean"] == 20.0


# --------------------------------------------------------------------------- zip
def test_list_zip_reads_only_directory():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a/report.txt", "hello" * 1000)
        zf.writestr("a/big.bin", np.random.default_rng(0).bytes(3 * 1024 * 1024))
    out = archive.list_zip(remote(buf.getvalue()))
    assert out["n_members"] == 2
    assert {m["name"] for m in out["members"]} == {"a/report.txt", "a/big.bin"}
    assert out["bytes_fetched_to_list"] < 200_000  # central directory only, not the 3 MB member
