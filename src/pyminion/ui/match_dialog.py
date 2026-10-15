"""Let the user pick the ESOUI add-on for folders that matched more than one."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from pyminion.db.repo import PendingMatch

UNMANAGED = 0  # combo data: leave the folder unmanaged
DECIDE_LATER = -1  # combo data: keep asking


def _plain_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


class MatchDialog(QDialog):
    def __init__(self, pending: list[PendingMatch], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Match folders to ESOUI")
        self.resize(760, 420)
        self._combos: dict[str, QComboBox] = {}

        intro = QLabel(
            "These folders could belong to more than one ESOUI add-on, for example an add-on "
            "and a patch for it. Choose which one is installed."
        )
        intro.setWordWrap(True)

        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        for row, match in enumerate(pending):
            folder = match.folder
            details = " · ".join(
                part
                for part in (folder.title, folder.author, folder.version and f"v{folder.version}")
                if part
            )
            info = QVBoxLayout()
            name = _plain_label(folder.dir_name)
            font = name.font()
            font.setBold(True)
            name.setFont(font)
            info.addWidget(name)
            info.addWidget(_plain_label(details))
            grid.addLayout(info, row, 0)

            combo = QComboBox()
            for entry in match.candidates:
                combo.addItem(f"{entry.name} — by {entry.author} — v{entry.version}", entry.uid)
            combo.addItem("Not on ESOUI (leave unmanaged)", UNMANAGED)
            combo.addItem("Decide later", DECIDE_LATER)
            grid.addWidget(combo, row, 1)
            self._combos[folder.dir_name] = combo

        container = QWidget()
        container.setLayout(grid)
        scroll = QScrollArea()
        scroll.setWidget(container)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(scroll, 1)
        layout.addWidget(buttons)

    def choices(self) -> dict[str, int | None]:
        """dir_name -> chosen uid, or None for unmanaged. Folders left for later are omitted."""
        result: dict[str, int | None] = {}
        for dir_name, combo in self._combos.items():
            value = combo.currentData()
            if value == DECIDE_LATER:
                continue
            result[dir_name] = None if value == UNMANAGED else value
        return result
