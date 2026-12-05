"""Plain-text reading and grep over remote files, streamed with range requests."""

from __future__ import annotations

import re
from collections.abc import Iterator

from ..storage import RemoteFile, VolveError

CHUNK = 1024 * 1024


def looks_binary(sample: bytes) -> bool:
    if not sample:
        return False
    if b"\x00" in sample[:8192]:
        return True
    control = sum(1 for b in sample[:8192] if b < 9 or 13 < b < 32)
    return control / min(len(sample), 8192) > 0.10


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def iter_lines(f: RemoteFile, max_bytes: int) -> Iterator[tuple[int, str]]:
    """Yield (line_number, text) from the start of the file, reading at most max_bytes."""
    offset, lineno, carry = 0, 0, b""
    limit = min(f.size, max_bytes)
    while offset < limit:
        chunk = f.read_at(offset, min(CHUNK, limit - offset))
        if not chunk:
            break
        offset += len(chunk)
        parts = (carry + chunk).split(b"\n")
        carry = parts.pop()
        for p in parts:
            lineno += 1
            yield lineno, _decode(p.rstrip(b"\r"))
    if carry and offset >= f.size:
        lineno += 1
        yield lineno, _decode(carry.rstrip(b"\r"))


def read_text(f: RemoteFile, start_line: int = 1, max_lines: int = 200, max_scan_mb: float = 64) -> dict:
    sample = f.read_at(0, 8192)
    if looks_binary(sample):
        raise VolveError("This looks like a binary file. Use file_info / open_file for a format-aware reader.")
    lines: list[str] = []
    last = 0
    max_bytes = int(max_scan_mb * 1024 * 1024)
    for n, line in iter_lines(f, max_bytes):
        last = n
        if n < start_line:
            continue
        if len(lines) >= max_lines:
            break
        lines.append(line[:2000])
    out = {
        "size_bytes": f.size,
        "start_line": start_line,
        "lines_returned": len(lines),
        "text": "\n".join(lines),
    }
    if len(lines) == max_lines:
        out["next_start_line"] = start_line + max_lines
    elif not lines and last < start_line:
        out["note"] = f"File has only {last} lines (within the first {max_scan_mb:g} MB scanned)."
    return out


def grep(f: RemoteFile, pattern: str, ignore_case: bool = True, max_matches: int = 100,
         context: int = 0, max_scan_mb: float = 256) -> dict:
    try:
        rx = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        raise VolveError(f"Invalid regular expression: {exc}") from exc
    if looks_binary(f.read_at(0, 8192)):
        raise VolveError("This looks like a binary file; grep only works on text files.")
    matches: list[dict] = []
    window: list[tuple[int, str]] = []
    pending: list[dict] = []  # matches still collecting trailing context
    scanned = 0
    max_bytes = int(max_scan_mb * 1024 * 1024)
    for n, line in iter_lines(f, max_bytes):
        scanned = n
        for m in pending:
            if n <= m["line"] + context:
                m["after"].append(line[:500])
        pending = [m for m in pending if n < m["line"] + context]
        if rx.search(line):
            m = {"line": n, "text": line[:1000]}
            if context:
                m["before"] = [t[:500] for _, t in window[-context:]]
                m["after"] = []
                pending.append(m)
            matches.append(m)
            if len(matches) >= max_matches:
                break
        if context:
            window.append((n, line))
            window = window[-context:]
    out = {"pattern": pattern, "n_matches": len(matches), "lines_scanned": scanned, "matches": matches}
    if len(matches) >= max_matches:
        out["note"] = f"stopped at max_matches={max_matches}"
    if len(matches) < max_matches and f.size > max_bytes:
        out["note_scan"] = f"only the first {max_scan_mb:g} MB of {f.size / 1048576:.0f} MB were scanned"
    return out
