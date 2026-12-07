"""The window over the real `launcher_state.classify` / `check_run` and the
real `preflight` (I1-I3; see test_launcher_seam.py): the dock for an
unwritable folder, a run refused before it starts, a run the runner refuses.
Only the write probe and the process list are replaced. Skipped where Tk
cannot open a display.
"""
import time

import pytest

tk = pytest.importorskip("tkinter")       # no tkinter in the Linux test Python

from installer import gui, manifest, platforms, steps   # noqa: E402
from installer import gui_layout  # noqa: E402
from tkinter import messagebox  # noqa: E402
from installer import runner  # noqa: E402
from installer import gui_widgets as W                  # noqa: E402
from installer import launcher_state as ls              # noqa: E402

from test_launcher_seam import (REAL_PRISTINE, UNWRITABLE, WRITES,  # noqa: E402
                                make_game_dir, remastered, world)   # noqa: F401

pytestmark = pytest.mark.skipif(
    not REAL_PRISTINE.is_file(),
    reason=f"no {REAL_PRISTINE.name} to build fixtures from")


class Recorder:
    """The runner's runs, recorded: a refused run never reaches them."""

    def __init__(self, monkeypatch):
        self.calls = []
        for name in ("install", "reconfigure", "restore"):
            monkeypatch.setattr(runner, name, self._make(name))

    def _make(self, name):
        def call(*a, **k):
            self.calls.append(name)
            return True
        return call


def wait(win, until, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        win.process_messages()
        if until():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def window(tk_root, world):
    tops = []

    def build(game):
        top = tk.Toplevel(tk_root)
        tops.append(top)
        win = gui.LauncherWindow(top, str(game))
        assert wait(win, lambda: not win.refreshing)
        return win
    yield build
    for top in tops:
        if top.winfo_exists():
            top.destroy()


def dock(win):
    c = win.canvas
    return (c.itemcget(win.dock_title_id, "text"),
            c.itemcget(win.dock_detail_id, "text"))


def tile(win):
    c = win.canvas
    return "".join(c.itemcget(i, "text") for i in c.find_withtag("tile-folder")
                   if c.type(i) == "text")


def test_the_window_on_an_unwritable_original(window, world, tmp_path):
    game = make_game_dir(tmp_path, REAL_PRISTINE.read_bytes())
    world.deny()
    win = window(game)
    title, _ = dock(win)
    assert title.startswith(UNWRITABLE)
    assert "original and unmodified" not in title
    assert "original and unmodified" not in tile(win)
    assert "Program Files" in tile(win) or "cannot be written" in tile(win)
    main = win.named["main"]
    assert main.label == ("RESTART AS ADMINISTRATOR"
                          if platforms.current().can_elevate()
                          else "CHOOSE ANOTHER FOLDER")
    assert win.dock_dot.colour == W.AMBER


@pytest.mark.parametrize("kind", ["repair", "update", "uninstall"])
def test_the_window_refuses_a_run_on_an_unwritable_remaster(
        window, world, monkeypatch, kind):
    """I2: the run never starts; the home dock says why, amber, with the
    restart as its button; no failed screen, no "back to the original"."""
    game = remastered(world, version="1.1" if kind == "update" else None)
    rec = Recorder(monkeypatch)
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **k: True)
    world.deny()
    win = window(game)
    win.run(kind)
    assert wait(win, lambda: win.note is not None)
    assert rec.calls == [] and not win.busy and win.screen == "home"
    assert dock(win)[0] == "This folder cannot be written to."
    assert win.dock_dot.colour == W.AMBER
    if platforms.current().can_elevate():
        assert win.named["main"].label == "RESTART AS ADMINISTRATOR"
    assert "back to the original" not in " ".join(dock(win))


@pytest.mark.parametrize("kind", WRITES)
def test_the_window_says_close_the_game_first(window, world, monkeypatch,
                                              tmp_path, kind):
    """I3: every run with the game running: the amber dock says "Close the
    game first", the buttons stay live, nothing ran."""
    if kind == "install":
        game = make_game_dir(tmp_path, REAL_PRISTINE.read_bytes())
    else:
        game = remastered(world)
    rec = Recorder(monkeypatch)
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **k: True)
    win = window(game)
    world.running = True
    options = steps.Options(resolution="2560x1440")
    win.run(kind, options) if kind.startswith("apply") else win.run(kind)
    assert wait(win, lambda: win.note is not None)
    assert rec.calls == [] and win.screen == "home" and not win.busy
    assert dock(win)[0] == "Close the game first"
    assert win.dock_dot.colour == W.AMBER
    assert win.named["main"].enabled


def test_a_game_started_after_the_check_is_refused_by_the_runner(
        window, world, monkeypatch):
    """The real runner: the pre-check passes, then the game starts; the
    runner refuses, and the window says so on the home dock instead of
    "The repair failed. Your game is back to the original version"."""
    game = remastered(world)
    real = ls.check_run

    def then_start(*a, **k):
        answer = real(*a, **k)
        world.running = True
        return answer
    monkeypatch.setattr(gui.launcher_state, "check_run", then_start)
    win = window(game)
    win.run("repair")
    # the refusal re-checks the folder: the dock says "Checking the game
    # folder…" until that answer is drawn (slower on a mounted drive)
    assert wait(win, lambda: not win.busy and win.note is not None
                and not win.refreshing)
    assert win.screen == "home"
    assert dock(win)[0] == "Close the game first"
    assert gui_layout.FAILED["repair"] not in " ".join(dock(win))
    assert manifest.read(game) is not None
