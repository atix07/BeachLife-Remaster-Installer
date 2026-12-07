"""PLAY and UPDATE's "Play 1.x" (Task 12): the window asks `launch.check`,
starts the game with `launch.start` on the worker thread, closes after a
start, and stays open (saying why) after a block, a stop or an error.

`launch.check` / `launch.start` are recording stand-ins: the real game is
never started. Skipped where Tk cannot open a display.
"""
import threading
import time
import types
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")       # no tkinter in the Linux test Python

from installer import gui, launch, wine
from tkinter import messagebox
from installer import gui_widgets as W
from tests.test_gui_states import (TARGET, dock, main, outdated,     # noqa: F401
                                   platform, ready, settle, views, make)


class Launch:
    """`launch.check` / `launch.start`, recorded."""

    def __init__(self):
        self.checks, self.starts = [], []
        self.check_result = launch.Ready(Path(TARGET), None, None)
        self.start_result = launch.Started(None)
        self.start_raises = None
        self.gate = None
        self.title_while_starting = None
        self.win = None

    def check(self, game_dir):
        self.checks.append((str(game_dir), threading.current_thread()))
        return self.check_result

    def start(self, rdy, log, **kw):
        self.starts.append((rdy, threading.current_thread()))
        if self.gate is not None:
            assert self.gate.wait(5)
        if self.start_raises is not None:
            raise self.start_raises
        return self.start_result


@pytest.fixture
def fake(monkeypatch):
    rec = Launch()
    monkeypatch.setattr(launch, "check", rec.check)
    monkeypatch.setattr(launch, "start", rec.start)
    return rec


def wait_until(win, cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        win.process_messages()
        if cond():
            return True
        time.sleep(0.01)
    return False


def window(make, views, fake, view=None):
    views[TARGET] = view or ready()
    win = make(TARGET)
    fake.win = win
    return win


def test_play_checks_then_starts_on_the_worker_and_closes(make, views, fake):
    win = window(make, views, fake)
    fake.gate = threading.Event()
    win.named["main"].invoke()
    assert wait_until(win, lambda: fake.starts)
    # while it starts, the dock says so and the button is gone
    assert dock(win)[0] == "Starting Beach Life…"
    assert win.main_spec is None
    assert win.canvas.find_withtag("main") == () or "main" not in win.named
    assert fake.checks[0][0] == TARGET
    me = threading.current_thread()
    assert fake.checks[0][1] is not me and fake.starts[0][1] is not me
    assert fake.starts[0][0] is fake.check_result
    assert win.root.winfo_exists()
    fake.gate.set()
    assert wait_until(win, lambda: not win.root.winfo_exists())


def test_the_old_version_link_does_the_same(make, views, fake):
    win = window(make, views, fake, outdated())
    win.named["play-old"].invoke()
    assert wait_until(win, lambda: not win.root.winfo_exists())
    assert len(fake.checks) == 1 and len(fake.starts) == 1


def test_stopped_turns_the_dock_red_and_opens_details_with_the_tail(
        make, views, fake, tmp_path):
    fake.start_result = launch.Stopped(3, tmp_path / "wine.log",
                                       ["wine: bad thing", "err: boom"], False)
    win = window(make, views, fake)
    win.named["main"].invoke()
    assert wait_until(win, lambda: win.details_open)
    assert win.root.winfo_exists()
    assert dock(win)[0] == "The game stopped right away (exit code 3)."
    assert win.dock_dot.colour == W.RED
    assert win.canvas.itemcget(win.dock_title_id, "fill") == W.RED
    assert "wine: bad thing" in win.log_lines and "err: boom" in win.log_lines
    assert main(win) == ("PLAY", True)       # try again


def test_blocked_shows_its_detail_and_keeps_the_window(make, views, fake):
    fake.check_result = launch.Blocked("no-wine", "Wine 10.0 or newer is needed.")
    win = window(make, views, fake)
    win.named["main"].invoke()
    assert wait_until(win, lambda: dock(win)[0] == "Wine 10.0 or newer is needed.")
    assert fake.starts == []
    assert win.root.winfo_exists()
    assert win.dock_dot.colour != W.GREEN
    assert main(win) == ("PLAY", True)


def test_the_game_already_running_refuses_play(make, views, fake):
    fake.check_result = launch.Blocked("running", "Beach Life is already running.")
    win = window(make, views, fake)
    win.named["main"].invoke()
    assert wait_until(win, lambda: dock(win)[0] == "Beach Life is already running.")
    assert fake.starts == [] and win.root.winfo_exists()
    # it can be asked again once the game is closed
    fake.check_result = launch.Ready(Path(TARGET), None, None)
    win.named["main"].invoke()
    assert wait_until(win, lambda: not win.root.winfo_exists())


@pytest.mark.parametrize("exc,detail", [
    (OSError("access denied"), "Access denied."),
    (wine.WineError("no prefix"), "No prefix.")])
def test_a_start_that_raises_is_a_red_dock_and_details(make, views, fake, exc,
                                                       detail):
    fake.start_raises = exc
    win = window(make, views, fake)
    win.named["main"].invoke()
    assert wait_until(win, lambda: win.details_open)
    assert win.root.winfo_exists()
    assert dock(win) == ("Could not start the game", detail)
    assert win.dock_dot.colour == W.RED
    assert any(str(exc) in line for line in win.log_lines)
    assert main(win) == ("PLAY", True)       # try again


def test_a_second_click_while_starting_is_ignored(make, views, fake):
    win = window(make, views, fake)
    fake.gate = threading.Event()
    win.play()
    assert wait_until(win, lambda: fake.starts)
    win.play()
    fake.gate.set()
    assert wait_until(win, lambda: not win.root.winfo_exists())
    assert len(fake.checks) == 1 and len(fake.starts) == 1


@pytest.mark.parametrize("kind", ["repair", "update", "uninstall", "apply",
                                  "apply-reinstall", "install"])
def test_no_run_starts_while_the_game_is_starting(make, views, fake,
                                                  monkeypatch, kind):
    """M9: Game files stays reachable during "Starting Beach Life…"; a
    Repair must not start beside the game start (on Linux that can last a
    minute)."""
    win = window(make, views, fake)
    checked = []
    monkeypatch.setattr(gui.launcher_state, "check_run",
                        lambda *a, **k: checked.append(a))
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **k: True)
    win.can_restore = True
    fake.gate = threading.Event()
    win.play()
    assert wait_until(win, lambda: fake.starts)
    win.run(kind, gui.steps.Options())
    time.sleep(0.1)
    win.process_messages()
    assert checked == [] and not win.busy and not win.prechecking
    fake.gate.set()
    assert wait_until(win, lambda: not win.root.winfo_exists())


