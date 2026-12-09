"""The launcher window's panels (Task 11): Options with Apply and the
Advanced fold (mockup 4), Game files, About.

The runner is a recording stand-in, and so are `launcher_state.classify`
and the platform (its data folder in tmp), so no test reads or writes the
real settings file or the real game. The game folder is a tmp folder, so
the Options' starting values can be read from real files. Skipped where Tk
cannot open a display.
"""
import dataclasses
import threading
import time
import types
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")       # no tkinter in the Linux test Python

from installer import gui, launcher_state, preflight, steps
from installer import gui_layout
from tkinter import filedialog
from tkinter import messagebox
import os
from installer import runner
import webbrowser
from installer.launcher_state import Kind, View

LICENCES = ["DDrawCompat: ISC", "Nunito: OFL", "Liberation Sans: OFL",
            "Wine (Linux): LGPL"]
SITE = "https://beachlife-remaster.netlify.app"
NOTE = ("The menus are always 1920x1080. Some changes rebuild the game files "
        "(about a minute).")
MADE = {"resolution": "2560x1440", "controls": False, "cursors": True,
        "wrapper": True, "multicore": False, "hud_scale": "1.25",
        "display_filter": "sharp", "target": "windows"}


# --- views -------------------------------------------------------------------

def original(game):
    report = preflight.Report(state=preflight.State.FRESH, game_dir=str(game),
                              edition="English",
                              messages=["Beach Life v1.1, original."])
    return View(Kind.ORIGINAL, "Not remastered yet", "", "install-remaster",
                report=report)


def made(version="1.2", options=None, edition="English", languages=()):
    return types.SimpleNamespace(version=version, edition=edition,
                                 options=dict(MADE if options is None
                                              else options),
                                 languages=list(languages))


def ready(game, options=None):
    return View(Kind.READY, "Ready to play",
                f"Remaster 1.2 · Game v1.1 English · 2560x1440 · {game}",
                "play", made=made("1.2", options))


# --- fixtures ------------------------------------------------------------------

@pytest.fixture
def platform(monkeypatch, tmp_path):
    """The platform layer: no search, a tmp data folder, elevation
    recorded."""
    real = gui.platforms.current()
    fake = types.SimpleNamespace(**{n: getattr(real, n) for n in real.INTERFACE})
    fake.NAME = "windows"
    fake.DEFAULT_TARGET = "windows"
    fake.find_game = lambda: None
    fake.data_dir = lambda: tmp_path / "data"
    fake.config_dir = lambda: tmp_path / "data"
    fake.can_elevate = lambda: True
    fake.restarts = []

    def restart_elevated(argv, cwd=None):
        fake.restarts.append(list(argv))
        return False                      # so the window stays open
    fake.restart_elevated = restart_elevated
    monkeypatch.setattr(gui.platforms, "current", lambda: fake)
    return fake


@pytest.fixture
def views(monkeypatch):
    """folder -> View for the stand-in classify (NO_GAME for anything
    else); `backup[folder]`: a backup there (the View's can_restore, as
    launcher_state sets it: a backup or a remaster)."""
    table, backups = {}, {}

    def classify(game_dir):
        key = None if game_dir is None else str(game_dir)
        v = table.get(key) or View(Kind.NO_GAME, "Where is your Beach Life?",
                                   "", "none")
        return dataclasses.replace(v, can_restore=bool(backups.get(key))
                                   or v.made is not None)

    monkeypatch.setattr(gui.launcher_state, "classify", classify)
    ns = types.SimpleNamespace(table=table, backups=backups, refusal=None)
    monkeypatch.setattr(gui.launcher_state, "check_run",
                        lambda kind, game_dir, target=None: ns.refusal)
    return ns


class Runner:
    """The runner, recorded: each call waits on `gate` when one is set,
    reports a step, and returns `result`."""

    def __init__(self):
        self.calls = []
        self.result = True
        self.gate = None

    def _go(self, name, args, log, progress, on_refused=None):
        self.calls.append((name, args))
        if self.gate is not None:
            self.gate.wait(10)
        progress(1, 2, "Step one")
        log("did a thing")
        return self.result

    def install(self, game, payload, options, log, progress, on_refused=None,
                pick_patch=None, on_updated=None):
        return self._go("install", (str(game), options), log, progress)

    def reconfigure(self, game, payload, options, log, progress,
                    on_refused=None):
        return self._go("reconfigure", (str(game), options), log, progress)

    def restore(self, game, log, on_refused=None):
        return self._go("restore", (str(game),), log, lambda *a: None)


