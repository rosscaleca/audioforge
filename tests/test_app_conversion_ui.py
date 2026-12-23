"""Tests that conversion results from the background thread reach the window."""

import threading
import time
import tkinter
from pathlib import Path

import pytest

from audioforge.core.ffmpeg import CancelledError


@pytest.fixture
def app(tmp_dir, monkeypatch):
    """A hidden app window with one file queued and dialogs recorded, not shown."""
    pytest.importorskip("customtkinter")
    import audioforge.app as app_module

    try:
        app = app_module.AudioForgeApp()
    except tkinter.TclError as e:
        if "display" not in str(e):
            raise
        pytest.skip(str(e))
    app.root.withdraw()

    source = tmp_dir / "chapter.mp3"
    source.write_bytes(b"\x00")
    app.file_panel.add_files([source])
    monkeypatch.setattr(app.settings_panel, "get_output_dir", lambda: tmp_dir)
    monkeypatch.setattr("audioforge.core.ffmpeg.find_ffmpeg", lambda: Path("ffmpeg"))

    app.dialogs = []
    for kind in ("showinfo", "showerror"):
        monkeypatch.setattr(
            app_module.messagebox,
            kind,
            lambda title, message, kind=kind: app.dialogs.append(
                (kind, _visible_button(app))
            ),
        )
    yield app
    app.root.destroy()


def _visible_button(app) -> str:
    return "Convert" if app._convert_btn.winfo_manager() else "Cancel"


def _status(app) -> str:
    return app.progress_panel._status_label.cget("text")


def _run_until(app, condition, timeout: float = 3.0) -> bool:
    """Run the real event loop until condition() is true or the timeout expires."""
    deadline = time.monotonic() + timeout
    result = False

    def check():
        nonlocal result
        result = condition()
        if result or time.monotonic() > deadline:
            app.root.quit()
        else:
            app.root.after(20, check)

    app.root.after(0, check)
    app.root.mainloop()
    return result


def _set_converter(monkeypatch, convert):
    monkeypatch.setattr("audioforge.core.converter.convert", convert)


def test_progress_is_shown_while_converting(app, monkeypatch):
    release = threading.Event()

    def convert(on_progress, on_status, **kwargs):
        on_status("Converting...")
        on_progress(40)
        release.wait(5)

    _set_converter(monkeypatch, convert)
    app._start_conversion()
    try:
        assert _run_until(app, lambda: _status(app) == "Converting...")
        assert app.progress_panel._progress_bar.get() == pytest.approx(0.4)
        assert _visible_button(app) == "Cancel"
    finally:
        release.set()
        _run_until(app, lambda: app.dialogs)


def test_success_shows_done_and_restores_convert_button(app, monkeypatch):
    _set_converter(monkeypatch, lambda **kwargs: None)

    app._start_conversion()

    assert _run_until(app, lambda: app.dialogs)
    # The button must already be back when the (blocking) dialog opens
    assert app.dialogs == [("showinfo", "Convert")]
    assert _status(app).startswith("Done: ")
    assert app.progress_panel._progress_bar.get() == 1


def test_window_is_redrawn_before_result_dialog(app, monkeypatch):
    """The dialog blocks redraws, so pending ones must finish before it opens."""
    events = []
    restore = app._restore_convert_btn

    def restore_and_watch_redraw():
        restore()
        # Tk redraws widgets in idle callbacks, which run in order
        app.root.after_idle(lambda: events.append("redrawn"))

    monkeypatch.setattr(app, "_restore_convert_btn", restore_and_watch_redraw)
    monkeypatch.setattr(
        "audioforge.app.messagebox.showinfo", lambda *args: events.append("dialog")
    )
    _set_converter(monkeypatch, lambda **kwargs: None)

    app._start_conversion()

    assert _run_until(app, lambda: "dialog" in events)
    assert events == ["redrawn", "dialog"]


def test_failure_shows_error_and_restores_convert_button(app, monkeypatch):
    def convert(**kwargs):
        raise RuntimeError("boom")

    _set_converter(monkeypatch, convert)

    app._start_conversion()

    assert _run_until(app, lambda: app.dialogs)
    assert app.dialogs == [("showerror", "Convert")]
    assert _status(app) == "Conversion failed"


def test_cancel_restores_convert_button(app, monkeypatch):
    def convert(cancel_event, **kwargs):
        cancel_event.wait(5)
        raise CancelledError("cancelled")

    _set_converter(monkeypatch, convert)
    app._start_conversion()
    assert _visible_button(app) == "Cancel"

    app._cancel_conversion()

    assert _run_until(app, lambda: _visible_button(app) == "Convert")
    assert _status(app) == "Cancelled"
    assert app.dialogs == []