def test_closing_while_the_game_starts_is_refused(make, views, fake):
    """Task 12's minor: closing mid-start still started the game, with no
    window to say what came of it."""
    win = window(make, views, fake)
    fake.gate = threading.Event()
    bells = []
    win.root.bell = lambda *a: bells.append(1)
    win.play()
    assert wait_until(win, lambda: fake.starts)
    win.on_close()
    assert win.root.winfo_exists() and bells == [1]
    fake.gate.set()
    assert wait_until(win, lambda: not win.root.winfo_exists())


def test_a_refresh_while_starting_does_not_redraw_the_old_dock(make, views, fake):
    win = window(make, views, fake)
    fake.gate = threading.Event()
    win.play()
    assert wait_until(win, lambda: fake.starts)
    win._show_state()
    assert dock(win)[0] == "Starting Beach Life…"
    fake.gate.set()
    assert wait_until(win, lambda: not win.root.winfo_exists())


# --- Linux (stage 4, Task 5) --------------------------------------------------

@pytest.fixture
def on_linux(platform, views, monkeypatch):
    """Linux: classify takes the window's probe too."""
    platform.NAME = "linux"
    platform.screen_size = lambda: (1920, 1080)
    monkeypatch.setattr(gui.launcher_state, "classify",
                        lambda game_dir, wine_probe=None:
                        views.get(str(game_dir)))
    return platform


def test_linux_play_shows_starting_and_refuses_close(make, views, fake,
                                                     on_linux):
    win = window(make, views, fake)
    fake.gate = threading.Event()
    win.named["main"].invoke()
    assert wait_until(win, lambda: fake.starts)
    assert dock(win)[0] == "Starting Beach Life…"
    # an indeterminate bar, moving, and the window will not close
    assert win.bar is not None and win.bar.moving
    win.on_close()
    assert win.root.winfo_exists()
    # a redraw while it starts keeps the bar
    win._redraw()
    assert win.bar is not None and win.bar.moving
    old = win.bar
    fake.gate.set()
    assert wait_until(win, lambda: not win.root.winfo_exists())
    assert not old.moving