@pytest.fixture
def rec(monkeypatch):
    r = Runner()
    for name in ("install", "reconfigure", "restore"):
        monkeypatch.setattr(runner, name, getattr(r, name))
    yield r
    if r.gate is not None:
        r.gate.set()


def wait(win, until, timeout=5.0):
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
def make(tk_root, platform, views, rec):
    tops = []

    def build(game, view=None, backup=False):
        if view is not None:
            views.table[str(game)] = view
        views.backups[str(game)] = backup
        top = tk.Toplevel(tk_root)
        tops.append(top)
        w = gui.LauncherWindow(top, str(game))
        assert settle(w)
        return w
    yield build
    for top in tops:
        if top.winfo_exists():
            top.destroy()


@pytest.fixture
def game(tmp_path):
    folder = tmp_path / "Beach Life"
    folder.mkdir()
    return folder


def text(win, item):
    return win.canvas.itemcget(item, "text")


def texts(win):
    return [text(win, i) for i in win.canvas.find_all()
            if win.canvas.type(i) == "text"]


def label(win, name):
    return text(win, win.named[name].text_id)


def top(win, name):
    return win.named[name].box[1]


# --- Options: the rows, the note, the buttons (mockup 4) ---------------------------

ROWS = ["resolution", "hud", "scaling", "controls", "cursors", "multicore"]
LABELS = ["Resolution", "HUD size", "Picture scaling",
          "Modern controls (WASD, Q/E, 1/2/3)", "48 px colour cursors",
          "Use multiple CPU cores (faster)"]


def test_options_rows_are_in_mockup_order(make, game):
    win = make(game, ready(game))
    win.show_panel("options")
    assert [label(win, n) for n in ROWS] == LABELS
    tops = [top(win, n) for n in ROWS]
    assert tops == sorted(tops) and len(set(tops)) == len(tops)
    assert win.named["resolution"].values == steps.SLOTS
    assert win.named["hud"].values == list(steps.HUD_SCALES.values())
    assert win.named["scaling"].values == list(steps.FILTER_LABELS.values())


def test_ddrawcompat_is_under_an_advanced_fold(make, game):
    win = make(game, ready(game))
    win.show_panel("options")
    assert "wrapper" not in win.named
    assert label(win, "advanced").startswith("Advanced")
    win.named["advanced"].invoke()
    assert label(win, "wrapper") == "Install DDrawCompat (untick for dgVoodoo2)"
    assert top(win, "wrapper") > top(win, "multicore")
    win.named["wrapper"].invoke()
    assert win.wrapper_var.get() is False
    win.named["advanced"].invoke()
    assert "wrapper" not in win.named


def test_the_fold_opens_by_itself_when_ddrawcompat_is_off(make, game):
    win = make(game, ready(game, {**MADE, "wrapper": False}))
    win.show_panel("options")
    assert "wrapper" in win.named


def test_the_open_fold_still_fits_above_the_buttons(make, game):
    win = make(game, ready(game))
    win.show_panel("options")
    win.named["advanced"].invoke()
    panel = tuple(win.px(v) for v in gui_layout.PANEL)
    buttons = min(win.named[n].box[1] for n in ("Apply", "Close"))
    for name in ROWS + ["wrapper"]:
        x0, y0, x1, y1 = win.named[name].box
        assert panel[0] <= x0 and x1 <= panel[2] and panel[1] <= y0
        assert y1 <= buttons
    note = next(i for i in win.canvas.find_all()
                if win.canvas.type(i) == "text" and text(win, i) == NOTE)
    assert win.canvas.bbox(note)[3] <= buttons


def remastered_in(game, languages=("Polish", "German", "French"),
                  edition="Polish", language=True):
    """A remaster of several languages, `edition` the current one; an older
    manifest's options lack "language" (`language=False`)."""
    options = {**MADE, "language": edition} if language else dict(MADE)
    return View(Kind.READY, "Ready to play", "", "play",
                made=made("1.2", options, edition, languages))


