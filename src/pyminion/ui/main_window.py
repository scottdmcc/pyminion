"""Main application window."""

import sqlite3
from collections import Counter
from datetime import datetime
from functools import partial
from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from pyminion import __version__
from pyminion.core.inventory import AddonRow, load_addon_rows
from pyminion.core.refresh import RefreshReport, refresh
from pyminion.core.updates import Status
from pyminion.db.repo import (
    META_SETUP_COMPLETE,
    load_catalog,
    pending_matches,
    resolve_match,
    set_meta,
    sync_installed_versions,
)
from pyminion.net.http import is_allowed_url
from pyminion.paths import catalog_cache_path
from pyminion.settings import SettingsStore
from pyminion.ui.addon_table import (
    ROW_ROLE,
    UPDATE_STATUSES,
    AddonFilterProxy,
    AddonTableModel,
    Column,
)
from pyminion.ui.match_dialog import MatchDialog
from pyminion.ui.settings_dialog import SettingsDialog
from pyminion.ui.theme import apply_theme
from pyminion.ui.workers import BackgroundRunner

ESOUI_PAGE_HOSTS = frozenset({"www.esoui.com"})


def open_esoui_page(url: str) -> bool:
    """Open an add-on's ESOUI page in the browser, but only for genuine ESOUI URLs."""
    if not is_allowed_url(url, ESOUI_PAGE_HOSTS):
        return False
    return QDesktopServices.openUrl(QUrl(url))


