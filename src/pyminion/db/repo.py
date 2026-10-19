"""Database queries. Parameterized SQL only."""

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from pyminion.core.deps import DepGraph, ProviderInfo, Requirement
from pyminion.core.matcher import MatchResult, MatchStatus
from pyminion.core.scanner import AddonFolder
from pyminion.core.versions import versions_agree
from pyminion.net.esoui import CatalogEntry

META_SETUP_COMPLETE = "setup_complete"
META_LAST_REFRESH = "last_refresh"
META_LAST_TTC_UPDATE = "last_ttc_update"  # ISO time of the last successful price table update
META_TTC_REGIONS = "ttc_regions"  # regions it was for, e.g. "us" or "us,eu"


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


def replace_categories(conn: sqlite3.Connection, categories: dict[int, str]) -> None:
    with conn:
        conn.execute("DELETE FROM category")
        conn.executemany("INSERT INTO category (id, title) VALUES (?, ?)", categories.items())


def load_categories(conn: sqlite3.Connection) -> dict[int, str]:
    """Categories that have at least one add-on in the catalog, by title."""
    rows = conn.execute(
        "SELECT id, title FROM category WHERE id IN (SELECT category_id FROM catalog)"
        " ORDER BY title COLLATE NOCASE"
    )
    return {row["id"]: row["title"] for row in rows}


# --- search -------------------------------------------------------------------------------------

SEARCH_LIMIT = 300
_MIN_TRIGRAM = 3  # the trigram index can't match shorter terms; those use LIKE instead


@dataclass(frozen=True)
class SearchHit:
    entry: CatalogEntry
    mode: str | None  # tracked mode, None if not in the list
    installed: bool