def test_options_lists_only_remastered_languages(make, game):
    win = make(game, remastered_in(game))
    win.show_panel("options")
    row = win.named["language"]
    assert label(win, "language") == "Language"
    assert row.values == ["French", "German", "Polish"]      # the game's order
    assert win.language_var.get() == "Polish"                 # the current one
    # a cycler row: after Picture scaling, before the tick boxes
    assert top(win, "scaling") < top(win, "language") < top(win, "controls")


@pytest.mark.parametrize("languages", [(), ("English",)])
def test_one_language_has_no_language_row(make, game, rec, languages):
    """A remaster of one language (or from before languages) has nothing to
    switch: no row, as Picture scaling has none where it does not apply, and
    Apply never names a language."""
    win = make(game, remastered_in(game, languages, "English"))
    win.show_panel("options")
    assert "language" not in win.named
    assert [label(win, n) for n in ROWS] == LABELS
    assert win._options().language == ""                     # noqa: SLF001


def test_before_an_install_there_is_no_language_row(make, game, rec):
    win = make(game, original(game))
    win.show_panel("options")
    assert "language" not in win.named
    win.close_panel()
    win.run("install")
    assert wait(win, lambda: not win.busy and rec.calls)
    assert rec.calls[0][1][1].language == ""      # the game's own Language=


def test_switching_language_is_a_reconfigure(make, game, rec):
    win = make(game, remastered_in(game))
    win.show_panel("options")
    win.named["language"].step(-1)                            # Polish -> German
    new = win._options()                                      # noqa: SLF001
    assert new.language == "German"
    assert runner.apply_kind({**MADE, "language": "Polish"}, new) == "reconfigure"
    win.named["Apply"].invoke()
    assert wait(win, lambda: not win.busy and rec.calls)
    name, (where, options) = rec.calls[0]
    assert (name, where) == ("reconfigure", str(game))
    assert options.language == "German"
    assert options.controls is False and options.resolution == "2560x1440"


@pytest.mark.parametrize("language", [True, False])
def test_the_current_language_is_no_change(make, game, rec, language):
    """Apply with the language as it is closes the panel, also for a
    manifest whose options lack the key (its edition is the language)."""
    win = make(game, remastered_in(game, language=language))
    win.show_panel("options")
    win.named["Apply"].invoke()
    assert win.panel is None and not win.busy and rec.calls == []


def test_the_language_row_and_the_open_fold_fit_above_the_buttons(make, game):
    """Eight rows (the language and DDrawCompat's): every row, and the note,
    above Apply and Close, and no two rows overlap."""
    win = make(game, remastered_in(game))
    win.show_panel("options")
    win.named["advanced"].invoke()
    names = ["resolution", "hud", "scaling", "language", "controls", "cursors",
             "multicore", "wrapper"]
    panel = tuple(win.px(v) for v in gui_layout.PANEL)
    buttons = min(win.named[n].box[1] for n in ("Apply", "Close"))
    boxes = [win.named[n].box for n in names]
    for x0, y0, x1, y1 in boxes:
        assert panel[0] <= x0 and x1 <= panel[2] and panel[1] <= y0
        assert y1 <= buttons
    for a, b in zip(boxes, boxes[1:]):
        assert a[3] <= b[1], (a, b)
    note = next(i for i in win.canvas.find_all()
                if win.canvas.type(i) == "text" and text(win, i) == NOTE)
    assert win.canvas.bbox(note)[3] <= buttons


def test_linux_has_no_picture_scaling_and_no_fold(make, game, platform):
    platform.NAME = "linux"
    win = make(game, ready(game))
    win.show_panel("options")
    for name in ("scaling", "advanced", "wrapper"):
        assert name not in win.named
    assert [label(win, n) for n in ROWS if n != "scaling"] == [
        lab for lab in LABELS if lab != "Picture scaling"]


