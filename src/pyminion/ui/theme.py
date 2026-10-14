"""Light / dark / follow-the-OS theming."""

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from pyminion.settings import Theme

_COLOR_SCHEMES = {
    Theme.AUTO: Qt.ColorScheme.Unknown,  # Unknown = follow the OS
    Theme.LIGHT: Qt.ColorScheme.Light,
    Theme.DARK: Qt.ColorScheme.Dark,
}


def init_style(app: QApplication) -> None:
    # The native macOS style follows the color scheme. The default Windows 10 and many Linux styles
    # don't, so use Fusion, which does, everywhere else.
    if sys.platform != "darwin":
        app.setStyle("Fusion")


def apply_theme(app: QApplication, theme: Theme) -> None:
    app.styleHints().setColorScheme(_COLOR_SCHEMES[theme])
