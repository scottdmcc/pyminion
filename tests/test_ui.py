import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt

from pyminion.settings import Settings, SettingsStore, Theme, TtcRegion
from pyminion.ui.main_window import MainWindow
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


def test_main_window_shows_addons_dir(qapp, conn: sqlite3.Connection) -> None:
    store = SettingsStore(conn)
    window = MainWindow(conn, store)
    label = window.centralWidget()
    assert label.textFormat() == Qt.TextFormat.PlainText
    assert str(store.load().addons_dir) in label.text()
