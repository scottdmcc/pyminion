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
