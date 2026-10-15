"""Database queries. Parameterized SQL only."""

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from pyminion.core.matcher import MatchResult, MatchStatus
from pyminion.core.scanner import AddonFolder
from pyminion.core.versions import versions_agree
from pyminion.net.esoui import CatalogEntry

META_SETUP_COMPLETE = "setup_complete"
META_LAST_REFRESH = "last_refresh"


# --- meta ---------------------------------------------------------------------------------------


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row["value"]


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


# --- catalog ------------------------------------------------------------------------------------


def replace_catalog(conn: sqlite3.Connection, entries: Iterable[CatalogEntry]) -> None:
    rows = [
        (
            e.uid,
            e.name,
            e.author,
            e.version,
            e.date_ms,
            e.category_id,
            e.info_url,
            json.dumps(e.dirs),
            e.downloads,
            e.favorites,
            int(e.is_library),
        )
        for e in entries
    ]
    with conn:
        conn.execute("DELETE FROM catalog")
        conn.executemany(
            "INSERT INTO catalog (uid, name, author, version, date_ms, category_id, info_url, dirs,"
            " downloads, favorites, is_library) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.execute("INSERT INTO catalog_fts (catalog_fts) VALUES ('rebuild')")


def _catalog_entry(row: sqlite3.Row) -> CatalogEntry:
    return CatalogEntry(
        uid=row["uid"],
        name=row["name"],
        author=row["author"],
        version=row["version"],
        date_ms=row["date_ms"],
        category_id=row["category_id"],
        info_url=row["info_url"],
        dirs=tuple(json.loads(row["dirs"])),
        downloads=row["downloads"],
        favorites=row["favorites"],
    )


def load_catalog(conn: sqlite3.Connection) -> dict[int, CatalogEntry]:
    return {row["uid"]: _catalog_entry(row) for row in conn.execute("SELECT * FROM catalog")}


# --- scan results -------------------------------------------------------------------------------


def save_scan(conn: sqlite3.Connection, folders: Iterable[AddonFolder]) -> None:
    """Replace providers/dependencies with a fresh scan, and sync installed_dir with the folders
    present on disk (keeping ownership of folders that are still there)."""
    folders = list(folders)
    providers = [p for f in folders for p in f.providers]
    dependencies = [
        (p.rel_path, dep.name, dep.min_version, optional)
        for p in providers
        for optional, deps in ((0, p.manifest.depends_on), (1, p.manifest.optional_depends_on))
        for dep in deps
    ]
    present = {f.name for f in folders}
    with conn:
        conn.execute("DELETE FROM provider")  # cascades to dependency
        conn.executemany(
            "INSERT INTO provider (rel_path, name, addon_version, top_dir, embedded, title, author,"
            " version, is_library) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    p.rel_path,
                    p.manifest.name,
                    p.manifest.addon_version,
                    p.top_dir,
                    int(p.embedded),
                    p.manifest.title,
                    p.manifest.author,
                    p.manifest.version,
                    int(p.manifest.is_library),
                )
                for p in providers
            ],
        )
        # A required dependency also listed as optional keeps the required entry (inserted first).
        conn.executemany(
            "INSERT OR IGNORE INTO dependency (provider_path, depends_on, min_version, optional)"
            " VALUES (?, ?, ?, ?)",
            sorted(dependencies, key=lambda d: d[3]),
        )
        known = {row[0] for row in conn.execute("SELECT dir_name FROM installed_dir")}
        conn.executemany(
            "DELETE FROM installed_dir WHERE dir_name = ?", [(d,) for d in known - present]
        )
        conn.executemany(
            "DELETE FROM match_candidate WHERE dir_name = ?", [(d,) for d in known - present]
        )
        conn.executemany(
            "INSERT INTO installed_dir (dir_name) VALUES (?)", [(d,) for d in present - known]
        )


def unresolved_dirs(conn: sqlite3.Connection) -> set[str]:
    """Folders not owned by a tracked add-on that the user hasn't chosen to leave unmanaged."""
    rows = conn.execute(
        "SELECT dir_name FROM installed_dir WHERE uid IS NULL AND unmanaged_confirmed = 0"
    )
    return {row[0] for row in rows}


# --- matching -----------------------------------------------------------------------------------


