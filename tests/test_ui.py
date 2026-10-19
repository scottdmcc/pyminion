import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt

from pyminion.core.inventory import AddonRow
from pyminion.core.updates import Status
from pyminion.db.repo import FolderInfo, PendingMatch
from pyminion.net.esoui import CatalogEntry
from pyminion.settings import Settings, SettingsStore, Theme, TtcRegion
from pyminion.ui.addon_table import AddonFilterProxy, AddonTableModel, Column
from pyminion.ui.main_window import MainWindow, open_esoui_page
from pyminion.ui.match_dialog import DECIDE_LATER, UNMANAGED, MatchDialog
from pyminion.ui.settings_dialog import SettingsDialog
from pyminion.ui.theme import apply_theme


def test_settings_dialog_roundtrip(qapp, tmp_path: Path) -> None:
    settings = Settings(
        addons_dir=tmp_path / "AddOns",
        archive_dir=tmp_path / "archive",
        rss_url="https://www.esoui.com/feed",
        versions_to_keep=4,
        theme=Theme.LIGHT,
        ttc_region=TtcRegion.EU,
    )
    assert SettingsDialog(settings).settings() == settings


def test_settings_dialog_reads_edits(qapp, tmp_path: Path) -> None:
    dialog = SettingsDialog(Settings(addons_dir=tmp_path / "a", archive_dir=tmp_path / "b"))
    dialog.addons_dir.line_edit.setText(f"  {tmp_path / 'other'}  ")
    dialog.versions_to_keep.setValue(7)
    dialog.theme.setCurrentIndex(dialog.theme.findData(Theme.DARK))
    result = dialog.settings()
    assert result.addons_dir == tmp_path / "other"
    assert result.versions_to_keep == 7
    assert result.theme is Theme.DARK


def test_apply_theme(qapp) -> None:
    for theme in Theme:
        apply_theme(qapp, theme)
    apply_theme(qapp, Theme.AUTO)


def row(name: str, status: Status, *, library=False, uid=1) -> AddonRow:
    return AddonRow(
        uid, name, "author", "1.0", "2.0", status, True, (name,), library, "https://x", "install"
    )


def test_table_sorts_updates_first_and_filters(qapp) -> None:
    model = AddonTableModel()
    model.set_rows(
        [
            row("Zeta", Status.UP_TO_DATE),
            row("LibThing", Status.UP_TO_DATE, library=True),
            row("Alpha", Status.UPDATE_AVAILABLE),
        ]
    )
    proxy = AddonFilterProxy()
    proxy.setSourceModel(model)
    proxy.sort(Column.STATUS)

    def names() -> list[str]:
        return [proxy.index(i, Column.NAME).data() for i in range(proxy.rowCount())]

    assert names()[0] == "Alpha"
    assert proxy.index(0, Column.NAME).data(Qt.ItemDataRole.FontRole).bold()
    proxy.set_show_libraries(False)
    assert "LibThing" not in names()
    proxy.set_filter_text("zet")
    assert names() == ["Zeta"]


def test_match_dialog_choices(qapp) -> None:
    def cand(uid: int) -> CatalogEntry:
        return CatalogEntry(uid, f"N{uid}", "a", "1", 0, 1, "https://x", ("F",), 0, 0)

    pending = [
        PendingMatch(FolderInfo("A", "A", "", ""), (cand(1), cand(2))),
        PendingMatch(FolderInfo("B", "B", "", ""), (cand(3), cand(4))),
        PendingMatch(FolderInfo("C", "C", "", ""), (cand(5), cand(6))),
    ]
    dialog = MatchDialog(pending)
    combos = dialog._combos
    combos["B"].setCurrentIndex(combos["B"].findData(UNMANAGED))
    combos["C"].setCurrentIndex(combos["C"].findData(DECIDE_LATER))
    assert dialog.choices() == {"A": 1, "B": None}


def test_open_esoui_page_rejects_other_hosts(qapp) -> None:
    assert not open_esoui_page("https://evil.example/downloads/info1-X.html")
    assert not open_esoui_page("http://www.esoui.com/downloads/info1-X.html")
    assert not open_esoui_page("https://api.mmoui.com/v3/game/ESO/filelist.json")


def test_main_window_loads_rows(qapp, conn: sqlite3.Connection, tmp_path: Path) -> None:
    window = MainWindow(conn, SettingsStore(conn), tmp_path / "test.db")
    assert window.table.model().rowCount() == 0
    assert window.match_banner.isHidden()


