"""Main application window."""

import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QMessageBox

from pyminion import __version__
from pyminion.db.repo import META_SETUP_COMPLETE, set_meta
from pyminion.settings import SettingsStore
from pyminion.ui.settings_dialog import SettingsDialog
from pyminion.ui.theme import apply_theme


class MainWindow(QMainWindow):
    def __init__(self, conn: sqlite3.Connection, settings_store: SettingsStore) -> None:
        super().__init__()
        self._conn = conn
        self._settings_store = settings_store
        self.setWindowTitle("PyMinion")
        self.resize(1000, 650)

        self._placeholder = QLabel()
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setTextFormat(Qt.TextFormat.PlainText)
        self.setCentralWidget(self._placeholder)
        self._build_menus()
        self._refresh_placeholder()

    def _build_menus(self) -> None:
        settings_action = QAction("&Settings…", self)
        settings_action.setMenuRole(QAction.MenuRole.PreferencesRole)  # macOS: app menu
        settings_action.setShortcut(QKeySequence.StandardKey.Preferences)
        settings_action.triggered.connect(self.open_settings)

        quit_action = QAction("&Quit", self)
        quit_action.setMenuRole(QAction.MenuRole.QuitRole)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)

        about_action = QAction("&About PyMinion", self)
        about_action.setMenuRole(QAction.MenuRole.AboutRole)
        about_action.triggered.connect(self._show_about)

        file_menu = self.menuBar().addMenu("&File")
        file_menu.addAction(settings_action)
        file_menu.addSeparator()
        file_menu.addAction(quit_action)
        self.menuBar().addMenu("&Help").addAction(about_action)

    def open_settings(self) -> bool:
        """Show the Settings dialog; save and apply on accept. Returns True if saved."""
        dialog = SettingsDialog(self._settings_store.load(), self)
        if not dialog.exec():
            return False
        settings = dialog.settings()
        self._settings_store.save(settings)
        set_meta(self._conn, META_SETUP_COMPLETE, "1")
        apply_theme(QApplication.instance(), settings.theme)
        self._refresh_placeholder()
        return True

    def run_first_time_setup(self) -> None:
        QMessageBox.information(
            self,
            "Welcome to PyMinion",
            "Before PyMinion can manage your add-ons, confirm where ESO's AddOns folder is "
            "and where downloaded add-ons should be kept.",
        )
        self.open_settings()

    def _refresh_placeholder(self) -> None:
        settings = self._settings_store.load()
        self._placeholder.setText(f"No add-ons loaded yet.\n\nAddOns folder: {settings.addons_dir}")

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            "About PyMinion",
            f"PyMinion {__version__}\n\nAn ESOUI add-on manager for The Elder Scrolls Online.",
        )
