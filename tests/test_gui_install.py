"""The launcher window's runs (Task 10): installing over the loading screens
(mockup 3), the ETA, the honest failure texts, uninstall's question, the
Details log, and what happens after a successful install.

The runner is a recording stand-in (as `ready` in test_gui_window.py), and
so are `launcher_state.classify` / `check_disc` and the platform (its data
folder in tmp), so no test reads or writes the real settings file or the
real game. Skipped where Tk cannot open a display.
"""
import inspect
import random
import sys
import threading
import time
import types
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")       # no tkinter in the Linux test Python

from installer import gui, gui_art, launcher_state, preflight, runner, steps
from installer import gui_layout, gui_runs, patch_fetch
from tkinter import messagebox
from installer import gui_widgets as W
from installer.launcher_state import Kind, View

FOUND = r"C:\Program Files (x86)\Eidos Interactive\Beach Life"
TARGET = r"C:\Games\Beach Life"
ISO = r"D:\Downloads\Beachlife.iso"

UPDATE_FAILED = ("The update failed. Your game is back to the original "
                 "version; your saves are untouched. Install again to retry.")
REPAIR_FAILED = ("The repair failed. Your game is back to the original "
                 "version; your saves are untouched. Install again to retry.")
UNINSTALL_ASK = ("This removes the remaster and puts the game back exactly as "
                 "it was. The original game stays installed.\n\nContinue?")
DISC_KEPT_LINE = ("The game itself is installed and original; only the "
                  "remaster step failed.")


# --- views -------------------------------------------------------------------

def original(game=FOUND):
    report = preflight.Report(state=preflight.State.FRESH, game_dir=game,
                              messages=["Beach Life v1.1, original."])
    return View(Kind.ORIGINAL, "Not remastered yet", "", "install-remaster",
                report=report)


def made(version="1.2", options=None):
    return types.SimpleNamespace(version=version, options=options or {},
                                 edition="English")


def ready(game=FOUND, options=None):
    return View(Kind.READY, "Ready to play",
                f"Remaster 1.2 · Game v1.1 English · 1920x1080 · {game}",
                "play", made=made("1.2", options), can_restore=True)


def outdated(options=None):
    return View(Kind.OUTDATED, "Remaster 1.1 installed; this launcher has 1.2",
                "", "update", made=made("1.1", options), can_restore=True)


def disc_ready(target=TARGET):
    return View(Kind.DISC_READY, "Ready to install", "", "install",
                facts={"disc": "Beach Life, English disc", "needs_gb": 1.2,
                       "target": str(target)})


# --- fixtures ------------------------------------------------------------------

@pytest.fixture
def platform(monkeypatch, tmp_path):
    """The platform layer: no search, a tmp data folder, the default disc
    target, and the Start-menu shortcut recorded."""
    real = gui.platforms.current()
    fake = types.SimpleNamespace(**{n: getattr(real, n) for n in real.INTERFACE})
    fake.NAME = "windows"      # these tests are the Windows window's; the Linux
    # ones set NAME = "linux" on top
    fake.find_game = lambda: None
    fake.default_game_dir = lambda: Path(TARGET)
    fake.data = tmp_path / "data"
    fake.data_dir = lambda: fake.data
    fake.config_dir = lambda: fake.data
    fake.shortcuts = []
    fake.icons = []
    fake.link = tmp_path / "Beach Life Remaster.lnk"

    def ensure_shortcut(target, *, icon=None):
        fake.icons.append(icon)
        fake.shortcuts.append((target, threading.current_thread()))
        return fake.link
    fake.ensure_shortcut = ensure_shortcut
    monkeypatch.setattr(gui.platforms, "current", lambda: fake)
    return fake


@pytest.fixture
def views(monkeypatch):
    """folder -> View for the stand-in classify (NO_GAME for anything else);
    `disc` for check_disc. `calls` counts the classifications."""
    table = {}
    table_calls = []

    def classify(game_dir):
        table_calls.append(game_dir)
        key = None if game_dir is None else str(game_dir)
        return table.get(key) or View(Kind.NO_GAME, "Where is your Beach Life?",
                                      "", "none")

    monkeypatch.setattr(gui.launcher_state, "classify", classify)
    monkeypatch.setattr(gui.launcher_state, "check_disc",
                        lambda disc, target, payload: disc_ready(target))
    ns = types.SimpleNamespace(table=table, calls=table_calls, refusal=None,
                               checked=[])

    def check_run(kind, game_dir, target=None):
        ns.checked.append((kind, game_dir, target, threading.current_thread()))
        return ns.refusal
    monkeypatch.setattr(gui.launcher_state, "check_run", check_run)
    return ns


class Runner:
    """The runner, recorded: each call logs `lines`, reports `steps`, waits
    on `gate` when one is set, runs `then` and returns `result`; with
    `refuse` (a runner.Refused) it refuses instead, as the runner does
    before changing anything."""

    def __init__(self):
        self.calls = []
        self.result = True
        self.steps = [(1, 2, "Step one")]
        self.lines = ["did a thing"]
        self.gate = None
        self.then = None
        self.refuse = None
        self.picks = []          # each run's pick_patch, in order
        self.languages = []      # each disc install's language
        self.updated = False     # the run updates a v1.0 copy first
        self.on_updated = None   # the last install's on_updated

    def _go(self, name, args, log, progress, on_refused=None):
        self.calls.append((name, args, threading.current_thread()))
        if self.updated and self.on_updated is not None:
            self.on_updated()
        if self.refuse is not None:
            log(self.refuse.reason)
            on_refused(self.refuse)
            return False
        for step in self.steps:
            progress(*step)
        for line in self.lines:
            log(line)
        if self.gate is not None:
            self.gate.wait(10)
        if self.then is not None:
            self.then()
        return self.result

    def install(self, game, payload, options, log, progress, on_refused=None,
                pick_patch=None, on_updated=None):
        self.picks.append(pick_patch)
        self.on_updated = on_updated
        return self._go("install", (str(game), options), log, progress,
                        on_refused)

    def install_from_disc(self, disc, target, payload, options, log, progress,
                          on_refused=None, language="", pick_patch=None,
                          on_updated=None):
        self.picks.append(pick_patch)
        self.languages.append(language)
        self.on_updated = on_updated
        return self._go("install_from_disc", (str(disc), str(target), options),
                        log, progress, on_refused)

    def restore(self, game, log, on_refused=None):
        return self._go("restore", (str(game),), log, lambda *a: None,
                        on_refused)


