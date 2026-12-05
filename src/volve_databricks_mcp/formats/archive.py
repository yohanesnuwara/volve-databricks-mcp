"""ZIP archives: list members by reading only the central directory over range requests."""

from __future__ import annotations

import zipfile

from ..storage import RemoteFile, VolveError, human_size


def list_zip(f: RemoteFile, max_entries: int = 500) -> dict:
    try:
        zf = zipfile.ZipFile(f)
    except zipfile.BadZipFile as exc:
        raise VolveError(f"Not a valid ZIP archive: {exc}") from exc
    infos = zf.infolist()
    members = [
        {"name": i.filename, "size": i.file_size, "compressed": i.compress_size}
        for i in infos[:max_entries]
        if not i.is_dir()
    ]
    total = sum(i.file_size for i in infos)
    out = {
        "n_members": len(infos),
        "uncompressed_total": human_size(total),
        "members": members,
        "bytes_fetched_to_list": f.bytes_fetched,
    }
    if len(infos) > max_entries:
        out["truncated"] = True
    return out
