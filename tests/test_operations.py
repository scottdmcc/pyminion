import hashlib
import json
from pathlib import Path

import httpx
import pytest
from conftest import addon_zip, catalog_json, write_addon

from pyminion.core.installer import AddonsLockedError
from pyminion.core.inventory import load_addon_rows
from pyminion.core.operations import FolderConflictError, OperationError, Operations
from pyminion.core.refresh import refresh
from pyminion.core.updates import Status
from pyminion.db.connection import connect, migrate
from pyminion.settings import Settings


class FakeEsoui:
    """Serves filelist.json, filedetails/<uid>.json and the zips."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.releases: dict[int, dict] = {}  # uid -> {name, version, date, zip, dirs, md5}
        self.downloads = 0

    def release(self, uid: int, name: str, version: str, date: int, folders: list[str], **kw):
        zip_path = self.tmp / f"src-{uid}-{version}.zip"
        if len(folders) == 1:
            addon_zip(zip_path, folders[0], version, kw.get("extra"))
        else:
            from conftest import make_zip

            make_zip(
                zip_path,
                {f"{f}/{f}.txt": f"## Version: {version}\n" for f in folders},
            )
        data = zip_path.read_bytes()
        self.releases[uid] = {
            "name": name,
            "version": version,
            "date": date,
            "dirs": kw.get("dirs", folders),
            "data": data,
            "md5": kw.get("md5", hashlib.md5(data, usedforsecurity=False).hexdigest()),
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("filelist.json"):
            return httpx.Response(
                200,
                content=catalog_json(
                    *(
                        {
                            "uid": u,
                            "name": r["name"],
                            "version": r["version"],
                            "date": r["date"],
                            "dirs": r["dirs"],
                        }
                        for u, r in self.releases.items()
                    )
                ),
            )
        if "/filedetails/" in path:
            uid = int(path.rsplit("/", 1)[1].removesuffix(".json"))
            r = self.releases[uid]
            return httpx.Response(
                200,
                content=json.dumps(
                    [
                        {
                            "UID": str(uid),
                            "UIVersion": r["version"],
                            "UIDate": r["date"],
                            "UIMD5": r["md5"],
                            "UIFileName": f"{r['name']}-{r['version']}.zip",
                            "UIDownload": f"https://cdn.esoui.com/downloads/getfile.php?id={uid}",
                        }
                    ]
                ).encode(),
            )
        if path.endswith("getfile.php"):
            self.downloads += 1
            return httpx.Response(200, content=self.releases[int(request.url.params["id"])]["data"])
        return httpx.Response(404)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.esoui = FakeEsoui(tmp_path)
        self.db = tmp_path / "t.db"
        self.addons = tmp_path / "AddOns"
        self.addons.mkdir()
        self.settings = Settings(
            addons_dir=self.addons, archive_dir=tmp_path / "archive", versions_to_keep=2
        )
        conn = connect(self.db)
        migrate(conn)
        conn.close()

    def ops(self) -> Operations:
        return Operations(self.db, self.settings, client_factory=self.esoui.client)

    def refresh(self):
        return refresh(
            self.db, self.addons, self.db.parent / "cache.json", client_factory=self.esoui.client
        )

    def rows(self):
        conn = connect(self.db)
        try:
            return {r.name: r for r in load_addon_rows(conn)}
        finally:
            conn.close()

    def archives(self) -> list[str]:
        root = self.settings.archive_dir
        return (
            sorted(str(p.relative_to(root)) for p in root.rglob("*.zip")) if root.exists() else []
        )


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_update_existing_addon(env: Env) -> None:
    write_addon(env.addons, "Foo", Version="1.0")
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    env.refresh()
    env.esoui.release(1, "Foo", "2.0", 2000, ["Foo"])
    env.refresh()
    assert env.rows()["Foo"].status is Status.UPDATE_AVAILABLE

    outcome = env.ops().install(1)
    assert outcome.ok
    assert "## Version: 2.0" in (env.addons / "Foo" / "Foo.txt").read_text()
    row = env.rows()["Foo"]
    assert (row.installed_version, row.status) == ("2.0", Status.UP_TO_DATE)
    env.refresh()  # a later scan must not undo what the install recorded
    assert env.rows()["Foo"].status is Status.UP_TO_DATE
    assert env.archives() == ["1/2000/Foo-2.0.zip"]


def test_reinstall_uses_archive(env: Env) -> None:
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    env.refresh()
    ops = env.ops()
    ops.install(1)
    ops.install(1)
    assert env.esoui.downloads == 1


def test_retention_keeps_newest(env: Env) -> None:
    ops = env.ops()
    for i, version in enumerate(["1.0", "2.0", "3.0"]):
        env.esoui.release(1, "Foo", version, 1000 * (i + 1), ["Foo"])
        env.refresh()
        ops.install(1)
    assert env.archives() == ["1/2000/Foo-2.0.zip", "1/3000/Foo-3.0.zip"]
    conn = connect(env.db)
    assert conn.execute("SELECT previous_version FROM tracked").fetchone()[0] == "2.0"
    conn.close()


def test_checksum_mismatch_installs_nothing(env: Env) -> None:
    write_addon(env.addons, "Foo", Version="1.0")
    env.esoui.release(1, "Foo", "2.0", 2000, ["Foo"], md5="0" * 32)
    env.refresh()
    with pytest.raises(Exception, match="checksum"):
        env.ops().install(1)
    assert "## Version: 1.0" in (env.addons / "Foo" / "Foo.txt").read_text()
    assert env.archives() == []


def test_folder_conflict_requires_confirmation(env: Env) -> None:
    env.esoui.release(7, "LibA", "1.0", 1000, ["LibA"])
    env.esoui.release(9, "Bundle", "1.0", 1000, ["Bundle", "LibA"])
    env.refresh()
    ops = env.ops()
    ops.install(7)
    with pytest.raises(FolderConflictError) as exc_info:
        ops.install(9)
    assert exc_info.value.conflicts == {"LibA": "LibA"}
    assert not (env.addons / "Bundle").exists()
    ops.install(9, replace_conflicts=True)
    rows = env.rows()
    assert rows["Bundle"].dirs == ("Bundle", "LibA")
    assert rows["LibA"].status is Status.NOT_INSTALLED


def test_update_removes_folders_dropped_by_new_version(env: Env) -> None:
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo", "FooData"])
    env.refresh()
    env.ops().install(1)
    env.esoui.release(1, "Foo", "2.0", 2000, ["Foo"])
    env.refresh()
    env.ops().install(1)
    assert not (env.addons / "FooData").exists()
    assert env.rows()["Foo"].dirs == ("Foo",)


def test_update_many_continues_after_failure(env: Env) -> None:
    env.esoui.release(1, "Good", "1.0", 1000, ["Good"])
    env.esoui.release(2, "Bad", "1.0", 1000, ["Bad"], md5="0" * 32)
    env.esoui.release(3, "AlsoGood", "1.0", 1000, ["AlsoGood"])
    env.refresh()
    outcomes = env.ops().update_many([1, 2, 3])
    assert [(o.name, o.ok) for o in outcomes] == [
        ("Good", True),
        ("Bad", False),
        ("AlsoGood", True),
    ]


def test_update_many_stops_when_locked(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    for uid in (1, 2, 3):
        env.esoui.release(uid, f"A{uid}", "1.0", 1000, [f"A{uid}"])
    env.refresh()
    from pyminion.core import operations

    calls = []

    def locked(zip_path, addons_dir):
        calls.append(zip_path)
        raise AddonsLockedError("in use")

    monkeypatch.setattr(operations, "install_from_zip", locked)
    outcomes = env.ops().update_many([1, 2, 3])
    assert len(calls) == 1
    assert [o.ok for o in outcomes] == [False, False, False]
    assert "Skipped" in outcomes[2].message


def test_uninstall_keeps_row_and_archive(env: Env) -> None:
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    env.refresh()
    ops = env.ops()
    ops.install(1)
    ops.uninstall(1)
    assert not (env.addons / "Foo").exists()
    assert env.rows()["Foo"].status is Status.NOT_INSTALLED
    assert env.archives() == ["1/1000/Foo-1.0.zip"]
    ops.remove_from_list(1)
    assert "Foo" not in env.rows()
    assert env.archives() == []


def test_remove_from_list_refuses_installed(env: Env) -> None:
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    env.refresh()
    env.ops().install(1)
    with pytest.raises(OperationError, match="uninstall it first"):
        env.ops().remove_from_list(1)


def test_uninstall_unmanaged_folder(env: Env) -> None:
    write_addon(env.addons, "MyOwn")
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    env.refresh()
    ops = env.ops()
    ops.install(1)
    with pytest.raises(OperationError, match="belongs to"):
        ops.uninstall_folder("Foo")
    ops.uninstall_folder("MyOwn")
    assert not (env.addons / "MyOwn").exists()
    assert (env.addons / "Foo").exists()


def test_missing_addons_dir(env: Env) -> None:
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    env.refresh()
    env.addons.rmdir()
    with pytest.raises(OperationError, match="not found"):
        env.ops().install(1)
