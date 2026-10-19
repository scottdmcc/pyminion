"""Search the ESOUI catalog and add add-ons to the list (install, download only, or watch)."""

from collections.abc import Callable
from datetime import datetime
from enum import IntEnum, StrEnum
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
    QTimer,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from pyminion.db.repo import SEARCH_LIMIT, SearchHit
from pyminion.ui.addon_table import MODE_LABELS

ROW_ROLE = Qt.ItemDataRole.UserRole + 1
SORT_ROLE = Qt.ItemDataRole.UserRole + 2
SEARCH_DELAY_MS = 250

_ModelIndex = QModelIndex | QPersistentModelIndex

# search(text, category_id, libraries_only, hide_tracked) -> hits
SearchFn = Callable[[str, int | None, bool, bool], list[SearchHit]]


class SearchAction(StrEnum):
    INSTALL = "install"
    DOWNLOAD_ONLY = "download_only"
    WATCH = "watch"


class Column(IntEnum):
    NAME = 0
    AUTHOR = 1
    VERSION = 2
    UPDATED = 3
    DOWNLOADS = 4
    CATEGORY = 5
    IN_LIST = 6


_HEADERS = ["Name", "Author", "Version", "Updated", "Downloads", "Category", "In your list"]


def in_list_label(hit: SearchHit) -> str:
    if hit.installed:
        return "Installed"
    if hit.mode is None:
        return ""
    return "Not installed" if hit.mode == "install" else MODE_LABELS.get(hit.mode, "")


