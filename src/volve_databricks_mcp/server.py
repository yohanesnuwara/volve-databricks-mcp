"""MCP server exposing the Equinor Volve dataset stored in a Databricks Unity Catalog volume."""

from __future__ import annotations

import fnmatch
import functools
import logging
import posixpath
import re
import shutil
import threading
import time
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import catalog, wells
from .config import Settings
from .formats import archive, documents, las, tables, text
from .formats import dlis as dlis_fmt
from .formats import segy as segy_fmt
from .storage import Entry, VolveError, VolveStore, human_size

log = logging.getLogger("volve_databricks_mcp")

INSTRUCTIONS = """\
Browse and read the Equinor Volve field dataset (North Sea, block 15/9) stored in a Databricks
Unity Catalog volume (~1.6 TB, ~400k files). Paths are relative to the volume root, e.g.
"Well_logs/02.LWD_EWL/15_9-F-1"; absolute /Volumes/... paths inside the volume also work.

Questions about WHAT data exists or WHERE it is ("where are the reservoir models?", "which well
reports exist?", "what do I need to build a reservoir model from scratch?") -> start with
dataset_guide (topic search over a curated, verified catalog), data_for_workflow (data needed for
a workflow and where each piece lives), or well_overview (everything available for one well).
Then confirm details with list_directory / find_files and read files with the readers.

Readers: open_file picks one automatically; or read_las, read_dlis, segy_info / read_segy_traces,
read_table, read_document, read_text / grep_file, list_archive. They return summaries and
samples, not whole files; use download_file for full local analysis. SEG-Y is read with HTTP
range requests, so multi-GB cubes can be inspected without downloading them. Each remote request
takes 1-3 s, so prefer targeted paths over broad scans.
Well names: folders use underscores (15_9-F-11 A), data files use slashes (15/9-F-11 A).
"""

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True, idempotent_hint=True)
WRITES_LOCAL = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True,
                               idempotent_hint=True)

# extension -> (format name, reader tool)
FORMATS: dict[str, tuple[str, str]] = {
    ".las": ("LAS well log", "read_las"),
    ".dlis": ("DLIS well log", "read_dlis"),
    ".dls": ("DLIS well log", "read_dlis"),
    ".lis": ("LIS well log", "read_dlis"),
    ".segy": ("SEG-Y seismic", "segy_info"),
    ".sgy": ("SEG-Y seismic", "segy_info"),
    ".seg": ("SEG-Y seismic", "segy_info"),
    ".csv": ("CSV table", "read_table"),
    ".tsv": ("TSV table", "read_table"),
    ".xlsx": ("Excel workbook", "read_table"),
    ".xlsm": ("Excel workbook", "read_table"),
    ".xls": ("Excel workbook (legacy)", "read_table"),
    ".pdf": ("PDF document", "read_document"),
    ".docx": ("Word document", "read_document"),
    ".docm": ("Word document", "read_document"),
    ".pptx": ("PowerPoint", "read_document"),
    ".zip": ("ZIP archive", "list_archive"),
}
TEXT_EXTS = {
    ".txt", ".asc", ".ascii", ".dat", ".xml", ".json", ".prn", ".log", ".md", ".html", ".htm",
    ".data", ".inc", ".grdecl", ".sch", ".ev", ".vol", ".prop", ".dev", ".wellpath", ".irap",
    ".csv_", ".out", ".prt", ".rsm", ".ecl", ".gsg", ".pvt", ".tops", ".pick", ".hdr", ".ini",
}

settings = Settings.from_env()
store = VolveStore(settings)
mcp = MCPServer(
    name="volve-databricks",
    title="Volve field data (Databricks)",
    instructions=INSTRUCTIONS,
    version="0.1.0",
)


