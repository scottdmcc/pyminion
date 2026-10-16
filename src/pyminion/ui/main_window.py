"""Main application window."""

import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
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
from pyminion.core.installer import AddonsLockedError, InstallError
from pyminion.core.inventory import AddonRow, load_addon_rows
from pyminion.core.operations import FolderConflictError, OperationError, Operations, Outcome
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
from pyminion.net.http import is_allowed_url, make_client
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
from pyminion.ui.workers import BackgroundRunner, ProgressFn

ESOUI_PAGE_HOSTS = frozenset({"www.esoui.com"})


def open_esoui_page(url: str) -> bool:
    """Open an add-on's ESOUI page in the browser, but only for genuine ESOUI URLs."""
    if not is_allowed_url(url, ESOUI_PAGE_HOSTS):
        return False
    return QDesktopServices.openUrl(QUrl(url))


def can_install(row: AddonRow) -> bool:
    """Install (not installed) or update (update available) this row."""
    return (
        row.uid is not None
        and row.mode == "install"
        and (row.status in UPDATE_STATUSES or row.status is Status.NOT_INSTALLED)
    )


def can_uninstall(row: AddonRow) -> bool:
    return row.installed


def can_remove_from_list(row: AddonRow) -> bool:
    return row.uid is not None and not row.installed


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


