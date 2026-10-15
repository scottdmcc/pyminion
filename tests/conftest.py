import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pyminion.db.connection import connect, migrate  # noqa: E402
from pyminion.paths import DATA_DIR_ENV  # noqa: E402


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the app data directory at a temp dir so tests never touch real user data."""
    path = tmp_path / "data"
    monkeypatch.setenv(DATA_DIR_ENV, str(path))
    return path


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "test.db")
    migrate(connection)
    yield connection
    connection.close()


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def write_addon(root: Path, rel_path: str, ext: str = ".txt", **fields: str) -> Path:
    """Create AddOns/<rel_path>/<name><ext> with `## Key: value` lines (underscores -> no space)."""
    folder = root / rel_path
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"## {key.replace('_', '')}: {value}" for key, value in fields.items()]
    path = folder / f"{folder.name}{ext}"
    path.write_text("\n".join([*lines, "", "main.lua", ""]), encoding="utf-8")
    return path


def catalog_json(*entries: dict) -> bytes:
    """filelist.json bytes. Each entry needs uid/name/dirs; other fields get defaults."""
    import json

    raw = []
    for e in entries:
        uid = e["uid"]
        raw.append(
            {
                "UID": str(uid),
                "UICATID": str(e.get("cat", 1)),
                "UIVersion": e.get("version", "1.0"),
                "UIDate": e.get("date", 1_000),
                "UIName": e["name"],
                "UIAuthorName": e.get("author", "someone"),
                "UIFileInfoURL": f"https://www.esoui.com/downloads/info{uid}-X.html",
                "UIDownloadTotal": str(e.get("downloads", 10)),
                "UIFavoriteTotal": "1",
                "UIDir": e["dirs"],
            }
        )
    return json.dumps(raw).encode()