# --- end-to-end through the window, against a fake ESOUI ------------------------------------------

import pytest  # noqa: E402
from conftest import write_addon  # noqa: E402
from PySide6.QtWidgets import QMessageBox  # noqa: E402
from test_operations import Env  # noqa: E402

from pyminion.core import operations  # noqa: E402
from pyminion.core.installer import AddonsLockedError  # noqa: E402
from pyminion.db.connection import connect  # noqa: E402


@pytest.fixture
def ui(qapp, tmp_path: Path):
    env = Env(tmp_path)
    conn = connect(env.db)
    SettingsStore(conn).save(env.settings)
    window = MainWindow(conn, SettingsStore(conn), env.db, client_factory=env.esoui.client)

    def settle() -> None:
        for _ in range(5):
            window.wait_for_background_jobs()
            qapp.processEvents()

    def select(name: str) -> None:
        proxy = window.table.model()
        for i in range(proxy.rowCount()):
            if proxy.index(i, Column.NAME).data() == name:
                window.table.selectRow(i)
                return
        raise AssertionError(f"{name} not in table")

    window.settle, window.select, window.env = settle, select, env
    yield window
    conn.close()


def answer_yes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked = []

    def question(parent, title, text, *args, **kwargs):
        asked.append(text)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", question)
    return asked


def test_update_all_from_window(ui) -> None:
    env = ui.env
    write_addon(env.addons, "Foo", Version="1.0")
    env.esoui.release(1, "Foo", "2.0", 2000, ["Foo"])
    env.esoui.release(2, "Bar", "1.0", 1000, ["Bar"])
    ui.refresh()
    ui.settle()
    assert ui.update_all_action.isEnabled()
    assert ui.update_all_action.text() == "Update &All (1)"

    ui.update_all_action.trigger()
    ui.settle()
    assert "## Version: 2.0" in (env.addons / "Foo" / "Foo.txt").read_text()
    assert not ui.update_all_action.isEnabled()
    assert "Installed Foo 2.0" in ui.statusBar().currentMessage()


def test_install_conflict_asks_then_replaces(ui, monkeypatch: pytest.MonkeyPatch) -> None:
    env = ui.env
    env.esoui.release(7, "LibA", "1.0", 1000, ["LibA"])
    env.esoui.release(9, "Bundle", "1.0", 1000, ["Bundle", "LibA"])
    ui.refresh()
    ui.settle()
    ops = env.ops()
    ops.install(7)
    ui.reload_rows()

    asked = answer_yes(monkeypatch)
    env_conn = connect(env.db)
    env_conn.execute("INSERT INTO tracked (uid, mode, source) VALUES (9, 'install', 'search')")
    env_conn.commit()
    env_conn.close()
    ui.reload_rows()
    ui.select("Bundle")
    assert ui.update_action.text() == "&Install"
    ui.update_action.trigger()
    ui.settle()
    assert asked and "LibA" in asked[0]
    assert (env.addons / "Bundle").exists()


def test_uninstall_from_window(ui, monkeypatch: pytest.MonkeyPatch) -> None:
    env = ui.env
    write_addon(env.addons, "MyOwn")
    ui.refresh()
    ui.settle()
    ui.select("MyOwn")
    asked = answer_yes(monkeypatch)
    ui.uninstall_action.trigger()
    ui.settle()
    assert asked and "MyOwn" in asked[0]
    assert not (env.addons / "MyOwn").exists()


def test_locked_addons_shows_warning(ui, monkeypatch: pytest.MonkeyPatch) -> None:
    env = ui.env
    write_addon(env.addons, "Foo", Version="1.0")
    env.esoui.release(1, "Foo", "2.0", 2000, ["Foo"])
    ui.refresh()
    ui.settle()

    def locked(zip_path, addons_dir):
        raise AddonsLockedError("Foo is in use. If ESO is running, exit it and try again.")

    monkeypatch.setattr(operations, "install_from_zip", locked)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text: warnings.append(title))
    ui.select("Foo")
    ui.update_action.trigger()
    ui.settle()
    assert warnings == ["AddOns folder in use"]
    assert ui.refresh_action.isEnabled()  # no longer busy


# --- milestone 4: undo, modes, favorites feed, dependencies ---------------------------------------

from test_operations import manifest  # noqa: E402

from pyminion.ui import main_window  # noqa: E402