def _like(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search_catalog(
    conn: sqlite3.Connection,
    text: str,
    *,
    category_id: int | None = None,
    libraries_only: bool = False,
    hide_tracked: bool = False,
    limit: int = SEARCH_LIMIT,
) -> list[SearchHit]:
    """Catalog entries whose name or author contains every word of `text` (any case), best
    matches first: names starting with the text, then names containing every word (rather than
    only the author matching), then the most downloaded. An empty `text` lists everything that
    passes the filters, most downloaded first. Returns up to `limit` + 1 hits, so callers can
    tell there are more."""
    terms = text.split()
    long_terms = [t for t in terms if len(t) >= _MIN_TRIGRAM]
    short_terms = [t for t in terms if len(t) < _MIN_TRIGRAM]
    sql = [
        "SELECT c.*, t.mode AS t_mode,"
        " EXISTS (SELECT 1 FROM installed_dir d WHERE d.uid = c.uid) AS t_installed"
        " FROM catalog c"
    ]
    params: list[object] = []
    if long_terms:
        sql.append("JOIN catalog_fts ON catalog_fts.rowid = c.uid")
    sql.append("LEFT JOIN tracked t ON t.uid = c.uid WHERE 1")
    if long_terms:
        # Each term is quoted, so FTS operators typed by the user are matched literally.
        sql.append("AND catalog_fts MATCH ?")
        params.append(" AND ".join('"' + t.replace('"', '""') + '"' for t in long_terms))
    for term in short_terms:
        sql.append("AND (c.name LIKE ? ESCAPE '\\' OR c.author LIKE ? ESCAPE '\\')")
        params += [_like(term), _like(term)]
    if category_id is not None:
        sql.append("AND c.category_id = ?")
        params.append(category_id)
    if libraries_only:
        sql.append("AND c.is_library = 1")
    if hide_tracked:
        sql.append("AND t.uid IS NULL")
    # Substring matches all rank about the same, so popularity beats FTS rank here.
    order = ["c.downloads DESC", "c.name COLLATE NOCASE"]
    if terms:
        in_name = " AND ".join("c.name LIKE ? ESCAPE '\\'" for _ in terms)
        order[:0] = [
            "CASE WHEN c.name LIKE ? ESCAPE '\\' THEN 0 ELSE 1 END",  # starts with the text
            f"CASE WHEN {in_name} THEN 0 ELSE 1 END",  # every word is in the name
        ]
        params += [_like(text.strip())[1:], *(_like(t) for t in terms)]
    sql.append("ORDER BY " + ", ".join(order) + " LIMIT ?")
    params.append(limit + 1)
    return [
        SearchHit(_catalog_entry(row), row["t_mode"], bool(row["t_installed"]))
        for row in conn.execute(" ".join(sql), params)
    ]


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


def primary_dir(entry: CatalogEntry | None, dirs: Iterable[str]) -> str:
    """The folder whose manifest version stands for the add-on: the first of the catalog's
    folders that is installed, else the alphabetically first installed folder."""
    dirs = sorted(dirs)
    return next((d for d in entry.dirs if d in dirs), dirs[0]) if entry else dirs[0]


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
        local = local_versions.get(primary_dir(entry, dirs), "")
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


# --- tracked add-ons and folder ownership -------------------------------------------------------


def get_catalog_entry(conn: sqlite3.Connection, uid: int) -> CatalogEntry | None:
    row = conn.execute("SELECT * FROM catalog WHERE uid = ?", (uid,)).fetchone()
    return None if row is None else _catalog_entry(row)


def get_tracked(conn: sqlite3.Connection, uid: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM tracked WHERE uid = ?", (uid,)).fetchone()


def owned_dirs(conn: sqlite3.Connection, uid: int) -> list[str]:
    rows = conn.execute(
        "SELECT dir_name FROM installed_dir WHERE uid = ? ORDER BY dir_name", (uid,)
    )
    return [row[0] for row in rows]


def dir_owners(conn: sqlite3.Connection, dirs: Iterable[str]) -> dict[str, int | None]:
    """Owner uid (None = unmanaged) of each of `dirs` that is currently installed."""
    owners = {}
    for dir_name in dirs:
        row = conn.execute(
            "SELECT uid FROM installed_dir WHERE dir_name = ?", (dir_name,)
        ).fetchone()
        if row is not None:
            owners[dir_name] = row["uid"]
    return owners


def addon_name(conn: sqlite3.Connection, uid: int) -> str:
    row = conn.execute("SELECT name FROM catalog WHERE uid = ?", (uid,)).fetchone()
    return row["name"] if row else f"add-on #{uid}"


def record_install(
    conn: sqlite3.Connection,
    uid: int,
    entry: CatalogEntry | None,
    version: str,
    date_ms: int | None,
    dirs: Iterable[str],
    previous_version: str | None,
    source: str = "search",
) -> None:
    """Record that PyMinion installed release `version` of `uid` into `dirs`. Call after
    save_scan so the manifest version read back from disk is current."""
    dirs = list(dirs)
    local_versions = {
        row["rel_path"]: row["version"]
        for row in conn.execute("SELECT rel_path, version FROM provider WHERE embedded = 0")
    }
    manifest_version = local_versions.get(primary_dir(entry, dirs), "") if dirs else ""
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO tracked (uid, mode, source) VALUES (?, 'install', ?)",
            (uid, source),
        )
        if previous_version and previous_version != version:
            conn.execute(
                "UPDATE tracked SET previous_version = ? WHERE uid = ?", (previous_version, uid)
            )
        conn.execute(
            "UPDATE tracked SET installed_version = ?, installed_date_ms = ?, manifest_version = ?"
            " WHERE uid = ?",
            (version, date_ms, manifest_version, uid),
        )
        for dir_name in dirs:
            conn.execute(
                "INSERT INTO installed_dir (dir_name, uid) VALUES (?, ?) ON CONFLICT (dir_name)"
                " DO UPDATE SET uid = excluded.uid, unmanaged_confirmed = 0",
                (dir_name, uid),
            )
            conn.execute("DELETE FROM match_candidate WHERE dir_name = ?", (dir_name,))


def track(conn: sqlite3.Connection, uids: Iterable[int], mode: str, source: str) -> None:
    """Add add-ons to the list with `mode`, or switch ones already there to `mode`."""
    with conn:
        conn.executemany(
            "INSERT INTO tracked (uid, mode, source) VALUES (?, ?, ?)"
            " ON CONFLICT (uid) DO UPDATE SET mode = excluded.mode",
            [(uid, mode, source) for uid in uids],
        )


def set_mode(conn: sqlite3.Connection, uid: int, mode: str) -> None:
    with conn:
        conn.execute("UPDATE tracked SET mode = ? WHERE uid = ?", (mode, uid))


def import_favorites(
    conn: sqlite3.Connection, uids: Iterable[int], catalog: dict[int, CatalogEntry]
) -> int:
    """Track favorites from the RSS feed that haven't been imported before. Each add-on is
    imported once, so removing it from the list in PyMinion sticks. Returns how many were added."""
    seen = {row[0] for row in conn.execute("SELECT uid FROM rss_seen")}
    new = [uid for uid in dict.fromkeys(uids) if uid in catalog and uid not in seen]
    added = 0
    with conn:
        for uid in new:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO tracked (uid, mode, source) VALUES (?, 'install', 'rss')",
                (uid,),
            )
            added += cursor.rowcount
            conn.execute("INSERT INTO rss_seen (uid, seen_at) VALUES (?, datetime('now'))", (uid,))
    return added


