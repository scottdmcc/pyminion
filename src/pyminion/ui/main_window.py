"""Main application window."""

import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from PySide6.QtCore import QItemSelection, QItemSelectionModel, QPoint, Qt, QUrl
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QKeySequence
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
from pyminion.core.deps import MissingLibrary, broken_by_removal, catalog_provider
from pyminion.core.installer import AddonsLockedError
from pyminion.core.inventory import AddonRow, load_addon_rows, missing_libraries
from pyminion.core.operations import (
    FolderConflictError,
    Operations,
    Outcome,
    Target,
    UninstallReport,
)
from pyminion.core.pricetable import TTC_DIR, PriceTableResult, now_utc, price_table_due
from pyminion.core.refresh import RefreshReport, refresh
from pyminion.core.updates import Status
from pyminion.db.repo import (
    META_LAST_TTC_UPDATE,
    META_SETUP_COMPLETE,
    META_TTC_REGIONS,
    SearchHit,
    dir_display_names,
    get_meta,
    load_catalog,
    load_categories,
    load_dep_graph,
    pending_matches,
    resolve_match,
    search_catalog,
    set_meta,
    set_mode,
    sync_installed_versions,
    track,
)
from pyminion.net.http import is_allowed_url, make_client
from pyminion.paths import catalog_cache_path
from pyminion.settings import SettingsStore
from pyminion.ui.addon_table import (
    MODE_LABELS,
    ROW_ROLE,
    UPDATE_STATUSES,
    AddonFilterProxy,
    AddonTableModel,
    Column,
)
from pyminion.ui.deps_dialog import DependencyDialog
from pyminion.ui.match_dialog import MatchDialog
from pyminion.ui.search_dialog import SearchAction, SearchDialog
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


def can_undo(row: AddonRow) -> bool:
    return bool(row.undo_version)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _bullets(lines: list[str], limit: int = 12) -> str:
    shown = [f"• {line}" for line in lines[:limit]]
    if len(lines) > limit:
        shown.append(f"…and {len(lines) - limit} more")
    return "\n".join(shown)


def _row_key(row: AddonRow) -> tuple[int | None, str]:
    return (row.uid, "" if row.uid is not None else row.dirs[0])


