"""Run blocking work (network, disk) on Qt's thread pool and deliver results on the UI thread."""

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

log = logging.getLogger(__name__)

ProgressFn = Callable[[str], None]


class _Signals(QObject):
    finished = Signal(object)
    failed = Signal(object)  # the exception
    progress = Signal(str)


class _Job(QRunnable):
    def __init__(self, fn: Callable[[ProgressFn], Any], signals: _Signals) -> None:
        super().__init__()
        self._fn = fn
        self._signals = signals

    def run(self) -> None:
        try:
            result = self._fn(self._signals.progress.emit)
        except Exception as exc:
            log.info("Background job failed: %s", exc, exc_info=True)
            self._signals.failed.emit(exc)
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
        fn: Callable[[ProgressFn], Any],
        on_done: Callable[[Any], None],
        on_error: Callable[[Exception], None],
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        """Run `fn(progress)` in the background; `progress(message)` may be called from it."""
        signals = _Signals()
        self._active.add(signals)
        signals.finished.connect(on_done)
        signals.failed.connect(on_error)
        if on_progress is not None:
            signals.progress.connect(on_progress)
        signals.finished.connect(lambda _: self._active.discard(signals))
        signals.failed.connect(lambda _: self._active.discard(signals))
        self._pool.start(_Job(fn, signals))

    def wait(self, msecs: int = -1) -> bool:
        return self._pool.waitForDone(msecs)