def test_the_bar_stops_when_the_play_ends_without_a_start(make, views, fake,
                                                          on_linux, tmp_path):
    fake.start_result = launch.Stopped(3, tmp_path / "wine.log", ["x"], False)
    win = window(make, views, fake)
    win.named["main"].invoke()
    assert wait_until(win, lambda: win.details_open)
    assert win.bar is None


def test_windows_play_has_no_bar(make, views, fake):
    win = window(make, views, fake)
    fake.gate = threading.Event()
    win.named["main"].invoke()
    assert wait_until(win, lambda: fake.starts)
    assert win.bar is None
    fake.gate.set()
    assert wait_until(win, lambda: not win.root.winfo_exists())


def test_a_system_wine_that_stops_offers_the_download(make, views, fake,
                                                      on_linux, monkeypatch,
                                                      tmp_path):
    from installer import cli
    monkeypatch.setattr(cli, "_download_offer", lambda window=False: "Get Wine 11.0 (70 MB).")
    fake.start_result = launch.Stopped(3, tmp_path / "wine.log", ["boom"], True)
    win = window(make, views, fake)
    win.named["main"].invoke()
    assert wait_until(win, lambda: win.details_open)
    assert dock(win) == ("The game stopped right away (exit code 3).",
                         "Get Wine 11.0 (70 MB).")
    assert main(win) == ("DOWNLOAD WINE", True)
    assert "Get Wine 11.0 (70 MB)." in win.log_lines


def test_our_own_wine_that_stops_offers_nothing(make, views, fake, on_linux,
                                                monkeypatch, tmp_path):
    from installer import cli
    monkeypatch.setattr(cli, "_download_offer", lambda window=False: "Get Wine.")
    fake.start_result = launch.Stopped(3, tmp_path / "wine.log", ["boom"], False)
    win = window(make, views, fake)
    win.named["main"].invoke()
    assert wait_until(win, lambda: win.details_open)
    assert main(win) == ("PLAY", True)
    assert dock(win)[1] == ""


def test_the_window_words_the_download_offer_for_its_button(monkeypatch):
    from installer import cli
    monkeypatch.setattr(wine, "load_pinned", lambda: types.SimpleNamespace(
        version="11.0", size=70 << 20))
    assert cli._download_offer(window=True) == (
        "Download Wine 11.0 (70 MB) with the button below, or install Wine "
        "10.0 or newer from your distribution.")
    assert cli._download_offer() == (
        "Run again with --get-wine to download Wine 11.0 (70 MB), or install "
        "Wine 10.0 or newer from your distribution.")


PREFIX_FAILED = wine.WineError(
    "could not create the Wine prefix (exit 1):\nwine: chdir to /d/prefix : "
    "No such file or directory\nwine: second line")


def _system_ready(source="system"):
    return launch.Ready(Path(TARGET), wine.Wine(("wine",), (11, 0), source),
                        None)


def test_a_prefix_failure_with_a_system_wine_offers_the_download(
        make, views, fake, on_linux, monkeypatch):
    """I1: the dock says the error's first line as a sentence, Details holds
    the whole of it, and DOWNLOAD WINE is the way out (as after a stop)."""
    from installer import cli
    monkeypatch.setattr(cli, "_download_offer",
                        lambda window=False: "Get Wine 11.0 (70 MB).")
    fake.check_result = _system_ready()
    fake.start_raises = PREFIX_FAILED
    win = window(make, views, fake)
    win.named["main"].invoke()
    assert wait_until(win, lambda: win.details_open)
    assert dock(win) == ("Could not start the game",
                         "Could not create the Wine prefix (exit 1).")
    assert win.dock_dot.colour == W.RED
    assert main(win) == ("DOWNLOAD WINE", True)
    assert "play-old" not in win.named
    for line in ("wine: chdir to /d/prefix : No such file or directory",
                 "wine: second line", "Get Wine 11.0 (70 MB)."):
        assert line in win.log_lines


def test_a_prefix_failure_with_our_own_wine_offers_no_download(
        make, views, fake, on_linux, monkeypatch):
    from installer import cli
    monkeypatch.setattr(cli, "_download_offer", lambda window=False: "Get Wine.")
    fake.check_result = _system_ready("downloaded")
    fake.start_raises = PREFIX_FAILED
    win = window(make, views, fake)
    win.named["main"].invoke()
    assert wait_until(win, lambda: win.details_open)
    assert dock(win) == ("Could not start the game",
                         "Could not create the Wine prefix (exit 1).")
    assert main(win) == ("PLAY", True)
    assert "Get Wine." not in win.log_lines