def remove_tracked(conn: sqlite3.Connection, uid: int) -> list[str]:
    """Stop tracking an add-on that is not installed. Returns archive paths to delete."""
    paths = [row["path"] for row in conn.execute("SELECT path FROM archive WHERE uid = ?", (uid,))]
    with conn:
        conn.execute("DELETE FROM archive WHERE uid = ?", (uid,))
        conn.execute("DELETE FROM denylist WHERE uid = ?", (uid,))
        conn.execute("DELETE FROM tracked WHERE uid = ?", (uid,))
    return paths


# --- denylist / undo ----------------------------------------------------------------------------


def add_denylist(conn: sqlite3.Connection, uid: int, version: str) -> None:
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO denylist (uid, version, created_at)"
            " VALUES (?, ?, datetime('now'))",
            (uid, version),
        )


def remove_denylist(conn: sqlite3.Connection, uid: int, version: str) -> None:
    with conn:
        conn.execute("DELETE FROM denylist WHERE uid = ? AND version = ?", (uid, version))


def undo_target(conn: sqlite3.Connection, uid: int) -> sqlite3.Row | None:
    """The archived release Undo would reinstall: the newest one older than the installed
    release, skipping denylisted versions. None if there isn't one (or the release date of the
    installed version isn't known)."""
    tracked = get_tracked(conn, uid)
    if tracked is None or tracked["installed_date_ms"] is None or not owned_dirs(conn, uid):
        return None
    return conn.execute(
        "SELECT * FROM archive a WHERE uid = ? AND date_ms < ? AND NOT EXISTS"
        " (SELECT 1 FROM denylist d WHERE d.uid = a.uid AND d.version = a.version)"
        " ORDER BY date_ms DESC LIMIT 1",
        (uid, tracked["installed_date_ms"]),
    ).fetchone()


def installed_release_version(conn: sqlite3.Connection, uid: int) -> str | None:
    """The ESOUI version string of the installed release (as the catalog spells it, which is
    what the denylist is compared with)."""
    tracked = get_tracked(conn, uid)
    if tracked is None:
        return None
    date_ms = tracked["installed_date_ms"]
    row = conn.execute(
        "SELECT version FROM archive WHERE uid = ? AND date_ms = ?", (uid, date_ms)
    ).fetchone()
    if row is not None:
        return row["version"]
    entry = get_catalog_entry(conn, uid)
    if entry is not None and entry.date_ms == date_ms:
        return entry.version
    return tracked["installed_version"]