def test_undo_from_window(ui, monkeypatch: pytest.MonkeyPatch) -> None:
    env = ui.env
    ops = env.ops()
    for i, version in enumerate(["1.0", "2.0"]):
        env.esoui.release(1, "Foo", version, 1000 * (i + 1), ["Foo"])
        env.refresh()
        ops.install(1)
    ui.reload_rows()
    ui.select("Foo")
    assert ui.undo_action.isEnabled()
    asked = answer_yes(monkeypatch)
    ui.undo_action.trigger()
    ui.settle()
    assert asked and "2.0 → 1.0" in asked[0]
    assert "## Version: 1.0" in (env.addons / "Foo" / "Foo.txt").read_text()
    assert "Rolled Foo back to 1.0" in ui.statusBar().currentMessage()
    assert ui.selected_rows()[0].status is Status.ROLLED_BACK  # selection kept across reload
    assert not ui.undo_action.isEnabled()
    assert not ui.update_all_action.isEnabled()


def test_download_only_mode_downloads(ui) -> None:
    env = ui.env
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    write_addon(env.addons, "Foo", Version="1.0")
    ui.refresh()
    ui.settle()
    ui.select("Foo")
    assert ui.mode_actions["install"].isChecked()
    ui.mode_actions["download_only"].trigger()
    ui.settle()
    assert env.archives() == ["1/1000/Foo-1.0.zip"]
    assert ui.selected_rows()[0].status is Status.DOWNLOADED
    assert ui.mode_actions["download_only"].isChecked()
    assert not ui.update_action.isEnabled()


def test_install_offers_missing_library(ui, monkeypatch: pytest.MonkeyPatch) -> None:
    env = ui.env
    env.esoui.release(
        1, "Foo", "1.0", 1000, ["Foo"], files={"Foo/Foo.txt": manifest("Foo", DependsOn="LibA")}
    )
    env.esoui.release(2, "LibA", "1.0", 1000, ["LibA"], cat=53)
    ui.refresh()
    ui.settle()
    env_conn = connect(env.db)
    env_conn.execute("INSERT INTO tracked (uid, mode, source) VALUES (1, 'install', 'search')")
    env_conn.commit()
    env_conn.close()
    ui.reload_rows()
    ui.select("Foo")
    asked = answer_yes(monkeypatch)
    ui.update_action.trigger()
    ui.settle()
    assert asked and "LibA — needed by Foo" in asked[0]
    assert (env.addons / "LibA").is_dir()
    assert ui.deps_banner.isHidden()


def test_missing_library_banner(ui) -> None:
    env = ui.env
    env.esoui.release(2, "LibA", "1.0", 1000, ["LibA"], cat=53)
    write_addon(env.addons, "MyOwn", DependsOn="LibA")
    ui.refresh()
    ui.settle()
    assert not ui.deps_banner.isHidden()
    assert "MyOwn needs LibA" in ui.deps_banner_label.text()


def test_uninstall_warns_and_installs_bundled_library(ui, monkeypatch) -> None:
    env = ui.env
    bundled = {
        "CharacterKnowledge/CharacterKnowledge.txt": manifest("CharacterKnowledge"),
        "CharacterKnowledge/Libs/LibEJ/LibEJ.txt": manifest("LibEJ"),
    }
    env.esoui.release(1, "CharacterKnowledge", "1.0", 1000, ["CharacterKnowledge"], files=bundled)
    env.esoui.release(2, "LibEJ", "1.0", 1000, ["LibEJ"], cat=53)
    write_addon(env.addons, "TraitBuddy", DependsOn="LibEJ")
    env.refresh()
    env.ops().install(1)
    ui.reload_rows()
    ui.select("CharacterKnowledge")
    texts = []

    def choose(parent, title, text, choices):
        texts.append(text)
        return 0  # install the library, then uninstall

    monkeypatch.setattr(main_window, "ask_choice", choose)
    ui.uninstall_action.trigger()
    ui.settle()
    assert "TraitBuddy needs LibEJ (bundled in CharacterKnowledge)" in texts[0]
    assert (env.addons / "LibEJ").is_dir()
    assert not (env.addons / "CharacterKnowledge").exists()


def test_uninstall_offers_orphans(ui, monkeypatch: pytest.MonkeyPatch) -> None:
    env = ui.env
    write_addon(env.addons, "MyOwn", DependsOn="LibC")
    write_addon(env.addons, "LibC", IsLibrary="true")
    ui.refresh()
    ui.settle()
    ui.select("MyOwn")
    asked = answer_yes(monkeypatch)
    ui.uninstall_action.trigger()
    ui.settle()
    assert len(asked) == 2 and "LibC" in asked[1]
    assert list(env.addons.iterdir()) == []


