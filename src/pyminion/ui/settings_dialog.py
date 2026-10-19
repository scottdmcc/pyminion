"""Settings dialog."""

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from pyminion.settings import (
    MAX_VERSIONS_TO_KEEP,
    MIN_VERSIONS_TO_KEEP,
    Settings,
    Theme,
    TtcRegion,
)

_THEME_LABELS = {Theme.AUTO: "Match system", Theme.LIGHT: "Light", Theme.DARK: "Dark"}
_REGION_LABELS = {
    TtcRegion.US: "North America (NA)",
    TtcRegion.EU: "Europe (EU)",
    TtcRegion.BOTH: "Both",
}


class FolderField(QWidget):
    """Line edit plus a Browse… button that opens a folder picker."""

    def __init__(self, path: Path, dialog_title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dialog_title = dialog_title
        self.line_edit = QLineEdit(str(path))
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.line_edit, 1)
        layout.addWidget(browse)

    def path(self) -> Path:
        text = self.line_edit.text().strip()
        return Path(text).expanduser() if text else Path()

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, self._dialog_title, self.line_edit.text())
        if chosen:
            self.line_edit.setText(chosen)


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(600)

        self.rss_url = QLineEdit(settings.rss_url)
        self.rss_url.setPlaceholderText("https://www.esoui.com/…")
        self.rss_url.setToolTip("Your ESOUI favorites RSS feed. Used to import favorites.")

        self.addons_dir = FolderField(settings.addons_dir, "Choose the ESO AddOns folder")
        self.addons_dir.setToolTip("Where the game loads add-ons from.")
        self.archive_dir = FolderField(settings.archive_dir, "Choose the downloads folder")
        self.archive_dir.setToolTip(
            "Where downloaded add-on zips are kept. Must be separate from the AddOns folder."
        )

        self.versions_to_keep = QSpinBox()
        self.versions_to_keep.setRange(MIN_VERSIONS_TO_KEEP, MAX_VERSIONS_TO_KEEP)
        self.versions_to_keep.setValue(settings.versions_to_keep)
        self.versions_to_keep.setToolTip(
            "Downloaded versions kept per add-on, including the installed one. "
            "Older versions make Undo possible."
        )

        self.theme = _enum_combo(_THEME_LABELS, settings.theme)
        self.ttc_region = _enum_combo(_REGION_LABELS, settings.ttc_region)
        self.ttc_region.setToolTip(
            "Megaserver(s) to download Tamriel Trade Centre prices for. Used when the "
            "TamrielTradeCentre add-on is installed."
        )
        self.ttc_auto_update = QCheckBox("Update the price table once a day")
        self.ttc_auto_update.setChecked(settings.ttc_auto_update)
        self.ttc_auto_update.setToolTip(
            "Download the latest Tamriel Trade Centre prices after a refresh, at most once a day. "
            "File ▸ Update TTC Price Table works either way."
        )

        form = QFormLayout()
        form.addRow("RSS feed URL:", self.rss_url)
        form.addRow("AddOns folder:", self.addons_dir)
        form.addRow("Downloads folder:", self.archive_dir)
        form.addRow("Versions to keep:", self.versions_to_keep)
        form.addRow("Theme:", self.theme)
        form.addRow("TTC prices:", self.ttc_region)
        form.addRow("", self.ttc_auto_update)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def settings(self) -> Settings:
        return Settings(
            addons_dir=self.addons_dir.path(),
            archive_dir=self.archive_dir.path(),
            rss_url=self.rss_url.text().strip(),
            versions_to_keep=self.versions_to_keep.value(),
            # Qt stores combo data as plain str, so convert back to the enums.
            theme=Theme(self.theme.currentData()),
            ttc_region=TtcRegion(self.ttc_region.currentData()),
            ttc_auto_update=self.ttc_auto_update.isChecked(),
        )

    def accept(self) -> None:
        settings = self.settings()
        errors = settings.validate()
        if errors:
            QMessageBox.warning(self, "Invalid settings", "\n\n".join(errors))
            return
        if not settings.addons_dir.is_dir():
            answer = QMessageBox.question(
                self,
                "AddOns folder not found",
                f"The AddOns folder does not exist:\n\n{settings.addons_dir}\n\nSave anyway?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        super().accept()


def _enum_combo[E](labels: dict[E, str], current: E) -> QComboBox:
    combo = QComboBox()
    for value, label in labels.items():
        combo.addItem(label, value)
    combo.setCurrentIndex(combo.findData(current))
    return combo