class MainWindow(QMainWindow):
    def __init__(
        self,
        conn: sqlite3.Connection,
        settings_store: SettingsStore,
        db_path: Path,
        client_factory: Callable[[], httpx.Client] = make_client,
    ) -> None:
        super().__init__()
        self._conn = conn
        self._client_factory = client_factory
        self._settings_store = settings_store
        self._db_path = db_path
        self._runner = BackgroundRunner(self)
        self._busy = False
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
        self.table.selectionModel().selectionChanged.connect(self._update_actions)
        self.reload_rows()

    # --- construction ---------------------------------------------------------------------------

    def _build_actions(self) -> None:
        self.refresh_action = QAction("&Refresh", self)
        self.refresh_action.setShortcuts([QKeySequence.StandardKey.Refresh, QKeySequence("Ctrl+R")])
        self.refresh_action.setToolTip("Check ESOUI for updates and rescan the AddOns folder")
        self.refresh_action.triggered.connect(self.refresh)

        self.update_action = QAction("&Update", self)
        self.update_action.setShortcut(QKeySequence("Ctrl+U"))
        self.update_action.setToolTip("Install or update the selected add-ons")
        self.update_action.triggered.connect(self.update_selected)

        self.update_all_action = QAction("Update &All", self)
        self.update_all_action.setShortcut(QKeySequence("Ctrl+Shift+U"))
        self.update_all_action.setToolTip("Update every add-on that has an update")
        self.update_all_action.triggered.connect(self.update_all)

        self.uninstall_action = QAction("U&ninstall…", self)
        self.uninstall_action.setToolTip("Delete the selected add-ons from the AddOns folder")
        self.uninstall_action.triggered.connect(self.uninstall_selected)

        self.remove_action = QAction("Remove from &List", self)
        self.remove_action.setToolTip("Stop tracking the selected add-ons that aren't installed")
        self.remove_action.triggered.connect(self.remove_selected_from_list)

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
        addon_menu = self.menuBar().addMenu("&Add-ons")
        for action in (
            self.update_action,
            self.update_all_action,
            self.uninstall_action,
            self.remove_action,
        ):
            addon_menu.addAction(action)
        self.menuBar().addMenu("&Help").addAction(self.about_action)

    def _build_toolbar(self) -> None:
        toolbar = self.addToolBar("Main")
        toolbar.setMovable(False)
        toolbar.addAction(self.refresh_action)
        toolbar.addSeparator()
        toolbar.addAction(self.update_action)
        toolbar.addAction(self.update_all_action)
        toolbar.addAction(self.uninstall_action)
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
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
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
            f"{_plural(needs_match, 'folder')} could belong to more than one ESOUI add-on. "
            "Choose the right one so PyMinion can track updates."
        )
        self._update_actions()

    def _update_summary(self, rows: list[AddonRow]) -> None:
        counts = Counter(r.status for r in rows)
        updates = sum(counts[s] for s in UPDATE_STATUSES)
        parts = [_plural(len(rows), "add-on"), _plural(updates, "update")]
        if counts[Status.UNMANAGED]:
            parts.append(f"{counts[Status.UNMANAGED]} unmanaged")
        self._summary.setText(" · ".join(parts))

    def selected_rows(self) -> list[AddonRow]:
        indexes = self.table.selectionModel().selectedRows()
        return [index.data(ROW_ROLE) for index in indexes]

    def _updatable_rows(self) -> list[AddonRow]:
        return [r for r in self._model.rows() if can_install(r) and r.status in UPDATE_STATUSES]

    def _update_actions(self) -> None:
        selected = self.selected_rows()
        installable = [r for r in selected if can_install(r)]
        idle = not self._busy
        self.refresh_action.setEnabled(idle)
        self.update_action.setEnabled(idle and bool(installable))
        only_new = installable and all(r.status is Status.NOT_INSTALLED for r in installable)
        self.update_action.setText("&Install" if only_new else "&Update")
        updatable = len(self._updatable_rows())
        self.update_all_action.setEnabled(idle and updatable > 0)
        self.update_all_action.setText(f"Update &All ({updatable})" if updatable else "Update &All")
        self.uninstall_action.setEnabled(idle and any(can_uninstall(r) for r in selected))
        self.remove_action.setEnabled(idle and any(can_remove_from_list(r) for r in selected))

    # --- background jobs ------------------------------------------------------------------------

    def _start_job(
        self,
        message: str,
        fn: Callable[[ProgressFn], Any],
        on_done: Callable[[Any], None],
        on_error: Callable[[Exception], None] | None = None,
    ) -> bool:
        """Run one background job at a time; everything that touches AddOns goes through here."""
        if self._busy:
            return False
        self._set_busy(True)
        self.statusBar().showMessage(message)

        def done(result: Any) -> None:
            self._set_busy(False)
            on_done(result)

        def failed(exc: Exception) -> None:
            self._set_busy(False)
            self.statusBar().clearMessage()
            self.reload_rows()  # a failed job may still have changed something
            (on_error or self._show_error)(exc)

        self._runner.run(fn, done, failed, self.statusBar().showMessage)
        return True

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_actions()

    def _operations_factory(self) -> Callable[[ProgressFn], Operations]:
        """Call on the UI thread: settings are read now (the UI's database connection can't be
        used from a worker), and the returned factory builds Operations inside the job."""
        settings = self._settings_store.load()

        def make(progress: ProgressFn) -> Operations:
            return Operations(
                self._db_path, settings, client_factory=self._client_factory, progress=progress
            )

        return make

    def _show_error(self, exc: Exception) -> None:
        if isinstance(exc, AddonsLockedError):
            QMessageBox.warning(self, "AddOns folder in use", str(exc))
        else:
            QMessageBox.warning(self, "Something went wrong", str(exc) or type(exc).__name__)

    def _show_outcomes(self, outcomes: list[Outcome], verb: str) -> None:
        self.reload_rows()
        failures = [o for o in outcomes if not o.ok]
        warnings = [(o.name, w) for o in outcomes for w in o.warnings]
        succeeded = len(outcomes) - len(failures)
        if not failures and not warnings:
            message = outcomes[0].message if len(outcomes) == 1 else f"{verb} {succeeded} add-ons."
            self.statusBar().showMessage(message)
            return
        self.statusBar().showMessage(f"{verb} {succeeded} of {len(outcomes)} add-ons.")
        lines = [f"✗ {o.name}: {o.message}" for o in failures]
        lines += [f"⚠ {name}: {warning}" for name, warning in warnings]
        box = QMessageBox(
            QMessageBox.Icon.Warning if failures else QMessageBox.Icon.Information,
            "Finished with problems" if failures else "Finished with warnings",
            f"{verb} {succeeded} of {len(outcomes)} add-ons.",
            parent=self,
        )
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setDetailedText("\n\n".join(lines))
        box.setInformativeText("\n".join(lines[:5]) + ("\n…" if len(lines) > 5 else ""))
        box.exec()

    # --- refresh --------------------------------------------------------------------------------

    def refresh(self) -> None:
        addons_dir = self._settings_store.load().addons_dir

        def job(_progress: ProgressFn) -> RefreshReport:
            return refresh(self._db_path, addons_dir, catalog_cache_path(), self._client_factory)

        self._start_job("Checking ESOUI for updates…", job, self._on_refresh_done)

    def _on_refresh_done(self, report: RefreshReport) -> None:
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

    # --- install / update -----------------------------------------------------------------------

    def update_selected(self) -> None:
        self._install([r for r in self.selected_rows() if can_install(r)])

    def update_all(self) -> None:
        self._install(self._updatable_rows())

    def _install(self, rows: list[AddonRow]) -> None:
        if len(rows) == 1:
            self._install_one(rows[0].uid, rows[0].name, replace_conflicts=False)
        elif rows:
            uids = [r.uid for r in rows]
            make_ops = self._operations_factory()
            self._start_job(
                f"Updating {_plural(len(rows), 'add-on')}…",
                lambda progress: make_ops(progress).update_many(uids),
                lambda outcomes: self._show_outcomes(outcomes, "Updated"),
            )

    def _install_one(self, uid: int, name: str, *, replace_conflicts: bool) -> None:
        make_ops = self._operations_factory()
        self._start_job(
            f"Installing {name}…",
            lambda progress: make_ops(progress).install(uid, replace_conflicts=replace_conflicts),
            lambda outcome: self._show_outcomes([outcome], "Installed"),
            self._on_install_error,
        )

    def _on_install_error(self, exc: Exception) -> None:
        if not isinstance(exc, FolderConflictError):
            self._show_error(exc)
            return
        folders = "\n".join(f"• {d}  (from {owner})" for d, owner in exc.conflicts.items())
        answer = QMessageBox.question(
            self,
            "Replace folders from other add-ons?",
            f"{exc.name} includes folders that currently belong to other add-ons:\n\n{folders}\n\n"
            f"Installing will replace them with the copies from {exc.name}. Continue?",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._install_one(exc.uid, exc.name, replace_conflicts=True)

    # --- uninstall / remove ---------------------------------------------------------------------

    def uninstall_selected(self) -> None:
        rows = [r for r in self.selected_rows() if can_uninstall(r)]
        if not rows:
            return
        listing = "\n".join(f"• {r.name}  ({', '.join(r.dirs)})" for r in rows)
        answer = QMessageBox.question(
            self,
            "Uninstall add-ons?",
            f"Delete these folders from the AddOns folder?\n\n{listing}\n\n"
            "Saved settings (SavedVariables) are not touched.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        make_ops = self._operations_factory()

        def job(progress: ProgressFn) -> list[Outcome]:
            ops = make_ops(progress)
            outcomes = []
            for row in rows:
                try:
                    if row.uid is not None:
                        outcomes.append(ops.uninstall(row.uid))
                    else:
                        outcomes.append(ops.uninstall_folder(row.dirs[0]))
                except AddonsLockedError:
                    raise
                except (OperationError, InstallError, OSError) as exc:
                    outcomes.append(Outcome(row.uid, row.name, False, str(exc)))
            return outcomes

        self._start_job(
            f"Uninstalling {_plural(len(rows), 'add-on')}…",
            job,
            lambda outcomes: self._show_outcomes(outcomes, "Uninstalled"),
        )

    def remove_selected_from_list(self) -> None:
        rows = [r for r in self.selected_rows() if can_remove_from_list(r)]
        if not rows:
            return
        make_ops = self._operations_factory()

        def job(progress: ProgressFn) -> list[Outcome]:
            ops = make_ops(progress)
            return [ops.remove_from_list(r.uid) for r in rows]

        self._start_job(
            "Removing from the list…",
            job,
            lambda outcomes: self._show_outcomes(outcomes, "Removed"),
        )

    # --- matches --------------------------------------------------------------------------------

    def review_matches(self) -> None:
        if self._busy:
            return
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

    # --- links / context menu -------------------------------------------------------------------

    def _open_page(self, row: AddonRow | None) -> None:
        if row is not None and row.info_url:
            open_esoui_page(row.info_url)

    def _show_context_menu(self, pos: QPoint) -> None:
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        row: AddonRow = index.data(ROW_ROLE)
        menu = QMenu(self)
        if can_install(row):
            menu.addAction(self.update_action)
        if can_uninstall(row):
            menu.addAction(self.uninstall_action)
        if can_remove_from_list(row):
            menu.addAction(self.remove_action)
        if not menu.isEmpty():
            menu.addSeparator()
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
