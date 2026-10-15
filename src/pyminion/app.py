"""Application bootstrap."""

import logging
import sqlite3
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from pyminion import __version__
from pyminion.db.connection import SchemaTooNewError, connect, migrate
from pyminion.db.repo import META_SETUP_COMPLETE, get_meta
from pyminion.paths import APP_NAME, database_path
from pyminion.settings import SettingsStore
from pyminion.ui.main_window import MainWindow
from pyminion.ui.theme import apply_theme, init_style


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    init_style(app)

    db_path = database_path()
    try:
        conn = connect(db_path)
        migrate(conn)
    except (sqlite3.Error, SchemaTooNewError) as exc:
        QMessageBox.critical(None, APP_NAME, f"Could not open the database at\n{db_path}\n\n{exc}")
        return 1

    try:
        settings_store = SettingsStore(conn)
        apply_theme(app, settings_store.load().theme)
        window = MainWindow(conn, settings_store, db_path)
        window.show()
        if get_meta(conn, META_SETUP_COMPLETE) is None:
            QTimer.singleShot(0, window.run_first_time_setup)
        else:
            QTimer.singleShot(0, window.refresh)
        status = app.exec()
        window.wait_for_background_jobs()
        return status
    finally:
        conn.close()
