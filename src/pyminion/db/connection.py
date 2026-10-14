"""SQLite connection setup and schema migrations."""

import re
import sqlite3
from importlib import resources
from pathlib import Path

_MIGRATIONS_PACKAGE = "pyminion.db.migrations"
_MIGRATION_NAME = re.compile(r"(\d{4})_\w+\.sql")


class SchemaTooNewError(RuntimeError):
    """The database was written by a newer PyMinion than this one."""


def connect(path: Path | str) -> sqlite3.Connection:
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def load_migrations() -> list[tuple[int, str]]:
    """All migrations as (version, sql), sorted. Versions must run 1..N without gaps."""
    migrations = []
    for entry in resources.files(_MIGRATIONS_PACKAGE).iterdir():
        match = _MIGRATION_NAME.fullmatch(entry.name)
        if match:
            migrations.append((int(match.group(1)), entry.read_text(encoding="utf-8")))
    migrations.sort()
    versions = [version for version, _ in migrations]
    if versions != list(range(1, len(versions) + 1)):
        raise RuntimeError(f"migration versions must be contiguous from 1, got {versions}")
    return migrations


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations, each in its own transaction. Returns the resulting version."""
    migrations = load_migrations()
    latest = migrations[-1][0] if migrations else 0
    current = schema_version(conn)
    if current > latest:
        raise SchemaTooNewError(
            f"database schema version {current} is newer than supported version {latest}"
        )
    for version, sql in migrations[current:]:
        try:
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version:d};\nCOMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.rollback()
            raise
    return latest