def test_the_note_and_the_buttons(make, game):
    win = make(game, ready(game))
    win.show_panel("options")
    assert NOTE in texts(win)
    assert label(win, "Apply") == "Apply" and label(win, "Close") == "Close"
    apply, close = win.named["Apply"].box, win.named["Close"].box
    assert apply[2] < close[0] and apply[1] == close[1]
    assert win.named["Options"].active          # the open panel's pill
    assert win.named["main"].label == "PLAY"    # the dock stays


# --- Options: the starting values ------------------------------------------------

def test_starting_values_come_from_the_manifest(make, game):
    (game / "BeachLife.ini").write_bytes(b"[Video]\r\nHudScale=1\r\n")
    win = make(game, ready(game))
    assert win.res_var.get() == "2560x1440"
    assert win.controls_var.get() is False
    assert win.cursors_var.get() is True
    assert win.multicore_var.get() is False
    assert win.hud_scale_var.get() == "Up to 1.25x"
    assert win.display_filter_var.get() == "Sharp"


def test_starting_values_come_from_the_folder(make, game):
    (game / "BeachLife.ini").write_bytes(
        b"[Video]\r\nResWidth=1366\r\nResHeight=768\r\nHudScale=1\r\n")
    (game / "DDrawCompat-BeachLife.ini").write_bytes(
        b"DisplayFilter = integer\r\n")
    win = make(game, original(game))
    assert win.res_var.get() == "1366x768"
    assert win.hud_scale_var.get() == "Classic (1x)"
    assert win.display_filter_var.get() == "Pixel-perfect"
    assert win.multicore_var.get() is True


def test_starting_values_else_the_defaults(make, game):
    (game / "BeachLife.ini").write_bytes(
        b"[Video]\r\nResWidth=800\r\nResHeight=600\r\n")
    win = make(game, original(game))
    d = steps.Options()
    assert win.res_var.get() == d.resolution        # 800x600 is no slot
    assert win.hud_scale_var.get() == "Auto"
    assert win.display_filter_var.get() == "Smooth"
    assert (win.controls_var.get(), win.cursors_var.get(),
            win.wrapper_var.get(), win.multicore_var.get()) == (
        d.controls, d.cursors, d.wrapper, d.multicore)


def test_a_resolution_picked_in_the_game_wins_over_the_manifest(make, game):
    """M3 (controller's ruling): the live INI holds a slot, so Options start
    from it, not from what the remaster was made with."""
    (game / "BeachLife.ini").write_bytes(
        b"[Video]\r\nResWidth=1366\r\nResHeight=768\r\n")
    win = make(game, ready(game))                # the manifest: 2560x1440
    assert win.res_var.get() == "1366x768"
    assert win.controls_var.get() is False       # the rest: the manifest's


def test_a_live_resolution_that_is_no_slot_keeps_the_manifests(make, game):
    (game / "BeachLife.ini").write_bytes(
        b"[Video]\r\nResWidth=800\r\nResHeight=600\r\n")
    win = make(game, ready(game))
    assert win.res_var.get() == "2560x1440"


@pytest.mark.parametrize("kind", ["repair", "update"])
def test_repair_and_update_keep_the_resolution_picked_in_the_game(
        make, game, rec, kind):
    (game / "BeachLife.ini").write_bytes(
        b"[Video]\r\nResWidth=1280\r\nResHeight=720\r\n")
    view = ready(game) if kind == "repair" else View(
        Kind.OUTDATED, "Remaster 1.1 installed; this launcher has 1.2", "",
        "update", made=made("1.1"))
    win = make(game, view)
    win.run(kind)
    assert wait(win, lambda: not win.busy and rec.calls)
    options = rec.calls[0][1][1]
    assert options.resolution == "1280x720"
    assert options.display_filter == "sharp"     # the manifest's


def test_apply_with_only_the_in_game_resolution_different_does_nothing(
        make, game, rec):
    (game / "BeachLife.ini").write_bytes(
        b"[Video]\r\nResWidth=1366\r\nResHeight=768\r\n")
    win = make(game, ready(game))
    win.show_panel("options")
    win.named["Apply"].invoke()
    time.sleep(0.05)
    win.process_messages()
    assert win.panel is None and rec.calls == []


