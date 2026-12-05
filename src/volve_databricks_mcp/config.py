"""Runtime settings, read from environment variables (and a .env file if present)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

DEFAULT_HOST = "https://dbc-a2f41c1c-aee2.cloud.databricks.com"
DEFAULT_ROOT = "/Volumes/equinor_asa_volve_data_village/public/volve"
DEFAULT_INDEX_EXCLUDE = "PI System Manager Sleipner"


def _load_env_files() -> None:
    """Load .env from VOLVE_MCP_ENV_FILE, the working directory, or the repo root.

    Variables already set in the environment (e.g. by the MCP client config) win.
    """
    explicit = os.environ.get("VOLVE_MCP_ENV_FILE")
    if explicit:
        load_dotenv(explicit, override=False)
    found = find_dotenv(usecwd=True)
    if found:
        load_dotenv(found, override=False)
    repo_env = Path(__file__).resolve().parents[2] / ".env"
    if repo_env.is_file():
        load_dotenv(repo_env, override=False)


@dataclass(frozen=True)
class Settings:
    host: str
    profile: str | None
    root: str
    cache_dir: Path
    max_download_mb: float
    index_ttl_hours: float
    max_workers: int
    index_exclude: tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> "Settings":
        _load_env_files()
        cache = os.environ.get("VOLVE_CACHE_DIR") or (
            Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "volve-databricks-mcp"
        )
        profile = os.environ.get("DATABRICKS_CONFIG_PROFILE") or None
        return cls(
            # With a profile, let the profile supply the host unless one is set explicitly.
            host=os.environ.get("DATABRICKS_HOST") or ("" if profile else DEFAULT_HOST),
            profile=profile,
            root=os.environ.get("VOLVE_ROOT", DEFAULT_ROOT).rstrip("/"),
            cache_dir=Path(cache).expanduser(),
            max_download_mb=float(os.environ.get("VOLVE_MAX_DOWNLOAD_MB", "1024")),
            index_ttl_hours=float(os.environ.get("VOLVE_INDEX_TTL_HOURS", "168")),
            max_workers=int(os.environ.get("VOLVE_MAX_WORKERS", "24")),
            # Folders (relative paths) left out of the full-volume search index, comma-separated.
            # Default skips the PI sensor dump (~376k of ~404k files); set it empty to index everything.
            index_exclude=tuple(
                p.strip().strip("/")
                for p in os.environ.get("VOLVE_INDEX_EXCLUDE", DEFAULT_INDEX_EXCLUDE).split(",")
                if p.strip()
            ),
        )