# --- dependencies -------------------------------------------------------------------------------


def load_dep_graph(conn: sqlite3.Connection) -> DepGraph:
    library_dirs = {
        row[0]
        for row in conn.execute(
            "SELECT d.dir_name FROM installed_dir d JOIN catalog c ON c.uid = d.uid"
            " WHERE c.is_library = 1"
        )
    }
    providers = [
        ProviderInfo(
            name=row["name"],
            addon_version=row["addon_version"],
            top_dir=row["top_dir"],
            embedded=bool(row["embedded"]),
            is_library=bool(row["is_library"])
            or (not row["embedded"] and row["top_dir"] in library_dirs),
        )
        for row in conn.execute(
            "SELECT name, addon_version, top_dir, embedded, is_library FROM provider"
        )
    ]
    requirements = [
        Requirement(
            top_dir=row["top_dir"],
            dependent=row["name"],
            name=row["depends_on"],
            min_version=row["min_version"],
            optional=bool(row["optional"]),
        )
        for row in conn.execute(
            "SELECT p.top_dir, p.name, d.depends_on, d.min_version, d.optional"
            " FROM dependency d JOIN provider p ON p.rel_path = d.provider_path"
        )
    ]
    return DepGraph(providers, requirements)


def dir_display_names(conn: sqlite3.Connection) -> dict[str, str]:
    """Top-level folder -> the name to show for the add-on it belongs to."""
    names = {
        row["rel_path"]: row["title"] or row["rel_path"]
        for row in conn.execute("SELECT rel_path, title FROM provider WHERE embedded = 0")
    }
    for row in conn.execute(
        "SELECT d.dir_name, c.name FROM installed_dir d JOIN catalog c ON c.uid = d.uid"
    ):
        names[row["dir_name"]] = row["name"]
    return names


# --- archive ------------------------------------------------------------------------------------


def find_archive(conn: sqlite3.Connection, uid: int, version: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM archive WHERE uid = ? AND version = ?", (uid, version)
    ).fetchone()


def add_archive(
    conn: sqlite3.Connection,
    uid: int,
    version: str,
    date_ms: int,
    file_name: str,
    rel_path: str,
    md5: str,
    size: int,
) -> None:
    with conn:
        conn.execute(
            "INSERT INTO archive (uid, version, date_ms, file_name, path, md5, size, downloaded_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now')) ON CONFLICT (uid, version) DO UPDATE"
            " SET date_ms = excluded.date_ms, file_name = excluded.file_name,"
            " path = excluded.path, md5 = excluded.md5, size = excluded.size,"
            " downloaded_at = excluded.downloaded_at",
            (uid, version, date_ms, file_name, rel_path, md5, size),
        )


def prune_archives(
    conn: sqlite3.Connection, uid: int, keep: int, protect_date_ms: int | None
) -> list[str]:
    """Drop all but the newest `keep` archives of `uid`, never the one dated `protect_date_ms`
    (the installed version). Denylisted versions are dropped first, since Undo skips them.
    Returns the archive paths whose files should be deleted."""
    rows = conn.execute(
        "SELECT id, path, date_ms FROM archive a WHERE uid = ? ORDER BY EXISTS"
        " (SELECT 1 FROM denylist d WHERE d.uid = a.uid AND d.version = a.version), date_ms DESC",
        (uid,),
    ).fetchall()
    kept = [r for r in rows if r["date_ms"] == protect_date_ms]
    for row in rows:
        if len(kept) >= keep:
            break
        if row not in kept:
            kept.append(row)
    doomed = [r for r in rows if r not in kept]
    with conn:
        conn.executemany("DELETE FROM archive WHERE id = ?", [(r["id"],) for r in doomed])
    return [r["path"] for r in doomed]
