"""Application bootstrap."""

import sys

from PySide6.QtWidgets import QApplication, QLabel, QMainWindow

from pyminion import __version__


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"PyMinion {__version__}")
        self.resize(1000, 650)
        self.setCentralWidget(QLabel("No add-ons loaded yet."))


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("PyMinion")
    window = MainWindow()
    window.show()
    return app.exec()