class MainWindow(QMainWindow):
    def __init__(
        self, conn: sqlite3.Connection, settings_store: SettingsStore, db_path: Path
    ) -> None:
        super().__init__()
        self._conn = conn
        self._settings_store = settings_store
        self._db_path = db_path
        self._runner = BackgroundRunner(self)
        self._refreshing = False
        self.setWindowTitle("PyMinion")
        self.resize(1100, 700)

        self._model = AddonTableModel()
        self._proxy = AddonFilterProxy()
        self._proxy.setSourceModel(self._model)

        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self.setCentralWidget(self._build_central())
        self._summary = QLabel()
        self._summary.setTextFormat(Qt.TextFormat.PlainText)
        self.statusBar().addPermanentWidget(self._summary)
        self.reload_rows()

    # --- construction ---------------------------------------------------------------------------

    def _build_actions(self) -> None:
        self.refresh_action = QAction("&Refresh", self)
        self.refresh_action.setShortcuts([QKeySequence.StandardKey.Refresh, QKeySequence("Ctrl+R")])
        self.refresh_action.setToolTip("Check ESOUI for updates and rescan the AddOns folder")
        self.refresh_action.triggered.connect(self.refresh)

        self.settings_action = QAction("&Settings…", self)
        self.settings_action.setMenuRole(QAction.MenuRole.PreferencesRole)  # macOS: app menu
        self.settings_action.setShortcut(QKeySequence.StandardKey.Preferences)
        self.settings_action.triggered.connect(self.open_settings)

        self.quit_action = QAction("&Quit", self)
        self.quit_action.setMenuRole(QAction.MenuRole.QuitRole)
        self.quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        self.quit_action.triggered.connect(self.close)

        self.about_action = QAction("&About PyMinion", self)
        self.about_action.setMenuRole(QAction.MenuRole.AboutRole)
        self.about_action.triggered.connect(self._show_about)

    def _build_menus(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        file_menu.addAction(self.refresh_action)
        file_menu.addSeparator()
        file_menu.addAction(self.settings_action)
        file_menu.addSeparator()
        file_menu.addAction(self.quit_action)
        self.menuBar().addMenu("&Help").addAction(self.about_action)

    def _build_toolbar(self) -> None:
        toolbar = self.addToolBar("Main")
        toolbar.setMovable(False)
        toolbar.addAction(self.refresh_action)
        toolbar.addSeparator()
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter by name, author, or folder")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMaximumWidth(320)
        self.filter_edit.textChanged.connect(self._proxy.set_filter_text)
        toolbar.addWidget(self.filter_edit)
        self.show_libraries = QCheckBox("Show libraries")
        self.show_libraries.setChecked(True)
        self.show_libraries.toggled.connect(self._proxy.set_show_libraries)
        toolbar.addWidget(self.show_libraries)

    def _build_central(self) -> QWidget:
        self.match_banner = QFrame()
        self.match_banner.setFrameShape(QFrame.Shape.StyledPanel)
        self.match_banner_label = QLabel()
        review = QPushButton("Review matches…")
        review.clicked.connect(self.review_matches)
        banner_layout = QHBoxLayout(self.match_banner)
        banner_layout.addWidget(self.match_banner_label, 1)
        banner_layout.addWidget(review)
        self.match_banner.hide()

        self.table = QTableView()
        self.table.setModel(self._proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(Column.STATUS, Qt.SortOrder.AscendingOrder)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.setWordWrap(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(Column.NAME, QHeaderView.ResizeMode.Stretch)
        self.table.doubleClicked.connect(lambda index: self._open_page(index.data(ROW_ROLE)))
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(6, 6, 6, 0)
        layout.addWidget(self.match_banner)
        layout.addWidget(self.table)
        return central

    # --- data -----------------------------------------------------------------------------------

    def reload_rows(self) -> None:
        rows = load_addon_rows(self._conn)
        self._model.set_rows(rows)
        self._update_summary(rows)
        needs_match = sum(r.status is Status.NEEDS_MATCH for r in rows)
        self.match_banner.setVisible(needs_match > 0)
        self.match_banner_label.setText(
            f"{needs_match} folder{'s' if needs_match != 1 else ''} could belong to more than one "
            "ESOUI add-on. Choose the right one so PyMinion can track updates."
        )

    def _update_summary(self, rows: list[AddonRow]) -> None:
        counts = Counter(r.status for r in rows)
        updates = sum(counts[s] for s in UPDATE_STATUSES)
        parts = [f"{len(rows)} add-ons", f"{updates} update{'s' if updates != 1 else ''}"]
        if counts[Status.UNMANAGED]:
            parts.append(f"{counts[Status.UNMANAGED]} unmanaged")
        self._summary.setText(" · ".join(parts))

    def refresh(self) -> None:
        if self._refreshing:
            return
        settings = self._settings_store.load()
        self._set_refreshing(True)
        self.statusBar().showMessage("Checking ESOUI for updates…")
        job = partial(refresh, self._db_path, settings.addons_dir, catalog_cache_path())
        self._runner.run(job, self._on_refresh_done, self._on_refresh_failed)

    def _set_refreshing(self, refreshing: bool) -> None:
        self._refreshing = refreshing
        self.refresh_action.setEnabled(not refreshing)

    def _on_refresh_done(self, report: RefreshReport) -> None:
        self._set_refreshing(False)
        self.reload_rows()
        if report.addons_dir_missing:
            self.statusBar().clearMessage()
            QMessageBox.warning(
                self,
                "AddOns folder not found",
                f"{self._settings_store.load().addons_dir}\n\nwas not found, so it was not "
                "scanned. Check the AddOns folder in Settings.",
            )
        elif report.catalog_error:
            source = "a saved copy of the catalog" if report.catalog_from_cache else "old data"
            self.statusBar().showMessage(
                f"Could not reach ESOUI ({report.catalog_error}); using {source}."
            )
        else:
            checked = datetime.now().strftime("%H:%M")
            self.statusBar().showMessage(f"Checked ESOUI at {checked}.")

    def _on_refresh_failed(self, message: str) -> None:
        self._set_refreshing(False)
        self.statusBar().clearMessage()
        QMessageBox.warning(self, "Refresh failed", message)

    def review_matches(self) -> None:
        pending = pending_matches(self._conn)
        if not pending:
            self.reload_rows()
            return
        dialog = MatchDialog(pending, self)
        if not dialog.exec():
            return
        for dir_name, uid in dialog.choices().items():
            resolve_match(self._conn, dir_name, uid)
        sync_installed_versions(self._conn, load_catalog(self._conn))
        self.reload_rows()

    # --- links ----------------------------------------------------------------------------------

    def _open_page(self, row: AddonRow | None) -> None:
        if row is not None and row.info_url:
            open_esoui_page(row.info_url)

    def _show_context_menu(self, pos: QPoint) -> None:
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        row: AddonRow = index.data(ROW_ROLE)
        menu = QMenu(self)
        open_action = menu.addAction("Open on ESOUI")
        open_action.setEnabled(bool(row.info_url))
        open_action.triggered.connect(lambda: self._open_page(row))
        if row.status is Status.NEEDS_MATCH:
            menu.addAction("Review matches…").triggered.connect(self.review_matches)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # --- settings -------------------------------------------------------------------------------

    def open_settings(self) -> bool:
        """Show the Settings dialog; save and apply on accept. Returns True if saved."""
        previous = self._settings_store.load()
        dialog = SettingsDialog(previous, self)
        if not dialog.exec():
            return False
        settings = dialog.settings()
        self._settings_store.save(settings)
        set_meta(self._conn, META_SETUP_COMPLETE, "1")
        apply_theme(QApplication.instance(), settings.theme)
        if settings.addons_dir != previous.addons_dir:
            self.refresh()
        return True

    def run_first_time_setup(self) -> None:
        QMessageBox.information(
            self,
            "Welcome to PyMinion",
            "Before PyMinion can manage your add-ons, confirm where ESO's AddOns folder is "
            "and where downloaded add-ons should be kept.",
        )
        if self.open_settings():
            self.refresh()  # also covers the case where the default AddOns folder was kept

    def wait_for_background_jobs(self) -> None:
        self._runner.wait()

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            "About PyMinion",
            f"PyMinion {__version__}\n\nAn ESOUI add-on manager for The Elder Scrolls Online.",
        )