# --- milestone 5: search, TTC price table, dependency tree ----------------------------------------

from conftest import make_zip  # noqa: E402

from pyminion.db.repo import search_catalog  # noqa: E402
from pyminion.ui.deps_dialog import PROBLEM_ROLE, DependencyDialog  # noqa: E402
from pyminion.ui.search_dialog import SearchAction, SearchDialog  # noqa: E402


def search_dialog(ui) -> SearchDialog:
    def search(text, category, libraries, hide):
        return search_catalog(
            ui._conn, text, category_id=category, libraries_only=libraries, hide_tracked=hide
        )

    return SearchDialog(search, {53: "Libraries"}, lambda url: None, ui)


def choose(dialog: SearchDialog, *names: str) -> None:
    proxy = dialog.table.model()
    for i in range(proxy.rowCount()):
        if proxy.index(i, 0).data() in names:
            dialog.table.selectionModel().select(
                proxy.index(i, 0),
                dialog.table.selectionModel().SelectionFlag.Select
                | dialog.table.selectionModel().SelectionFlag.Rows,
            )


def test_search_dialog_filters(ui) -> None:
    env = ui.env
    env.esoui.release(1, "Foo Bar", "1.0", 1000, ["Foo"])
    env.esoui.release(2, "LibFoo", "1.0", 1000, ["LibFoo"], cat=53)
    ui.refresh()
    ui.settle()
    dialog = search_dialog(ui)
    assert dialog.table.model().rowCount() == 2
    assert not dialog.install_button.isEnabled()
    dialog.query.setText("libf")
    dialog.run_search()  # normally after a short delay
    assert dialog.table.model().rowCount() == 1
    dialog.query.setText("")
    dialog.libraries_only.setChecked(True)
    assert [dialog.table.model().index(0, 0).data()] == ["LibFoo"]
    assert dialog.status.text() == "1 match"


def test_search_install_and_watch(ui) -> None:
    env = ui.env
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    env.esoui.release(2, "Bar", "1.0", 1000, ["Bar"])
    env.esoui.release(3, "Baz", "1.0", 1000, ["Baz"])
    ui.refresh()
    ui.settle()

    dialog = search_dialog(ui)
    choose(dialog, "Foo", "Bar")
    assert dialog.install_button.isEnabled()
    dialog.install_button.click()
    assert dialog.action is SearchAction.INSTALL
    ui.add_from_search(dialog.action, dialog.chosen())
    ui.settle()
    assert (env.addons / "Foo").is_dir() and (env.addons / "Bar").is_dir()
    assert "Installed 2 add-ons" in ui.statusBar().currentMessage()
    assert {r.name for r in ui.selected_rows()} == {"Foo", "Bar"}

    dialog = search_dialog(ui)
    assert {dialog.table.model().index(i, 6).data() for i in range(3)} == {"Installed", ""}
    choose(dialog, "Baz")
    dialog.watch_button.click()
    ui.add_from_search(dialog.action, dialog.chosen())
    ui.settle()
    baz = ui.env.rows()["Baz"]
    assert (baz.mode, baz.installed) == ("watch", False)
    assert not (env.addons / "Baz").exists()


def test_search_download_only(ui) -> None:
    env = ui.env
    env.esoui.release(1, "Foo", "1.0", 1000, ["Foo"])
    ui.refresh()
    ui.settle()
    dialog = search_dialog(ui)
    choose(dialog, "Foo")
    dialog.download_button.click()
    ui.add_from_search(dialog.action, dialog.chosen())
    ui.settle()
    assert env.archives() == ["1/1000/Foo-1.0.zip"]
    assert not (env.addons / "Foo").exists()


def ttc_zip(tmp_path: Path, prices: str) -> bytes:
    return make_zip(
        tmp_path / "ttc.zip", {"PriceTableNA.lua": prices, "ItemLookUpTable_EN.lua": "-- en"}
    ).read_bytes()


def test_ttc_updates_after_refresh_once_a_day(ui, tmp_path: Path) -> None:
    env = ui.env
    write_addon(env.addons, "TamrielTradeCentre")
    env.esoui.ttc["us"] = ttc_zip(tmp_path, "-- day 1")
    ui.refresh()
    ui.settle()
    prices = env.addons / "TamrielTradeCentre" / "PriceTableNA.lua"
    assert prices.read_text() == "-- day 1"
    assert "Updated the TTC price table (NA)" in ui.statusBar().currentMessage()
    assert ui.ttc_action.isEnabled()

    env.esoui.ttc["us"] = ttc_zip(tmp_path, "-- day 2")
    ui.refresh()
    ui.settle()
    assert prices.read_text() == "-- day 1"  # not due yet
    assert env.esoui.ttc_requests == ["us"]
    ui.ttc_action.trigger()  # the menu item always downloads
    ui.settle()
    assert prices.read_text() == "-- day 2"