class SearchModel(QAbstractTableModel):
    def __init__(self, categories: dict[int, str]) -> None:
        super().__init__()
        self._hits: list[SearchHit] = []
        self._categories = categories

    def set_hits(self, hits: list[SearchHit]) -> None:
        self.beginResetModel()
        self._hits = list(hits)
        self.endResetModel()

    def rowCount(self, parent: _ModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._hits)

    def columnCount(self, parent: _ModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(Column)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return _HEADERS[section]
        return None

    def data(self, index: _ModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        hit = self._hits[index.row()]
        entry, column = hit.entry, Column(index.column())
        match role:
            case Qt.ItemDataRole.DisplayRole:
                match column:
                    case Column.NAME:
                        return entry.name
                    case Column.AUTHOR:
                        return entry.author
                    case Column.VERSION:
                        return entry.version
                    case Column.UPDATED:
                        return datetime.fromtimestamp(entry.date_ms / 1000).strftime("%Y-%m-%d")
                    case Column.DOWNLOADS:
                        return f"{entry.downloads:,}"
                    case Column.CATEGORY:
                        return self._categories.get(entry.category_id or -1, "")
                    case Column.IN_LIST:
                        return in_list_label(hit)
            case Qt.ItemDataRole.TextAlignmentRole if column is Column.DOWNLOADS:
                return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            case Qt.ItemDataRole.ToolTipRole:
                folders = ", ".join(entry.dirs) or "unknown"
                return f"{entry.name}\nFolders: {folders}\nDouble-click to open the ESOUI page"
            case _ if role == ROW_ROLE:
                return hit
            case _ if role == SORT_ROLE:
                match column:
                    case Column.UPDATED:
                        return entry.date_ms
                    case Column.DOWNLOADS:
                        return entry.downloads
                    case _:
                        return str(self.data(index)).casefold()
        return None


class SearchDialog(QDialog):
    """Pick add-ons from the catalog. On accept, `action` and `chosen()` say what to do; the main
    window carries it out (installs run as background jobs there)."""

    def __init__(
        self,
        search: SearchFn,
        categories: dict[int, str],
        open_page: Callable[[str], object],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Find Add-ons on ESOUI")
        self.resize(1000, 600)
        self._search = search
        self._open_page = open_page
        self.action: SearchAction | None = None

        self.query = QLineEdit()
        self.query.setPlaceholderText("Search by name or author")
        self.query.setClearButtonEnabled(True)
        self.category = QComboBox()
        self.category.addItem("All categories", None)
        for category_id, title in categories.items():
            self.category.addItem(title, category_id)
        self.libraries_only = QCheckBox("Libraries only")
        self.hide_tracked = QCheckBox("Hide add-ons in my list")
        filters = QHBoxLayout()
        filters.addWidget(self.query, 1)
        filters.addWidget(self.category)
        filters.addWidget(self.libraries_only)
        filters.addWidget(self.hide_tracked)

        self._model = SearchModel(categories)
        self._proxy = QSortFilterProxyModel()
        self._proxy.setSourceModel(self._model)
        self._proxy.setSortRole(SORT_ROLE)
        self.table = QTableView()
        self.table.setModel(self._proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(-1, Qt.SortOrder.AscendingOrder)  # keep relevance order
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(Column.NAME, QHeaderView.ResizeMode.Stretch)
        self.table.doubleClicked.connect(self._open_index)

        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.install_button = QPushButton("Install")
        self.install_button.setToolTip("Add to your list and install now")
        self.download_button = QPushButton("Download Only")
        self.download_button.setToolTip("Add to your list; keep the latest zip without installing")
        self.watch_button = QPushButton("Watch")
        self.watch_button.setToolTip("Add to your list; only show when updates come out")
        self.open_button = QPushButton("Open on ESOUI")
        close = QPushButton("Close")
        self.install_button.clicked.connect(lambda: self._choose(SearchAction.INSTALL))
        self.download_button.clicked.connect(lambda: self._choose(SearchAction.DOWNLOAD_ONLY))
        self.watch_button.clicked.connect(lambda: self._choose(SearchAction.WATCH))
        self.open_button.clicked.connect(self._open_selected)
        close.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addWidget(self.status, 1)
        for button in (
            self.open_button,
            self.watch_button,
            self.download_button,
            self.install_button,
            close,
        ):
            buttons.addWidget(button)

        layout = QVBoxLayout(self)
        layout.addLayout(filters)
        layout.addWidget(self.table, 1)
        layout.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(SEARCH_DELAY_MS)
        self._timer.timeout.connect(self.run_search)
        self.query.textChanged.connect(self._timer.start)
        self.category.currentIndexChanged.connect(self.run_search)
        self.libraries_only.toggled.connect(self.run_search)
        self.hide_tracked.toggled.connect(self.run_search)
        self.table.selectionModel().selectionChanged.connect(self._update_buttons)
        self.run_search()
        self.query.setFocus()

    def run_search(self) -> None:
        self._timer.stop()
        hits = self._search(
            self.query.text(),
            self.category.currentData(),
            self.libraries_only.isChecked(),
            self.hide_tracked.isChecked(),
        )
        more = len(hits) > SEARCH_LIMIT
        self._model.set_hits(hits[:SEARCH_LIMIT])
        unfiltered = not self.query.text().strip() and self.category.currentData() is None
        if not hits and unfiltered and not self.libraries_only.isChecked():
            self.status.setText("The ESOUI catalog hasn't been downloaded yet. Refresh first.")
        elif more:
            self.status.setText(f"Showing the first {SEARCH_LIMIT} matches. Type more to narrow.")
        else:
            self.status.setText(f"{len(hits)} match{'' if len(hits) == 1 else 'es'}")
        self._update_buttons()

    def chosen(self) -> list[SearchHit]:
        return [index.data(ROW_ROLE) for index in self.table.selectionModel().selectedRows()]

    def _update_buttons(self) -> None:
        chosen = self.chosen()
        self.install_button.setEnabled(any(not h.installed for h in chosen))
        self.download_button.setEnabled(bool(chosen))
        self.watch_button.setEnabled(bool(chosen))
        self.open_button.setEnabled(len(chosen) == 1)

    def _choose(self, action: SearchAction) -> None:
        if self.chosen():
            self.action = action
            self.accept()

    def _open_selected(self) -> None:
        chosen = self.chosen()
        if len(chosen) == 1:
            self._open_page(chosen[0].entry.info_url)

    def _open_index(self, index: QModelIndex) -> None:
        hit: SearchHit | None = index.data(ROW_ROLE)
        if hit is not None:
            self._open_page(hit.entry.info_url)