def test_hud_size_comes_from_the_live_ini(make, game, tmp_path, platform):
    """M4: the game reads its VirtualStore copy when there is one; so do
    the Options' starting values, for the HUD size as for the resolution."""
    (game / "BeachLife.ini").write_bytes(b"[Video]\r\nHudScale=1\r\n")
    copy = tmp_path / "VirtualStore.ini"
    copy.write_bytes(b"[Video]\r\nHudScale=1.25\r\n")
    platform.live_ini = lambda g, **k: (copy, copy)
    win = make(game, original(game))
    assert win.hud_scale_var.get() == "Up to 1.25x"


def test_another_folder_starts_from_its_own_values(make, game, tmp_path, views):
    win = make(game, ready(game))
    assert win.controls_var.get() is False
    other = tmp_path / "Other"
    other.mkdir()
    views.table[str(other)] = original(other)
    win.set_folder(other)
    assert settle(win)
    assert win.controls_var.get() is True
    assert win.res_var.get() == "1920x1080"


# --- Options: Apply --------------------------------------------------------------

def test_before_any_install_apply_is_hidden_and_the_choices_kept(make, game, rec):
    win = make(game, original(game))
    win.show_panel("options")
    assert "Apply" not in win.named
    assert label(win, "Close") == "Close"
    win.named["resolution"].invoke()             # 1920x1080 -> 2560x1440
    win.named["cursors"].invoke()
    win.close_panel()
    win.run("install")
    assert wait(win, lambda: not win.busy and rec.calls)
    options = rec.calls[0][1][1]
    assert options.resolution == "2560x1440" and options.cursors is False


def test_apply_with_nothing_changed_closes_the_panel(make, game, rec):
    win = make(game, ready(game))
    win.show_panel("options")
    win.named["Apply"].invoke()
    assert win.panel is None and not win.busy
    assert rec.calls == []


def test_apply_reconfigures_with_the_busy_dock(make, game, rec):
    win = make(game, ready(game))
    win.show_panel("options")
    win.named["resolution"].invoke()             # 2560x1440 -> 1280x720
    win.named["hud"].invoke()
    rec.gate = threading.Event()
    win.named["Apply"].invoke()
    assert wait(win, lambda: win.busy)
    assert win.screen == "installing" and win.kind == "apply"
    assert text(win, win.step_id) == gui_layout.BUSY_LABELS["apply"]
    assert wait(win, lambda: rec.calls)
    name, (where, options) = rec.calls[0]
    assert name == "reconfigure" and where == str(game)
    assert options == steps.Options(
        resolution="1280x720", controls=False, cursors=True, wrapper=True,
        multicore=False, hud_scale="1", display_filter="sharp",
        target="windows")
    rec.gate.set()
    assert wait(win, lambda: not win.busy and win.screen == "home")


def test_apply_keeps_the_installed_target(make, game, rec, platform):
    platform.DEFAULT_TARGET = "wine"
    win = make(game, ready(game))
    win.show_panel("options")
    win.named["resolution"].invoke()
    win.named["Apply"].invoke()
    assert wait(win, lambda: not win.busy and rec.calls)
    assert rec.calls[0][1][1].target == "windows"


def test_apply_on_a_windows_copy_takes_this_systems_target(make, game, rec,
                                                           platform):
    """M9: a "Remastered for Windows" folder on Linux kept target
    "windows" through Apply; Apply there is the install for this system."""
    from installer import launch
    platform.NAME, platform.DEFAULT_TARGET = "linux", "wine"
    platform.screen_size = lambda: None
    b = launch.Blocked("windows-copy", "Remastered for Windows.")
    view = dataclasses.replace(ready(game), kind=Kind.BLOCKED,
                               title="Remastered for Windows",
                               action="install-here", blocked=b)
    win = make(game, view)
    win.show_panel("options")
    win.named["resolution"].invoke()
    win.named["Apply"].invoke()
    assert wait(win, lambda: not win.busy and rec.calls)
    name, (where, options) = rec.calls[0]
    assert name == "install" and options.target == "wine"


def test_a_failed_apply_says_so(make, game, rec):
    rec.result = False
    win = make(game, ready(game))
    win.show_panel("options")
    win.named["multicore"].invoke()
    win.named["Apply"].invoke()
    assert wait(win, lambda: win.screen == "failed")
    shown = f"{text(win, win.dock_title_id)} {text(win, win.dock_detail_id)}"
    assert shown == gui_layout.FAILED["apply"] == ("Apply failed. Use Repair in Game "
                                            "files.")
    assert win.details_open


