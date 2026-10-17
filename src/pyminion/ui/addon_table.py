"""Table model for the main add-on list, plus its filter/sort proxy."""

from enum import IntEnum
from functools import cache
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
)
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap

from pyminion.core.inventory import AddonRow
from pyminion.core.updates import Status

ROW_ROLE = Qt.ItemDataRole.UserRole + 1
SORT_ROLE = Qt.ItemDataRole.UserRole + 2

_ModelIndex = QModelIndex | QPersistentModelIndex


class Column(IntEnum):
    NAME = 0
    STATUS = 1
    INSTALLED = 2
    LATEST = 3
    AUTHOR = 4
    TYPE = 5
    MODE = 6


_HEADERS = {
    Column.NAME: "Name",
    Column.STATUS: "Status",
    Column.INSTALLED: "Installed",
    Column.LATEST: "Latest",
    Column.AUTHOR: "Author",
    Column.TYPE: "Type",
    Column.MODE: "Mode",
}

MODE_LABELS = {"install": "Install updates", "download_only": "Download only", "watch": "Watch"}

# Mid-tone colors that stay readable on both light and dark backgrounds.
STATUS_COLORS = {
    Status.UPDATE_AVAILABLE: "#e69500",
    Status.VERSION_DIFFERS: "#c9a227",
    Status.NOT_DOWNLOADED: "#d08c2b",
    Status.UP_TO_DATE: "#3ba55c",
    Status.ROLLED_BACK: "#b5651d",
    Status.DOWNLOADED: "#2a9d8f",
    Status.NOT_INSTALLED: "#8e8e8e",
    Status.NOT_ON_ESOUI: "#d9534f",
    Status.NEEDS_MATCH: "#9b59b6",
    Status.UNMANAGED: "#5b7db1",
}
_STATUS_ORDER = {status: i for i, status in enumerate(Status)}
UPDATE_STATUSES = frozenset({Status.UPDATE_AVAILABLE, Status.VERSION_DIFFERS})


@cache
def status_icon(status: Status) -> QIcon:
    pixmap = QPixmap(12, 12)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(STATUS_COLORS[status]))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(1, 1, 10, 10)
    painter.end()
    return QIcon(pixmap)


class AddonTableModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self._rows: list[AddonRow] = []

    def set_rows(self, rows: list[AddonRow]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def rows(self) -> list[AddonRow]:
        return list(self._rows)

    def rowCount(self, parent: _ModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: _ModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(Column)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return _HEADERS[Column(section)]
        return None

    def data(self, index: _ModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        column = Column(index.column())
        match role:
            case Qt.ItemDataRole.DisplayRole:
                return _display(row, column)
            case Qt.ItemDataRole.DecorationRole if column is Column.STATUS:
                return status_icon(row.status)
            case Qt.ItemDataRole.FontRole if row.status in UPDATE_STATUSES:
                font = QFont()
                font.setBold(True)
                return font
            case Qt.ItemDataRole.ToolTipRole:
                return _tooltip(row)
            case _ if role == ROW_ROLE:
                return row
            case _ if role == SORT_ROLE:
                return _sort_key(row, column)
        return None


def _display(row: AddonRow, column: Column) -> str:
    match column:
        case Column.NAME:
            return row.name
        case Column.STATUS:
            return row.status.value
        case Column.INSTALLED:
            return row.installed_version or ("?" if row.dirs and row.uid else "")
        case Column.LATEST:
            return row.latest_version
        case Column.AUTHOR:
            return row.author
        case Column.TYPE:
            return "Library" if row.is_library else "Add-on"
        case Column.MODE:  # blank for the default, so the exceptions stand out
            return "" if row.mode == "install" else MODE_LABELS.get(row.mode, "")


def _tooltip(row: AddonRow) -> str:
    lines = [row.name]
    if row.dirs:
        lines.append("Folders: " + ", ".join(row.dirs))
    if row.status is Status.ROLLED_BACK:
        lines.append(f"Version {row.latest_version} was undone; the next release will be offered")
    if row.undo_version:
        lines.append(f"Undo would reinstall version {row.undo_version}")
    if row.info_url:
        lines.append("Double-click to open the ESOUI page")
    return "\n".join(lines)


def _sort_key(row: AddonRow, column: Column) -> Any:
    if column is Column.STATUS:
        return f"{_STATUS_ORDER[row.status]:02d}{row.name.casefold()}"
    return _display(row, column).casefold()


class AddonFilterProxy(QSortFilterProxyModel):
    def __init__(self) -> None:
        super().__init__()
        self.setSortRole(SORT_ROLE)
        self._text = ""
        self._show_libraries = True

    def set_filter_text(self, text: str) -> None:
        self.beginFilterChange()
        self._text = text.strip().casefold()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_show_libraries(self, show: bool) -> None:
        self.beginFilterChange()
        self._show_libraries = show
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(self, source_row: int, source_parent: _ModelIndex) -> bool:
        index = self.sourceModel().index(source_row, 0, source_parent)
        row: AddonRow = index.data(ROW_ROLE)
        if row.is_library and not self._show_libraries:
            return False
        if not self._text:
            return True
        haystack = " ".join((row.name, row.author, *row.dirs)).casefold()
        return self._text in haystack
