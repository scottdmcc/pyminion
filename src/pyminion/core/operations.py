"""Install / update / uninstall add-ons: coordinates the API, archive, AddOns folder and database.

Runs on a worker thread; each call opens its own database connection.
"""

import logging
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from pyminion.core.downloader import (
    ChecksumError,
    archive_rel_path,
    delete_archived,
    download_zip,
    file_md5,
)
from pyminion.core.installer import AddonsLockedError, InstallError, install_from_zip, remove_dirs
from pyminion.core.safezip import UnsafeZipError, read_contents
from pyminion.core.scanner import scan_addons
from pyminion.db import repo
from pyminion.db.connection import connect
from pyminion.net import http
from pyminion.net.esoui import CatalogError, FileDetails, fetch_file_details
from pyminion.settings import Settings

log = logging.getLogger(__name__)

Progress = Callable[[str], object]


class OperationError(Exception):
    """An operation failed in an expected way (message is user-facing)."""


class FolderConflictError(OperationError):
    """Installing would replace folders that belong to other add-ons."""

    def __init__(self, uid: int, name: str, conflicts: dict[str, str]) -> None:
        self.uid = uid
        self.name = name
        self.conflicts = conflicts  # folder -> name of the add-on that owns it
        listing = ", ".join(f"{d} (from {owner})" for d, owner in conflicts.items())
        super().__init__(f"Installing {name} would replace folders from other add-ons: {listing}")


@dataclass(frozen=True)
class Outcome:
    uid: int | None
    name: str
    ok: bool
    message: str = ""
    warnings: tuple[str, ...] = field(default=())


# Failures that skip one add-on in a batch but let the others continue.
_PER_ADDON_ERRORS = (
    OperationError,
    InstallError,
    UnsafeZipError,
    ChecksumError,
    CatalogError,
    httpx.HTTPError,
    http.DisallowedURLError,
    http.ResponseTooLargeError,
    OSError,
)


