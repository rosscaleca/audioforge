"""Runs callbacks from background threads on the Tkinter main thread."""

import queue
from typing import Callable

_POLL_INTERVAL_MS = 50


class UiDispatcher:
    """Queue of UI callbacks, drained by the main thread.

    Background threads must not call Tkinter, and that includes after(): on
    Python 3.12 and earlier with Tcl/Tk 9, it silently drops the callback and
    can crash the process.
    """

    def __init__(self, root):
        self._root = root
        self._callbacks: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._poll()

    def call(self, callback: Callable[[], None]) -> None:
        """Schedule callback to run on the main thread. Callable from any thread."""
        self._callbacks.put(callback)

    def _poll(self) -> None:
        try:
            while True:
                try:
                    callback = self._callbacks.get_nowait()
                except queue.Empty:
                    break
                callback()
        finally:
            # Keep polling even if a callback raised
            self._root.after(_POLL_INTERVAL_MS, self._poll)