def test_apply_reinstalls_when_controls_change(make, game, rec):
    win = make(game, ready(game))
    win.show_panel("options")
    win.named["controls"].invoke()
    win.named["Apply"].invoke()
    assert wait(win, lambda: win.kind == "apply-reinstall")
    assert wait(win, lambda: not win.busy and rec.calls)
    name, (where, options) = rec.calls[0]
    assert name == "install" and where == str(game)
    assert options.controls is True and options.resolution == "2560x1440"
    assert options.target == "windows"


def test_apply_on_an_older_remaster_reinstalls(make, game, rec):
    """A reconfigure would put this payload's renderer beside an older
    remaster's exe; the older remaster is rebuilt instead."""
    old = View(Kind.OUTDATED, "Remaster 1.1 installed; this launcher has 1.2",
               "", "update", made=made("1.1"))
    win = make(game, old)
    win.show_panel("options")
    win.named["resolution"].invoke()
    win.named["Apply"].invoke()
    assert wait(win, lambda: win.kind == "apply-reinstall")
    assert wait(win, lambda: not win.busy and rec.calls)
    assert rec.calls[0][0] == "install"


def unwritable(views, elevate=True):
    views.refusal = launcher_state.Refusal(
        "unwritable", "This folder cannot be written to.",
        "Use Restart as administrator, or move the game out of Program Files.",
        "restart-elevated" if elevate else "none")


def test_apply_on_an_unwritable_folder_offers_restart(make, game, rec,
                                                      platform, views):
    unwritable(views)
    win = make(game, ready(game))
    win.show_panel("options")
    win.named["resolution"].invoke()
    win.named["Apply"].invoke()
    assert wait(win, lambda: win.apply_refused)
    assert not win.busy and rec.calls == []
    assert "Apply" not in win.named
    restart = win.named["restart"]
    assert restart.label == "Restart as administrator"
    assert any(t.startswith("This folder cannot be written to.")
               for t in texts(win))
    restart.invoke()
    assert platform.restarts and platform.restarts[0][-2:] == [
        "--game-dir", str(game)]


def test_apply_on_an_unwritable_folder_without_elevation(make, game, rec,
                                                         platform, views):
    platform.can_elevate = lambda: False
    unwritable(views, elevate=False)
    win = make(game, ready(game))
    win.show_panel("options")
    win.named["resolution"].invoke()
    win.named["Apply"].invoke()
    assert wait(win, lambda: win.apply_refused)
    assert not win.busy and rec.calls == []
    assert "restart" not in win.named
    assert any(t.startswith("This folder cannot be written to.")
               for t in texts(win))


def test_the_window_has_no_write_probe_of_its_own():
    """The probe runs on the worker (launcher_state.check_run, through
    preflight.writable), never on the Tk thread."""
    assert not hasattr(gui, "_writable")


# --- Game files ------------------------------------------------------------------

FILES = ["repair", "uninstall", "change folder", "open folder", "show log"]
FILE_LABELS = ["Repair", "Uninstall remaster", "Change game folder",
               "Open game folder", "Show log"]


def test_game_files_rows(make, game):
    win = make(game, ready(game), backup=True)
    win.show_panel("files")
    assert [label(win, n) for n in FILES] == FILE_LABELS
    tops = [top(win, n) for n in FILES]
    assert tops == sorted(tops)
    assert all(win.named[n].enabled for n in FILES)
    assert win.named["Game files"].active


def test_repair_reinstalls_with_the_saved_options(make, game, rec):
    win = make(game, ready(game), backup=True)
    win.show_panel("files")
    win.named["repair"].invoke()
    assert wait(win, lambda: win.kind == "repair")
    assert wait(win, lambda: not win.busy and rec.calls)
    name, (_, options) = rec.calls[0]
    assert name == "install" and options.resolution == "2560x1440"


def test_uninstall_asks_then_restores(make, game, rec, monkeypatch):
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **k: True)
    win = make(game, ready(game), backup=True)
    win.show_panel("files")
    win.named["uninstall"].invoke()
    assert wait(win, lambda: not win.busy and rec.calls)
    assert rec.calls[0] == ("restore", (str(game),))