def test_ttc_auto_update_can_be_turned_off(ui, tmp_path: Path) -> None:
    from dataclasses import replace

    env = ui.env
    SettingsStore(ui._conn).save(replace(env.settings, ttc_auto_update=False))
    write_addon(env.addons, "TamrielTradeCentre")
    env.esoui.ttc["us"] = ttc_zip(tmp_path, "-- prices")
    ui.refresh()
    ui.settle()
    assert env.esoui.ttc_requests == []


def test_ttc_failure_reported_in_status_bar(ui) -> None:
    env = ui.env
    write_addon(env.addons, "TamrielTradeCentre")  # nothing served: the download fails
    ui.refresh()
    ui.settle()
    assert "Could not update the TTC price table" in ui.statusBar().currentMessage()
    assert ui.refresh_action.isEnabled()


def test_installing_ttc_restores_the_price_table(ui, tmp_path: Path) -> None:
    env = ui.env
    env.esoui.release(
        9,
        "Tamriel Trade Centre",
        "1.0",
        1000,
        ["TamrielTradeCentre"],
        files={"TamrielTradeCentre/TamrielTradeCentre.txt": manifest("TamrielTradeCentre")},
    )
    env.esoui.ttc["us"] = ttc_zip(tmp_path, "-- prices")
    ui.refresh()
    ui.settle()
    assert env.esoui.ttc_requests == []  # not installed yet
    env_conn = connect(env.db)
    env_conn.execute("INSERT INTO tracked (uid, mode, source) VALUES (9, 'install', 'search')")
    env_conn.commit()
    env_conn.close()
    ui.reload_rows()
    ui.select("Tamriel Trade Centre")
    ui.update_action.trigger()
    ui.settle()
    assert (env.addons / "TamrielTradeCentre" / "PriceTableNA.lua").read_text() == "-- prices"


def tree_items(tree) -> dict[str, object]:
    items = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
    return {item.text(0): item for item in items}


def test_dependency_dialog(ui) -> None:
    env = ui.env
    write_addon(env.addons, "TraitBuddy", DependsOn="LibCK>=300 LibGone")
    write_addon(env.addons, "LibCK", IsLibrary="true", AddOnVersion="301010")
    write_addon(env.addons, "CharacterKnowledge")
    write_addon(env.addons / "CharacterKnowledge", "LibCK", IsLibrary="true", AddOnVersion="301020")
    write_addon(env.addons, "Fine", DependsOn="LibCK")
    ui.refresh()
    ui.settle()
    from pyminion.db.repo import dir_display_names, load_dep_graph

    dialog = DependencyDialog(
        load_dep_graph(ui._conn), dir_display_names(ui._conn), ui, focus_dirs=["TraitBuddy"]
    )
    addons = tree_items(dialog.addons_tree)
    trait = addons["TraitBuddy"]
    assert trait.isExpanded() and trait.isSelected()
    assert trait.text(2) == "1 problem"
    children = {trait.child(i).text(0): trait.child(i) for i in range(trait.childCount())}
    assert children["LibCK"].text(2) == "✓ bundled in CharacterKnowledge"
    assert children["LibCK"].text(1) == "301020"
    assert children["LibGone"].text(2) == "✗ missing"
    bundled = addons["CharacterKnowledge"].child(0)
    assert bundled.text(0) == "Bundled (1)"

    libraries = tree_items(dialog.libraries_tree)
    assert "shadowed" in libraries["LibCK"].text(2)
    assert libraries["LibGone"].text(2) == "✗ missing"
    assert "Missing: LibGone" in dialog.summary.text()
    assert "Newer copy bundled in another add-on: LibCK" in dialog.summary.text()

    dialog.problems_only.setChecked(True)
    visible = [name for name, item in addons.items() if not item.isHidden()]
    assert visible == ["TraitBuddy"]
    assert not addons["Fine"].data(0, PROBLEM_ROLE)
    dialog.problems_only.setChecked(False)
    dialog.filter.setText("libgone")
    assert [name for name, item in addons.items() if not item.isHidden()] == ["TraitBuddy"]
