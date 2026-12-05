"""SEG-Y reading over HTTP range requests: headers, geometry and individual traces.

Only the bytes needed are fetched, so multi-GB cubes can be inspected without downloading them.
"""

from __future__ import annotations

import struct
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from ..storage import RemoteFile, VolveError

TEXT_LEN, BIN_LEN, TRACE_HDR_LEN = 3200, 400, 240
INT32_MIN = -(2**31)  # "not set" marker some writers use for coordinates

# format code -> (bytes per sample, numpy dtype (big-endian), description)
FORMATS = {
    1: (4, None, "4-byte IBM float"),
    2: (4, ">i4", "4-byte two's complement integer"),
    3: (2, ">i2", "2-byte two's complement integer"),
    5: (4, ">f4", "4-byte IEEE float"),
    6: (8, ">f8", "8-byte IEEE float"),
    8: (1, "i1", "1-byte two's complement integer"),
    9: (8, ">i8", "8-byte two's complement integer"),
    10: (4, ">u4", "4-byte unsigned integer"),
    11: (2, ">u2", "2-byte unsigned integer"),
    16: (1, "u1", "1-byte unsigned integer"),
}

# (name, 1-based byte offset in the 400-byte binary header, size)
BINARY_FIELDS = [
    ("job_id", 1, 4),
    ("line_number", 5, 4),
    ("reel_number", 9, 4),
    ("traces_per_ensemble", 13, 2),
    ("aux_traces_per_ensemble", 15, 2),
    ("sample_interval_us", 17, 2),
    ("sample_interval_original_us", 19, 2),
    ("samples_per_trace", 21, 2),
    ("samples_per_trace_original", 23, 2),
    ("format_code", 25, 2),
    ("ensemble_fold", 27, 2),
    ("trace_sorting_code", 29, 2),
    ("measurement_system", 55, 2),
    ("segy_revision", 301, 2),
    ("fixed_length_trace_flag", 303, 2),
    ("extended_textual_headers", 305, 2),
]

# (name, 1-based byte offset in the 240-byte trace header, size)
TRACE_FIELDS = [
    ("trace_sequence_line", 1, 4),
    ("trace_sequence_file", 5, 4),
    ("field_record", 9, 4),
    ("trace_number", 13, 4),
    ("cdp", 21, 4),
    ("offset", 37, 4),
    ("coordinate_scalar", 71, 2),
    ("source_x", 73, 4),
    ("source_y", 77, 4),
    ("group_x", 81, 4),
    ("group_y", 85, 4),
    ("coordinate_units", 89, 2),
    ("delay_ms", 109, 2),
    ("samples", 115, 2),
    ("sample_interval_us", 117, 2),
    ("cdp_x", 181, 4),
    ("cdp_y", 185, 4),
    ("inline", 189, 4),
    ("crossline", 193, 4),
]

SORTING = {0: "unknown", 1: "as recorded", 2: "CDP ensemble", 3: "single fold continuous profile",
           4: "horizontally stacked", 5: "common source", 6: "common receiver", 7: "common offset",
           8: "common midpoint", 9: "common conversion point"}
UNITS = {1: "meters", 2: "feet"}


def looks_like_segy(head: bytes) -> bool:
    """Content sniffing for SEG-Y files with unusual extensions (e.g. '.0002680')."""
    if len(head) < TEXT_LEN + BIN_LEN:
        return False
    first = head[0]
    if first not in (0xC3, ord("C")):  # 'C' of 'C01' in EBCDIC or ASCII
        return False
    for endian in (">", "<"):
        fmt = _unpack(head[TEXT_LEN:], 25, 2, endian)
        ns = _unpack(head[TEXT_LEN:], 21, 2, endian)
        if fmt in FORMATS and ns > 0:
            return True
    return False


def _unpack(buf: bytes, offset: int, size: int, endian: str) -> int:
    fmt = {2: "h", 4: "i"}[size]
    return struct.unpack_from(endian + fmt, buf, offset - 1)[0]