def test_repair_and_uninstall_greyed_when_not_remastered(make, game):
    win = make(game, original(game))
    win.show_panel("files")
    assert not win.named["repair"].enabled
    assert not win.named["uninstall"].enabled
    assert win.named["change folder"].enabled


def test_change_game_folder_opens_the_chooser(make, game, tmp_path, monkeypatch):
    other = tmp_path / "Elsewhere"
    other.mkdir()
    asked = []
    monkeypatch.setattr(filedialog, "askdirectory",
                        lambda **k: asked.append(k) or str(other))
    win = make(game, ready(game))
    win.show_panel("files")
    win.named["change folder"].invoke()
    assert asked and win._game() == str(other)


def test_open_game_folder(make, game, monkeypatch, platform):
    from installer.platforms import windows
    platform.open_folder = windows.open_folder   # Windows: Explorer
    opened = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    win = make(game, ready(game))
    win.show_panel("files")
    win.named["open folder"].invoke()
    assert opened == [str(game)]


def test_show_log_opens_details(make, game):
    win = make(game, ready(game))
    win.show_panel("files")
    win.named["show log"].invoke()
    assert win.details_open


# --- About -----------------------------------------------------------------------

def test_about_shows_versions_link_and_licences(make, game, monkeypatch,
                                               platform):
    """The link opens through the platform (I4: on Linux `xdg-open` with
    the clean environment; on Windows the browser, as before)."""
    opened = []
    platform.open_url = lambda url: opened.append(url)
    monkeypatch.setattr(webbrowser, "open",
                        lambda *a, **k: pytest.fail("not through the platform"))
    win = make(game, ready(game))
    win.show_panel("about")
    shown = texts(win)
    assert f"Beach Life Remaster {steps.REMASTER_VERSION}" in shown
    assert "Game v1.1 English" in shown
    for line in LICENCES:
        assert line in shown
    # unshield is not shipped (iscab.py only follows its format notes).
    assert not any("unshield" in t for t in shown)
    assert opened == []                          # no network until a click
    win.named["website"].invoke()
    assert opened == [SITE]
    assert win.named["About"].active


def test_about_without_a_game_leaves_the_game_out(make, game):
    win = make(game)                             # NO_GAME
    win.show_panel("about")
    shown = texts(win)
    assert f"Beach Life Remaster {steps.REMASTER_VERSION}" in shown
    assert not any(t.startswith("Game v") for t in shown)


def test_about_names_an_original_games_edition(make, game):
    win = make(game, original(game))
    win.show_panel("about")
    assert "Game v1.1 English" in texts(win)


# --- the Linux panels (stage 4, Task 6) ------------------------------------------

@pytest.fixture(autouse=True)
def _linux_classify(monkeypatch, views):
    """On Linux the window passes its Wine probe to classify."""
    inner = gui.launcher_state.classify
    monkeypatch.setattr(gui.launcher_state, "classify",
                        lambda game_dir, wine_probe=None: inner(game_dir))


def on_linux(platform, removed=True):
    platform.NAME = "linux"
    platform.removes = []

    def remove_shortcut():
        platform.removes.append(1)
        return removed
    platform.remove_shortcut = remove_shortcut
    # The window never reads the screen itself (it runs xrandr).
    platform.screen_size = lambda: pytest.fail("the window read the screen")


def linux_view(game, screen=(1366, 768), gamescope=False, wine=None):
    facts = {"screen": screen, "gamescope": gamescope}
    if wine:
        facts["wine"] = wine
    return dataclasses.replace(ready(game), facts=facts)


def res_values(win):
    return win.named["resolution"].values


def test_linux_options_skip_resolutions_larger_than_the_screen(
        make, game, platform):
    on_linux(platform)
    win = make(game, linux_view(game, (1920, 1080)))
    win.show_panel("options")
    assert res_values(win) == ["1280x720", "1366x768", "1920x1080"]
    win2 = make(game, linux_view(game, (1366, 768)))
    win2.show_panel("options")
    assert res_values(win2) == ["1280x720", "1366x768"]


