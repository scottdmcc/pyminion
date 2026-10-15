"""Run blocking work (network, disk) on Qt's thread pool and deliver results on the UI thread."""

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

log = logging.getLogger(__name__)


class _Signals(QObject):
    finished = Signal(object)
    failed = Signal(str)


class _Job(QRunnable):
    def __init__(self, fn: Callable[[], Any], signals: _Signals) -> None:
        super().__init__()
        self._fn = fn
        self._signals = signals

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:
            log.exception("Background job failed")
            self._signals.failed.emit(str(exc) or type(exc).__name__)
        else:
            self._signals.finished.emit(result)


class BackgroundRunner(QObject):
    """Signals are created on the UI thread, so their slots run there (queued connections)."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = QThreadPool.globalInstance()
        self._active: set[_Signals] = set()  # keep signal objects alive until the job reports

    def run(
        self,
        fn: Callable[[], Any],
        on_done: Callable[[Any], None],
        on_error: Callable[[str], None],
    ) -> None:
        signals = _Signals()
        self._active.add(signals)
        signals.finished.connect(on_done)
        signals.failed.connect(on_error)
        signals.finished.connect(lambda _: self._active.discard(signals))
        signals.failed.connect(lambda _: self._active.discard(signals))
        self._pool.start(_Job(fn, signals))

    def wait(self, msecs: int = -1) -> bool:
        return self._pool.waitForDone(msecs)
