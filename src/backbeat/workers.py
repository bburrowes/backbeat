"""Running slow work off the window's thread."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any

from PySide6.QtCore import QThread, Signal


class Worker(QThread):
    """Runs a generator in a thread, and sends what it yields in batches.

    Batches keep the window responsive when thousands of results arrive.
    """

    results = Signal(list)
    failed = Signal(str)

    def __init__(self, work: Callable[[], Iterator[Any]], *, batch_seconds: float = 0.1) -> None:
        super().__init__()
        self._work = work
        self._batch_seconds = batch_seconds
        self._cancelled = False

    def cancel(self) -> None:
        """Stop soon. Work already running in other processes still finishes."""
        self._cancelled = True

    @property
    def cancelled(self) -> bool:
        """Whether ``cancel`` was called."""
        return self._cancelled

    def run(self) -> None:  # Runs in the thread.
        batch: list[Any] = []
        sent = time.monotonic()
        iterator = None
        try:
            iterator = self._work()
            for item in iterator:
                if self._cancelled:
                    break
                batch.append(item)
                if time.monotonic() - sent >= self._batch_seconds:
                    self.results.emit(batch)
                    batch, sent = [], time.monotonic()
            if batch and not self._cancelled:
                self.results.emit(batch)
        except Exception as error:  # Shown to the person instead of lost in a thread.
            self.failed.emit(f"{type(error).__name__}: {error}")
        finally:
            close = getattr(iterator, "close", None)
            if close is not None:
                close()
