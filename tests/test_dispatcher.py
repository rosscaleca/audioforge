"""Unit tests for UiDispatcher. No display needed."""

import pytest

from audioforge.ui.dispatcher import UiDispatcher


class FakeRoot:
    """Stands in for a Tk root: tick() fires whatever after() scheduled."""

    def __init__(self):
        self._scheduled = []

    def after(self, ms, callback):
        self._scheduled.append(callback)

    def tick(self):
        scheduled, self._scheduled = self._scheduled, []
        for callback in scheduled:
            callback()


def test_callbacks_wait_for_the_main_thread_and_run_in_order():
    root = FakeRoot()
    dispatcher = UiDispatcher(root)
    calls = []

    dispatcher.call(lambda: calls.append(1))
    dispatcher.call(lambda: calls.append(2))
    assert calls == []

    root.tick()
    assert calls == [1, 2]


def test_failing_callback_does_not_stop_later_ones():
    root = FakeRoot()
    dispatcher = UiDispatcher(root)
    calls = []

    def fail():
        raise ValueError("boom")

    dispatcher.call(fail)
    dispatcher.call(lambda: calls.append("later"))

    with pytest.raises(ValueError):
        root.tick()
    root.tick()
    assert calls == ["later"]