def test_linux_options_keep_every_slot_with_gamescope_or_an_unknown_screen(
        make, game, platform):
    on_linux(platform)
    win = make(game, linux_view(game, (1366, 768), gamescope=True))
    win.show_panel("options")
    assert res_values(win) == steps.SLOTS
    win = make(game, linux_view(game, None))
    win.show_panel("options")
    assert res_values(win) == steps.SLOTS


def test_linux_options_keep_a_saved_resolution_that_is_too_large_with_a_note(
        make, game, platform):
    on_linux(platform)
    win = make(game, linux_view(game, (1920, 1080)))     # saved: 2560x1440
    assert win.res_var.get() == "2560x1440"
    win.show_panel("options")
    assert win.named["resolution"].var.get() == "2560x1440"
    assert "Larger than this screen" in shown_texts(win)
    win.res_var.set("1920x1080")
    win._redraw()
    assert "Larger than this screen" not in shown_texts(win)


def shown_texts(win):
    c = win.canvas
    return [text(win, i) for i in c.find_all()
            if c.type(i) == "text" and c.itemcget(i, "state") != "hidden"]


def test_linux_options_note_follows_the_resolution_cycled_to(make, game,
                                                             platform):
    """I7: the note stayed after cycling to a slot that fits (it was
    computed at draw time only); the note under it makes room for it."""
    on_linux(platform)
    win = make(game, linux_view(game, (1920, 1080)))     # saved: 2560x1440
    win.show_panel("options")
    note_y = lambda: win.canvas.coords(                  # noqa: E731
        next(i for i in win.canvas.find_all()
             if win.canvas.type(i) == "text" and text(win, i) == NOTE))[1]
    below = note_y()
    cycler = win.named["resolution"]
    seen = []
    assert "Larger than this screen" in shown_texts(win)
    for _ in cycler.values:
        cycler.invoke()
        seen.append((win.res_var.get(),
                     "Larger than this screen" in shown_texts(win), note_y()))
    up = below - win.px(20)
    assert seen == [("1280x720", False, up), ("1366x768", False, up),
                    ("1920x1080", False, up)]
    win.res_var.set("2560x1440")                     # back: it returns
    assert "Larger than this screen" in shown_texts(win)
    assert note_y() == below
    win.close_panel()
    win.res_var.set("2560x1440")                     # no panel: nothing drawn
    assert "Larger than this screen" not in shown_texts(win)


def test_linux_game_files_names_the_wine_and_removes_the_menu_entry(
        make, game, platform):
    on_linux(platform)
    win = make(game, linux_view(game, wine="11.0 (downloaded)"))
    win.show_panel("files")
    assert "Wine 11.0 (downloaded)" in texts(win)
    assert label(win, "remove entry") == "Remove menu entry"
    win.named["remove entry"].invoke()
    assert platform.removes == [1]
    assert "Menu entry removed." in texts(win)
    win.close_panel()
    win.show_panel("files")
    assert "Menu entry removed." not in texts(win)     # said once


def test_linux_remove_menu_entry_says_when_there_was_none(
        make, game, platform):
    on_linux(platform, removed=False)
    win = make(game, linux_view(game, wine="11.0 (downloaded)"))
    win.show_panel("files")
    win.named["remove entry"].invoke()
    assert "There was no menu entry to remove." in texts(win)


def test_linux_about_says_experimental(make, game, platform):
    on_linux(platform)
    win = make(game, linux_view(game))
    win.show_panel("about")
    assert (f"Beach Life Remaster {steps.REMASTER_VERSION} · Linux "
            "(experimental)") in texts(win)


def test_windows_panels_are_unchanged(make, game):
    win = make(game, ready(game))
    win.show_panel("options")
    assert res_values(win) == steps.SLOTS
    shown = texts(win)
    assert NOTE in shown and "Larger than this screen" not in shown
    win.show_panel("files")
    assert [label(win, n) for n in win.named
            if n in FILES] == FILE_LABELS
    assert "remove entry" not in win.named
    assert not any(t.startswith("Wine ") for t in texts(win))
    win.show_panel("about")
    shown = texts(win)
    assert f"Beach Life Remaster {steps.REMASTER_VERSION}" in shown
    assert not any("experimental" in t for t in shown)
