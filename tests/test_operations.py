import hashlib
import json
from pathlib import Path

import httpx
import pytest
from conftest import addon_zip, catalog_json, write_addon

from pyminion.core.installer import AddonsLockedError
from pyminion.core.inventory import load_addon_rows
from pyminion.core.operations import FolderConflictError, OperationError, Operations, Target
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
        self.rss: bytes | None = None
        self.categories: list[dict] | None = None  # categorylist.json entries
        self.ttc: dict[str, bytes] = {}  # region -> PriceTable.zip bytes
        self.ttc_requests: list[str] = []

    def release(self, uid: int, name: str, version: str, date: int, folders: list[str], **kw):
        zip_path = self.tmp / f"src-{uid}-{version}.zip"
        if "files" in kw:
            from conftest import make_zip

            make_zip(zip_path, kw["files"])
        elif len(folders) == 1:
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
            "cat": kw.get("cat", 1),
            "data": data,
            "md5": kw.get("md5", hashlib.md5(data, usedforsecurity=False).hexdigest()),
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host.endswith(".tamrieltradecentre.com"):
            region = request.url.host.split(".")[0]
            self.ttc_requests.append(region)
            if path == "/download/PriceTable" and region in self.ttc:
                return httpx.Response(200, content=self.ttc[region])
            return httpx.Response(404)
        if path.endswith("categorylist.json") and self.categories is not None:
            return httpx.Response(200, content=json.dumps(self.categories).encode())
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
                            "cat": r["cat"],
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
        if path.endswith("rss.php") and self.rss is not None:
            return httpx.Response(200, content=self.rss)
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

    def refresh(self, rss_url: str = ""):
        return refresh(
            self.db,
            self.addons,
            self.db.parent / "cache.json",
            client_factory=self.esoui.client,
            rss_url=rss_url,
        )

    def query(self, sql: str, *args):
        conn = connect(self.db)
        try:
            return [tuple(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()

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


def manifest(name: str, version: str = "1.0", **fields: str) -> str:
    lines = [f"## Title: {name}", f"## Version: {version}"]
    lines += [f"## {key}: {value}" for key, value in fields.items()]
    return "\n".join([*lines, f"{name}.lua", ""])


# --- undo -----------------------------------------------------------------------------------------


def install_versions(env: Env, *versions: str) -> None:
    ops = env.ops()
    for i, version in enumerate(versions):
        env.esoui.release(1, "Foo", version, 1000 * (i + 1), ["Foo"])
        env.refresh()
        ops.install(1)


def test_undo_reinstalls_previous_and_denylists(env: Env) -> None:
    install_versions(env, "1.0", "2.0")
    assert env.rows()["Foo"].undo_version == "1.0"

    outcome = env.ops().undo(1)
    assert "Rolled Foo back to 1.0" in outcome.message
    assert "## Version: 1.0" in (env.addons / "Foo" / "Foo.txt").read_text()
    row = env.rows()["Foo"]
    assert (row.installed_version, row.status) == ("1.0", Status.ROLLED_BACK)
    assert row.undo_version == ""  # nothing older than 1.0 is saved
    assert env.query("SELECT uid, version FROM denylist") == [(1, "2.0")]
    assert env.archives() == ["1/1000/Foo-1.0.zip", "1/2000/Foo-2.0.zip"]  # bad zip kept
    env.refresh()
    assert env.rows()["Foo"].status is Status.ROLLED_BACK  # survives a rescan

    # A newer release is offered again. Undo from it skips the denylisted 2.0, and retention
    # (keep 2) drops the denylisted zip first.
    env.esoui.release(1, "Foo", "3.0", 3000, ["Foo"])
    env.refresh()
    assert env.rows()["Foo"].status is Status.UPDATE_AVAILABLE
    env.ops().install(1)
    assert env.rows()["Foo"].undo_version == "1.0"
    assert env.archives() == ["1/1000/Foo-1.0.zip", "1/3000/Foo-3.0.zip"]


def test_undo_twice_skips_denylisted(env: Env) -> None:
    env.settings = Settings(
        addons_dir=env.addons, archive_dir=env.settings.archive_dir, versions_to_keep=5
    )
    install_versions(env, "1.0", "2.0", "3.0")
    env.ops().undo(1)  # 3.0 -> 2.0
    env.ops().undo(1)  # 2.0 -> 1.0
    assert env.rows()["Foo"].installed_version == "1.0"
    assert sorted(env.query("SELECT version FROM denylist")) == [("2.0",), ("3.0",)]


def test_undo_unavailable(env: Env) -> None:
    install_versions(env, "1.0")
    assert env.rows()["Foo"].undo_version == ""
    with pytest.raises(OperationError, match="No earlier version"):
        env.ops().undo(1)


def test_undo_refuses_damaged_archive(env: Env) -> None:
    install_versions(env, "1.0", "2.0")
    (env.settings.archive_dir / "1/1000/Foo-1.0.zip").write_bytes(b"corrupt")
    with pytest.raises(OperationError, match="missing or damaged"):
        env.ops().undo(1)
    assert "## Version: 2.0" in (env.addons / "Foo" / "Foo.txt").read_text()
    assert env.query("SELECT * FROM denylist") == []


# --- modes ----------------------------------------------------------------------------------------


def test_download_only(env: Env) -> None:
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    env.refresh()
    conn = connect(env.db)
    conn.execute("INSERT INTO tracked (uid, mode, source) VALUES (1, 'download_only', 'search')")
    conn.commit()
    conn.close()
    assert env.rows()["Foo"].status is Status.NOT_DOWNLOADED

    env.addons.rmdir()  # downloading doesn't need the AddOns folder
    outcomes = env.ops().download_many([1])
    assert outcomes[0].ok
    assert env.archives() == ["1/1000/Foo-1.0.zip"]
    assert env.rows()["Foo"].status is Status.DOWNLOADED

    env.esoui.release(1, "Foo", "2.0", 2000, ["Foo"])
    env.refresh()
    assert env.rows()["Foo"].status is Status.NOT_DOWNLOADED


# --- favorites feed -------------------------------------------------------------------------------

RSS_URL = "https://www.esoui.com/downloads/rss.php?u=1"


def rss(*uids: int) -> bytes:
    items = "".join(
        f"<item><link>https://www.esoui.com/downloads/info{u}-X.html</link></item>" for u in uids
    )
    return f"<rss><channel>{items}</channel></rss>".encode()


def test_rss_import_once(env: Env) -> None:
    write_addon(env.addons, "Foo", Version="1.0")
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    env.esoui.release(2, "Bar", "1.0", 1000, ["Bar"])
    env.esoui.rss = rss(1, 2, 99)  # 99 isn't in the catalog
    report = env.refresh(RSS_URL)
    assert (report.favorites_added, report.rss_error) == (1, None)  # Foo was already installed
    rows = env.rows()
    assert rows["Bar"].status is Status.NOT_INSTALLED  # tracked, not installed automatically

    env.ops().remove_from_list(2)
    assert env.refresh(RSS_URL).favorites_added == 0
    assert "Bar" not in env.rows()  # removing it from the list sticks


def test_rss_error_doesnt_stop_refresh(env: Env) -> None:
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    env.esoui.rss = b"<html>oops"
    report = env.refresh(RSS_URL)
    assert report.rss_error and report.catalog_size == 1


# --- dependencies ---------------------------------------------------------------------------------


def test_install_reports_missing_library(env: Env) -> None:
    env.esoui.release(
        1, "Foo", "1.0", 1000, ["Foo"], files={"Foo/Foo.txt": manifest("Foo", DependsOn="LibA")}
    )
    env.esoui.release(2, "LibA", "1.0", 1000, ["LibA"], cat=53)
    env.refresh()
    outcome = env.ops().install(1)
    assert [(m.name, m.entry.uid, m.needed_by) for m in outcome.missing] == [("LibA", 2, ("Foo",))]
    env.ops().update_many([2], source="dependency")
    assert env.query("SELECT source FROM tracked WHERE uid = 2") == [("dependency",)]


def test_update_warns_when_bundled_library_dropped(env: Env) -> None:
    write_addon(env.addons, "Other", DependsOn="LibB")
    bundled = {
        "Big/Big.txt": manifest("Big"),
        "Big/Libs/LibB/LibB.txt": manifest("LibB", IsLibrary="true"),
    }
    env.esoui.release(1, "Big", "1.0", 1000, ["Big"], files=bundled)
    env.esoui.release(2, "LibB", "1.0", 1000, ["LibB"], cat=53)
    env.refresh()
    env.ops().install(1)
    env.esoui.release(1, "Big", "2.0", 2000, ["Big"], files={"Big/Big.txt": manifest("Big", "2")})
    env.refresh()
    outcome = env.ops().install(1)
    assert any("Other needs LibB, which is no longer installed" in w for w in outcome.warnings)
    assert [m.entry.uid for m in outcome.missing] == [2]


def test_uninstall_offers_orphaned_libraries(env: Env) -> None:
    env.esoui.release(
        1, "Foo", "1.0", 1000, ["Foo"], files={"Foo/Foo.txt": manifest("Foo", DependsOn="LibA")}
    )
    env.esoui.release(
        2,
        "LibA",
        "1.0",
        1000,
        ["LibA"],
        cat=53,
        files={"LibA/LibA.txt": manifest("LibA", DependsOn="LibC")},
    )
    write_addon(env.addons, "LibC", IsLibrary="true")  # unmanaged, used only by LibA
    write_addon(env.addons, "LibShared", IsLibrary="true")
    write_addon(env.addons, "Keeper", DependsOn="LibShared")
    env.refresh()
    ops = env.ops()
    ops.install(1)
    ops.install(2)

    report = ops.uninstall_many([Target(1, "Foo", ("Foo",))])
    assert [o.ok for o in report.outcomes] == [True]
    assert [(t.uid, t.dirs) for t in report.orphans] == [(2, ("LibA",)), (None, ("LibC",))]
    second = ops.uninstall_many(report.orphans)
    assert all(o.ok for o in second.outcomes) and second.orphans == []
    assert sorted(p.name for p in env.addons.iterdir()) == ["Keeper", "LibShared"]


def test_uninstall_installs_standalone_library_first(env: Env) -> None:
    bundled = {
        "CharacterKnowledge/CharacterKnowledge.txt": manifest("CharacterKnowledge"),
        "CharacterKnowledge/Libs/LibEJ/LibEJ.txt": manifest("LibEJ", AddOnVersion="5"),
    }
    env.esoui.release(1, "CharacterKnowledge", "1.0", 1000, ["CharacterKnowledge"], files=bundled)
    env.esoui.release(
        2,
        "LibEJ",
        "1.0",
        1000,
        ["LibEJ"],
        cat=53,
        files={"LibEJ/LibEJ.txt": manifest("LibEJ", AddOnVersion="5")},
    )
    write_addon(env.addons, "TraitBuddy", DependsOn="LibEJ>=5")
    env.refresh()
    ops = env.ops()
    ops.install(1)

    report = ops.uninstall_many([Target(1, "CharacterKnowledge", ())], install_first=[2])
    assert [o.ok for o in report.outcomes] == [True, True]
    assert (env.addons / "LibEJ").is_dir() and not (env.addons / "CharacterKnowledge").exists()
    assert report.orphans == []  # TraitBuddy uses the standalone copy


def test_uninstall_skipped_when_library_install_fails(env: Env) -> None:
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    env.esoui.release(2, "LibA", "1.0", 1000, ["LibA"], md5="0" * 32)
    env.refresh()
    env.ops().install(1)
    report = env.ops().uninstall_many([Target(1, "Foo", ())], install_first=[2])
    assert [o.ok for o in report.outcomes] == [False, False]
    assert (env.addons / "Foo").is_dir()


def test_refresh_saves_categories(env: Env) -> None:
    env.esoui.release(1, "LibA", "1.0", 1000, ["LibA"], cat=53)
    env.refresh()  # the fake serves no category list: logged, refresh still works
    assert env.query("SELECT COUNT(*) FROM catalog") == [(1,)]
    env.esoui.categories = [{"UICATID": "53", "UICATTitle": "Libraries"}]
    env.refresh()
    assert env.query("SELECT id, title FROM category") == [(53, "Libraries")]