@pytest.fixture
def rec(monkeypatch):
    r = Runner()
    for name in ("install", "install_from_disc", "restore"):
        monkeypatch.setattr(runner, name, getattr(r, name))
    yield r
    if r.gate is not None:
        r.gate.set()


def wait(win, until, timeout=5.0):
    """Drain the worker's messages until `until()`."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        win.process_messages()
        if until():
            return True
        time.sleep(0.01)
    return False


def settle(win, timeout=5.0):
    return wait(win, lambda: not win.refreshing, timeout)


@pytest.fixture
def make(tk_root, platform, views):
    tops = []

    def build(initial_dir=""):
        top = tk.Toplevel(tk_root)
        tops.append(top)
        w = gui.LauncherWindow(top, str(initial_dir))
        assert settle(w)
        return w
    yield build
    for top in tops:
        if top.winfo_exists():
            top.destroy()


def text(win, item):
    return win.canvas.itemcget(item, "text")


def failure(win):
    """The failure text as the dock shows it: the red headline, then the
    rest on the detail line."""
    title, detail = text(win, win.dock_title_id), text(win, win.dock_detail_id)
    return f"{title} {detail}" if detail else title


def tagged(win, tag):
    return win.canvas.find_withtag(tag)


def started(win):
    """The run is drawn: the busy dock is up."""
    return win.screen == "installing" and win.step_id is not None


# --- the busy screen (mockup 3) ---------------------------------------------------

def test_the_busy_screen_follows_mockup_3(make, views, rec):
    views.table[FOUND] = original()
    win = make(FOUND)
    assert win.tiles_shown and tagged(win, "chip")
    rec.steps = [(41, 52, "Building the 1.25x HUD")]
    rec.gate = threading.Event()
    win.named["main"].invoke()
    assert wait(win, lambda: started(win)
                and "41" in text(win, win.step_count_id))
    assert win.busy and win.screen == "installing"
    # the tiles, pills, chip and logo are gone; a loading screen is behind
    for name in ("Options", "Game files", "About", "main", "folder-choose",
                 "disc-choose", "disc-drive", "folder-tile", "disc-tile"):
        assert name not in win.named
    for tag in ("chip", "tile-folder", "tile-disc"):
        assert not tagged(win, tag)
    assert win.backdrop_name in gui_art.LOADING
    # the dock: the step, "step i of n", the bar, Details
    assert text(win, win.step_id) == "Building the 1.25x HUD"
    assert text(win, win.step_count_id).startswith("step 41 of 52")
    assert abs(win.bar.fraction - 41 / 52) < 1e-9
    details = win.named["details"]
    assert details.label == "Details ▴" and details.kind == "link"
    dock = tuple(win.px(v) for v in gui_layout.DOCK)
    for box in (details.box, win.canvas.bbox(win.step_id),
                win.canvas.bbox(win.step_count_id)):
        assert dock[0] < box[0] and box[2] < dock[2]
        assert dock[1] < box[1] and box[3] < dock[3]
    assert win.canvas.bbox(win.step_count_id)[2] < details.box[0]
    # closing is refused while busy
    win.on_close()
    assert win.root.winfo_exists()
    details.invoke()
    assert win.details_open and "Copy log" in win.named
    rec.gate.set()
    assert wait(win, lambda: not win.busy)


def test_backdrop_cycles_loading_screens_without_repeats(make, views, rec,
                                                         monkeypatch):
    views.table[FOUND] = original()
    win = make(FOUND)
    win.rng = random.Random(7)
    built = []
    frosted = gui_art.frosted
    monkeypatch.setattr(gui.gui_art, "frosted",
                        lambda *a, **k: built.append(1) or frosted(*a, **k))
    rec.steps, rec.lines, rec.gate = [], [], threading.Event()
    win.run("install")
    assert wait(win, lambda: started(win))
    names = [win.backdrop_name]
    for i in range(1, 25):
        win.messages.put(("progress", (i, 24, f"step {i}")))
        win.process_messages()
        names.append(win.backdrop_name)
    assert set(names) <= set(gui_art.LOADING)
    for i in range(1, 25):
        changed = names[i] != names[i - 1]
        assert changed == (i % gui_layout.BACKDROP_EVERY == 0), (i, names)
    assert gui_layout.BACKDROP_EVERY == 4
    # each look composited once (its frosted dock), never once per step
    assert len(built) == len(set(names))
    rec.gate.set()
    assert wait(win, lambda: not win.busy)


def test_the_backdrop_never_repeats_whatever_the_draw(make, views, rec):
    views.table[FOUND] = original()
    win = make(FOUND)
    rec.steps, rec.lines, rec.gate = [], [], threading.Event()
    for seed in range(20):
        win.rng = random.Random(seed)
        win.art_index = None
        win.show_installing("install")
        before = win.backdrop_name
        for i in range(1, 41):
            win._progress(i, 40, "x")                  # noqa: SLF001
            if i % gui_layout.BACKDROP_EVERY == 0:
                assert win.backdrop_name != before
            before = win.backdrop_name
    rec.gate.set()


@pytest.mark.parametrize("i, n, elapsed, eta", [
    (1, 52, 2, ""),
    (2, 52, 4, ""),
    (3, 52, 3, " · about a minute left"),             # 49 s
    (41, 52, 205, " · about a minute left"),           # 55 s (mockup 3)
    (40, 52, 80, " · less than a minute left"),        # 24 s
    (44, 52, 220, " · less than a minute left"),       # 40 s
    (43, 52, 430, " · about 2 minutes left"),          # 90 s
    (3, 52, 6, " · about 2 minutes left"),             # 98 s
    (10, 52, 100, " · about 7 minutes left"),          # 420 s
    (52, 52, 300, " · less than a minute left"),
])
def test_the_eta(make, views, rec, i, n, elapsed, eta):
    views.table[FOUND] = original()
    win = make(FOUND)
    now = [1000.0]
    win.clock = lambda: now[0]
    rec.steps, rec.lines, rec.gate = [], [], threading.Event()
    win.run("install")
    assert wait(win, lambda: started(win))
    now[0] += elapsed
    win.messages.put(("progress", (i, n, "Building")))
    win.process_messages()
    assert text(win, win.step_count_id) == f"step {i} of {n}{eta}"
    rec.gate.set()
    assert wait(win, lambda: not win.busy)


def test_eta_wording():
    assert gui_layout._eta(3, 3, 52) == " · about a minute left"
    assert gui_layout._eta(44.9, 1, 2) == " · less than a minute left"
    assert gui_layout._eta(45, 1, 2) == " · about a minute left"
    assert gui_layout._eta(89, 1, 2) == " · about a minute left"
    assert gui_layout._eta(90, 1, 2) == " · about 2 minutes left"
    assert gui_layout._eta(150, 1, 2) == " · about 3 minutes left"
    assert gui_layout._eta(10, 0, 2) == ""


# --- the failures -------------------------------------------------------------

def test_the_failure_texts_are_the_approved_copy():
    assert gui_layout.FAILED["install"] == ("Install failed. Your game was put back "
                                     "as it was.")
    assert gui_layout.FAILED["update"] == UPDATE_FAILED
    assert gui_layout.FAILED["repair"] == REPAIR_FAILED
    assert gui_layout.FAILED["uninstall"] == "Uninstall failed. See Details."
    assert gui_layout.FAILED["install-disc"] == "Install failed. Nothing was installed."
    assert gui_layout.FAILED_DISC_KEPT == ("Install failed. The game is installed and "
                                    "original; only the remaster step failed.")
    assert set(gui_layout.FAILED) == set(gui_layout.RUNS)


def test_the_disc_line_is_the_runners():
    """The disc failure text depends on this exact line from the runner."""
    assert gui_layout.DISC_KEPT == DISC_KEPT_LINE
    assert DISC_KEPT_LINE in inspect.getsource(runner._install_from_disc)


def _fail(win, rec, kind, monkeypatch, **run):
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **k: True)
    rec.result = False
    win.run(kind, **run)
    assert wait(win, lambda: win.screen == "failed")


def _check_failed(win, expected):
    assert failure(win) == expected
    assert win.canvas.itemcget(win.dock_title_id, "fill") == W.RED
    assert win.dock_dot.colour == W.RED
    assert win.bar is not None and win.bar.failed and win.bar.colour == W.RED
    assert win.details_open
    assert "did a thing" in text(win, win.log_text_id)
    assert win.named["main"].label == "BACK" and win.named["main"].enabled
    assert not win.busy
    for name in ("Options", "Game files", "About"):
        assert name not in win.named
    # the whole text is on screen, inside the dock and left of BACK
    dock = tuple(win.px(v) for v in gui_layout.DOCK)
    for item in (win.dock_title_id, win.dock_detail_id):
        x0, y0, x1, y1 = win.canvas.bbox(item)
        assert dock[0] < x0 and x1 < win.named["main"].box[0]
        assert dock[1] < y0 and y1 < dock[3]
    assert "…" not in failure(win)


@pytest.mark.parametrize("kind, view, expected", [
    ("install", original, "Install failed. Your game was put back as it was."),
    ("update", outdated, UPDATE_FAILED),
    ("repair", ready, REPAIR_FAILED),
    ("uninstall", ready, "Uninstall failed. See Details."),
])
def test_a_failure_names_the_operation(make, views, rec, monkeypatch, kind,
                                       view, expected):
    views.table[FOUND] = view()
    win = make(FOUND)
    _fail(win, rec, kind, monkeypatch)
    _check_failed(win, expected)
    # BACK: a fresh refresh, and the folder's state again
    before = len(views.calls)
    win.named["main"].invoke()
    assert win.screen == "home" and not win.details_open
    assert len(views.calls) == before + 1
    assert settle(win)
    assert text(win, win.dock_title_id) == view().title
    assert "Options" in win.named


def test_the_bar_turns_red_where_it_stopped(make, views, rec, monkeypatch):
    views.table[FOUND] = original()
    win = make(FOUND)
    rec.steps = [(5, 52, "Patching the exe"), (13, 52, "Building the HUD")]
    _fail(win, rec, "install", monkeypatch)
    assert abs(win.bar.fraction - 13 / 52) < 1e-9 and win.bar.failed
    # the loading screen stays behind the failure
    assert win.backdrop_name in gui_art.LOADING


def test_escape_closes_details_then_goes_back(make, views, rec, monkeypatch):
    views.table[FOUND] = original()
    win = make(FOUND)
    _fail(win, rec, "install", monkeypatch)
    win.back()
    assert not win.details_open and win.screen == "failed"
    win.back()
    assert win.screen == "home"


def test_the_failed_dock_reopens_details(make, views, rec, monkeypatch):
    views.table[FOUND] = original()
    win = make(FOUND)
    _fail(win, rec, "install", monkeypatch)
    win.back()
    assert not win.details_open
    link = win.named["details"]
    assert link.box[2] < win.named["main"].box[0]
    link.invoke()
    assert win.details_open


@pytest.mark.parametrize("kept", [True, False])
def test_a_disc_failure_says_what_is_left(make, views, rec, monkeypatch,
                                         kept):
    win = make("")
    win.set_disc(ISO)
    assert settle(win)
    rec.lines = ["did a thing"] + ([DISC_KEPT_LINE] if kept else [])
    _fail(win, rec, "install-disc", monkeypatch)
    _check_failed(win, gui_layout.FAILED_DISC_KEPT if kept else
                  gui_layout.FAILED["install-disc"])
    assert rec.calls[0][0] == "install_from_disc"
    assert rec.calls[0][1][:2] == (ISO, TARGET)
    # the original game the unpack left is the folder from now on
    win.named["main"].invoke()
    assert settle(win)
    assert win._game() == (TARGET if kept else "")       # noqa: SLF001


def test_a_failed_install_after_the_update_says_it_stays(make, views, rec,
                                                        monkeypatch):
    """Fix round 1, I-2: a v1.0 copy was updated to 1.1, then a remaster step
    failed: the rollback keeps the update, so "put back as it was" would be
    false. The runner says so through on_updated, not the log."""
    views.table[FOUND] = original()
    win = make(FOUND)
    rec.updated = True
    _fail(win, rec, "install", monkeypatch)
    _check_failed(win, gui_layout.FAILED_UPDATED)
    assert "put back as it was" not in failure(win)
    assert gui_layout.FAILED_UPDATED == (
        "Install failed. The game was updated to version 1.1, and stays so; "
        "only the remaster's changes were undone.")
    # the next failed run, with no update: the usual text again
    win.named["main"].invoke()
    assert settle(win)
    rec.updated = False
    _fail(win, rec, "install", monkeypatch)
    _check_failed(win, gui_layout.FAILED["install"])


def test_a_disc_install_failed_after_the_update_says_so(make, views, rec,
                                                        monkeypatch):
    """The unpacked v1.0 game was updated, then the remaster step failed: the
    game is installed and at 1.1, not original."""
    win = make("")
    win.set_disc(ISO)
    assert settle(win)
    rec.updated = True
    rec.lines = ["did a thing", DISC_KEPT_LINE]
    _fail(win, rec, "install-disc", monkeypatch)
    _check_failed(win, gui_layout.FAILED_DISC_UPDATED)
    assert gui_layout.FAILED_DISC_UPDATED == (
        "Install failed. The game is installed and updated to version 1.1; "
        "only the remaster step failed.")
    assert "original" not in failure(win)


@pytest.mark.parametrize("kind, view", [
    ("install", original), ("update", outdated), ("repair", ready),
    ("uninstall", ready), ("apply-reinstall", ready)])
def test_a_run_the_runner_refuses_is_no_failure(make, views, rec,
                                                monkeypatch, kind, view):
    """I3: the runner refused (the game started after the pre-check):
    nothing changed, so no failed screen and no "back to the original
    version"; the home dock says "Close the game first" in amber and its
    button stays live."""
    views.table[FOUND] = view()
    win = make(FOUND)
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **k: True)
    rec.refuse = runner.Refused("running", runner.RUNNING)
    win.run(kind, steps.Options()) if kind.startswith("apply") else win.run(kind)
    assert wait(win, lambda: rec.calls and not win.busy and not win.refreshing)
    assert win.screen == "home"
    shown = f"{text(win, win.dock_title_id)} {text(win, win.dock_detail_id)}"
    assert text(win, win.dock_title_id) == "Close the game first"
    assert "back to the original" not in shown and "failed" not in shown
    assert win.dock_dot.colour == W.AMBER
    assert win.named["main"].enabled
    assert win.named["main"].label != "BACK"
    assert "Options" in win.named


def test_a_refused_run_never_starts(make, views, rec):
    """The pre-check's refusal: the runner is never called, the screen
    never changes, and the check ran off the Tk thread."""
    views.table[FOUND] = ready()
    views.refusal = launcher_state.Refusal("running", "Close the game first")
    win = make(FOUND)
    win.run("repair")
    assert wait(win, lambda: win.note is not None)
    assert rec.calls == [] and win.screen == "home" and not win.busy
    assert text(win, win.dock_title_id) == "Close the game first"
    (kind, game, _, thread), = views.checked
    assert (kind, game) == ("repair", FOUND)
    assert thread is not threading.main_thread()
    # the next run clears the note and is checked again
    views.refusal = None
    win.run("repair")
    assert wait(win, lambda: rec.calls)
    assert win.note is None


def test_a_refusal_with_a_restart_puts_it_in_the_dock(make, views, rec):
    views.table[FOUND] = ready()
    views.refusal = launcher_state.Refusal(
        "unwritable", "This folder cannot be written to.",
        "Use Restart as administrator, or move the game out of Program "
        "Files.", "restart-elevated")
    win = make(FOUND)
    win.run("update")
    assert wait(win, lambda: win.note is not None)
    assert text(win, win.dock_title_id) == "This folder cannot be written to."
    assert text(win, win.dock_detail_id).startswith("Use Restart as")
    assert win.named["main"].label == "RESTART AS ADMINISTRATOR"
    # another folder: the note is gone
    win.set_folder(TARGET)
    assert win.note is None


def test_the_disc_install_is_checked_against_its_target(make, views, rec):
    win = make("")
    win.set_disc(ISO)
    assert settle(win)
    views.refusal = launcher_state.Refusal("unwritable", "This folder cannot "
                                           "be written to.", "",
                                           "restart-elevated")
    win.named["main"].invoke()
    assert wait(win, lambda: win.note is not None)
    (kind, _, target, _), = views.checked
    assert (kind, target) == ("install-disc", TARGET)
    assert rec.calls == []
    assert text(win, win.dock_title_id) == "This folder cannot be written to."
    assert text(win, win.dock_detail_id) == ISO


def test_an_unknown_run_is_refused(make):
    win = make("")
    with pytest.raises(ValueError):
        win.run("format-c")


# --- what each run hands the runner -------------------------------------------

def test_install_uses_the_windows_options(make, views, rec):
    views.table[FOUND] = original()
    win = make(FOUND)
    win.controls_var.set(False)
    win.hud_scale_var.set("Up to 1.25x")
    win.named["main"].invoke()
    assert wait(win, lambda: not win.busy and rec.calls)
    name, (game, options), thread = rec.calls[0]
    assert (name, game) == ("install", FOUND)
    assert thread is not threading.main_thread()
    assert options == steps.Options(
        resolution=win.res_var.get(), controls=False, cursors=True,
        wrapper=True, hud_scale="1.25", display_filter="smooth",
        multicore=win.multicore_var.get(),
        target=gui.platforms.current().DEFAULT_TARGET)


MANIFEST = {"resolution": "2560x1440", "controls": False, "cursors": True,
            "wrapper": True, "hud_scale": "1.75", "display_filter": "sharp",
            "multicore": False, "target": "windows", "retired_option": 3}


@pytest.mark.parametrize("kind", ["update", "repair"])
def test_update_and_repair_use_the_manifests_options(make, views, rec,
                                                     platform, kind):
    platform.DEFAULT_TARGET = "wine"
    views.table[FOUND] = (outdated(MANIFEST) if kind == "update"
                          else ready(options=MANIFEST))
    win = make(FOUND)
    win.controls_var.set(True)           # the window's choices are not used
    if kind == "update":
        assert win.named["main"].label == "UPDATE"
        win.named["main"].invoke()
    else:
        win.run("repair")
    assert wait(win, lambda: not win.busy and rec.calls)
    name, (game, options), _ = rec.calls[0]
    assert (name, game) == ("install", FOUND)
    assert options == steps.Options(
        resolution="2560x1440", controls=False, cursors=True, wrapper=True,
        hud_scale="1.75", display_filter="sharp", multicore=False,
        target="wine")


def test_apply_reinstall_runs_the_given_options(make, views, rec,
                                                monkeypatch):
    views.table[FOUND] = ready()
    win = make(FOUND)
    opts = steps.Options(resolution="2560x1440", cursors=False)
    win.run("apply-reinstall", opts)
    assert wait(win, lambda: not win.busy and rec.calls)
    assert rec.calls[0][:2] == ("install", (FOUND, opts))
    rec.calls.clear()
    _fail(win, rec, "apply-reinstall", monkeypatch, options=opts)
    _check_failed(win, gui_layout.FAILED["apply-reinstall"])


def test_the_disc_install_goes_to_its_target(make, views, rec, platform):
    win = make("")
    win.set_disc(ISO)
    assert settle(win)
    assert win.named["main"].label == "INSTALL"
    rec.then = lambda: views.table.__setitem__(TARGET, ready(TARGET))
    win.named["main"].invoke()
    assert wait(win, lambda: not win.busy and rec.calls)
    assert settle(win)
    name, (disc, target, options), _ = rec.calls[0]
    assert (name, disc, target) == ("install_from_disc", ISO, TARGET)
    assert options == win._options()                     # noqa: SLF001
    assert win._game() == TARGET and win.disc_path is None  # noqa: SLF001
    assert launcher_state.load_settings(platform.data).game_dir == TARGET
    assert text(win, win.dock_title_id) == "Ready to play"


# --- the official 1.1 patch, when its download fails; the disc's language --------

EUROPEAN = ["French", "Italian", "German", "Spanish", "Polish"]


def euro_ready(target=TARGET, language="French"):
    return View(Kind.DISC_READY, "Ready to install", "", "install",
                facts={"disc": "Beach Life, European disc, version 1.0",
                       "needs_gb": 1.2, "target": str(target),
                       "languages": list(EUROPEAN), "language": language,
                       "version": "1.0", "protected": True})


def pinned(name, size):
    return patch_fetch.Pinned(name, size, "0" * 32, ())


def test_pick_patch_runs_on_the_ui_thread(make, views, rec, monkeypatch,
                                          tmp_path):
    """The runner asks on its worker; the window opens the file dialog on
    the Tk thread, titled with the download-failed text for that file, and
    hands the answer back; each call opens its own dialog, titled by the
    pinned file it asks for."""
    views.table[FOUND] = original()
    win = make(FOUND)
    picked = tmp_path / "blife11pl.zip"
    asked = []

    def dialog(**kw):
        asked.append((threading.current_thread(), kw))
        return "" if len(asked) == 1 else str(picked)
    monkeypatch.setattr(gui_runs.filedialog, "askopenfilename", dialog)
    got = []
    rec.then = lambda: got.extend(
        [rec.picks[-1](pinned("other.zip", 1234)),
         rec.picks[-1](pinned("blife11pl.zip", 602568)),
         threading.current_thread()])
    win.named["main"].invoke()
    assert wait(win, lambda: not win.busy and rec.calls)
    first, second, worker = got
    assert worker is not threading.main_thread()
    assert first is None and Path(second) == picked
    assert [t for t, _ in asked] == [threading.main_thread()] * 2
    assert [kw["title"] for _, kw in asked] == [
        patch_fetch.DOWNLOAD_FAILED.format(name="other.zip", size=1234),
        patch_fetch.DOWNLOAD_FAILED.format(name="blife11pl.zip", size=602568)]
    assert all(kw["parent"] is win.root for _, kw in asked)


@pytest.mark.parametrize("kind, view", [
    ("install", original), ("update", outdated), ("repair", ready),
    ("apply-reinstall", ready), ("install-disc", None)])
def test_every_install_run_passes_pick_patch(make, views, rec, kind, view):
    if view is not None:
        views.table[FOUND] = view()
    win = make(FOUND if view is not None else "")
    if kind == "install-disc":
        win.set_disc(ISO)
        assert settle(win)
    win.run(kind, steps.Options()) if kind == "apply-reinstall" else win.run(kind)
    assert wait(win, lambda: not win.busy and rec.calls)
    assert rec.picks and rec.picks[0] is not None
    assert rec.picks[0] == win._pick_patch                # noqa: SLF001


def test_a_disc_install_passes_the_chosen_language(make, views, rec,
                                                   monkeypatch):
    monkeypatch.setattr(gui.launcher_state, "check_disc",
                        lambda disc, target, payload: euro_ready(target, "Polish"))
    win = make("")
    win.set_disc(ISO)
    assert settle(win)
    win.named["disc-language"].step(-1)                  # Polish -> Spanish
    win.named["main"].invoke()
    assert wait(win, lambda: not win.busy and rec.calls)
    assert rec.languages == ["Spanish"]
    assert rec.calls[0][1][2].language == ""     # the INI the unpack writes


def test_an_english_disc_passes_no_language(make, views, rec):
    win = make("")
    win.set_disc(ISO)
    assert settle(win)
    assert "disc-language" not in win.named
    win.named["main"].invoke()
    assert wait(win, lambda: not win.busy and rec.calls)
    assert rec.languages == [""]


def folder_tile(win):
    c = win.canvas
    return "".join(c.itemcget(i, "text") for i in c.find_withtag("tile-folder")
                   if c.type(i) == "text")


@pytest.mark.parametrize("reason", [
    patch_fetch.DOWNLOAD_FAILED.format(name="blife11pl.zip", size=602568),
    patch_fetch.WRONG_PICK.format(file="blife11pl (1).zip",
                                  name="blife11pl.zip"),
    runner.NOT_THE_BUILD_AFTER.format(file="BeachLife.exe")])
def test_a_refused_update_says_why_in_the_folder_tile(make, views, rec,
                                                      reason):
    """The runner's refusal is the folder tile's line, whole and in amber
    (the dock's title has room for its first clause only)."""
    views.table[FOUND] = original()
    win = make(FOUND)
    rec.refuse = runner.Refused("refused", reason)
    win.named["main"].invoke()
    assert wait(win, lambda: rec.calls and not win.busy and not win.refreshing)
    assert win.screen == "home" and win.note is not None
    assert folder_tile(win).endswith(reason)
    assert "Beach Life v1.1, original." not in folder_tile(win)
    c = win.canvas
    lines = [i for i in c.find_withtag("tile-folder") if c.type(i) == "text"
             and c.itemcget(i, "text") and c.itemcget(i, "text") in reason]
    assert lines and all(c.itemcget(i, "fill") == gui_layout.TILE_WARN
                         for i in lines)
    tile = win.box(gui_layout.TILES[0])
    for i in c.find_withtag("tile-folder"):
        x0, y0, x1, y1 = c.bbox(i)
        assert tile[0] <= x0 and x1 <= tile[2] and tile[1] <= y0 and y1 <= tile[3]
    # another folder: the note and its line are gone
    win.set_folder(TARGET)
    assert win.note is None


def test_a_refusal_after_the_update_says_it_stays(make, views, rec):
    """The reason in the tile; "updated to 1.1, and stays so" whole on the
    dock's detail line."""
    views.table[FOUND] = original()
    win = make(FOUND)
    reason = ("This folder's menu scripts have already been changed, and the "
              "installer has no backup of the original ones, so it cannot "
              "patch them safely.")
    rec.refuse = runner.Refused("refused", reason, runner.UPDATED_ONLY)
    win.named["main"].invoke()
    assert wait(win, lambda: rec.calls and not win.busy and not win.refreshing)
    assert folder_tile(win).endswith(reason)
    assert text(win, win.dock_detail_id) == runner.UPDATED_ONLY


# --- uninstall ------------------------------------------------------------------

def test_uninstall_asks_first(make, views, rec, monkeypatch):
    views.table[FOUND] = ready()
    win = make(FOUND)
    asked = []
    answer = [False]

    def askyesno(title, message, **k):
        asked.append((title, message))
        return answer[0]
    monkeypatch.setattr(messagebox, "askyesno", askyesno)
    win.run("uninstall")
    assert asked == [("Beach Life Remaster", UNINSTALL_ASK)]
    assert not win.busy and rec.calls == []
    answer[0] = True
    win.run("uninstall")
    assert wait(win, lambda: not win.busy and rec.calls)
    assert rec.calls[0][:2] == ("restore", (FOUND,))


def test_game_files_uninstall_runs_the_uninstall(make, views, rec,
                                                 monkeypatch):
    views.table[FOUND] = ready()
    win = make(FOUND)
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **k: True)
    win.show_panel("files")
    win.named["uninstall"].invoke()
    assert wait(win, lambda: not win.busy and rec.calls)
    assert rec.calls[0][0] == "restore"