def ask_choice(parent: QWidget, title: str, text: str, choices: list[str]) -> int | None:
    """A warning box with `choices` plus Cancel. Returns the chosen index, None for Cancel."""
    box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    buttons = [box.addButton(label, QMessageBox.ButtonRole.AcceptRole) for label in choices]
    box.setDefaultButton(buttons[0])
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.exec()
    clicked = box.clickedButton()
    return buttons.index(clicked) if clicked in buttons else None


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
        self._when_idle: list[Callable[[], object]] = []  # run in order once no job is running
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
        self.find_action = QAction("&Find Add-ons…", self)
        self.find_action.setShortcut(QKeySequence.StandardKey.Find)
        self.find_action.setToolTip("Search ESOUI for add-ons to install, download, or watch")
        self.find_action.triggered.connect(self.open_search)

        self.deps_action = QAction("&Dependencies…", self)
        self.deps_action.setToolTip(
            "Show what each add-on needs, where it comes from, and what uses each library"
        )
        self.deps_action.triggered.connect(lambda: self.show_dependencies())

        self.ttc_action = QAction("Update &TTC Price Table", self)
        self.ttc_action.setToolTip("Download the latest Tamriel Trade Centre prices now")
        self.ttc_action.triggered.connect(lambda: self.update_price_table())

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

        self.undo_action = QAction("Und&o Update…", self)
        self.undo_action.setToolTip(
            "Reinstall the previous saved version and skip the current one until a newer release"
        )
        self.undo_action.triggered.connect(self.undo_selected)

        self.mode_menu = QMenu("&Mode", self)
        self.mode_menu.setToolTip("What PyMinion does when an update comes out")
        self._mode_group = QActionGroup(self)
        self._mode_group.setExclusionPolicy(QActionGroup.ExclusionPolicy.ExclusiveOptional)
        self.mode_actions: dict[str, QAction] = {}
        mode_tips = {
            "install": "Offer updates to install (Update / Update All)",
            "download_only": "Download updates to the Downloads folder, but don't install them",
            "watch": "Only show when an update is available",
        }
        for mode, label in MODE_LABELS.items():
            action = QAction(label, self, checkable=True)
            action.setToolTip(mode_tips[mode])
            action.triggered.connect(lambda _checked, m=mode: self.set_selected_mode(m))
            self._mode_group.addAction(action)
            self.mode_menu.addAction(action)
            self.mode_actions[mode] = action
        self.mode_menu.setToolTipsVisible(True)

        self.show_downloads_action = QAction("Show &Downloaded Files", self)
        self.show_downloads_action.setToolTip("Open the folder with this add-on's saved zips")
        self.show_downloads_action.triggered.connect(self.show_downloads)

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
        file_menu.addAction(self.ttc_action)
        file_menu.addSeparator()
        file_menu.addAction(self.settings_action)
        file_menu.addSeparator()
        file_menu.addAction(self.quit_action)
        addon_menu = self.menuBar().addMenu("&Add-ons")
        addon_menu.addAction(self.find_action)
        addon_menu.addSeparator()
        for action in (
            self.update_action,
            self.update_all_action,
            self.undo_action,
            self.uninstall_action,
            self.remove_action,
        ):
            addon_menu.addAction(action)
        addon_menu.addSeparator()
        addon_menu.addMenu(self.mode_menu)
        addon_menu.addAction(self.show_downloads_action)
        addon_menu.addAction(self.deps_action)
        self.menuBar().addMenu("&Help").addAction(self.about_action)

    def _build_toolbar(self) -> None:
        toolbar = self.addToolBar("Main")
        toolbar.setMovable(False)
        toolbar.addAction(self.refresh_action)
        toolbar.addAction(self.find_action)
        toolbar.addSeparator()
        toolbar.addAction(self.update_action)
        toolbar.addAction(self.update_all_action)
        toolbar.addAction(self.undo_action)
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

        self.deps_banner = QFrame()
        self.deps_banner.setFrameShape(QFrame.Shape.StyledPanel)
        self.deps_banner_label = QLabel()
        self.deps_banner_label.setTextFormat(Qt.TextFormat.PlainText)
        self.deps_banner_label.setWordWrap(True)
        install_libs = QPushButton("Install Libraries…")
        install_libs.clicked.connect(self.install_missing_libraries)
        deps_layout = QHBoxLayout(self.deps_banner)
        deps_layout.addWidget(self.deps_banner_label, 1)
        deps_layout.addWidget(install_libs)
        self.deps_banner.hide()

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
        layout.addWidget(self.deps_banner)
        layout.addWidget(self.table)
        return central

    # --- data -----------------------------------------------------------------------------------

    def reload_rows(self) -> None:
        keep_selected = {_row_key(r) for r in self.selected_rows()}
        rows = load_addon_rows(self._conn)
        self._model.set_rows(rows)
        if keep_selected:
            self._select(keep_selected)
        self._update_summary(rows)
        needs_match = sum(r.status is Status.NEEDS_MATCH for r in rows)
        self.match_banner.setVisible(needs_match > 0)
        self.match_banner_label.setText(
            f"{_plural(needs_match, 'folder')} could belong to more than one ESOUI add-on. "
            "Choose the right one so PyMinion can track updates."
        )
        self._missing = [m for m in missing_libraries(self._conn) if m.entry is not None]
        self.deps_banner.setVisible(bool(self._missing))
        if len(self._missing) == 1:
            lib = self._missing[0]
            self.deps_banner_label.setText(
                f"{', '.join(lib.needed_by)} needs {lib.name}, which isn't installed."
            )
        else:
            self.deps_banner_label.setText(
                f"{len(self._missing)} libraries your add-ons need aren't installed: "
                + ", ".join(m.name for m in self._missing)
            )
        self._update_actions()

    def _select(self, keys: set[tuple[int | None, str]]) -> None:
        proxy = self.table.model()
        selection = QItemSelection()
        for i in range(proxy.rowCount()):
            index = proxy.index(i, 0)
            if _row_key(index.data(ROW_ROLE)) in keys:
                selection.select(index, proxy.index(i, proxy.columnCount() - 1))
        self.table.selectionModel().select(
            selection, QItemSelectionModel.SelectionFlag.ClearAndSelect
        )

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
        self.find_action.setEnabled(idle)
        self.ttc_action.setEnabled(idle and self._ttc_installed())
        self.update_action.setEnabled(idle and bool(installable))
        only_new = installable and all(r.status is Status.NOT_INSTALLED for r in installable)
        self.update_action.setText("&Install" if only_new else "&Update")
        updatable = len(self._updatable_rows())
        self.update_all_action.setEnabled(idle and updatable > 0)
        self.update_all_action.setText(f"Update &All ({updatable})" if updatable else "Update &All")
        self.uninstall_action.setEnabled(idle and any(can_uninstall(r) for r in selected))
        self.remove_action.setEnabled(idle and any(can_remove_from_list(r) for r in selected))
        self.undo_action.setEnabled(idle and any(can_undo(r) for r in selected))
        tracked = [r for r in selected if r.uid is not None]
        self.mode_menu.setEnabled(idle and bool(tracked))
        modes = {r.mode for r in tracked}
        for mode, action in self.mode_actions.items():
            action.setChecked(modes == {mode})
        self.show_downloads_action.setEnabled(any(r.has_archive for r in selected))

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
            self._run_queued()

        def failed(exc: Exception) -> None:
            self._set_busy(False)
            self.statusBar().clearMessage()
            self.reload_rows()  # a failed job may still have changed something
            (on_error or self._show_error)(exc)
            self._run_queued()

        self._runner.run(fn, done, failed, self.statusBar().showMessage)
        return True

    def run_when_idle(self, task: Callable[[], object]) -> None:
        """Run `task` now if no job is running, otherwise after the running job (and anything it
        starts) has finished."""
        self._when_idle.append(task)
        self._run_queued()

    def _run_queued(self) -> None:
        while self._when_idle and not self._busy:
            self._when_idle.pop(0)()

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
        self._report_outcomes(outcomes, verb)
        missing = [m for o in outcomes for m in o.missing]
        if missing:
            self._offer_missing(missing)
        # Installing TTC replaces its folder, which removes the price table it doesn't ship.
        ttc = {r.uid for r in self._model.rows() if r.installed and TTC_DIR in r.dirs}
        if verb in ("Installed", "Updated", "Rolled back") and any(
            o.ok and o.uid in ttc for o in outcomes
        ):
            self.run_when_idle(lambda: self.update_price_table(automatic=True, force=True))

    def _report_outcomes(self, outcomes: list[Outcome], verb: str) -> None:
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
        settings = self._settings_store.load()

        def job(_progress: ProgressFn) -> RefreshReport:
            return refresh(
                self._db_path,
                settings.addons_dir,
                catalog_cache_path(),
                self._client_factory,
                rss_url=settings.rss_url,
            )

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
            message = f"Checked ESOUI at {datetime.now().strftime('%H:%M')}."
            if report.favorites_added:
                added = _plural(report.favorites_added, "favorite")
                message += f" Added {added} from your RSS feed."
            if report.rss_error:
                message += f" Could not read your favorites feed ({report.rss_error})."
            self.statusBar().showMessage(message)
        self.download_pending()
        self.run_when_idle(lambda: self.update_price_table(automatic=True))

    # --- install / update -----------------------------------------------------------------------

    def update_selected(self) -> None:
        self._install([r for r in self.selected_rows() if can_install(r)])

    def update_all(self) -> None:
        self._install(self._updatable_rows())

    def _install(self, rows: list[AddonRow]) -> None:
        self._install_uids([(r.uid, r.name) for r in rows if r.uid is not None], "Updated")

    def _install_uids(self, items: list[tuple[int, str]], verb: str) -> None:
        if len(items) == 1:
            self._install_one(items[0][0], items[0][1], replace_conflicts=False)
        elif items:
            uids = [uid for uid, _name in items]
            make_ops = self._operations_factory()
            self._start_job(
                f"{'Updating' if verb == 'Updated' else 'Installing'} "
                f"{_plural(len(items), 'add-on')}…",
                lambda progress: make_ops(progress).update_many(uids),
                lambda outcomes: self._show_outcomes(outcomes, verb),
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
        listing = _bullets([f"{r.name}  ({', '.join(r.dirs)})" for r in rows])
        text = (
            f"Delete these folders from the AddOns folder?\n\n{listing}\n\n"
            "Saved settings (SavedVariables) are not touched."
        )
        removed = {d for r in rows for d in r.dirs}
        broken = broken_by_removal(load_dep_graph(self._conn), removed)
        install_first: list[int] = []
        if broken:
            names = dir_display_names(self._conn)
            catalog = load_catalog(self._conn).values()
            lines: dict[str, None] = {}
            fixes: dict[int, str] = {}
            for b in broken:
                who = names.get(b.requirement.top_dir, b.requirement.top_dir)
                line = f"{who} needs {b.requirement.name}"
                if b.embedded_only:
                    where = sorted({names.get(p.top_dir, p.top_dir) for p in b.removed_providers})
                    line += f" (bundled in {', '.join(where)})"
                    entry = catalog_provider(catalog, b.requirement.name)
                    if entry is not None and not set(entry.dirs) & removed:
                        fixes[entry.uid] = entry.name
                lines[line] = None
            text += "\n\nThese add-ons need libraries that would be removed:\n" + _bullets(
                list(lines)
            )
            if fixes:
                choice = ask_choice(
                    self,
                    "Uninstall add-ons?",
                    f"{text}\n\nInstall {', '.join(fixes.values())} from ESOUI first, so they "
                    "keep working?",
                    ["Install Library, Then Uninstall", "Uninstall Anyway"],
                )
                if choice is None:
                    return
                install_first = list(fixes) if choice == 0 else []
            elif not self._confirm("Uninstall add-ons?", f"{text}\n\nUninstall anyway?"):
                return
        elif not self._confirm("Uninstall add-ons?", text):
            return
        self._run_uninstall([Target(r.uid, r.name, r.dirs) for r in rows], install_first)

    def _confirm(self, title: str, text: str) -> bool:
        return QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes

    def _run_uninstall(self, targets: list[Target], install_first: list[int]) -> None:
        make_ops = self._operations_factory()
        self._start_job(
            f"Uninstalling {_plural(len(targets), 'add-on')}…",
            lambda progress: make_ops(progress).uninstall_many(
                targets, install_first=install_first
            ),
            self._on_uninstall_done,
        )

    def _on_uninstall_done(self, report: UninstallReport) -> None:
        self._show_outcomes(report.outcomes, "Uninstalled")
        if report.orphans and self._confirm(
            "Remove unused libraries?",
            "No remaining add-on uses these libraries:\n\n"
            + _bullets([t.name for t in report.orphans])
            + "\n\nUninstall them too?",
        ):
            self._run_uninstall(report.orphans, [])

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

    # --- undo -----------------------------------------------------------------------------------

    def undo_selected(self) -> None:
        rows = [r for r in self.selected_rows() if can_undo(r)]
        if not rows:
            return
        listing = _bullets(
            [f"{r.name}: {r.installed_version or '?'} → {r.undo_version}" for r in rows]
        )
        if not self._confirm(
            "Undo update?",
            f"Reinstall the previous saved version?\n\n{listing}\n\n"
            "The current version will be skipped; PyMinion will offer the next release.",
        ):
            return
        uids = [r.uid for r in rows]
        make_ops = self._operations_factory()
        self._start_job(
            "Rolling back…",
            lambda progress: make_ops(progress).undo_many(uids),
            lambda outcomes: self._show_outcomes(outcomes, "Rolled back"),
        )

    # --- modes, downloads -----------------------------------------------------------------------

    def set_selected_mode(self, mode: str) -> None:
        rows = [r for r in self.selected_rows() if r.uid is not None]
        if self._busy or not rows:
            return
        for row in rows:
            set_mode(self._conn, row.uid, mode)
        self.reload_rows()
        self.download_pending()

    def download_pending(self) -> bool:
        """Download the latest release of download-only add-ons that don't have it yet."""
        uids = [
            r.uid
            for r in self._model.rows()
            if r.uid is not None and r.status is Status.NOT_DOWNLOADED
        ]
        if not uids:
            return False
        make_ops = self._operations_factory()
        return self._start_job(
            f"Downloading {_plural(len(uids), 'add-on')}…",
            lambda progress: make_ops(progress).download_many(uids),
            lambda outcomes: self._show_outcomes(outcomes, "Downloaded"),
        )

    def show_downloads(self) -> None:
        row = next((r for r in self.selected_rows() if r.has_archive), None)
        if row is None:
            return
        folder = self._settings_store.load().archive_dir / str(row.uid)
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # --- missing libraries ----------------------------------------------------------------------

    def install_missing_libraries(self) -> None:
        self._offer_missing(missing_libraries(self._conn))

    def _offer_missing(self, missing: list[MissingLibrary]) -> None:
        if self._busy:
            return
        merged: dict[str, MissingLibrary] = {}
        for lib in missing:
            key = lib.name.casefold()
            if key in merged:
                needed_by = tuple(dict.fromkeys(merged[key].needed_by + lib.needed_by))
                lib = MissingLibrary(merged[key].name, needed_by, merged[key].entry or lib.entry)
            merged[key] = lib
        installable = [m for m in merged.values() if m.entry is not None]
        unknown = [m.name for m in merged.values() if m.entry is None]
        if not installable:
            return
        text = "These libraries are needed but not installed:\n\n" + _bullets(
            [f"{m.entry.name} — needed by {', '.join(m.needed_by)}" for m in installable]
        )
        if unknown:
            text += f"\n\nNot found on ESOUI (install these yourself): {', '.join(unknown)}"
        if not self._confirm("Install missing libraries?", f"{text}\n\nInstall them now?"):
            return
        uids = list(dict.fromkeys(m.entry.uid for m in installable))
        make_ops = self._operations_factory()
        self._start_job(
            f"Installing {_plural(len(uids), 'library')}…",
            lambda progress: make_ops(progress).update_many(uids, source="dependency"),
            lambda outcomes: self._show_outcomes(outcomes, "Installed"),
        )

    # --- search ---------------------------------------------------------------------------------

    def open_search(self) -> None:
        if self._busy:
            return

        def search(text: str, category: int | None, libraries: bool, hide: bool):
            return search_catalog(
                self._conn, text, category_id=category, libraries_only=libraries, hide_tracked=hide
            )

        dialog = SearchDialog(search, load_categories(self._conn), open_esoui_page, self)
        if dialog.exec() and dialog.action is not None:
            self.add_from_search(dialog.action, dialog.chosen())

    def add_from_search(self, action: SearchAction, hits: list[SearchHit]) -> None:
        """Track the chosen add-ons with the mode for `action`; install or download them."""
        if self._busy or not hits:
            return
        track(self._conn, [h.entry.uid for h in hits], action.value, "search")
        self.reload_rows()
        self._select({(h.entry.uid, "") for h in hits})
        if action is SearchAction.INSTALL:
            self._install_uids(
                [(h.entry.uid, h.entry.name) for h in hits if not h.installed], "Installed"
            )
        elif action is SearchAction.DOWNLOAD_ONLY:
            self.download_pending()
        else:
            self.statusBar().showMessage(
                f"Watching {_plural(len(hits), 'add-on')}; updates will show in the list."
            )

    # --- dependencies ----------------------------------------------------------------------------

    def show_dependencies(self, focus_dirs: tuple[str, ...] = ()) -> None:
        dialog = DependencyDialog(
            load_dep_graph(self._conn), dir_display_names(self._conn), self, focus_dirs
        )
        dialog.exec()

    # --- TTC price table -------------------------------------------------------------------------

    def _ttc_installed(self) -> bool:
        return any(TTC_DIR in r.dirs and r.installed for r in self._model.rows())

    def update_price_table(self, *, automatic: bool = False, force: bool = False) -> bool:
        """Download the TTC price table. Automatic updates happen at most once a day (unless
        `force`), only if enabled in Settings, and report problems in the status bar only."""
        settings = self._settings_store.load()
        regions = settings.ttc_region.regions
        if not self._ttc_installed():
            if not automatic:
                QMessageBox.information(
                    self, "TTC not installed", "The TamrielTradeCentre add-on isn't installed."
                )
            return False
        if automatic and not settings.ttc_auto_update:
            return False
        last = get_meta(self._conn, META_LAST_TTC_UPDATE)
        last_regions = get_meta(self._conn, META_TTC_REGIONS)
        if automatic and not force and not price_table_due(last, last_regions, regions, now_utc()):
            return False
        make_ops = self._operations_factory()

        def on_error(exc: Exception) -> None:
            if automatic:
                self.statusBar().showMessage(f"Could not update the TTC price table: {exc}")
            else:
                self._show_error(exc)

        return self._start_job(
            "Downloading the Tamriel Trade Centre price table…",
            lambda progress: make_ops(progress).update_price_table(regions),
            self._on_price_table_done,
            on_error,
        )

    def _on_price_table_done(self, result: PriceTableResult) -> None:
        names = {"us": "NA", "eu": "EU"}
        regions = " and ".join(names[r] for r in result.regions)
        self.statusBar().showMessage(
            f"Updated the TTC price table ({regions}) at {datetime.now().strftime('%H:%M')}."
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
        if can_undo(row):
            menu.addAction(self.undo_action)
        if can_uninstall(row):
            menu.addAction(self.uninstall_action)
        if can_remove_from_list(row):
            menu.addAction(self.remove_action)
        if row.uid is not None:
            menu.addSeparator()
            menu.addMenu(self.mode_menu)
        if row.has_archive:
            menu.addAction(self.show_downloads_action)
        if row.installed:
            menu.addAction("Show Dependencies…").triggered.connect(
                lambda: self.show_dependencies(row.dirs)
            )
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
