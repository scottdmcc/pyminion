"""The rows shown in the main add-on table: tracked add-ons plus unmatched folders."""

import sqlite3
from collections import defaultdict
from dataclasses import dataclass

from pyminion.core.deps import MissingLibrary, find_missing
from pyminion.core.updates import Status, tracked_status
from pyminion.db.repo import dir_display_names, load_catalog, load_dep_graph


@dataclass(frozen=True)
class AddonRow:
    uid: int | None  # None for folders not matched to ESOUI
    name: str
    author: str
    installed_version: str  # "" if unknown or not installed
    latest_version: str
    status: Status
    installed: bool
    dirs: tuple[str, ...]
    is_library: bool
    info_url: str = ""
    mode: str = ""  # tracked mode: 'install' | 'download_only' | 'watch'; "" for folders
    undo_version: str = ""  # archived version Undo would reinstall; "" = Undo unavailable
    has_archive: bool = False  # at least one download is saved


def load_addon_rows(conn: sqlite3.Connection) -> list[AddonRow]:
    catalog = load_catalog(conn)
    owned: dict[int | None, list[str]] = defaultdict(list)
    for row in conn.execute("SELECT dir_name, uid FROM installed_dir ORDER BY dir_name"):
        owned[row["uid"]].append(row["dir_name"])
    providers = {
        row["rel_path"]: row
        for row in conn.execute(
            "SELECT rel_path, title, author, version, is_library FROM provider WHERE embedded = 0"
        )
    }
    denylist = {(row["uid"], row["version"]) for row in conn.execute("SELECT * FROM denylist")}
    pending = {row[0] for row in conn.execute("SELECT DISTINCT dir_name FROM match_candidate")}
    archives: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in conn.execute("SELECT uid, version, date_ms FROM archive ORDER BY date_ms DESC"):
        archives[row["uid"]].append(row)

    rows = []
    for t in conn.execute("SELECT * FROM tracked"):
        entry = catalog.get(t["uid"])
        dirs = tuple(owned.get(t["uid"], ()))
        local = providers.get(dirs[0]) if dirs else None
        saved = archives.get(t["uid"], [])
        undo_to = next(
            (
                a
                for a in saved
                if dirs
                and t["installed_date_ms"] is not None
                and a["date_ms"] < t["installed_date_ms"]
                and (t["uid"], a["version"]) not in denylist
            ),
            None,
        )
        rows.append(
            AddonRow(
                uid=t["uid"],
                name=entry.name if entry else (local["title"] if local else f"#{t['uid']}"),
                author=entry.author if entry else (local["author"] if local else ""),
                installed_version=t["installed_version"] or "",
                latest_version=entry.version if entry else "",
                status=tracked_status(
                    installed=bool(dirs),
                    installed_version=t["installed_version"] or "",
                    installed_date_ms=t["installed_date_ms"],
                    latest=entry,
                    latest_denylisted=entry is not None and (entry.uid, entry.version) in denylist,
                    mode=t["mode"],
                    latest_archived=entry is not None
                    and any(a["version"] == entry.version for a in saved),
                ),
                installed=bool(dirs),
                dirs=dirs or (entry.dirs if entry else ()),
                is_library=bool(entry and entry.is_library)
                or any(providers[d]["is_library"] for d in dirs if d in providers),
                info_url=entry.info_url if entry else "",
                mode=t["mode"],
                undo_version=undo_to["version"] if undo_to else "",
                has_archive=bool(saved),
            )
        )
    for dir_name in owned.get(None, ()):
        local = providers.get(dir_name)
        rows.append(
            AddonRow(
                uid=None,
                name=local["title"] if local else dir_name,
                author=local["author"] if local else "",
                installed_version=local["version"] if local else "",
                latest_version="",
                status=Status.NEEDS_MATCH if dir_name in pending else Status.UNMANAGED,
                installed=True,
                dirs=(dir_name,),
                is_library=bool(local and local["is_library"]),
            )
        )
    return rows


def missing_libraries(conn: sqlite3.Connection) -> list[MissingLibrary]:
    """Libraries that installed add-ons require but that aren't installed anywhere."""
    return find_missing(load_dep_graph(conn), load_catalog(conn).values(), dir_display_names(conn))