def tool_errors(fn):
    """Turn anticipated failures into ToolError so the model sees the actual message."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except VolveError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            log.exception("tool %s failed", fn.__name__)
            raise ToolError(f"{type(exc).__name__}: {exc}") from exc

    return wrapper


def _fmt_entry(e: Entry) -> dict:
    d = {"path": e.path, "type": "dir" if e.is_dir else "file"}
    if not e.is_dir:
        d["size"] = human_size(e.size)
    if e.modified:
        d["modified"] = e.modified[:10]
    return d


def _ext(name: str) -> str:
    return posixpath.splitext(name)[1].lower()


def _detect(path: str) -> tuple[str, str]:
    ext = _ext(path)
    if ext in FORMATS:
        return FORMATS[ext]
    if ext in TEXT_EXTS:
        return ("text", "read_text")
    return ("unknown", "file_info")


def _sniff(e: Entry) -> tuple[str, str]:
    """Format from content, for files whose extension says nothing (e.g. SEG-Y named '.0002680')."""
    head = store.read_range(e.path, 0, 3600)
    if segy_fmt.looks_like_segy(head):
        return ("SEG-Y seismic (detected from content)", "segy_info")
    if not text.looks_binary(head):
        return ("text", "read_text")
    return ("unknown binary", "download_file")


_segy_cache: OrderedDict[tuple, segy_fmt.SegyFile] = OrderedDict()
_segy_lock = threading.Lock()


def _segy(path: str, inline_byte: int, crossline_byte: int) -> tuple[Entry, segy_fmt.SegyFile]:
    """Open SEG-Y files are kept between calls: range requests are slow, headers are reused."""
    e = store.stat_file(path)
    key = (e.path, e.size, e.modified, inline_byte, crossline_byte)
    with _segy_lock:
        if key in _segy_cache:
            _segy_cache.move_to_end(key)
            return e, _segy_cache[key]
    sg = segy_fmt.SegyFile(store.open_remote(e.path, e.size), inline_byte, crossline_byte)
    with _segy_lock:
        _segy_cache[key] = sg
        while len(_segy_cache) > 8:
            _segy_cache.popitem(last=False)
    return e, sg


def _local(e: Entry, max_download_mb: float | None = None) -> Path:
    return store.local_copy(e.path, max_download_mb, entry=e)


# ---------------------------------------------------------------------------- navigation
@mcp.tool(annotations=READ_ONLY)
@tool_errors
def list_directory(
    path: Annotated[str, Field(description="Folder relative to the volume root; '' for the root.")] = "",
    depth: Annotated[int, Field(ge=1, le=6, description="1 = direct children only; >1 recurses.")] = 1,
    max_entries: Annotated[int, Field(ge=1, le=5000)] = 300,
) -> dict:
    """List folders and files in a Volve folder (folders first), with sizes and dates."""
    entries = store.list_dir(path) if depth == 1 else store.walk(path, max_depth=depth)
    files = [e for e in entries if not e.is_dir]
    out = {
        "path": store.to_rel(store.to_abs(path)) or "/",
        "n_folders": len(entries) - len(files),
        "n_files": len(files),
        "files_total_size": human_size(sum(e.size or 0 for e in files)),
        "entries": [_fmt_entry(e) for e in entries[:max_entries]],
    }
    if len(entries) > max_entries:
        out["truncated"] = f"showing {max_entries} of {len(entries)}; raise max_entries or narrow the path"
    return out


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def find_files(
    pattern: Annotated[
        str | None,
        Field(description="Case-insensitive glob on the file name (e.g. '*F-11*', '*.las'), "
                          "or plain text matched anywhere in the path."),
    ] = None,
    extensions: Annotated[list[str] | None, Field(description="e.g. ['.las', '.dlis']")] = None,
    path: Annotated[str, Field(description="Only search under this folder ('' = whole volume).")] = "",
    include_dirs: bool = False,
    max_results: Annotated[int, Field(ge=1, le=5000)] = 200,
    refresh_index: Annotated[bool, Field(description="Rebuild the cached volume index.")] = False,
) -> dict:
    """Search the volume by file name, path text and/or extension.

    Uses a cached index of the volume (built in the background on first use, a few minutes; cached
    on disk for a week). While it builds, results are partial; searches with `path` walk that
    folder directly. The PI sensor-data folder is not indexed by default: search it with `path`.
    """
    scope = store.to_rel(store.to_abs(path))
    if scope and store.is_excluded(scope):
        entries = store.walk(scope)
        status = {"complete": True, "note": f"{scope!r} is not in the search index; walked it directly"}
    else:
        # With a scope, don't wait for the full index: walking one folder is quick.
        entries, status = store.ensure_index(wait_s=0 if scope else 20, refresh=refresh_index)
        if not status["complete"] and scope:
            entries = store.walk(scope)
            status = {"complete": True, "note": f"searched {scope!r} directly while the full index builds"}
    if not scope and settings.index_exclude:
        status = {**status, "not_indexed": list(settings.index_exclude),
                  "not_indexed_hint": "pass one of these as `path` to search inside it"}
    exts = {e.lower() if e.startswith(".") else "." + e.lower() for e in (extensions or [])}
    pat = (pattern or "").lower()
    is_glob = any(c in pat for c in "*?[")
    hits = []
    for e in entries:
        if e.is_dir and not include_dirs:
            continue
        if scope and not (e.path == scope or e.path.startswith(scope + "/")):
            continue
        if exts and _ext(e.name) not in exts:
            continue
        if pat:
            if is_glob:
                if not fnmatch.fnmatch(e.name.lower(), pat) and not fnmatch.fnmatch(e.path.lower(), pat):
                    continue
            elif pat not in e.path.lower():
                continue
        hits.append(e)
    by_ext = Counter(_ext(e.name) or "(none)" for e in hits if not e.is_dir)
    out = {
        "n_matches": len(hits),
        "matches_by_extension": dict(by_ext.most_common(15)),
        "results": [_fmt_entry(e) for e in hits[:max_results]],
        "index": status,
    }
    if len(hits) > max_results:
        out["truncated"] = f"showing {max_results} of {len(hits)}"
    return out


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def summarize_folder(
    path: Annotated[str, Field(description="Folder to summarise ('' = whole volume).")] = "",
    max_depth: Annotated[int | None, Field(ge=1, le=20, description="Limit recursion depth.")] = None,
) -> dict:
    """Totals for a folder tree: file count and size per subfolder and per extension."""
    scope = store.to_rel(store.to_abs(path))
    if scope and store.is_excluded(scope):
        entries, status = [], {"complete": False}
    else:
        entries, status = store.ensure_index(wait_s=0 if scope else 20)
    if status["complete"]:
        entries = [e for e in entries if not scope or e.path.startswith(scope + "/")]
        if max_depth:
            base = scope.count("/") + 1 if scope else 0
            entries = [e for e in entries if e.path.count("/") - base < max_depth]
    elif scope:
        entries = store.walk(scope, max_depth=max_depth)
    else:
        return {
            "path": "/",
            "note": "Whole-volume totals need the search index, which is still being built in the "
                    "background. Pass a folder `path` for an immediate summary, or call again later.",
            "index": status,
            "top_level": [_fmt_entry(e) for e in store.list_dir("")],
        }
    files = [e for e in entries if not e.is_dir]
    ext_count, ext_size = Counter(), Counter()
    child_count, child_size = Counter(), Counter()
    prefix = scope + "/" if scope else ""
    for e in files:
        x = _ext(e.name) or "(none)"
        ext_count[x] += 1
        ext_size[x] += e.size or 0
        rest = e.path[len(prefix):]
        child = rest.split("/", 1)[0] if "/" in rest else "(files here)"
        child_count[child] += 1
        child_size[child] += e.size or 0
    return {
        "path": scope or "/",
        "n_files": len(files),
        "n_folders": len(entries) - len(files),
        "total_size": human_size(sum(ext_size.values())),
        "by_extension": {k: {"files": ext_count[k], "size": human_size(ext_size[k])}
                         for k, _ in ext_size.most_common(30)},
        "by_subfolder": {k: {"files": child_count[k], "size": human_size(child_size[k])}
                         for k, _ in child_size.most_common(50)},
    }


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def file_info(path: str) -> dict:
    """Size, date, detected format and the recommended reader tool for a file or folder."""
    e = store.stat(path)
    if e.is_dir:
        return {"path": e.path, "type": "dir", "hint": "use list_directory"}
    fmt, tool = _detect(e.path)
    if fmt == "unknown":
        fmt, tool = _sniff(e)
    out = {"path": e.path, "type": "file", "size": human_size(e.size), "size_bytes": e.size,
           "modified": e.modified, "format": fmt, "reader_tool": tool}
    if tool == "download_file":
        out["note"] = ("No built-in reader for this format (e.g. CGM plots, TIF scans, PDS, RMS/Eclipse "
                       "binaries); download_file gives a local copy for specialised tools.")
        out["first_bytes_hex"] = store.read_range(e.path, 0, 32).hex(" ")
    return out


# -------------------------------------------------------------------------------- readers
@mcp.tool(annotations=READ_ONLY)
@tool_errors
def open_file(path: str) -> dict:
    """Open any file with the reader that fits its type, using default options.

    Use the specific reader tools for options (curve selection, depth ranges, pages, sheets...).
    """
    e = store.stat_file(path)
    fmt, tool = _detect(e.path)
    if fmt == "unknown":
        fmt, tool = _sniff(e)
    if tool == "download_file":
        tool = "file_info"
    handler = {
        "read_las": lambda: read_las(e.path),
        "read_dlis": lambda: read_dlis(e.path),
        "segy_info": lambda: segy_info(e.path),
        "read_table": lambda: read_table(e.path),
        "read_document": lambda: read_document(e.path),
        "list_archive": lambda: list_archive(e.path),
        "read_text": lambda: read_text(e.path),
        "file_info": lambda: file_info(e.path),
    }[tool]
    return {"reader": tool, "format": fmt, "size": human_size(e.size), **handler()}


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def read_text(
    path: str,
    start_line: Annotated[int, Field(ge=1)] = 1,
    max_lines: Annotated[int, Field(ge=1, le=5000)] = 200,
) -> dict:
    """Read lines from a text file (ASCII logs, XML/WITSML, Eclipse decks, CSV as raw text...)."""
    e = store.stat_file(path)
    return {"path": e.path, **text.read_text(store.open_remote(e.path, e.size), start_line, max_lines)}


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def grep_file(
    path: str,
    pattern: Annotated[str, Field(description="Python regular expression")],
    ignore_case: bool = True,
    context_lines: Annotated[int, Field(ge=0, le=10)] = 0,
    max_matches: Annotated[int, Field(ge=1, le=2000)] = 100,
) -> dict:
    """Search a text file for a regex and return matching lines with line numbers."""
    e = store.stat_file(path)
    return {"path": e.path, **text.grep(store.open_remote(e.path, e.size), pattern, ignore_case,
                                        max_matches, context_lines)}


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def read_las(
    path: str,
    curves: Annotated[list[str] | None, Field(description="Curve mnemonics to include (default all).")] = None,
    depth_min: float | None = None,
    depth_max: float | None = None,
    max_rows: Annotated[int, Field(ge=0, le=5000, description="Sample rows, evenly spaced.")] = 30,
    include_params: bool = True,
) -> dict:
    """Read a LAS well log: well header, curve list with units and statistics, sample rows."""
    e = store.stat_file(path)
    return {"path": e.path, **las.read_las(_local(e), curves, depth_min, depth_max, max_rows, include_params)}


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def read_dlis(
    path: str,
    frame: Annotated[str | None, Field(description="Frame name to read curve data from.")] = None,
    channels: Annotated[list[str] | None, Field(description="Channels in that frame (default all).")] = None,
    max_rows: Annotated[int, Field(ge=0, le=5000)] = 30,
    include_parameters: bool = True,
    max_download_mb: Annotated[float | None, Field(description="Override the download size limit.")] = None,
) -> dict:
    """Read a DLIS (or LIS) file: origins, frames, channels, tools, parameters.

    Pass `frame` (and optionally `channels`) to get channel statistics and sample rows.
    """
    e = store.stat_file(path)
    local = _local(e, max_download_mb)
    if _ext(e.path) == ".lis":
        return {"path": e.path, **dlis_fmt.read_lis(local)}
    return {"path": e.path, **dlis_fmt.read_dlis(local, frame, channels, max_rows,
                                                  include_parameters=include_parameters)}


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def segy_info(
    path: str,
    n_trace_headers: Annotated[int, Field(ge=0, le=50)] = 3,
    scan_geometry: Annotated[bool, Field(description="Estimate inline/crossline/XY ranges.")] = True,
    inline_byte: Annotated[int, Field(ge=1, le=237)] = 189,
    crossline_byte: Annotated[int, Field(ge=1, le=237)] = 193,
) -> dict:
    """Inspect a SEG-Y file without downloading it: textual & binary headers, trace count,
    sampling, first trace headers and the inline/crossline/coordinate geometry."""
    e, sg = _segy(path, inline_byte, crossline_byte)
    fetched_before = sg.f.bytes_fetched
    out: dict[str, Any] = {"path": e.path, "size": human_size(e.size), **sg.summary(),
                           "textual_header": [ln for ln in sg.text_header if ln.strip()]}
    if n_trace_headers:
        out["trace_headers"] = sg.read_trace_headers(list(range(min(n_trace_headers, sg.n_traces))))
    if scan_geometry:
        out["geometry"] = sg.geometry()
    out["bytes_fetched"] = human_size(sg.f.bytes_fetched - fetched_before)
    return out


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def read_segy_traces(
    path: str,
    trace_indices: Annotated[list[int] | None, Field(description="0-based trace numbers (negatives count from the end).")] = None,
    inline: int | None = None,
    crossline: int | None = None,
    max_samples: Annotated[int, Field(ge=0, le=5000, description="Decimate amplitudes to this many; 0 = stats only.")] = 200,
    inline_byte: int = 189,
    crossline_byte: int = 193,
) -> dict:
    """Read individual SEG-Y traces (header, amplitude stats and decimated samples) by trace
    index, or by inline + crossline for regular 3D cubes."""
    e, sg = _segy(path, inline_byte, crossline_byte)
    idx = list(trace_indices or [])
    if inline is not None and crossline is not None:
        idx.append(sg.locate(inline, crossline))
    if not idx:
        raise VolveError("Give trace_indices, or both inline and crossline.")
    if len(idx) > 50:
        raise VolveError("At most 50 traces per call; use download_file for bulk access.")
    with ThreadPoolExecutor(8) as pool:
        read = list(pool.map(sg.read_trace, idx))
    traces = [segy_fmt.trace_payload(hdr, data, sg.dt_us, max_samples) for hdr, data in read]
    return {"path": e.path, "samples_per_trace": sg.ns, "sample_interval_us": sg.dt_us, "traces": traces}


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def read_table(
    path: str,
    sheet: Annotated[str | None, Field(description="Excel sheet name (default: first sheet).")] = None,
    columns: list[str] | None = None,
    filter_column: str | None = None,
    filter_value: Annotated[str | None, Field(description="Exact match (case-insensitive), else substring.")] = None,
    max_rows: Annotated[int, Field(ge=0, le=2000)] = 30,
    row_offset: Annotated[int, Field(ge=0)] = 0,
    separator: Annotated[str | None, Field(description="Delimiter; default auto-detect.")] = None,
    skip_rows: Annotated[int, Field(ge=0)] = 0,
    describe: bool = True,
) -> dict:
    """Read CSV/TSV/Excel: sheets, columns and types, numeric summary, filtered/paged rows."""
    e = store.stat_file(path)
    return {"path": e.path, **tables.read_table(_local(e), sheet, columns, filter_column, filter_value,
                                                 max_rows, row_offset, separator, skip_rows, describe)}


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def read_document(
    path: str,
    start_page: Annotated[int, Field(ge=1, description="PDF only.")] = 1,
    max_pages: Annotated[int, Field(ge=1, le=200, description="PDF only.")] = 10,
    max_chars: Annotated[int, Field(ge=1000, le=500000)] = 40000,
) -> dict:
    """Extract text from a PDF, Word (.docx) or PowerPoint (.pptx) document, page by page."""
    e = store.stat_file(path)
    return {"path": e.path, **documents.read_document(_local(e), start_page, max_pages, max_chars)}


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def list_archive(path: str, max_entries: Annotated[int, Field(ge=1, le=10000)] = 500) -> dict:
    """List the members of a ZIP archive (reads only its directory, not the whole file)."""
    e = store.stat_file(path)
    return {"path": e.path, **archive.list_zip(store.open_remote(e.path, e.size), max_entries)}


@mcp.tool(annotations=WRITES_LOCAL)
@tool_errors
def download_file(
    path: str,
    dest_dir: Annotated[
        str | None,
        Field(description="Local folder to copy into; default leaves it in the server's cache."),
    ] = None,
    max_download_mb: Annotated[float | None, Field(description="Override the size limit.")] = None,
) -> dict:
    """Download a file to the local machine and return its local path, for analysis with your
    own code (e.g. segyio, lasio, pandas). Downloads are cached and reused."""
    e = store.stat_file(path)
    local = _local(e, max_download_mb)
    if dest_dir:
        dest = Path(dest_dir).expanduser().resolve()
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / local.name
        shutil.copy2(local, target)
        local = target
    return {"path": e.path, "local_path": str(local), "size": human_size(e.size)}


# ------------------------------------------------------------------- knowledge layer
_list_cache: dict[str, tuple[float, list[Entry]]] = {}
DDR_NAME = re.compile(r"(.+?)_(\d{4}_\d{2}_\d{2})$")  # 15_9_F_14_2007_11_06


def _cached_list(path: str, ttl_s: float = 3600) -> list[Entry]:
    """Directory listing reused for an hour (well_overview lists the same big folders repeatedly)."""
    hit = _list_cache.get(path)
    if hit and time.time() - hit[0] < ttl_s:
        return hit[1]
    try:
        entries = store.list_dir(path)
    except VolveError:
        entries = []
    _list_cache[path] = (time.time(), entries)
    return entries


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def dataset_guide(
    question: Annotated[
        str | None,
        Field(description="What you are looking for, in plain words (e.g. 'reservoir models', 'well "
                          "reports', 'formation tops', 'velocity model'). Omit for a full overview."),
    ] = None,
    max_sections: Annotated[int, Field(ge=1, le=25)] = 5,
) -> dict:
    """Where is what in the Volve dataset: a curated, verified catalog of data types with their
    folders, formats and the tool to read them. Start here for 'where can I find ...' questions."""
    if not question:
        return {
            "field": catalog.FIELD_FACTS,
            "catalog": [
                {"id": s.id, "title": s.title, "main_location": s.paths[0][0]} for s in catalog.SECTIONS
            ],
            "workflows": [{"id": w.id, "title": w.title} for w in catalog.WORKFLOWS],
            "next": "Call dataset_guide with a topic, data_for_workflow with a workflow id, or "
                    "well_overview with a well name.",
        }
    hits = catalog.search_sections(question, limit=max_sections)
    out: dict[str, Any] = {"question": question, "matches": [s.to_dict() for _, s in hits]}
    wf = catalog.match_workflow(question)
    if wf:
        out["related_workflow"] = {"id": wf.id, "title": wf.title,
                                   "hint": "call data_for_workflow for the full data plan"}
    if not hits:
        out["hint"] = ("Nothing in the curated catalog matches. Try other words, or search file names "
                       "with find_files (e.g. pattern '*report*').")
    return out


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def data_for_workflow(
    workflow: Annotated[
        str,
        Field(description="A workflow id (reservoir_model, petrophysical_interpretation, "
                          "seismic_interpretation, production_analysis, drilling_analysis, 4d_seismic) "
                          "or a plain description such as 'build a reservoir model from scratch'."),
    ],
) -> dict:
    """What data a subsurface workflow needs, step by step, and exactly where each input lives in
    Volve (plus known gaps and existing results to benchmark against)."""
    wf = catalog.match_workflow(workflow)
    if wf is None:
        hits = catalog.search_sections(workflow, limit=6)
        return {
            "workflow": workflow,
            "note": "No curated workflow matches; these catalog entries look relevant.",
            "available_workflows": [{"id": w.id, "title": w.title} for w in catalog.WORKFLOWS],
            "relevant_data": [s.to_dict() for _, s in hits],
        }
    return {**wf.to_dict(), "field": catalog.FIELD_FACTS}


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def well_overview(
    well: Annotated[str, Field(description="Well or wellbore, any common form: 'F-14', '15/9-F-11 A', "
                                           "'15_9-F-1 C', '19 BT2'. A main well also includes its sidetracks.")],
    include_production: bool = True,
    include_picks: bool = True,
    include_sidetracks: bool = True,
) -> dict:
    """Everything available for one well: log data by category, trajectories, daily drilling reports,
    WITSML, formation tops, perforations and production totals, with paths to each."""
    q = wells.well_key(well)
    if not q:
        raise VolveError(f"Could not interpret well name {well!r}.")

    def match(name: str) -> bool:
        return wells.matches(name, q, include_sidetracks)

    wellbores = sorted(e.name for e in _cached_list(wells.LOGS_BY_WELL) if e.is_dir and match(e.name))
    def is_parent(name: str) -> bool:  # main-well folder 'F11' for a query 'F11A'
        k = wells.well_key(name)
        return bool(k) and q.startswith(k) and q[len(k):][:1].isalpha()

    tech_mains = sorted(e.name for e in _cached_list(wells.WELLBORE_TECH)
                        if e.is_dir and (match(e.name) or is_parent(e.name)))
    if not wellbores and not tech_mains:
        known = sorted(e.name for e in _cached_list(wells.LOGS_BY_WELL) if e.is_dir)
        raise VolveError(f"No wellbore matches {well!r}. Wellbores with log data: {known}")

    def log_categories(wb: str) -> dict:
        base = f"{wells.LOGS_BY_WELL}/{wb}"
        cats = [e for e in store.list_dir(base) if e.is_dir]

        def summarize(cat: Entry) -> tuple[str, dict]:
            entries = store.walk(cat.path, max_depth=6)
            files = [x for x in entries if not x.is_dir]
            exts = Counter(_ext(x.name) or "(none)" for x in files)
            return cat.name, {
                "path": cat.path,
                "files": len(files),
                "size": human_size(sum(x.size or 0 for x in files)),
                "types": dict(exts.most_common(6)),
                "examples": [x.name for x in files[:4]],
            }

        with ThreadPoolExecutor(8) as pool:
            return dict(pool.map(summarize, cats))

    def trajectories() -> dict:
        out = {}
        for main in tech_mains:
            for e in _cached_list(f"{wells.WELLBORE_TECH}/{main}"):
                if e.is_dir and match(e.name):
                    files = store.list_dir(e.path)
                    out[e.name] = {
                        "path": e.path,
                        "surveys": [f.path for f in files if not f.is_dir and not f.name.lower().endswith(".pdf")],
                        "pdf_reports": [f.path for f in files if f.name.lower().endswith(".pdf")],
                    }
                elif not e.is_dir and e.name.lower().endswith(".pdf"):
                    out.setdefault("_well_summaries", []).append(e.path)
        return out

    def drilling_reports() -> dict:
        per: dict[str, list[str]] = {}
        for e in _cached_list(wells.DDR_XML):
            stem = posixpath.splitext(e.name)[0]
            m = DDR_NAME.match(stem)
            if m and match(m.group(1)):
                per.setdefault(m.group(1), []).append(m.group(2).replace("_", "-"))
        return {
            "folders": {"xml": wells.DDR_XML, "html": "Well_technical_data/Daily Drilling Report - HTML Version",
                        "pdf": "Well_technical_data/Daily Drilling report - PDF Version"},
            "per_wellbore": {k: {"reports": len(v), "first": min(v), "last": max(v),
                                 "file_pattern": f"{k}_YYYY_MM_DD.xml|html|pdf"} for k, v in sorted(per.items())},
        }

    def witsml() -> list[str]:
        return [e.path for e in _cached_list(wells.WITSML) if e.is_dir and match(e.name)]

    def picks_and_perfs() -> dict:
        out: dict[str, Any] = {}
        if include_picks:
            tops = wells.parse_picks(_local(store.stat_file(wells.PICKS_FILE)), q)
            out["formation_tops"] = {k: v for k, v in tops.items() if match(k)}
            out["formation_tops_source"] = wells.PICKS_FILE
        perfs = wells.parse_perforations(_local(store.stat_file(wells.PERFS_FILE)), q)
        out["perforations"] = [p for p in perfs if match(p["well"])]
        out["perforations_source"] = wells.PERFS_FILE
        return out

    def production() -> dict:
        e = store.stat_file(wells.PRODUCTION)
        df, _ = tables._read_frame(_local(e), "Daily Production Data", None, 0)
        rows = [r for r in wells.production_summary(df, q) if match(str(r["wellbore"]))]
        return {"source": f"{wells.PRODUCTION} (sheet 'Daily Production Data')", "wellbores": rows or
                "no production records for this well (exploration well or not produced)"}

    jobs = {
        "drilling_reports": drilling_reports,
        "trajectories": trajectories,
        "witsml_realtime": witsml,
        "tops_and_perforations": picks_and_perfs,
    }
    if include_production:
        jobs["production"] = production
    with ThreadPoolExecutor(6) as pool:
        futures = {k: pool.submit(fn) for k, fn in jobs.items()}
        logs = {wb: log_categories(wb) for wb in wellbores[:8]}
        results = {}
        for k, f in futures.items():
            try:
                results[k] = f.result()
            except VolveError as exc:
                results[k] = {"error": str(exc)}
    out = {
        "query": well,
        "wellbores": wellbores,
        "well_logs_by_category": logs,
        **results,
    }
    if len(wellbores) > 8:
        out["note"] = "log categories shown for the first 8 wellbores; ask for a specific sidetrack for others"
    return out


@mcp.prompt(title="Find data in Volve")
def find_volve_data(topic: str) -> str:
    """Locate a kind of data in the Volve dataset and explain what is there."""
    return (
        f"Find where '{topic}' data is in the Volve dataset. Use dataset_guide first, then confirm the "
        "folders with list_directory or find_files, and open one representative file with the right "
        "reader to show what it contains. Answer with exact paths, formats, and which wells or "
        "surveys are covered, and mention gaps you notice."
    )


@mcp.prompt(title="Plan a reservoir model from scratch")
def plan_reservoir_model(focus: str = "full field") -> str:
    """Data plan for building a new Volve reservoir model (static + dynamic), not reusing the existing one."""
    return (
        f"I want to build a reservoir model of Volve ({focus}) from scratch rather than reuse the "
        "existing Eclipse/RMS models. Call data_for_workflow('reservoir_model') for the data plan. "
        "Then check coverage: which wells have deviation surveys, formation tops, CPI logs (PHIF, SW, "
        "VSH, KLOGH) and pressure data (use well_overview on a few producers/injectors such as F-14, "
        "F-12, F-4, F-5, F-11 A, F-15 D), and confirm the depth horizons and faults. Produce a step-by-step "
        "plan: inputs with exact paths, how to read each, gaps and workarounds, and how to benchmark "
        "against the existing Eclipse model."
    )


@mcp.prompt(title="Summarise a well")
def summarize_well(well: str) -> str:
    """Overview of all data and key facts for one Volve well."""
    return (
        f"Summarise well {well} in the Volve dataset. Call well_overview('{well}'), then read the key "
        "items: the deviation survey header (location, TD), formation tops through the reservoir "
        "(Hugin Fm), the CPI log statistics with read_las, and the production totals. Point to the "
        "most useful reports with their paths."
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    import argparse

    p = argparse.ArgumentParser(description="Volve Databricks MCP server")
    p.add_argument("--transport", choices=["stdio", "streamable-http", "sse"], default="stdio")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    args = p.parse_args()
    if args.transport == "stdio":
        mcp.run("stdio")
    else:
        mcp.run(args.transport, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
