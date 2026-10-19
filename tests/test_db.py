import sqlite3
from pathlib import Path

import pytest

from pyminion.db import connection
from pyminion.db.connection import SchemaTooNewError, connect, migrate, schema_version
from pyminion.db.repo import get_meta, set_meta

EXPECTED_TABLES = {
    "catalog",
    "catalog_fts",
    "tracked",
    "installed_dir",
    "archive",
    "denylist",
    "provider",
    "dependency",
    "match_candidate",
    "setting",
    "meta",
    "rss_seen",
    "category",
}


def test_migrate_creates_schema(conn: sqlite3.Connection) -> None:
    tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master")}
    assert tables >= EXPECTED_TABLES
    assert schema_version(conn) == len(connection.load_migrations())


def test_migrate_is_idempotent(conn: sqlite3.Connection) -> None:
    version = schema_version(conn)
    assert migrate(conn) == version
    assert schema_version(conn) == version


def test_foreign_keys_enabled(conn: sqlite3.Connection) -> None:
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO dependency (provider_path, depends_on) VALUES ('missing', 'LibX')"
        )


def test_dependency_cascades_with_provider(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("INSERT INTO provider (rel_path, name, top_dir) VALUES ('A', 'A', 'A')")
        conn.execute("INSERT INTO dependency (provider_path, depends_on) VALUES ('A', 'LibX')")
        conn.execute("DELETE FROM provider WHERE rel_path = 'A'")
    assert conn.execute("SELECT COUNT(*) FROM dependency").fetchone()[0] == 0


def test_catalog_fts_search(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute(
            "INSERT INTO catalog (uid, name, author, version, date_ms, info_url) "
            "VALUES (7, 'LibAddonMenu-2.0', 'sirinsidiator', '2.0 r43', 0, 'https://x')"
        )
        conn.execute("INSERT INTO catalog_fts (catalog_fts) VALUES ('rebuild')")
    rows = conn.execute(
        "SELECT rowid FROM catalog_fts WHERE catalog_fts MATCH ?", ("sirinsid*",)
    ).fetchall()
    assert [row[0] for row in rows] == [7]


def test_schema_newer_than_app_is_rejected(conn: sqlite3.Connection) -> None:
    conn.execute(f"PRAGMA user_version = {schema_version(conn) + 1}")
    with pytest.raises(SchemaTooNewError):
        migrate(conn)


def test_failed_migration_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = connection.load_migrations()
    bad = (len(good) + 1, "CREATE TABLE half_done (x INTEGER);\nTHIS IS NOT SQL;")
    monkeypatch.setattr(connection, "load_migrations", lambda: [*good, bad])
    db = connect(tmp_path / "fail.db")
    with pytest.raises(sqlite3.Error):
        migrate(db)
    assert schema_version(db) == len(good)
    assert db.execute("SELECT name FROM sqlite_master WHERE name = 'half_done'").fetchone() is None
    db.close()


def test_meta_roundtrip(conn: sqlite3.Connection) -> None:
    assert get_meta(conn, "k") is None
    set_meta(conn, "k", "1")
    set_meta(conn, "k", "2")
    assert get_meta(conn, "k") == "2"
