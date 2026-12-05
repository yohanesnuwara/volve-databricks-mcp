"""Checks every path in the curated catalog against the live Databricks volume.

Skipped unless Databricks credentials are configured (DATABRICKS_TOKEN or a profile).
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from volve_databricks_mcp import catalog
from volve_databricks_mcp.config import Settings
from volve_databricks_mcp.storage import VolveError, VolveStore

settings = Settings.from_env()  # also loads .env
pytestmark = pytest.mark.skipif(
    not (os.environ.get("DATABRICKS_TOKEN") or os.environ.get("DATABRICKS_CONFIG_PROFILE")),
    reason="no Databricks credentials",
)


def test_catalog_paths_exist():
    store = VolveStore(settings)
    paths = sorted({p for s in catalog.SECTIONS for p, _ in s.paths if "<" not in p})
    # Templated per-well paths: check them for one well.
    paths += sorted({p.replace("<wellbore>", "15_9-F-11 A") for s in catalog.SECTIONS for p, _ in s.paths if "<" in p})

    def check(p: str) -> str | None:
        try:
            store.stat(p)
            return None
        except VolveError as exc:
            return f"{p}: {exc}"

    with ThreadPoolExecutor(16) as pool:
        missing = [m for m in pool.map(check, paths) if m]
    assert not missing, "\n".join(missing)