def _ibm_to_float(raw: np.ndarray) -> np.ndarray:
    """Vectorised IBM System/360 float -> IEEE float32."""
    raw = raw.astype(np.uint32)
    sign = np.where(raw >> 31, -1.0, 1.0)
    exponent = ((raw >> 24) & 0x7F).astype(np.int32) - 64
    mantissa = (raw & 0x00FFFFFF).astype(np.float64) / float(1 << 24)
    return (sign * mantissa * np.power(16.0, exponent)).astype(np.float32)


def _decode_text_header(raw: bytes) -> list[str]:
    # EBCDIC headers are full of 0x40 (space); ASCII ones of 0x20.
    encoding = "cp037" if raw.count(0x40) > raw.count(0x20) else "latin-1"
    text = raw.decode(encoding, errors="replace")
    lines = [text[i:i + 80].rstrip() for i in range(0, len(text), 80)]
    return [ln.replace("\x00", "") for ln in lines]


class SegyFile:
    def __init__(self, remote: RemoteFile, inline_byte: int = 189, crossline_byte: int = 193):
        self.f = remote
        self.inline_byte, self.crossline_byte = inline_byte, crossline_byte
        head = remote.read_at(0, TEXT_LEN + BIN_LEN)
        if len(head) < TEXT_LEN + BIN_LEN:
            raise VolveError("File is too small to be SEG-Y (needs at least 3600 bytes).")
        self.text_header = _decode_text_header(head[:TEXT_LEN])
        binhdr = head[TEXT_LEN:]
        self.endian = ">"
        fmt = _unpack(binhdr, 25, 2, ">")
        if fmt not in FORMATS:
            little = _unpack(binhdr, 25, 2, "<")
            if little in FORMATS:
                self.endian = "<"
            else:
                raise VolveError(
                    f"Unrecognised SEG-Y data sample format code ({fmt}); this may not be SEG-Y "
                    "(e.g. Seismic Unix or a proprietary format)."
                )
        self.binary = {n: _unpack(binhdr, o, s, self.endian) for n, o, s in BINARY_FIELDS}
        self.format_code = self.binary["format_code"]
        self.bps, dtype, self.format_name = FORMATS[self.format_code]
        self.dtype = None if dtype is None else (dtype if self.endian == ">" else dtype.replace(">", "<"))
        n_ext = max(0, self.binary["extended_textual_headers"])
        self.data_start = TEXT_LEN + BIN_LEN + TEXT_LEN * n_ext
        self.ns = self.binary["samples_per_trace"]
        self.dt_us = self.binary["sample_interval_us"]
        if self.ns <= 0:  # fall back to the first trace header
            th = self.read_trace_header(0, raw_offset=self.data_start)
            self.ns, self.dt_us = th["samples"], self.dt_us or th["sample_interval_us"]
        if self.ns <= 0:
            raise VolveError("Cannot determine samples per trace from the SEG-Y headers.")
        self.trace_len = TRACE_HDR_LEN + self.ns * self.bps
        payload = remote.size - self.data_start
        self.n_traces = payload // self.trace_len
        self.trailing_bytes = payload - self.n_traces * self.trace_len

    # ----------------------------------------------------------- trace headers
    def _trace_offset(self, i: int) -> int:
        if i < 0:
            i += self.n_traces
        if not 0 <= i < self.n_traces:
            raise VolveError(f"Trace index {i} out of range (0..{self.n_traces - 1}).")
        return self.data_start + i * self.trace_len

    def _parse_trace_header(self, raw: bytes) -> dict:
        fields = list(TRACE_FIELDS)
        if self.inline_byte != 189 or self.crossline_byte != 193:
            fields = [f for f in fields if f[0] not in ("inline", "crossline")]
            fields += [("inline", self.inline_byte, 4), ("crossline", self.crossline_byte, 4)]
        h = {n: _unpack(raw, o, s, self.endian) for n, o, s in fields}
        scalar = h["coordinate_scalar"]
        factor = 1.0 if scalar == 0 else (1.0 / abs(scalar) if scalar < 0 else float(scalar))
        for k in ("source_x", "source_y", "group_x", "group_y", "cdp_x", "cdp_y"):
            h[k] = None if h[k] == INT32_MIN else round(h[k] * factor, 3)
        return h

    def read_trace_header(self, i: int, raw_offset: int | None = None) -> dict:
        off = self._trace_offset(i) if raw_offset is None else raw_offset
        h = self._parse_trace_header(self.f.read_at(off, TRACE_HDR_LEN))
        if raw_offset is None:
            h = {"trace_index": i, **h}
        return h

    def read_trace_headers(self, indices: list[int]) -> list[dict]:
        with ThreadPoolExecutor(16) as pool:
            return list(pool.map(self.read_trace_header, indices))

    # -------------------------------------------------------------- geometry
    def _sort_order(self, hdrs: list[dict]) -> str | None:
        """'inline' if traces are sorted by (inline, crossline), 'crossline' if by (crossline, inline)."""
        il = [(h["inline"], h["crossline"]) for h in hdrs]
        xl = [(h["crossline"], h["inline"]) for h in hdrs]
        if len(set(il)) < 2:
            return None
        if il == sorted(il) or il == sorted(il, reverse=True):
            return "inline"
        if xl == sorted(xl) or xl == sorted(xl, reverse=True):
            return "crossline"
        return None

    def geometry(self, n_samples: int = 32) -> dict:
        """Survey extent from a sample of trace headers (not a full scan of the file)."""
        if self.n_traces == 0:
            return {"note": "no traces"}
        n = min(n_samples, self.n_traces)
        idx = sorted(set(np.linspace(0, self.n_traces - 1, n).astype(int).tolist()))
        hdrs = self.read_trace_headers(idx)
        geo: dict = {"traces_sampled": len(idx)}
        order = self._sort_order(hdrs)
        self._order = order
        first, last = hdrs[0], hdrs[-1]
        keys = ("inline", "crossline", "cdp_x", "cdp_y")
        geo["first_trace"] = {k: first[k] for k in keys}
        geo["last_trace"] = {k: last[k] for k in keys}
        for key in ("inline", "crossline", "cdp_x", "cdp_y", "offset"):
            vals = [h[key] for h in hdrs if h[key] is not None]
            if vals:
                geo[f"{key}_range"] = [min(vals), max(vals)]
        if order:
            major = order
            geo["sorting"] = f"{major}-major (sorted by {major}, then the other)"
            if major == "inline":
                geo["inline_range"] = sorted([first["inline"], last["inline"]])
            else:
                geo["crossline_range"] = sorted([first["crossline"], last["crossline"]])
            if self.n_traces > 1:
                second = self.read_trace_header(1)
                minor = "crossline" if major == "inline" else "inline"
                geo[f"{minor}_step"] = abs(second[minor] - first[minor]) or None
            geo["note"] = (
                f"{major} range is exact (first/last trace); other ranges come from "
                f"{len(idx)} sampled traces. Use read_segy_traces with inline+crossline to fetch a trace."
            )
        else:
            geo["note"] = (
                "Traces are not sorted by inline/crossline (2D line, pre-stack gathers, or the "
                "numbers live at non-standard header bytes: try inline_byte/crossline_byte). "
                "Ranges come from sampled traces."
            )
        return geo

    def locate(self, inline: int, crossline: int) -> int:
        """Trace index of (inline, crossline) in a sorted cube.

        Range requests are slow (~1-3 s each), so this does a parallel 16-way search
        (about 3 rounds) and then scans the remaining span with a single bulk read.
        """
        if getattr(self, "_order", None) is None:
            probe = sorted(set(np.linspace(0, self.n_traces - 1, min(16, self.n_traces)).astype(int).tolist()))
            self._order = self._sort_order(self.read_trace_headers(probe))
        if self._order is None:
            raise VolveError("Traces are not sorted by inline/crossline, so they can't be located; use trace_index.")

        def key(h: dict) -> tuple[int, int]:
            return (h["inline"], h["crossline"]) if self._order == "inline" else (h["crossline"], h["inline"])

        target = (inline, crossline) if self._order == "inline" else (crossline, inline)
        ends = self.read_trace_headers([0, self.n_traces - 1])
        sign = -1 if key(ends[0]) > key(ends[1]) else 1  # handle descending sort

        def cmp(h: dict) -> int:
            """0 if h is the target, +1 if the target lies after h in the file, -1 if before."""
            k = key(h)
            if k == target:
                return 0
            return 1 if (k < target) == (sign == 1) else -1

        for i, h in zip((0, self.n_traces - 1), ends):
            if cmp(h) == 0:
                return i
        lo, hi = 0, self.n_traces - 1
        if cmp(ends[0]) < 0 or cmp(ends[1]) > 0:
            hi = -1  # outside the sorted range
        bulk_traces = max(1, (8 * 1024 * 1024) // self.trace_len)
        while hi - lo + 1 > bulk_traces:
            probes = sorted(set(np.linspace(lo, hi, 17).astype(int).tolist()))
            hdrs = self.read_trace_headers(probes)
            for p, h in zip(probes, hdrs):
                c = cmp(h)
                if c == 0:
                    return p
                if c > 0:
                    lo = p + 1
                else:
                    hi = p - 1
                    break
        if hi >= lo:  # one request for the whole remaining span, then scan headers locally
            raw = self.f.read_at(self._trace_offset(lo), (hi - lo + 1) * self.trace_len)
            for j in range(hi - lo + 1):
                h = self._parse_trace_header(raw[j * self.trace_len: j * self.trace_len + TRACE_HDR_LEN])
                if cmp(h) == 0:
                    return lo + j
        raise VolveError(
            f"Inline {inline} / crossline {crossline} is not in this cube (it may lie outside the "
            f"survey outline, or off the line spacing). Use segy_info for the cube's extent."
        )

    # ------------------------------------------------------------- samples
    def read_trace(self, i: int) -> tuple[dict, np.ndarray]:
        off = self._trace_offset(i)
        raw = self.f.read_at(off, self.trace_len)
        hdr = {"trace_index": i, **self._parse_trace_header(raw[:TRACE_HDR_LEN])}
        body = raw[TRACE_HDR_LEN:]
        if self.format_code == 1:
            ints = np.frombuffer(body, dtype=self.endian + "u4")
            data = _ibm_to_float(ints)
        else:
            data = np.frombuffer(body, dtype=self.dtype).astype(np.float32)
        return hdr, data

    # --------------------------------------------------------------- summary
    def summary(self) -> dict:
        b = self.binary
        return {
            "endianness": "big" if self.endian == ">" else "little",
            "segy_revision": b["segy_revision"] / 256 if b["segy_revision"] > 2 else b["segy_revision"],
            "sample_format": f"{self.format_code} ({self.format_name})",
            "samples_per_trace": self.ns,
            "sample_interval": f"{self.dt_us} us ({self.dt_us / 1000:g} ms or m if depth)",
            "trace_length_ms_or_m": round((self.ns - 1) * self.dt_us / 1000, 3),
            "n_traces": self.n_traces,
            "trace_sorting": SORTING.get(b["trace_sorting_code"], b["trace_sorting_code"]),
            "measurement_system": UNITS.get(b["measurement_system"], b["measurement_system"]),
            "extended_textual_headers": b["extended_textual_headers"],
            "trailing_bytes_not_in_traces": self.trailing_bytes,
        }


def trace_payload(hdr: dict, data: np.ndarray, dt_us: int, max_samples: int) -> dict:
    finite = data[np.isfinite(data)]
    step = max(1, int(np.ceil(len(data) / max_samples))) if max_samples > 0 else len(data) or 1
    out = {
        "header": hdr,
        "stats": {
            "min": float(finite.min()) if finite.size else None,
            "max": float(finite.max()) if finite.size else None,
            "mean": float(finite.mean()) if finite.size else None,
            "rms": float(np.sqrt(np.mean(finite.astype(np.float64) ** 2))) if finite.size else None,
            "nonzero_samples": int(np.count_nonzero(finite)),
        },
    }
    if max_samples > 0:
        out["decimation"] = step
        t0 = hdr.get("delay_ms") or 0
        out["time_or_depth"] = [round(t0 + k * dt_us / 1000, 3) for k in range(0, len(data), step)]
        out["amplitudes"] = [round(float(v), 5) for v in data[::step]]
    return out
