"""Install / update / undo / uninstall add-ons: coordinates the API, archive, AddOns folder and
database.

Runs on a worker thread; each call opens its own database connection.
"""

import logging
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from pyminion.core.deps import (
    DepGraph,
    MissingLibrary,
    find_missing,
    orphaned_libraries,
    unused_libraries,
)
from pyminion.core.downloader import (
    ChecksumError,
    archive_rel_path,
    delete_archived,
    download_zip,
    file_md5,
)
from pyminion.core.installer import AddonsLockedError, InstallError, install_from_zip, remove_dirs
from pyminion.core.pricetable import PriceTableResult, now_utc, update_price_table
from pyminion.core.safezip import UnsafeZipError, read_contents
from pyminion.core.scanner import scan_addons
from pyminion.db import repo
from pyminion.db.connection import connect
from pyminion.net import http
from pyminion.net.esoui import CatalogEntry, CatalogError, FileDetails, fetch_file_details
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
    missing: tuple[MissingLibrary, ...] = field(default=())  # libraries it needs, not installed


@dataclass(frozen=True)
class Target:
    """Something to uninstall: a tracked add-on (uid) or an unmanaged folder (uid None)."""

    uid: int | None
    name: str
    dirs: tuple[str, ...]


@dataclass(frozen=True)
class UninstallReport:
    outcomes: list[Outcome]
    orphans: list[Target]  # libraries that nothing uses any more, offered for removal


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