class Operations:
    def __init__(
        self,
        db_path: Path,
        settings: Settings,
        client_factory: Callable[[], httpx.Client] = http.make_client,
        progress: Progress | None = None,
    ) -> None:
        self._db_path = db_path
        self._addons_dir = settings.addons_dir
        self._archive_dir = settings.archive_dir
        self._keep = settings.versions_to_keep
        self._client_factory = client_factory
        self._progress = progress or (lambda _message: None)

    @contextmanager
    def _session(self) -> Iterator[tuple[sqlite3.Connection, httpx.Client]]:
        if not self._addons_dir.is_dir():
            raise OperationError(f"The AddOns folder was not found: {self._addons_dir}")
        conn = connect(self._db_path)
        try:
            with self._client_factory() as client:
                yield conn, client
        finally:
            conn.close()

    # --- install / update -----------------------------------------------------------------------

    def install(self, uid: int, *, replace_conflicts: bool = False) -> Outcome:
        """Install or update one add-on. Raises on failure (FolderConflictError,
        AddonsLockedError, ...) so a single-add-on UI action can react to the specific error."""
        with self._session() as (conn, client):
            return self._install(conn, client, uid, replace_conflicts)

    def update_many(self, uids: Iterable[int]) -> list[Outcome]:
        """Install or update several add-ons. Failures are reported per add-on; if AddOns is
        locked (ESO running on Windows) the remaining add-ons are skipped."""
        uids = list(uids)
        outcomes: list[Outcome] = []
        with self._session() as (conn, client):
            for index, uid in enumerate(uids):
                name = repo.addon_name(conn, uid)
                self._progress(f"Updating {name} ({index + 1} of {len(uids)})…")
                try:
                    outcomes.append(self._install(conn, client, uid, replace_conflicts=False))
                except AddonsLockedError as exc:
                    outcomes.append(Outcome(uid, name, False, str(exc)))
                    outcomes.extend(
                        Outcome(u, repo.addon_name(conn, u), False, "Skipped: AddOns is in use.")
                        for u in uids[index + 1 :]
                    )
                    break
                except FolderConflictError as exc:
                    outcomes.append(
                        Outcome(uid, name, False, f"{exc} Update it on its own to confirm.")
                    )
                except _PER_ADDON_ERRORS as exc:
                    log.warning("Updating %s failed: %s", name, exc)
                    outcomes.append(Outcome(uid, name, False, str(exc)))
        return outcomes

    def _install(
        self, conn: sqlite3.Connection, client: httpx.Client, uid: int, replace_conflicts: bool
    ) -> Outcome:
        entry = repo.get_catalog_entry(conn, uid)
        if entry is None:
            raise OperationError(f"Add-on #{uid} is no longer listed on ESOUI.")
        self._progress(f"Downloading {entry.name}…")
        details = fetch_file_details(client, uid)
        zip_path = self._archived_zip(conn, client, details)
        contents = read_contents(zip_path)
        new_dirs = contents.top_dirs
        if not new_dirs:
            raise OperationError(f"The download for {entry.name} contains no add-on folders.")

        conflicts = {
            dir_name: repo.addon_name(conn, owner)
            for dir_name, owner in repo.dir_owners(conn, new_dirs).items()
            if owner is not None and owner != uid
        }
        if conflicts and not replace_conflicts:
            raise FolderConflictError(uid, entry.name, conflicts)

        warnings = []
        if entry.dirs and set(new_dirs) != set(entry.dirs):
            warnings.append(
                f"ESOUI lists folders {', '.join(entry.dirs)} but the download contains "
                f"{', '.join(new_dirs)}."
            )
        tracked = repo.get_tracked(conn, uid)
        previous_version = tracked["installed_version"] if tracked else None
        stale_dirs = set(repo.owned_dirs(conn, uid)) - set(new_dirs)

        self._progress(f"Installing {entry.name}…")
        install_from_zip(zip_path, self._addons_dir)
        if stale_dirs:  # folders the previous version had but this one doesn't
            try:
                remove_dirs(self._addons_dir, sorted(stale_dirs))
            except InstallError as exc:
                warnings.append(f"Could not remove old folders {sorted(stale_dirs)}: {exc}")

        repo.save_scan(conn, scan_addons(self._addons_dir))
        repo.record_install(
            conn, entry, details.version, details.date_ms, new_dirs, previous_version
        )
        repo.sync_installed_versions(conn, repo.load_catalog(conn))
        self._prune_archives(conn, uid, details.date_ms)
        return Outcome(
            uid, entry.name, True, f"Installed {entry.name} {details.version}.", tuple(warnings)
        )

    def _archived_zip(
        self, conn: sqlite3.Connection, client: httpx.Client, details: FileDetails
    ) -> Path:
        """The zip for this release, from the archive if already downloaded and intact."""
        row = repo.find_archive(conn, details.uid, details.version)
        if row is not None and row["md5"] == details.md5:
            path = self._archive_dir / row["path"]
            if path.is_file() and file_md5(path) == details.md5:
                return path
        path = download_zip(client, details, self._archive_dir)
        repo.add_archive(
            conn,
            details.uid,
            details.version,
            details.date_ms,
            details.file_name,
            archive_rel_path(details),
            details.md5,
            path.stat().st_size,
        )
        return path

    def _prune_archives(self, conn: sqlite3.Connection, uid: int, installed_date_ms: int) -> None:
        for rel_path in repo.prune_archives(conn, uid, self._keep, installed_date_ms):
            try:
                delete_archived(self._archive_dir, rel_path)
            except OSError as exc:
                log.warning("Could not delete archived %s: %s", rel_path, exc)

    # --- uninstall ------------------------------------------------------------------------------

    def uninstall(self, uid: int) -> Outcome:
        """Delete an add-on's folders. It stays in the list (as not installed) with its archive,
        so it can be reinstalled."""
        with self._session() as (conn, _client):
            name = repo.addon_name(conn, uid)
            dirs = repo.owned_dirs(conn, uid)
            if not dirs:
                raise OperationError(f"{name} is not installed.")
            self._progress(f"Uninstalling {name}…")
            remove_dirs(self._addons_dir, dirs)
            self._rescan(conn)
            return Outcome(uid, name, True, f"Uninstalled {name}.")

    def uninstall_folder(self, dir_name: str) -> Outcome:
        """Delete an unmanaged folder (one not owned by any tracked add-on)."""
        with self._session() as (conn, _client):
            owners = repo.dir_owners(conn, [dir_name])
            if dir_name not in owners:
                raise OperationError(f"{dir_name} is not in the AddOns folder.")
            if owners[dir_name] is not None:
                raise OperationError(f"{dir_name} belongs to an ESOUI add-on; uninstall that.")
            remove_dirs(self._addons_dir, [dir_name])
            self._rescan(conn)
            return Outcome(None, dir_name, True, f"Deleted {dir_name}.")

    def remove_from_list(self, uid: int) -> Outcome:
        """Stop tracking an add-on that isn't installed, deleting its archived downloads."""
        conn = connect(self._db_path)
        try:
            name = repo.addon_name(conn, uid)
            if repo.owned_dirs(conn, uid):
                raise OperationError(f"{name} is installed; uninstall it first.")
            for rel_path in repo.remove_tracked(conn, uid):
                try:
                    delete_archived(self._archive_dir, rel_path)
                except OSError as exc:
                    log.warning("Could not delete archived %s: %s", rel_path, exc)
            return Outcome(uid, name, True, f"Removed {name} from the list.")
        finally:
            conn.close()

    def _rescan(self, conn: sqlite3.Connection) -> None:
        repo.save_scan(conn, scan_addons(self._addons_dir))
        repo.sync_installed_versions(conn, repo.load_catalog(conn))