def frozen(monkeypatch, tmp_path):
    """A frozen build (PyInstaller's sys.frozen, its unpack folder)."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "bundle"),
                        raising=False)


# --- after a success --------------------------------------------------------------

def test_success_refreshes_to_play(make, views, rec, platform):
    views.table[FOUND] = original()
    win = make(FOUND)
    rec.then = lambda: views.table.__setitem__(FOUND, ready())
    before = len(views.calls)
    win.named["main"].invoke()
    assert wait(win, lambda: not win.busy)
    assert settle(win)
    assert len(views.calls) == before + 1
    assert win.screen == "home"
    assert text(win, win.dock_title_id) == "Ready to play"
    assert (win.named["main"].label, win.named["main"].enabled) == ("PLAY", True)
    assert platform.shortcuts == []           # not frozen: no shortcut


def test_frozen_success_makes_the_start_menu_shortcut(make, views, rec,
                                                      platform, monkeypatch,
                                                      tmp_path):
    exe = tmp_path / "Beach Life Remaster" / "BeachLifeRemaster.exe"
    frozen(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "executable", str(exe))
    views.table[FOUND] = original()
    win = make(FOUND)
    rec.then = lambda: views.table.__setitem__(FOUND, ready())
    win.run("install")
    assert wait(win, lambda: not win.busy)
    assert settle(win)
    assert len(platform.shortcuts) == 1
    target, thread = platform.shortcuts[0]
    assert target == exe and thread is not threading.main_thread()
    # the menu entry's icon is the launcher's logomark file
    assert platform.icons[0] is not None and platform.icons[0].name == "logomark.png"
    # the setting is what the link points at, so a moved launcher is seen
    s = launcher_state.load_settings(platform.data)
    assert s.shortcut_target == str(exe)


def test_a_failed_shortcut_logs_the_platforms_reason(make, views, platform,
                                                     monkeypatch, tmp_path):
    frozen(monkeypatch, tmp_path)
    platform.ensure_shortcut = lambda target, *, icon=None: None
    platform.shortcut_failure = lambda: "no writable applications folder"
    win = make(FOUND)
    lines = []
    monkeypatch.setattr(win, "log", lines.append)
    win._shortcut()
    assert lines == ["no writable applications folder"]
    platform.shortcut_failure = lambda: None
    win._shortcut()
    assert lines[-1] == "Could not make the Start-menu shortcut."


def test_gui_shortcut_on_start(make, views, platform, monkeypatch, tmp_path):
    """Frozen, with a remastered game known and the link not pointing at
    this launcher: the link is (re)made once on start, on the worker; the
    next start, with the target saved, leaves it alone."""
    exe = tmp_path / "moved" / "BeachLifeRemaster.exe"
    frozen(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "executable", str(exe))
    launcher_state.save_settings(platform.data, launcher_state.Settings(
        game_dir=None, shortcut_target=r"C:\old\BeachLifeRemaster.exe"))
    views.table[FOUND] = ready()
    win = make(FOUND)
    assert wait(win, lambda: platform.shortcuts)
    win.process_messages()
    assert len(platform.shortcuts) == 1
    target, thread = platform.shortcuts[0]
    assert target == exe and thread is not threading.main_thread()
    assert wait(win, lambda: launcher_state.load_settings(
        platform.data).shortcut_target == str(exe))
    win.refresh()
    assert settle(win)
    assert len(platform.shortcuts) == 1          # once per start
    make(FOUND)                                  # the next start
    time.sleep(0.2)
    assert len(platform.shortcuts) == 1


@pytest.mark.parametrize("case", ["source", "not-remastered", "no-game"])
def test_no_shortcut_on_start(make, views, platform, monkeypatch, tmp_path,
                              case):
    """Not frozen, or no remastered game known: nothing on start."""
    if case != "source":
        frozen(monkeypatch, tmp_path)
    views.table[FOUND] = original() if case == "not-remastered" else ready()
    make("" if case == "no-game" else FOUND)
    time.sleep(0.2)
    assert platform.shortcuts == []


def test_no_shortcut_after_a_failure_or_an_uninstall(make, views, rec,
                                                     platform, monkeypatch,
                                                     tmp_path):
    frozen(monkeypatch, tmp_path)
    # the link already points here, so the start leaves it alone
    launcher_state.save_settings(platform.data, launcher_state.Settings(
        shortcut_target=sys.executable))
    views.table[FOUND] = ready()
    win = make(FOUND)
    _fail(win, rec, "install", monkeypatch)
    win.named["main"].invoke()
    assert settle(win)
    rec.result = True
    win.run("uninstall")
    assert wait(win, lambda: not win.busy)
    assert platform.shortcuts == []


def test_a_read_only_settings_folder_costs_a_log_line(make, views, rec,
                                                      platform, monkeypatch,
                                                      tmp_path):
    frozen(monkeypatch, tmp_path)
    views.table[FOUND] = original()
    win = make(FOUND)

    def refuse(data_dir, s):
        raise OSError("read-only")
    monkeypatch.setattr(gui.launcher_state, "save_settings", refuse)
    win.run("install")
    assert wait(win, lambda: not win.busy)
    assert settle(win)
    assert len(platform.shortcuts) == 1
    assert any("Could not save the launcher settings" in line
               for line in win.log_lines)
    assert win.screen == "home"


# --- Details --------------------------------------------------------------------

def test_details_opened_while_busy_survives_the_refresh(make, views, rec):
    views.table[FOUND] = original()
    win = make(FOUND)
    rec.gate = threading.Event()
    rec.then = lambda: views.table.__setitem__(FOUND, ready())
    win.run("install")
    assert wait(win, lambda: "did a thing" in win.log_lines)
    win.named["details"].invoke()
    assert win.details_open and "Copy log" in win.named
    assert "did a thing" in text(win, win.log_text_id)
    rec.gate.set()
    assert wait(win, lambda: not win.busy)
    assert settle(win)
    assert text(win, win.dock_title_id) == "Ready to play"
    assert win.details_open and "Copy log" in win.named
    assert "did a thing" in text(win, win.log_text_id)


def test_details_keeps_its_glass_when_the_backdrop_changes(make, views, rec):
    views.table[FOUND] = original()
    win = make(FOUND)
    rec.steps, rec.lines, rec.gate = [], [], threading.Event()
    win.run("install")
    assert wait(win, lambda: started(win))
    win.toggle_details()
    glass = [i for i in tagged(win, "details") if win.canvas.type(i) == "image"]
    for i in range(1, 9):
        win.messages.put(("progress", (i, 24, "x")))
    win.process_messages()
    order = list(win.canvas.find_all())
    backdrop = tagged(win, "backdrop")
    assert len(backdrop) == 1
    assert order.index(backdrop[0]) < order.index(glass[0])
    rec.gate.set()
    assert wait(win, lambda: not win.busy)


def test_details_over_a_panel_hides_the_panel_completely(make, views):
    views.table[FOUND] = ready()
    win = make(FOUND)
    win.show_panel("options")
    c = win.canvas
    panel = [i for i in c.find_overlapping(*win.box(gui_layout.PANEL))
             if "backdrop" not in c.gettags(i)]
    assert any(c.type(i) == "line" for i in panel)        # the rules
    assert any(c.type(i) == "text" for i in panel)
    before = [i for i in c.find_all() if i in panel]
    win.toggle_details()
    order = list(c.find_all())
    art = tagged(win, "backdrop")[0]
    for i in panel:
        # under the art itself, not merely under the glass
        assert order.index(i) < order.index(art), c.type(i)
    # a widget under it still repaints (focus moves off it)
    win.named["resolution"].focus(True)
    win.named["resolution"].focus(False)
    win.toggle_details()
    order = list(c.find_all())
    assert [i for i in order if i in panel] == before       # the same order
    assert all(order.index(i) > order.index(art) for i in panel)


# --- the Wine download (stage 4, Task 5) --------------------------------------

@pytest.fixture
def get_wine(monkeypatch, views, platform):
    """`runner.get_wine`, recorded: phases to report, a gate, an error."""
    platform.NAME = "linux"
    platform.screen_size = lambda: (1920, 1080)
    probes = []

    def classify(game_dir, wine_probe=None):
        probes.append(wine_probe)
        return views.table.get(str(game_dir)) or View(
            Kind.NO_GAME, "Where is your Beach Life?", "", "none")
    monkeypatch.setattr(gui.launcher_state, "classify", classify)
    rec = types.SimpleNamespace(
        calls=[], phases=[("download", 5 << 20, 70 << 20),
                          ("unpack", 3, 12)],
        gate=None, error=None, probes=probes)

    def run(log, progress=None):
        rec.calls.append(threading.current_thread())
        for phase in rec.phases:
            progress(*phase)
        log("fetched")
        if rec.gate is not None:
            rec.gate.wait(10)
        if rec.error is not None:
            raise rec.error
    monkeypatch.setattr(runner, "get_wine", run)
    yield rec
    if rec.gate is not None:
        rec.gate.set()


def _no_wine_view():
    from installer import launch
    b = launch.Blocked("no-wine", "Wine 10.0 or newer is needed.")
    return View(Kind.BLOCKED, "Wine is needed to play", b.detail, "get-wine",
                made=made(), blocked=b)


def test_get_wine_runs_on_the_busy_screen_and_rechecks(make, views, get_wine):
    views.table[FOUND] = _no_wine_view()
    win = make(FOUND)
    get_wine.gate = threading.Event()
    win.named["main"].invoke()
    assert wait(win, lambda: started(win) and win.bar.fraction > 0)
    assert text(win, win.step_id) in ("Downloading Wine…", "Unpacking Wine…")
    assert get_wine.calls and get_wine.calls[0] is not threading.current_thread()
    # while it runs: no pills, the busy dock, and close is refused
    assert "Options" not in win.named
    win.on_close()
    assert win.root.winfo_exists()
    # a recheck after it: the probe is forgotten, then classify runs again
    win.wine_probe = probe = types.SimpleNamespace(
        forgotten=0, forget=lambda: setattr(probe, "forgotten",
                                            probe.forgotten + 1))
    before = len(get_wine.probes)
    get_wine.gate.set()
    assert wait(win, lambda: win.screen == "home" and not win.busy)
    assert probe.forgotten == 1
    assert settle(win)
    assert len(get_wine.probes) > before and get_wine.probes[-1] is probe


def test_get_wine_reports_megabytes_then_files(make, views, get_wine):
    views.table[FOUND] = _no_wine_view()
    win = make(FOUND)
    get_wine.phases = [("download", 5 << 20, 70 << 20)]
    get_wine.gate = threading.Event()
    win.run("get-wine")
    assert wait(win, lambda: started(win) and win.bar.fraction > 0)
    assert text(win, win.step_id) == "Downloading Wine…"
    assert text(win, win.step_count_id) == "5 of 70 MB"
    assert abs(win.bar.fraction - 5 / 70) < 1e-9
    # many megabytes never swap the loading screen
    art = win.art_index
    win._progress(30, 70, "Downloading Wine…", "30 of 70 MB")
    assert win.art_index == art
    win._progress(3, 12, "Unpacking Wine…", "3 of 12 files")
    assert text(win, win.step_id) == "Unpacking Wine…"
    assert text(win, win.step_count_id) == "3 of 12 files"
    get_wine.gate.set()
    assert wait(win, lambda: win.screen == "home")


def test_a_failed_get_wine_says_nothing_was_installed(make, views, get_wine):
    views.table[FOUND] = _no_wine_view()
    win = make(FOUND)
    get_wine.error = RuntimeError("the checksum did not match")
    win.run("get-wine")
    assert wait(win, lambda: win.screen == "failed")
    assert failure(win) == "The Wine download failed. Nothing was installed."
    assert win.details_open and win.bar.failed
    assert win.named["main"].label == "BACK"
    assert "the checksum did not match" in "\n".join(win.log_lines)


def test_a_failed_get_wine_says_the_download_failed_once(make, views, get_wine):
    """M4: "The Wine download failed: the Wine download failed: …"."""
    from installer import wine
    views.table[FOUND] = _no_wine_view()
    win = make(FOUND)
    get_wine.error = wine.WineError("the Wine download failed: no network")
    win.run("get-wine")
    assert wait(win, lambda: win.screen == "failed")
    lines = [line for line in win.log_lines if "no network" in line]
    assert lines == ["The Wine download failed: no network"]


def test_a_refused_get_wine_shows_the_reason(make, views, get_wine):
    views.table[FOUND] = _no_wine_view()
    win = make(FOUND)
    get_wine.error = runner.RefusedRun(
        runner.Refused("busy", "Another launcher is downloading Wine."))
    win.run("get-wine")
    assert wait(win, lambda: win.screen == "home" and not win.busy)
    assert win.note is not None
    # M1: the Wine wording, not the folder's
    assert win.note.title == "Another launcher is downloading Wine."
    assert win.dock_state[0] == "Another launcher is downloading Wine."
    assert win.dock_dot is not None and win.dock_state[2] == "amber"


def test_get_wine_is_a_run_with_its_own_texts():
    assert "get-wine" in gui_layout.RUNS
    assert gui_layout.BUSY_LABELS["get-wine"] == "Downloading Wine…"
    assert gui_layout.UNPACKING == "Unpacking Wine…"
    assert gui_layout.FAILED["get-wine"] == (
        "The Wine download failed. Nothing was installed.")


# --- M5: a menu entry the player removed stays removed (Linux) ---------------------

def _row_label(win, name):
    return win.canvas.itemcget(win.named[name].text_id, "text")


@pytest.fixture
def linux_menu(platform, views, monkeypatch, tmp_path):
    """The frozen window on Linux (classify takes the window's probe)."""
    frozen(monkeypatch, tmp_path)
    platform.NAME = "linux"
    platform.screen_size = lambda: (1920, 1080)
    platform.removes = []
    platform.remove_shortcut = lambda: platform.removes.append(1) or True
    monkeypatch.setattr(gui.launcher_state, "classify",
                        lambda game_dir, wine_probe=None:
                        views.table.get(str(game_dir)) or original())
    return platform


def test_a_removed_menu_entry_is_not_written_back(make, views, rec,
                                                  linux_menu):
    launcher_state.save_settings(linux_menu.data, launcher_state.Settings(
        shortcut_target="/old/place/BeachLifeRemaster", menu_entry="removed"))
    views.table[FOUND] = ready()
    win = make(FOUND)
    time.sleep(0.2)
    win.process_messages()
    assert linux_menu.shortcuts == []           # not on start
    win.run("repair")
    assert wait(win, lambda: not win.busy)
    assert settle(win)
    assert linux_menu.shortcuts == []           # nor after a run


def test_remove_then_add_the_menu_entry(make, views, linux_menu):
    launcher_state.save_settings(linux_menu.data, launcher_state.Settings(
        shortcut_target=sys.executable))        # the start leaves it alone
    views.table[FOUND] = ready()
    win = make(FOUND)
    win.show_panel("files")
    assert _row_label(win, "remove entry") == "Remove menu entry"
    win.named["remove entry"].invoke()
    assert linux_menu.removes == [1]
    assert launcher_state.load_settings(linux_menu.data).menu_entry == "removed"
    assert "remove entry" not in win.named
    assert _row_label(win, "add entry") == "Add menu entry"
    win.named["add entry"].invoke()
    assert len(linux_menu.shortcuts) == 1
    assert launcher_state.load_settings(linux_menu.data).menu_entry is None
    assert _row_label(win, "remove entry") == "Remove menu entry"
    assert "add entry" not in win.named


def test_the_menu_flag_round_trips_in_the_settings(tmp_path):
    s = launcher_state.Settings(menu_entry="removed")
    launcher_state.save_settings(tmp_path, s)
    assert launcher_state.load_settings(tmp_path).menu_entry == "removed"