_BatchStep = Callable[[sqlite3.Connection, httpx.Client, int], Outcome]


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
    def _session(
        self, *, needs_addons: bool = True
    ) -> Iterator[tuple[sqlite3.Connection, httpx.Client]]:
        if needs_addons and not self._addons_dir.is_dir():
            raise OperationError(f"The AddOns folder was not found: {self._addons_dir}")
        conn = connect(self._db_path)
        try:
            with self._client_factory() as client:
                yield conn, client
        finally:
            conn.close()

    def _batch(
        self, uids: Iterable[int], verb: str, step: _BatchStep, *, needs_addons: bool = True
    ) -> list[Outcome]:
        """Run `step` for each add-on. Failures are reported per add-on; if AddOns is locked
        (ESO running on Windows) the remaining add-ons are skipped."""
        uids = list(uids)
        outcomes: list[Outcome] = []
        with self._session(needs_addons=needs_addons) as (conn, client):
            for index, uid in enumerate(uids):
                name = repo.addon_name(conn, uid)
                self._progress(f"{verb} {name} ({index + 1} of {len(uids)})…")
                try:
                    outcomes.append(step(conn, client, uid))
                except AddonsLockedError as exc:
                    outcomes.append(Outcome(uid, name, False, str(exc)))
                    outcomes.extend(
                        Outcome(u, repo.addon_name(conn, u), False, "Skipped: AddOns is in use.")
                        for u in uids[index + 1 :]
                    )
                    break
                except FolderConflictError as exc:
                    outcomes.append(
                        Outcome(uid, name, False, f"{exc} Install it on its own to confirm.")
                    )
                except _PER_ADDON_ERRORS as exc:
                    log.warning("%s %s failed: %s", verb, name, exc)
                    outcomes.append(Outcome(uid, name, False, str(exc)))
        return outcomes

    # --- install / update -----------------------------------------------------------------------

    def install(
        self, uid: int, *, replace_conflicts: bool = False, source: str = "search"
    ) -> Outcome:
        """Install or update one add-on. Raises on failure (FolderConflictError,
        AddonsLockedError, ...) so a single-add-on UI action can react to the specific error."""
        with self._session() as (conn, client):
            return self._install(conn, client, uid, replace_conflicts, source)

    def update_many(self, uids: Iterable[int], *, source: str = "search") -> list[Outcome]:
        """Install or update several add-ons (see _batch for error handling)."""
        return self._batch(
            uids,
            "Updating",
            lambda conn, client, uid: self._install(conn, client, uid, False, source),
        )

    def _install(
        self,
        conn: sqlite3.Connection,
        client: httpx.Client,
        uid: int,
        replace_conflicts: bool,
        source: str = "search",
    ) -> Outcome:
        entry = repo.get_catalog_entry(conn, uid)
        if entry is None:
            raise OperationError(f"Add-on #{uid} is no longer listed on ESOUI.")
        self._progress(f"Downloading {entry.name}…")
        details = fetch_file_details(client, uid)
        zip_path = self._archived_zip(conn, client, details)
        outcome = self._install_zip(
            conn,
            uid,
            entry,
            zip_path,
            details.version,
            details.date_ms,
            replace_conflicts=replace_conflicts,
            source=source,
        )
        repo.remove_denylist(conn, uid, details.version)  # installed on purpose after an Undo
        return outcome

    def _install_zip(
        self,
        conn: sqlite3.Connection,
        uid: int,
        entry: CatalogEntry | None,
        zip_path: Path,
        version: str,
        date_ms: int,
        *,
        replace_conflicts: bool,
        source: str = "search",
    ) -> Outcome:
        """Clean-replace the add-on with the contents of `zip_path` and record it."""
        name = entry.name if entry else repo.addon_name(conn, uid)
        contents = read_contents(zip_path)
        new_dirs = contents.top_dirs
        if not new_dirs:
            raise OperationError(f"The download for {name} contains no add-on folders.")

        conflicts = {
            dir_name: repo.addon_name(conn, owner)
            for dir_name, owner in repo.dir_owners(conn, new_dirs).items()
            if owner is not None and owner != uid
        }
        if conflicts and not replace_conflicts:
            raise FolderConflictError(uid, name, conflicts)

        warnings = []
        if entry and entry.dirs and set(new_dirs) != set(entry.dirs):
            warnings.append(
                f"ESOUI lists folders {', '.join(entry.dirs)} but the download contains "
                f"{', '.join(new_dirs)}."
            )
        tracked = repo.get_tracked(conn, uid)
        previous_version = tracked["installed_version"] if tracked else None
        stale_dirs = set(repo.owned_dirs(conn, uid)) - set(new_dirs)
        graph_before = repo.load_dep_graph(conn)

        self._progress(f"Installing {name}…")
        install_from_zip(zip_path, self._addons_dir)
        if stale_dirs:  # folders the previous version had but this one doesn't
            try:
                remove_dirs(self._addons_dir, sorted(stale_dirs))
            except InstallError as exc:
                warnings.append(f"Could not remove old folders {sorted(stale_dirs)}: {exc}")

        repo.save_scan(conn, scan_addons(self._addons_dir))
        repo.record_install(conn, uid, entry, version, date_ms, new_dirs, previous_version, source)
        repo.sync_installed_versions(conn, repo.load_catalog(conn))
        self._prune_archives(conn, uid, date_ms)
        dep_warnings, missing = self._dependency_check(conn, graph_before, set(new_dirs))
        return Outcome(
            uid,
            name,
            True,
            f"Installed {name} {version}.",
            tuple(warnings + dep_warnings),
            tuple(missing),
        )

    def _dependency_check(
        self, conn: sqlite3.Connection, before: DepGraph, new_dirs: set[str]
    ) -> tuple[list[str], list[MissingLibrary]]:
        """After an install: dependencies of the new add-on that aren't met, and dependencies of
        other add-ons it broke (e.g. a bundled library copy the new version dropped)."""
        after = repo.load_dep_graph(conn)
        names = repo.dir_display_names(conn)
        unmet = after.unsatisfied()
        relevant = {r for r in unmet if r.top_dir in new_dirs} | (unmet - before.unsatisfied())
        warnings = []
        for req in sorted(relevant, key=lambda r: (r.top_dir.casefold(), r.name.casefold())):
            who = names.get(req.top_dir, req.top_dir)
            providers = after.providers_of(req.name)
            if providers:
                have = max((p.addon_version or 0) for p in providers)
                warnings.append(
                    f"{who} needs {req.name} version {req.min_version} or newer; "
                    f"the installed copy is version {have}."
                )
            elif req.top_dir not in new_dirs:
                warnings.append(f"{who} needs {req.name}, which is no longer installed.")
        missing = find_missing(
            after, repo.load_catalog(conn).values(), names, only={r.name for r in relevant}
        )
        for lib in missing:
            if lib.entry is None:
                warnings.append(
                    f"{', '.join(lib.needed_by)} needs {lib.name}, which isn't installed and "
                    "wasn't found on ESOUI."
                )
        return warnings, [lib for lib in missing if lib.entry is not None]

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

    def _prune_archives(
        self, conn: sqlite3.Connection, uid: int, installed_date_ms: int | None
    ) -> None:
        for rel_path in repo.prune_archives(conn, uid, self._keep, installed_date_ms):
            try:
                delete_archived(self._archive_dir, rel_path)
            except OSError as exc:
                log.warning("Could not delete archived %s: %s", rel_path, exc)

    # --- download only --------------------------------------------------------------------------

    def download_many(self, uids: Iterable[int]) -> list[Outcome]:
        """Save the latest release of each add-on to the Downloads folder without installing it.
        Works without the AddOns folder."""
        return self._batch(uids, "Downloading", self._download, needs_addons=False)

    def _download(self, conn: sqlite3.Connection, client: httpx.Client, uid: int) -> Outcome:
        entry = repo.get_catalog_entry(conn, uid)
        if entry is None:
            raise OperationError(f"Add-on #{uid} is no longer listed on ESOUI.")
        details = fetch_file_details(client, uid)
        self._archived_zip(conn, client, details)
        tracked = repo.get_tracked(conn, uid)
        self._prune_archives(conn, uid, tracked["installed_date_ms"] if tracked else None)
        return Outcome(uid, entry.name, True, f"Downloaded {entry.name} {details.version}.")

    # --- undo -----------------------------------------------------------------------------------

    def undo_many(self, uids: Iterable[int]) -> list[Outcome]:
        return self._batch(uids, "Rolling back", self._undo)

    def undo(self, uid: int) -> Outcome:
        """Reinstall the newest archived release older than the installed one, and denylist the
        installed release so it isn't offered again (a newer release is offered normally)."""
        with self._session() as (conn, client):
            return self._undo(conn, client, uid)

    def _undo(self, conn: sqlite3.Connection, _client: httpx.Client, uid: int) -> Outcome:
        name = repo.addon_name(conn, uid)
        target = repo.undo_target(conn, uid)
        if target is None:
            raise OperationError(f"No earlier version of {name} is saved, so it can't be undone.")
        bad_version = repo.installed_release_version(conn, uid)
        zip_path = self._archive_dir / target["path"]
        if not zip_path.is_file() or file_md5(zip_path) != target["md5"]:
            raise OperationError(
                f"The saved copy of {name} {target['version']} is missing or damaged."
            )
        outcome = self._install_zip(
            conn,
            uid,
            repo.get_catalog_entry(conn, uid),
            zip_path,
            target["version"],
            target["date_ms"],
            replace_conflicts=True,  # restoring what this add-on had before
        )
        if bad_version:
            repo.add_denylist(conn, uid, bad_version)
        skipped = f" Version {bad_version} will be skipped." if bad_version else ""
        return Outcome(
            uid,
            name,
            True,
            f"Rolled {name} back to {target['version']}.{skipped}",
            outcome.warnings,
            outcome.missing,
        )

    # --- uninstall ------------------------------------------------------------------------------

    def uninstall(self, uid: int) -> Outcome:
        """Delete an add-on's folders. It stays in the list (as not installed) with its archive,
        so it can be reinstalled."""
        with self._session() as (conn, _client):
            return self._uninstall(conn, uid)

    def uninstall_folder(self, dir_name: str) -> Outcome:
        """Delete an unmanaged folder (one not owned by any tracked add-on)."""
        with self._session() as (conn, _client):
            return self._uninstall_folder(conn, dir_name)

    def uninstall_many(
        self, targets: Iterable[Target], *, install_first: Iterable[int] = ()
    ) -> UninstallReport:
        """Uninstall several add-ons/folders. `install_first` are libraries to install before
        anything is removed (so add-ons relying on a bundled copy keep working); if one fails,
        nothing is uninstalled. The report lists libraries nothing uses any more."""
        targets, install_first = list(targets), list(install_first)
        outcomes: list[Outcome] = []
        with self._session() as (conn, client):
            for uid in install_first:
                name = repo.addon_name(conn, uid)
                self._progress(f"Installing {name}…")
                try:
                    outcomes.append(self._install(conn, client, uid, False, "dependency"))
                except (AddonsLockedError, *_PER_ADDON_ERRORS) as exc:
                    outcomes.append(Outcome(uid, name, False, str(exc)))
            if not all(o.ok for o in outcomes):
                outcomes.extend(
                    Outcome(
                        t.uid, t.name, False, "Skipped: a library could not be installed first."
                    )
                    for t in targets
                )
                return UninstallReport(outcomes, [])

            removed = {
                d
                for t in targets
                for d in (repo.owned_dirs(conn, t.uid) if t.uid is not None else t.dirs)
            }
            candidates = orphaned_libraries(repo.load_dep_graph(conn), removed)
            for index, target in enumerate(targets):
                self._progress(f"Uninstalling {target.name}…")
                try:
                    if target.uid is not None:
                        outcomes.append(self._uninstall(conn, target.uid))
                    else:
                        outcomes.append(self._uninstall_folder(conn, target.dirs[0]))
                except AddonsLockedError as exc:
                    outcomes.append(Outcome(target.uid, target.name, False, str(exc)))
                    outcomes.extend(
                        Outcome(t.uid, t.name, False, "Skipped: AddOns is in use.")
                        for t in targets[index + 1 :]
                    )
                    break
                except (OperationError, InstallError, OSError) as exc:
                    outcomes.append(Outcome(target.uid, target.name, False, str(exc)))
            return UninstallReport(outcomes, self._orphan_targets(conn, candidates))

    def _orphan_targets(self, conn: sqlite3.Connection, candidates: list[str]) -> list[Target]:
        """Turn orphan folder candidates into uninstall targets, re-checked against the AddOns
        folder as it is now."""
        graph = repo.load_dep_graph(conn)
        present = {p.top_dir for p in graph.providers}
        orphans = set(unused_libraries(graph, [d for d in candidates if d in present]))
        # Libraries that only other orphans use are orphans too.
        orphans.update(orphaned_libraries(graph, orphans))
        names = repo.dir_display_names(conn)
        targets, seen = [], set()
        for dir_name, owner in sorted(repo.dir_owners(conn, orphans).items()):
            if owner is None:
                targets.append(Target(None, names.get(dir_name, dir_name), (dir_name,)))
            elif owner not in seen and set(repo.owned_dirs(conn, owner)) <= orphans:
                seen.add(owner)
                dirs = tuple(repo.owned_dirs(conn, owner))
                targets.append(Target(owner, repo.addon_name(conn, owner), dirs))
        return targets

    def _uninstall(self, conn: sqlite3.Connection, uid: int) -> Outcome:
        name = repo.addon_name(conn, uid)
        dirs = repo.owned_dirs(conn, uid)
        if not dirs:
            raise OperationError(f"{name} is not installed.")
        self._progress(f"Uninstalling {name}…")
        remove_dirs(self._addons_dir, dirs)
        self._rescan(conn)
        return Outcome(uid, name, True, f"Uninstalled {name}.")

    def _uninstall_folder(self, conn: sqlite3.Connection, dir_name: str) -> Outcome:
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

    def update_price_table(self, regions: tuple[str, ...]) -> PriceTableResult:
        """Download and install the TTC price table, and remember when (see price_table_due)."""
        with self._session() as (conn, client):
            self._progress("Downloading the Tamriel Trade Centre price table…")
            result = update_price_table(self._addons_dir, regions, client)
            repo.set_meta(conn, repo.META_LAST_TTC_UPDATE, now_utc().isoformat())
            repo.set_meta(conn, repo.META_TTC_REGIONS, ",".join(regions))
            return result

    def _rescan(self, conn: sqlite3.Connection) -> None:
        repo.save_scan(conn, scan_addons(self._addons_dir))
        repo.sync_installed_versions(conn, repo.load_catalog(conn))
