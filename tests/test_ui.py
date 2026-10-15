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
    return AddonRow(uid, name, "author", "1.0", "2.0", status, (name,), library, "https://x")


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
