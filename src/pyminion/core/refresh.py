"""Refresh: download the catalog, scan AddOns, match new folders, sync installed versions."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

from pyminion.core.installer import recover_leftovers
from pyminion.core.matcher import MatchStatus, match_folders
from pyminion.core.scanner import scan_addons
from pyminion.db import repo
from pyminion.db.connection import connect
from pyminion.net import http
from pyminion.net.esoui import CatalogError, fetch_filelist

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RefreshReport:
    catalog_size: int
    catalog_from_cache: bool
    catalog_error: str | None  # set when the download failed (cache or stale catalog used)
    addons_dir_missing: bool
    folders_scanned: int
    newly_matched: int
    needs_match: int


def refresh(
    db_path: Path,
    addons_dir: Path,
    cache_path: Path,
    client_factory: Callable[[], httpx.Client] = http.make_client,
) -> RefreshReport:
    """Runs on a worker thread, so it opens its own database connection."""
    conn = connect(db_path)
    try:
        catalog_error, from_cache = None, False
        try:
            with client_factory() as client:
                fetched = fetch_filelist(client, cache_path)
            catalog_error, from_cache = fetched.error, fetched.from_cache
            if not from_cache or not repo.load_catalog(conn):
                repo.replace_catalog(conn, fetched.entries)
        except CatalogError as exc:
            catalog_error = str(exc)
        catalog = repo.load_catalog(conn)

        # If the AddOns folder is missing (e.g. an unmounted drive) leave the recorded state alone
        # rather than treating every add-on as deleted.
        if not addons_dir.is_dir():
            return RefreshReport(len(catalog), from_cache, catalog_error, True, 0, 0, 0)

        recover_leftovers(addons_dir)  # finish or undo an install that was interrupted
        folders = scan_addons(addons_dir)
        repo.save_scan(conn, folders)
        unresolved = repo.unresolved_dirs(conn)
        results = match_folders([f for f in folders if f.name in unresolved], catalog.values())
        repo.apply_matches(conn, results)
        repo.sync_installed_versions(conn, catalog)
        repo.set_meta(conn, repo.META_LAST_REFRESH, datetime.now(UTC).isoformat())
        return RefreshReport(
            catalog_size=len(catalog),
            catalog_from_cache=from_cache,
            catalog_error=catalog_error,
            addons_dir_missing=False,
            folders_scanned=len(folders),
            newly_matched=sum(r.status is MatchStatus.MATCHED for r in results),
            needs_match=sum(r.status is MatchStatus.AMBIGUOUS for r in results),
        )
    finally:
        conn.close()
