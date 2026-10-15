import shutil
from pathlib import Path

import httpx
import pytest
from conftest import catalog_json, write_addon

from pyminion.core.inventory import load_addon_rows
from pyminion.core.refresh import refresh
from pyminion.core.updates import Status
from pyminion.db.connection import connect, migrate
from pyminion.db.repo import load_catalog, pending_matches, resolve_match, sync_installed_versions

CATALOG = catalog_json(
    {
        "uid": 7,
        "name": "LibAddonMenu-2.0",
        "dirs": ["LibAddonMenu-2.0"],
        "cat": 53,
        "version": "2.0 r43",
        "date": 5_000,
    },
    {"uid": 20, "name": "WritWorthy", "dirs": ["WritWorthy"], "version": "7.6", "date": 9_000},
    {"uid": 30, "name": "Thing", "dirs": ["Thing"], "author": "x"},
    {"uid": 31, "name": "Thing", "dirs": ["Thing"], "author": "y"},
)


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.db = tmp_path / "t.db"
        self.addons = tmp_path / "AddOns"
        self.cache = tmp_path / "cache" / "filelist.json"
        self.catalog = CATALOG
        self.online = True
        conn = connect(self.db)
        migrate(conn)
        conn.close()
        write_addon(self.addons, "LibAddonMenu-2.0", ".addon", Version="2.0 r43", IsLibrary="true")
        write_addon(self.addons, "WritWorthy", Version="7.5.9")
        write_addon(self.addons, "Thing", Author="z")
        write_addon(self.addons, "MyOwnAddon")

    def client(self) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            if not self.online:
                return httpx.Response(503)
            return httpx.Response(200, content=self.catalog)

        return httpx.Client(transport=httpx.MockTransport(handler))

    def refresh(self):
        return refresh(self.db, self.addons, self.cache, client_factory=self.client)

    def rows(self) -> dict[str, object]:
        conn = connect(self.db)
        try:
            return {r.dirs[0] if r.dirs else r.name: r for r in load_addon_rows(conn)}
        finally:
            conn.close()


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_initial_refresh(env: Env) -> None:
    report = env.refresh()
    assert (report.catalog_size, report.folders_scanned) == (4, 4)
    assert (report.newly_matched, report.needs_match) == (2, 1)
    rows = env.rows()
    lam = rows["LibAddonMenu-2.0"]
    assert (lam.uid, lam.status, lam.is_library) == (7, Status.UP_TO_DATE, True)
    assert lam.info_url.startswith("https://www.esoui.com/")
    ww = rows["WritWorthy"]
    assert (ww.installed_version, ww.latest_version, ww.status) == (
        "7.5.9",
        "7.6",
        Status.UPDATE_AVAILABLE,
    )
    assert rows["Thing"].status is Status.NEEDS_MATCH
    assert rows["MyOwnAddon"].status is Status.UNMANAGED


def test_catalog_update_flags_update(env: Env) -> None:
    env.refresh()
    env.catalog = CATALOG.replace(b'"2.0 r43", "UIDate": 5000', b'"2.0 r44", "UIDate": 6000')
    env.refresh()
    assert env.rows()["LibAddonMenu-2.0"].status is Status.UPDATE_AVAILABLE


def test_manual_update_on_disk_is_noticed(env: Env) -> None:
    env.refresh()
    write_addon(env.addons, "WritWorthy", Version="7.6")
    env.refresh()
    assert env.rows()["WritWorthy"].status is Status.UP_TO_DATE


def test_deleted_folder_becomes_not_installed(env: Env) -> None:
    env.refresh()
    shutil.rmtree(env.addons / "WritWorthy")
    env.refresh()
    ww = env.rows()["WritWorthy"]
    assert ww.status is Status.NOT_INSTALLED
    assert ww.installed_version == ""


def test_missing_addons_dir_keeps_state(env: Env) -> None:
    env.refresh()
    env.addons.rename(env.addons.with_name("Unplugged"))
    report = env.refresh()
    assert report.addons_dir_missing
    assert env.rows()["WritWorthy"].status is Status.UPDATE_AVAILABLE


def test_offline_uses_cache(env: Env) -> None:
    env.refresh()
    env.online = False
    report = env.refresh()
    assert report.catalog_from_cache
    assert report.catalog_error
    assert report.catalog_size == 4


def test_offline_first_run_still_scans(env: Env) -> None:
    env.online = False
    report = env.refresh()
    assert report.catalog_size == 0
    assert report.catalog_error
    assert {r.status for r in env.rows().values()} == {Status.UNMANAGED}


def test_resolve_match(env: Env) -> None:
    env.refresh()
    conn = connect(env.db)
    [pending] = pending_matches(conn)
    assert pending.folder.dir_name == "Thing"
    assert {c.uid for c in pending.candidates} == {30, 31}
    resolve_match(conn, "Thing", 31)
    sync_installed_versions(conn, load_catalog(conn))
    conn.close()
    assert env.rows()["Thing"].uid == 31
    env.refresh()
    assert env.rows()["Thing"].uid == 31


def test_leave_unmanaged_is_remembered(env: Env) -> None:
    env.refresh()
    conn = connect(env.db)
    resolve_match(conn, "Thing", None)
    conn.close()
    env.refresh()
    assert env.rows()["Thing"].status is Status.UNMANAGED