def _track_installed(conn: sqlite3.Connection, uid: int, dir_name: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO tracked (uid, mode, source) VALUES (?, 'install', 'scan')", (uid,)
    )
    conn.execute(
        "UPDATE installed_dir SET uid = ?, unmanaged_confirmed = 0 WHERE dir_name = ?",
        (uid, dir_name),
    )
    conn.execute("DELETE FROM match_candidate WHERE dir_name = ?", (dir_name,))


def apply_matches(conn: sqlite3.Connection, results: Iterable[MatchResult]) -> None:
    with conn:
        for result in results:
            dir_name = result.folder.name
            if result.status is MatchStatus.MATCHED:
                _track_installed(conn, result.candidates[0].entry.uid, dir_name)
                continue
            conn.execute("DELETE FROM match_candidate WHERE dir_name = ?", (dir_name,))
            conn.executemany(
                "INSERT INTO match_candidate (dir_name, uid, score) VALUES (?, ?, ?)",
                [(dir_name, c.entry.uid, c.score) for c in result.candidates],
            )


def resolve_match(conn: sqlite3.Connection, dir_name: str, uid: int | None) -> None:
    """Record the user's choice for an ambiguous folder: an ESOUI add-on, or None = unmanaged."""
    with conn:
        if uid is None:
            conn.execute(
                "UPDATE installed_dir SET unmanaged_confirmed = 1 WHERE dir_name = ?", (dir_name,)
            )
            conn.execute("DELETE FROM match_candidate WHERE dir_name = ?", (dir_name,))
        else:
            _track_installed(conn, uid, dir_name)


@dataclass(frozen=True)
class FolderInfo:
    dir_name: str
    title: str
    author: str
    version: str


@dataclass(frozen=True)
class PendingMatch:
    folder: FolderInfo
    candidates: tuple[CatalogEntry, ...]  # best first


def pending_matches(conn: sqlite3.Connection) -> list[PendingMatch]:
    rows = conn.execute(
        "SELECT m.dir_name, c.*, p.title AS p_title, p.author AS p_author, p.version AS p_version"
        " FROM match_candidate m"
        " JOIN installed_dir d ON d.dir_name = m.dir_name AND d.uid IS NULL"
        " JOIN catalog c ON c.uid = m.uid"
        " LEFT JOIN provider p ON p.rel_path = m.dir_name"
        " ORDER BY m.dir_name COLLATE NOCASE, m.score DESC"
    )
    grouped: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        grouped[row["dir_name"]].append(row)
    return [
        PendingMatch(
            FolderInfo(
                dir_name,
                rows[0]["p_title"] or dir_name,
                rows[0]["p_author"] or "",
                rows[0]["p_version"] or "",
            ),
            tuple(_catalog_entry(r) for r in rows),
        )
        for dir_name, rows in grouped.items()
    ]


# --- installed versions -------------------------------------------------------------------------


def sync_installed_versions(conn: sqlite3.Connection, catalog: dict[int, CatalogEntry]) -> None:
    """Bring tracked.installed_* in line with the manifests on disk.

    Only acts when a tracked add-on's manifest version changed since we last looked (or it was
    removed), so versions recorded by PyMinion's own installs aren't overwritten by each scan.
    """
    owned: dict[int, list[str]] = defaultdict(list)
    for row in conn.execute("SELECT dir_name, uid FROM installed_dir WHERE uid IS NOT NULL"):
        owned[row["uid"]].append(row["dir_name"])
    local_versions = {
        row["rel_path"]: row["version"]
        for row in conn.execute("SELECT rel_path, version FROM provider WHERE embedded = 0")
    }
    updates = []
    for row in conn.execute("SELECT uid, manifest_version FROM tracked"):
        uid, dirs, entry = row["uid"], owned.get(row["uid"]), catalog.get(row["uid"])
        if not dirs:
            updates.append((None, None, None, uid))
            continue
        primary = next((d for d in entry.dirs if d in dirs), None) if entry else None
        local = local_versions.get(primary or sorted(dirs)[0], "")
        if local == row["manifest_version"]:
            continue
        date_ms = entry.date_ms if entry and versions_agree(local, entry.version) else None
        updates.append((local, local, date_ms, uid))
    with conn:
        conn.executemany(
            "UPDATE tracked SET manifest_version = ?, installed_version = ?, installed_date_ms = ?"
            " WHERE uid = ?",
            updates,
        )
