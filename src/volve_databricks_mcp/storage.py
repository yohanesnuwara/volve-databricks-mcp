"""Access to the Volve Unity Catalog volume: listing, metadata, range reads, cached downloads.

Every path handed to this module is relative to the volume root (``settings.root``) or an
absolute ``/Volumes/...`` path inside it; anything that would escape the root is rejected.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import posixpath
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import requests
import requests.adapters
from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import DatabricksError, NotFound, PermissionDenied

from .config import Settings

log = logging.getLogger(__name__)


class VolveError(Exception):
    """An anticipated failure whose message is meant for the user / model."""


@dataclass
class Entry:
    path: str  # relative to the volume root, "" for the root itself
    name: str
    is_dir: bool
    size: int | None = None
    modified: str | None = None  # ISO-8601 UTC

    def to_dict(self) -> dict:
        d = asdict(self)
        if self.is_dir:
            d.pop("size")
        return {k: v for k, v in d.items() if v is not None}


def _iso_from_ms(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_from_http(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return value


def human_size(n: float | None) -> str:
    if n is None:
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


class VolveStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._client: WorkspaceClient | None = None
        self._lock = threading.Lock()
        self._session = requests.Session()
        pool = max(32, settings.max_workers * 2)
        self._session.mount("https://", requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=pool))
        self._index: list[Entry] | None = None
        self._index_built_at: float | None = None

    # ------------------------------------------------------------------ client
    @property
    def client(self) -> WorkspaceClient:
        with self._lock:
            if self._client is None:
                kwargs = {}
                if self.settings.host:
                    kwargs["host"] = self.settings.host
                if self.settings.profile:
                    kwargs["profile"] = self.settings.profile
                try:
                    self._client = WorkspaceClient(**kwargs)
                except ValueError as exc:
                    raise VolveError(
                        "No Databricks credentials found. Set DATABRICKS_TOKEN (a personal access "
                        "token) in the MCP server's environment or in a .env file, or set "
                        f"DATABRICKS_CONFIG_PROFILE to a ~/.databrickscfg profile. Details: {exc}"
                    ) from exc
            return self._client

    # ------------------------------------------------------------------- paths
    def to_abs(self, path: str | None) -> str:
        root = self.settings.root
        p = (path or "").strip()
        if p.startswith("dbfs:"):
            p = p[len("dbfs:"):]
        if p.startswith("/Volumes/"):
            if p.rstrip("/") != root and not p.startswith(root + "/"):
                raise VolveError(f"Path {p!r} is outside the Volve volume ({root}).")
            p = p[len(root):]
        p = p.strip("/")
        if not p:
            return root
        norm = posixpath.normpath(p)
        if norm == ".." or norm.startswith("../") or norm.startswith("/"):
            raise VolveError(f"Path {path!r} escapes the Volve volume root.")
        return f"{root}/{norm}" if norm != "." else root

    def to_rel(self, abs_path: str) -> str:
        abs_path = abs_path.rstrip("/")
        root = self.settings.root
        return "" if abs_path == root else abs_path[len(root) + 1:]

    # --------------------------------------------------------------- listing
    def _wrap(self, exc: Exception, path: str) -> VolveError:
        if isinstance(exc, NotFound):
            return VolveError(f"Not found: {path!r}. Use list_directory or find_files to locate it.")
        if isinstance(exc, PermissionDenied):
            return VolveError(f"Permission denied for {path!r}: {exc}")
        return VolveError(f"Databricks error for {path!r}: {exc}")

    def list_dir(self, path: str = "") -> list[Entry]:
        abs_path = self.to_abs(path)
        try:
            raw = list(self.client.files.list_directory_contents(abs_path))
        except DatabricksError as exc:
            raise self._wrap(exc, path) from exc
        entries = [
            Entry(
                path=self.to_rel(e.path),
                name=e.name,
                is_dir=bool(e.is_directory),
                size=None if e.is_directory else (e.file_size or 0),
                modified=_iso_from_ms(e.last_modified),
            )
            for e in raw
        ]
        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        return entries

    def stat(self, path: str) -> Entry:
        abs_path = self.to_abs(path)
        rel = self.to_rel(abs_path)
        name = posixpath.basename(abs_path)
        try:
            meta = self.client.files.get_metadata(abs_path)
            return Entry(rel, name, False, meta.content_length, _iso_from_http(meta.last_modified))
        except NotFound:
            pass
        except DatabricksError as exc:
            raise self._wrap(exc, path) from exc
        try:
            self.client.files.get_directory_metadata(abs_path)
            return Entry(rel, name, True)
        except DatabricksError as exc:
            raise self._wrap(exc, path) from exc

    def stat_file(self, path: str) -> Entry:
        e = self.stat(path)
        if e.is_dir:
            raise VolveError(f"{path!r} is a directory; use list_directory instead.")
        return e

    def walk(
        self,
        path: str = "",
        max_depth: int | None = None,
        progress: Callable[[int, int], None] | None = None,
        sink: list[Entry] | None = None,
        exclude: tuple[str, ...] = (),
    ) -> list[Entry]:
        """Recursive listing of everything under `path`, sorted by path.

        A work queue lists each folder as soon as its parent is known (no per-level barrier),
        which matters for the deep, narrow trees in the Volve volume. Entries are appended to
        `sink` as they arrive, so callers can read partial results. Folders that cannot be
        listed are skipped and logged.
        """
        out: list[Entry] = sink if sink is not None else []
        root = self.to_rel(self.to_abs(path))
        if root:
            self.stat(root)  # fail fast on a bad starting path
        n_files = 0
        with ThreadPoolExecutor(self.settings.max_workers) as pool:
            pending = {pool.submit(self.list_dir, root): (root, 0)}
            while pending:
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for fut in done:
                    folder, depth = pending.pop(fut)
                    try:
                        entries = fut.result()
                    except VolveError as exc:
                        log.warning("skipping folder %r: %s", folder, exc)
                        continue
                    for e in entries:
                        out.append(e)
                        if not e.is_dir:
                            n_files += 1
                        elif e.path in exclude:
                            continue  # listed as a folder, but not descended into
                        elif max_depth is None or depth + 1 < max_depth:
                            pending[pool.submit(self.list_dir, e.path)] = (e.path, depth + 1)
                if progress:
                    progress(len(out) - n_files, n_files)
        return sorted(out, key=lambda e: e.path.lower())

    # ------------------------------------------------------------------ index
    @property
    def _index_file(self) -> Path:
        key = hashlib.sha1(repr((self.settings.root, self.settings.index_exclude)).encode()).hexdigest()[:12]
        return self.settings.cache_dir / f"index-{key}.json"

    def index(
        self,
        refresh: bool = False,
        progress: Callable[[int, int], None] | None = None,
        sink: list[Entry] | None = None,
    ) -> tuple[list[Entry], float]:
        """Full listing of the volume, cached in memory and on disk for VOLVE_INDEX_TTL_HOURS."""
        ttl = self.settings.index_ttl_hours * 3600
        now = time.time()
        if not refresh and self._index is not None and now - (self._index_built_at or 0) < ttl:
            return self._index, self._index_built_at
        if not refresh and self._index_file.is_file():
            try:
                data = json.loads(self._index_file.read_text())
                if data.get("root") == self.settings.root and now - data["built_at"] < ttl:
                    self._index = [Entry(*row) for row in data["entries"]]
                    self._index_built_at = data["built_at"]
                    return self._index, self._index_built_at
            except (OSError, ValueError, KeyError, TypeError):
                pass
        entries = list(self.walk("", progress=progress, sink=sink, exclude=self.settings.index_exclude))
        self._index, self._index_built_at = entries, time.time()
        self._index_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._index_file.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "root": self.settings.root,
                    "built_at": self._index_built_at,
                    "entries": [[e.path, e.name, e.is_dir, e.size, e.modified] for e in entries],
                }
            )
        )
        tmp.replace(self._index_file)
        return entries, self._index_built_at

    def is_excluded(self, rel: str) -> bool:
        """True if `rel` lies in a folder left out of the search index."""
        return any(rel == x or rel.startswith(x + "/") for x in self.settings.index_exclude)

    def _valid_index_available(self) -> bool:
        ttl = self.settings.index_ttl_hours * 3600
        if self._index is not None and time.time() - (self._index_built_at or 0) < ttl:
            return True
        if self._index_file.is_file():
            try:
                data = json.loads(self._index_file.read_text())
                return data.get("root") == self.settings.root and time.time() - data["built_at"] < ttl
            except (OSError, ValueError, KeyError):
                return False
        return False

    def ensure_index(self, wait_s: float = 20.0, refresh: bool = False) -> tuple[list[Entry], dict]:
        """Return the full index, building it in a background thread if needed.

        If the build does not finish within `wait_s`, returns the partial listing gathered
        so far together with a status dict whose "complete" is False.
        """
        if not refresh and self._valid_index_available():
            entries, built = self.index()
            return entries, {"complete": True, "built_at": _iso_from_ms(int(built * 1000))}
        with self._lock:
            state = getattr(self, "_build", None)
            if state is None or (not state["thread"].is_alive() and (refresh or state.get("error"))):
                state = {"partial": [], "dirs": 0, "files": 0, "started": time.time(), "error": None}

                def progress(d: int, f: int) -> None:
                    state["dirs"], state["files"] = d, f

                def run() -> None:
                    try:
                        self.index(refresh=True, progress=progress, sink=state["partial"])
                    except Exception as exc:  # noqa: BLE001 - surfaced through status
                        state["error"] = str(exc)

                state["thread"] = threading.Thread(target=run, name="volve-index", daemon=True)
                state["thread"].start()
                self._build = state
        state["thread"].join(wait_s)
        if state["error"]:
            raise VolveError(f"Building the file index failed: {state['error']}")
        if not state["thread"].is_alive() and self._index is not None:
            return self._index, {"complete": True, "built_at": _iso_from_ms(int(self._index_built_at * 1000))}
        return list(state["partial"]), {
            "complete": False,
            "note": "The full-volume index is still being built in the background; results are "
            "partial. Call again later, or pass `path` to search one folder directly.",
            "dirs_scanned": state["dirs"],
            "files_seen": state["files"],
            "elapsed_s": round(time.time() - state["started"]),
        }

    # ------------------------------------------------------------ byte access
    def _url(self, abs_path: str) -> str:
        host = self.client.config.host.rstrip("/")
        return f"{host}/api/2.0/fs/files{quote(abs_path)}"

    def _get(self, abs_path: str, headers: dict | None = None, stream: bool = False):
        h = dict(self.client.config.authenticate())
        if headers:
            h.update(headers)
        try:
            r = self._session.get(self._url(abs_path), headers=h, stream=stream, timeout=(15, 300))
        except requests.RequestException as exc:
            raise VolveError(f"Network error reading {self.to_rel(abs_path)!r}: {exc}") from exc
        if r.status_code == 404:
            raise VolveError(f"Not found: {self.to_rel(abs_path)!r}.")
        if r.status_code in (401, 403):
            raise VolveError(f"Access denied ({r.status_code}) for {self.to_rel(abs_path)!r}: {r.text[:300]}")
        if r.status_code == 416:
            return None
        if r.status_code >= 400:
            raise VolveError(f"HTTP {r.status_code} reading {self.to_rel(abs_path)!r}: {r.text[:300]}")
        return r

    def read_range(self, path: str, start: int, length: int) -> bytes:
        """Read `length` bytes from offset `start` (fewer at end of file) without a full download."""
        if length <= 0:
            return b""
        r = self._get(self.to_abs(path), {"Range": f"bytes={start}-{start + length - 1}"})
        if r is None:
            return b""
        if r.status_code == 200:  # server ignored Range: slice it ourselves
            return r.content[start:start + length]
        return r.content

    def open_remote(self, path: str, size: int | None = None) -> "RemoteFile":
        if size is None:
            size = self.stat_file(path).size or 0
        return RemoteFile(self, path, size)

    def local_copy(self, path: str, max_mb: float | None = None, entry: Entry | None = None) -> Path:
        """Download the file into the local cache (reused while size/mtime are unchanged)."""
        entry = entry or self.stat_file(path)
        limit = self.settings.max_download_mb if max_mb is None else max_mb
        if entry.size and entry.size > limit * 1024 * 1024:
            raise VolveError(
                f"{entry.path!r} is {human_size(entry.size)}, above the download limit of "
                f"{limit:g} MB. Pass a larger max_download_mb (or set VOLVE_MAX_DOWNLOAD_MB) "
                "if you really want the whole file."
            )
        abs_path = self.to_abs(path)
        key = hashlib.sha1(abs_path.encode()).hexdigest()[:16]
        folder = self.settings.cache_dir / "files" / key
        target = folder / entry.name
        meta_file = folder / ".meta.json"
        meta = {"path": abs_path, "size": entry.size, "modified": entry.modified}
        if target.is_file() and meta_file.is_file():
            try:
                if json.loads(meta_file.read_text()) == meta and target.stat().st_size == entry.size:
                    return target
            except (OSError, ValueError):
                pass
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / (entry.name + ".part")
        r = self._get(abs_path, stream=True)
        try:
            with open(tmp, "wb") as fh:
                for chunk in r.iter_content(chunk_size=4 * 1024 * 1024):
                    fh.write(chunk)
        finally:
            r.close()
        tmp.replace(target)
        meta_file.write_text(json.dumps(meta))
        return target


class RemoteFile(io.RawIOBase):
    """Seekable read-only file over HTTP range requests, with a small block cache.

    Lets zipfile, pypdf etc. read just the parts of a large remote file they need.
    """

    BLOCK = 1024 * 1024
    MAX_BLOCKS = 64

    def __init__(self, store: VolveStore, path: str, size: int):
        super().__init__()
        self.store, self.path, self.size = store, path, size
        self.pos = 0
        self.bytes_fetched = 0
        self._blocks: OrderedDict[int, bytes] = OrderedDict()

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            self.pos = offset
        elif whence == io.SEEK_CUR:
            self.pos += offset
        elif whence == io.SEEK_END:
            self.pos = self.size + offset
        self.pos = max(0, self.pos)
        return self.pos

    def _block(self, idx: int) -> bytes:
        if idx in self._blocks:
            self._blocks.move_to_end(idx)
            return self._blocks[idx]
        data = self.store.read_range(self.path, idx * self.BLOCK, self.BLOCK)
        self.bytes_fetched += len(data)
        self._blocks[idx] = data
        if len(self._blocks) > self.MAX_BLOCKS:
            self._blocks.popitem(last=False)
        return data

    def read_at(self, offset: int, n: int) -> bytes:
        """Read n bytes at offset; large spans are fetched in one request, bypassing the cache."""
        n = max(0, min(n, self.size - offset))
        if n == 0:
            return b""
        first, last = offset // self.BLOCK, (offset + n - 1) // self.BLOCK
        if n <= 64 * 1024 and not all(b in self._blocks for b in range(first, last + 1)):
            # Small scattered reads (e.g. SEG-Y trace headers): fetch just these bytes.
            data = self.store.read_range(self.path, offset, n)
            self.bytes_fetched += len(data)
            return data
        if n > 4 * self.BLOCK:
            data = self.store.read_range(self.path, offset, n)
            self.bytes_fetched += len(data)
            return data
        out = bytearray()
        while len(out) < n:
            idx, off = divmod(offset + len(out), self.BLOCK)
            block = self._block(idx)
            if off >= len(block):
                break
            out += block[off:off + n - len(out)]
        return bytes(out)

    def readinto(self, b) -> int:
        data = self.read_at(self.pos, len(b))
        b[: len(data)] = data
        self.pos += len(data)
        return len(data)

    def readall(self) -> bytes:
        data = self.read_at(self.pos, self.size - self.pos)
        self.pos += len(data)
        return data
