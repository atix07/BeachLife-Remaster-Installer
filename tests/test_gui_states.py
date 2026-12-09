"""The launcher window's states (Task 9): the dock for every `Kind`, the
first-start tiles (mockups 1 and 2), the settings file, restart as
administrator, and the command line.

`launcher_state.classify` and `check_disc` are monkeypatched to return a
`View`, and the platform is a stand-in (its data folder in tmp), so no test
reads or writes the real settings file. Skipped where Tk cannot open a
display.
"""
import contextlib
import sys
import threading
import time
import types
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")       # no tkinter in the Linux test Python

from installer import gui, launch, launcher_state, preflight
from installer import gui_layout
from tkinter import filedialog
from tkinter import font as tkfont
from installer import gui_widgets as W
from installer.launcher_state import Kind, Settings, View

FOUND = r"C:\Program Files (x86)\Eidos Interactive\Beach Life"
TARGET = r"C:\Games\Beach Life"
# the tile names the image by its file name, which the window takes with the
# system's own path rules: a path of the system the test runs on
ISO = (r"D:\Downloads\Beachlife.iso" if sys.platform == "win32"
       else "/home/player/Downloads/Beachlife.iso")

ORIGINAL_DETAIL = ("Your original files are backed up first, and one click "
                   "puts them back.")
DISC_DETAIL = ("The game is unpacked from your disc image and checked file by "
               "file, then remastered.")
NOT_FOUND = ("No Beach Life found on this PC. Point the launcher at the "
             "folder that holds BeachLife.exe.")
DISC_COPY = ("Pick your Beach Life .iso file or the disc drive. The launcher "
             "unpacks the game and remasters it in one go.")


# --- views -------------------------------------------------------------------

def no_game():
    return View(Kind.NO_GAME, "Where is your Beach Life?", "", "none")


def original(game=FOUND, message="Beach Life v1.1, original and unmodified."):
    report = preflight.Report(state=preflight.State.FRESH, game_dir=game,
                              messages=[message])
    return View(Kind.ORIGINAL, "Not remastered yet", ORIGINAL_DETAIL,
                "install-remaster", report=report)


def made(version):
    return types.SimpleNamespace(version=version, options={},
                                 edition="English")


def ready(game=TARGET):
    return View(Kind.READY, "Ready to play",
                f"Remaster 1.2 · Game v1.1 English · 1920x1080 · {game}",
                "play", made=made("1.2"))


def outdated():
    return View(Kind.OUTDATED, "Remaster 1.1 installed; this launcher has 1.2",
                "", "update", made=made("1.1"))


def refused(title, action, game=FOUND):
    report = preflight.Report(state=preflight.State.NOT_WRITABLE, game_dir=game,
                              messages=[title])
    return View(Kind.REFUSED, title, "", action, report=report)


def blocked():
    b = launch.Blocked("running", "Beach Life is already running.")
    return View(Kind.BLOCKED, b.detail, "", "none", made=made("1.2"), blocked=b)


def disc_ready(target=TARGET):
    return View(Kind.DISC_READY, "Ready to install", DISC_DETAIL, "install",
                facts={"disc": "Beach Life, English disc", "needs_gb": 1.2,
                       "target": str(target)})


# --- fixtures ------------------------------------------------------------------

@pytest.fixture
def platform(monkeypatch, tmp_path):
    """The platform layer, with the search, the default folder, the data
    folder and the elevation stubbed."""
    real = gui.platforms.current()
    fake = types.SimpleNamespace(**{n: getattr(real, n) for n in real.INTERFACE})
    fake.NAME = "windows"      # these tests are the Windows window's; the Linux
    # ones set NAME = "linux" on top
    fake.found = None
    fake.find_game = lambda: fake.found
    fake.default_game_dir = lambda: Path(TARGET)
    fake.data = tmp_path / "data"
    fake.data_dir = lambda: fake.data
    fake.config_dir = lambda: fake.data
    fake.can_elevate = lambda: True
    fake.restarts, fake.cwds, fake.allow = [], [], True

    def restart(argv, cwd=None):
        fake.restarts.append(list(argv))
        fake.cwds.append(cwd)
        return fake.allow
    fake.restart_elevated = restart
    monkeypatch.setattr(gui.platforms, "current", lambda: fake)
    return fake


class Views(dict):
    """folder -> View for the stand-in classify; NO_GAME for anything else."""
    calls: list
    discs: list


@pytest.fixture
def views(monkeypatch):
    table = Views()
    table.calls, table.discs = [], []
    table.disc_view = None

    def classify(game_dir):
        table.calls.append((game_dir, threading.current_thread()))
        key = None if game_dir is None else str(game_dir)
        return table.get(key) or no_game()

    def check_disc(disc_path, target_dir, payload_dir):
        table.discs.append((str(disc_path), str(target_dir),
                            threading.current_thread()))
        return table.disc_view or disc_ready(target_dir)
    monkeypatch.setattr(gui.launcher_state, "classify", classify)
    monkeypatch.setattr(gui.launcher_state, "check_disc", check_disc)
    return table


def settle(win, timeout=5.0):
    """Until the worker's checks have come back and been drawn."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        win.process_messages()
        if not win.refreshing:
            return True
        time.sleep(0.01)
    return False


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


def dock(win):
    c = win.canvas
    return (c.itemcget(win.dock_title_id, "text"),
            c.itemcget(win.dock_detail_id, "text"))


def main(win):
    m = win.named["main"]
    return m.label, m.enabled


def tile_text(win, which):
    """The tile's text items joined in the order they were drawn."""
    c = win.canvas
    return "".join(c.itemcget(i, "text")
                   for i in c.find_withtag(f"tile-{which}")
                   if c.type(i) == "text")


def label(win, name):
    return win.named[name].label


def click(win, x, y):
    """A left click at canvas (x, y), through the canvas's hit map (the
    test window is never mapped, so a generated event would not arrive)."""
    W._HitMap.of(win.canvas)._click(types.SimpleNamespace(x=x, y=y))


# --- one test per Kind ------------------------------------------------------------

def test_no_game_greys_install_on_the_tiles(make):
    win = make("")
    assert dock(win)[0] == "Where is your Beach Life?"
    assert main(win) == ("INSTALL", False)
    assert win.dock_dot.colour == W.DOTS["grey"]
    assert win.tiles_shown and win.logo == "none"
    assert win.selected_tile is None


def test_original_fills_the_left_tile(make, views):
    views[FOUND] = original()
    win = make(FOUND)
    assert dock(win) == ("Not remastered yet", ORIGINAL_DETAIL)
    assert main(win) == ("INSTALL REMASTER", True)
    assert win.dock_dot.colour == W.AMBER
    assert win.tiles_shown and win.selected_tile == "folder"


def test_disc_ready_fills_the_right_tile(make, views, monkeypatch):
    win = make("")
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **k: ISO)
    win.named["disc-choose"].invoke()
    assert settle(win)
    assert dock(win) == ("Ready to install", DISC_DETAIL)
    assert main(win) == ("INSTALL", True)
    assert win.dock_dot.colour == W.AMBER
    assert win.tiles_shown and win.selected_tile == "disc"


def test_ready_shows_the_big_logo_and_play(make, views):
    views[TARGET] = ready()
    win = make(TARGET)
    title, detail = dock(win)
    assert title == "Ready to play"
    assert detail.startswith("Remaster 1.2 · Game v1.1 English · 1920x1080")
    assert detail.endswith("Beach Life")
    assert main(win) == ("PLAY", True)
    assert win.dock_dot.colour == W.GREEN
    assert not win.tiles_shown and win.logo == "big"
    assert not [n for n in win.named if n.startswith(("folder-", "disc-"))]


def test_outdated_offers_update_and_play_the_old_one(make, views, monkeypatch):
    views[TARGET] = outdated()
    win = make(TARGET)
    assert dock(win)[0] == "Remaster 1.1 installed; this launcher has 1.2"
    assert main(win) == ("UPDATE", True)
    assert win.dock_dot.colour == W.AMBER
    assert not win.tiles_shown
    link = win.named["play-old"]
    assert link.label == "Play 1.1" and link.kind == "link"
    assert link.box[2] < win.named["main"].box[0]
    # (what it does is tested in test_gui_play.py)


def test_refused_unwritable_offers_restart_as_administrator(make, views,
                                                            platform):
    views[FOUND] = refused("The launcher cannot write to this folder.",
                           "restart-elevated")
    win = make(FOUND)
    assert dock(win)[0] == "The launcher cannot write to this folder."
    assert main(win) == ("RESTART AS ADMINISTRATOR", True)
    assert win.dock_dot.colour == W.AMBER
    win.named["main"].invoke()
    assert platform.restarts == [["-m", "installer.gui", "--window",
                                  "--game-dir", FOUND]]
    # from source the elevated Python starts in the project, where
    # `installer` imports (ShellExecute would start it in System32)
    project = Path(gui.__file__).resolve().parents[1]
    assert platform.cwds == [str(project)]
    assert (project / "installer" / "gui.py").is_file()
    assert not win.root.winfo_exists()


def test_restart_when_frozen_passes_only_the_window_args(make, views, platform,
                                                         monkeypatch):
    views[FOUND] = refused("Cannot write here.", "restart-elevated")
    win = make(FOUND)
    monkeypatch.setattr(gui.sys, "frozen", True, raising=False)
    win.named["main"].invoke()
    assert platform.restarts == [["--window", "--game-dir", FOUND]]
    assert platform.cwds == [None]


def test_a_long_refusal_keeps_its_last_words_in_the_tile(make, views):
    """preflight's unwritable message is four lines in the tile: the path
    gives up its second line so the advice is not cut (the owner's
    screenshot 9)."""
    message = ("This folder cannot be written to, so the install would fail "
               "part way through. Close the game if it is running. Use "
               "Restart as administrator, or move the game out of Program "
               "Files.")
    views[FOUND] = refused(message, "restart-elevated")
    win = make(FOUND)
    text = tile_text(win, "folder")
    assert text.endswith(message)
    assert "…" in text and "Beach Life" in text
    # the dock's title, too long beside RESTART AS ADMINISTRATOR, is cut at
    # the end of a clause rather than mid-sentence
    assert dock(win)[0] == "This folder cannot be written to…"


def test_fit_clause_prefers_a_clause_end():
    font = types.SimpleNamespace(measure=len)
    assert gui_layout._fit_clause(font, "short", 10) == "short"
    assert gui_layout._fit_clause(font, "One two, three four. Five", 12) == "One two…"
    assert gui_layout._fit_clause(font, "One two, three four. Five", 20) == (
        "One two, three four…")
    # no clause end that fits: cut at the end, as _fit_end
    assert gui_layout._fit_clause(font, "Onetwothree, four", 6) == (
        gui_layout._fit_end(font, "Onetwothree, four", 6))


def test_a_short_refusal_keeps_the_whole_path(make, views):
    views[FOUND] = refused("The launcher cannot write to this folder.",
                           "restart-elevated")
    win = make(FOUND)
    assert tile_text(win, "folder") == (
        gui_layout.FOLDER_TITLE + FOUND + "The launcher cannot write to this folder.")


def test_restart_refused_by_windows_says_so(make, views, platform):
    views[FOUND] = refused("Cannot write here.", "restart-elevated")
    platform.allow = False
    win = make(FOUND)
    win.named["main"].invoke()
    assert win.root.winfo_exists()
    assert dock(win)[1] == ("Windows did not allow it. Run the launcher as "
                            "administrator yourself.")


def test_refused_folder_offers_another(make, views, monkeypatch):
    views[FOUND] = refused("This Beach Life is not the version the remaster "
                           "supports.", "choose-folder")
    win = make(FOUND)
    assert dock(win)[0].startswith("This Beach Life is not the version")
    assert main(win) == ("CHOOSE ANOTHER FOLDER", True)
    assert win.dock_dot.colour == W.AMBER
    asked = []
    monkeypatch.setattr(filedialog, "askdirectory",
                        lambda **k: asked.append(k) or "")
    win.named["main"].invoke()
    assert asked


def test_a_damaged_remaster_record_says_so_plainly(make, views):
    """M10: a plain title and the way out; the raw path and JSON error only
    in Details."""
    raw = rf"{FOUND}\.remaster\manifest.json could not be read: Expecting ..."
    views[FOUND] = View(Kind.REFUSED, launcher_state.DAMAGED,
                        launcher_state.WAY_OUT, "choose-folder", log=[raw])
    win = make(FOUND)
    assert dock(win) == ("This folder's remaster record is damaged.",
                         "In Game files, use Uninstall remaster, then install "
                         "again.")
    assert main(win) == ("CHOOSE ANOTHER FOLDER", True)
    assert raw in win.log_lines
    assert "could not be read" not in "".join(dock(win))


def test_a_blocked_folder_is_checked_again_when_the_window_gets_the_focus(
        make, views):
    """M1: open the launcher while the game runs, close the game, come
    back: the window re-classifies on <FocusIn> (at most once per 2 s) and
    PLAY is live again."""
    views[TARGET] = blocked()
    win = make(TARGET)
    assert win.root.bind("<FocusIn>")             # bound on the window
    now = [100.0]
    win.clock = lambda: now[0]
    views.calls.clear()
    views[TARGET] = ready()
    win._focus_in()                                # noqa: SLF001
    assert settle(win)
    assert len(views.calls) == 1
    assert dock(win)[0] == "Ready to play" and main(win) == ("PLAY", True)
    # a READY folder is not checked on every focus
    now[0] += 10
    win._focus_in()                                # noqa: SLF001
    assert settle(win) and len(views.calls) == 1


def test_the_focus_check_is_debounced(make, views):
    views[TARGET] = blocked()
    win = make(TARGET)
    now = [100.0]
    win.clock = lambda: now[0]
    views.calls.clear()
    win._focus_in()                                # noqa: SLF001
    assert settle(win)
    now[0] += 1.0
    win._focus_in()                                # noqa: SLF001
    assert settle(win) and len(views.calls) == 1
    now[0] += 1.5
    win._focus_in()                                # noqa: SLF001
    assert settle(win) and len(views.calls) == 2


def test_close_the_game_first_is_checked_again_on_focus(make, views):
    """A run refused because the game was running: back in the window, the
    note goes and the folder is checked again."""
    views[FOUND] = original()
    win = make(FOUND)
    win.note = launcher_state.Refusal("running", "Close the game first")
    win._show_state()                              # noqa: SLF001
    assert dock(win)[0] == "Close the game first"
    views.calls.clear()
    win._focus_in()                                # noqa: SLF001
    assert settle(win)
    assert len(views.calls) == 1 and win.note is None
    assert dock(win)[0] == "Not remastered yet"
    # an unwritable note stays (closing a game does not change that)
    win.note = launcher_state.Refusal("unwritable", "This folder cannot be "
                                      "written to.")
    win.clock = lambda: 1e9
    win._focus_in()                                # noqa: SLF001
    assert settle(win) and len(views.calls) == 1 and win.note is not None


def test_blocked_greys_the_button(make, views):
    views[TARGET] = blocked()
    win = make(TARGET)
    assert dock(win)[0] == "Beach Life is already running."
    label_, enabled = main(win)
    assert not enabled
    assert win.dock_dot.colour == W.AMBER
    assert not win.tiles_shown


# --- the tiles' copy (mockups 1 and 2) ---------------------------------------------

def test_the_left_tile_when_the_game_is_found(make, views, platform):
    platform.found = Path(FOUND)
    views[FOUND] = original()
    win = make("")
    text = tile_text(win, "folder")
    assert text.startswith("The game is installed")
    assert "✓ Found it: " + FOUND in text
    assert text.endswith("Beach Life v1.1, original and unmodified.")
    assert label(win, "folder-choose") == "Choose another folder…"


LOW_DISK = ("Only 0.3 GB free on this drive; about 0.6 GB is needed, mostly "
            "for a one-time backup of the sprite archive.")


def test_the_left_tile_shows_preflights_advisories(make, views, platform):
    """M5: low disk space (and the other warnings) on the tile, in amber,
    under the state's line, not only in Details."""
    platform.found = Path(TARGET)
    view = original(TARGET)
    view.report.advisories = [LOW_DISK]
    view.report.messages.append(LOW_DISK)
    views[TARGET] = view
    win = make("")
    text = tile_text(win, "folder")
    assert "original and unmodified." in text
    assert "Only 0.3 GB free on this drive" in text
    c = win.canvas
    warn = [i for i in c.find_withtag("tile-folder") if c.type(i) == "text"
            and c.itemcget(i, "text").startswith("Only 0.3 GB")]
    assert warn and c.itemcget(warn[0], "fill") == gui_layout.TILE_WARN
    _inside(win, c.find_withtag("tile-folder"), win.box(gui_layout.TILES[0]))


def test_advisories_give_way_when_the_tile_is_full(make, views, platform):
    """A long path and a long line leave no room: the advisories stay in
    Details, and nothing spills out of the tile."""
    platform.found = Path(LONG)
    view = original(LONG, message="x " * 120)
    view.report.advisories = [LOW_DISK] * 3
    views[LONG] = view
    win = make("")
    _inside(win, win.canvas.find_withtag("tile-folder"),
            win.box(gui_layout.TILES[0]))


def test_the_left_tile_when_nothing_is_found(make):
    win = make("")
    assert tile_text(win, "folder") == "The game is installed" + NOT_FOUND
    assert label(win, "folder-choose") == "Choose game folder…"


def test_the_right_tile_before_a_choice(make):
    win = make("")
    assert tile_text(win, "disc") == "Install from a disc image" + DISC_COPY
    assert label(win, "disc-choose") == "Choose disc image…"
    assert "disc-target" not in win.named


def test_the_right_tile_after_a_choice(make, views, monkeypatch):
    win = make("")
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **k: ISO)
    win.named["disc-choose"].invoke()
    assert settle(win)
    text = tile_text(win, "disc")
    assert "✓ Beachlife.iso · Beach Life, English disc" in text
    assert "Install to: " + TARGET + " · needs 1.2 GB" in text
    assert label(win, "disc-target") == "Change folder…"
    assert label(win, "disc-choose") == "Other image…"
    # the disc is checked off the Tk thread, against the default folder
    (disc, target, thread), = views.discs
    assert (disc, target) == (ISO, TARGET)
    assert thread is not threading.main_thread()


def test_the_disc_tile_offers_a_drive_or_folder(make, views, monkeypatch,
                                               tmp_path):
    """"…or the disc drive": a folder or a drive goes to check_disc as the
    disc, before a choice and after one."""
    win = make("")
    folder = tmp_path / "BLDISC"
    folder.mkdir()
    link = win.named["disc-drive"]
    assert link.kind == "link" and link.label == gui_layout.USE_DRIVE
    tile = win.box(gui_layout.TILES[1])
    assert tile[0] <= link.box[0] and link.box[2] <= tile[2]
    assert tile[1] <= link.box[1] and link.box[3] <= tile[3]
    # above the tile's buttons, left-aligned with them
    choose = win.named["disc-choose"].box
    assert link.box[3] <= choose[1] and link.box[0] == choose[0]
    monkeypatch.setattr(filedialog, "askdirectory",
                        lambda **k: str(folder))
    link.invoke()
    assert settle(win)
    (disc, target, _), = views.discs
    assert disc == str(folder) and target == TARGET
    assert win.selected_tile == "disc"
    assert "✓ BLDISC · Beach Life, English disc" in tile_text(win, "disc")
    # still there after a choice, above "Change folder…" / "Other image…"
    assert win.named["disc-drive"].box[3] <= win.named["disc-choose"].box[1]


def test_clicking_the_found_game_tile_goes_back_to_it(make, views, platform,
                                                      monkeypatch):
    platform.found = Path(FOUND)
    views[FOUND] = original()
    win = make("")
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **k: ISO)
    win.named["disc-choose"].invoke()
    assert settle(win)
    assert win.selected_tile == "disc"
    # a click on the left tile (not its button) picks the found game again
    x0, y0, x1, y1 = win.box(gui_layout.TILES[0])
    click(win, (x0 + x1) // 2, y0 + 30)
    assert settle(win)
    assert win.selected_tile == "folder"
    assert dock(win)[0] == "Not remastered yet"
    assert main(win) == ("INSTALL REMASTER", True)
    # and the right tile, filled, takes it back
    x0, y0, x1, y1 = win.box(gui_layout.TILES[1])
    click(win, (x0 + x1) // 2, y0 + 30)
    assert win.selected_tile == "disc" and main(win) == ("INSTALL", True)


def test_the_tiles_are_not_buttons_without_something_to_choose(make):
    win = make("")
    x0, y0, x1, y1 = win.box(gui_layout.TILES[0])
    click(win, (x0 + x1) // 2, y0 + 30)
    assert win.selected_tile is None and win.source == "folder"


def test_change_folder_moves_the_disc_target(make, views, monkeypatch):
    win = make("")
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **k: ISO)
    win.named["disc-choose"].invoke()
    assert settle(win)
    monkeypatch.setattr(filedialog, "askdirectory",
                        lambda **k: r"E:\Games\Beach Life")
    win.named["disc-target"].invoke()
    assert settle(win)
    assert "Install to: E:\\Games\\Beach Life · needs 1.2 GB" in tile_text(
        win, "disc")
    assert win.disc_target == r"E:\Games\Beach Life"


EUROPEAN = ["French", "Italian", "German", "Spanish", "Polish"]
EURO_TITLE = "Beach Life, European disc, version 1.0"


def euro_ready(target=TARGET, language="French"):
    return View(Kind.DISC_READY, "Ready to install", DISC_DETAIL, "install",
                facts={"disc": EURO_TITLE, "needs_gb": 1.2,
                       "target": str(target), "languages": list(EUROPEAN),
                       "language": language, "version": "1.0",
                       "protected": True})


def choose_disc(win, monkeypatch):
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **k: ISO)
    win.named["disc-choose"].invoke()
    assert settle(win)


def cycler_value(win, name):
    w = win.named[name]
    return win.canvas.itemcget(w.value_id, "text")


def test_disc_view_offers_its_languages(make, views, monkeypatch):
    views.disc_view = euro_ready(language="German")
    win = make("")
    choose_disc(win, monkeypatch)
    row = win.named["disc-language"]
    assert isinstance(row, W.Cycler) and row.values == EUROPEAN
    assert win.canvas.itemcget(row.text_id, "text") == "Language"
    # the language the disc check took with no choice
    assert win.disc_language_var.get() == "German"
    assert cycler_value(win, "disc-language") == "German"
    row.step(+1)
    assert win.disc_language_var.get() == "Spanish"
    # inside the tile, under "Install to", above the drive link and buttons
    c, tile = win.canvas, win.box(gui_layout.TILES[1])
    assert tile[0] <= row.box[0] and row.box[2] <= tile[2]
    install_to = [i for i in c.find_withtag("tile-disc") if c.type(i) == "text"
                  and c.itemcget(i, "text") == "Install to: "]
    assert c.bbox(install_to[0])[3] <= c.bbox(row.text_id)[1]
    assert row.box[3] <= win.named["disc-drive"].box[1]
    # a redraw keeps the choice (Options opened and closed over the tiles)
    win.show_panel("options")
    win.close_panel()
    assert cycler_value(win, "disc-language") == "Spanish"
    # another disc: its own preselection
    views.disc_view = euro_ready(language="Polish")
    choose_disc(win, monkeypatch)
    assert win.disc_language_var.get() == "Polish"


def test_a_one_language_disc_has_no_language_row(make, views, monkeypatch):
    win = make("")
    choose_disc(win, monkeypatch)            # the English disc
    assert "disc-language" not in win.named
    english = euro_ready(language="English")
    english.facts["languages"] = ["English"]
    views.disc_view = english
    choose_disc(win, monkeypatch)
    assert "disc-language" not in win.named


REAL_CHECK_DISC = launcher_state.check_disc


def _ui_language(monkeypatch, locale):
    """The system's display language, as `disc.system_language` reads it:
    Windows' UI language id, elsewhere the locale."""
    if sys.platform == "win32":
        import ctypes
        langid = {"pl_PL": 0x0415, "en_US": 0x0409}[locale]
        monkeypatch.setattr(ctypes.windll.kernel32, "GetUserDefaultUILanguage",
                            lambda: langid)
    else:
        for key in ("LC_ALL", "LC_MESSAGES"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("LANG", f"{locale}.UTF-8")


@pytest.mark.parametrize("locale, expected", [("pl_PL", "Polish"),
                                              ("en_US", "French")])
def test_the_windows_language_is_preselected(make, views, monkeypatch,
                                             tmp_path, locale, expected):
    """The real check_disc (only the image is stood in): Polish Windows
    preselects Polish; English Windows, a language the disc lacks, the
    disc's first in the game's order."""
    from installer import disc
    _ui_language(monkeypatch, locale)
    known = tmp_path / "english.json"
    known.write_text("{}")
    report = disc.DiscReport(True, [EURO_TITLE], layout=disc.EURO,
                             version="1.0", languages=list(EUROPEAN),
                             protected=True,
                             files={n: None for n in EUROPEAN})
    monkeypatch.setattr(disc, "manifest_path", lambda payload: known)
    monkeypatch.setattr(disc, "load_manifest", lambda path: None)
    monkeypatch.setattr(disc, "open_source",
                        lambda path: contextlib.nullcontext())
    monkeypatch.setattr(disc, "recognise", lambda source, known: report)
    monkeypatch.setattr(disc, "space_needed", lambda files: 1_200_000_000)
    monkeypatch.setattr(gui.launcher_state, "check_disc", REAL_CHECK_DISC)
    win = make("")
    choose_disc(win, monkeypatch)
    assert win.disc_view.kind is Kind.DISC_READY
    assert win.disc_language_var.get() == expected
    assert cycler_value(win, "disc-language") == expected


@pytest.mark.parametrize("protected", [True, False])
def test_a_v10_disc_says_it_is_updated_before_install(make, views, monkeypatch,
                                                      tmp_path, protected):
    """Pre-review Fix A: before INSTALL, the dock's detail says the v1.0 disc
    is updated with Eidos' official 1.1 patch (internet needed) and, when it
    is, that it is copy-protected; whole, beside INSTALL, from the real
    check_disc."""
    from installer import disc
    _ui_language(monkeypatch, "en_US")
    known = tmp_path / "english.json"
    known.write_text("{}")
    report = disc.DiscReport(True, [EURO_TITLE], layout=disc.EURO,
                             version="1.0", languages=list(EUROPEAN),
                             protected=protected,
                             files={n: None for n in EUROPEAN})
    monkeypatch.setattr(disc, "manifest_path", lambda payload: known)
    monkeypatch.setattr(disc, "load_manifest", lambda path: None)
    monkeypatch.setattr(disc, "open_source",
                        lambda path: contextlib.nullcontext())
    monkeypatch.setattr(disc, "recognise", lambda source, known: report)
    monkeypatch.setattr(disc, "space_needed", lambda files: 1_200_000_000)
    monkeypatch.setattr(gui.launcher_state, "check_disc", REAL_CHECK_DISC)
    win = make("")
    choose_disc(win, monkeypatch)
    expected = launcher_state.DISC_V10 + (
        " " + launcher_state.DISC_PROTECTED if protected else "")
    assert dock(win) == ("Ready to install", expected)
    assert main(win) == ("INSTALL", True)
    x0, _, x1, _ = win.canvas.bbox(win.dock_detail_id)
    assert x1 < win.named["main"].box[0]


def v10(game=FOUND, protected=True):
    notices = [preflight.V10_NOTICE] + (
        [preflight.PROTECTED_ADVISORY] if protected else [])
    report = preflight.Report(state=preflight.State.FRESH, game_dir=game,
                              messages=[preflight.V10_STATE] + notices,
                              advisories=list(notices), needs_update=True,
                              protected=protected)
    return View(Kind.ORIGINAL, "Not remastered yet",
                preflight.PROTECTED_ADVISORY if protected else "",
                "install-remaster", report=report)


V10_LONG = (r"C:\Users\Ünïcødé Spíeler\Documents\Games and Other Things\Deep "
            r"Red Games Collection\Virtual Resort Spring Break\Beach Life")


@pytest.mark.parametrize("game", [FOUND, V10_LONG])
def test_a_v10_copy_shows_the_notice_whole(make, views, game):
    """The notice (internet needed) is the folder tile's line, whole, under
    one line of path; the protected line is the dock's detail, whole."""
    views[game] = v10(game)
    win = make(game)
    text = tile_text(win, "folder")
    assert text.endswith(preflight.V10_NOTICE)
    assert preflight.V10_STATE not in text       # the notice says it
    assert "✓ Found it: " in text
    _inside(win, win.canvas.find_withtag("tile-folder"),
            win.box(gui_layout.TILES[0]))
    assert dock(win) == ("Not remastered yet", preflight.PROTECTED_ADVISORY)
    assert main(win) == ("INSTALL REMASTER", True)


def test_an_unwritable_v10_folder_says_why_in_the_tile(make, views, monkeypatch,
                                                       tmp_path):
    """Fix round 1, I-1: a v1.0 copy under Program Files, the launcher not
    elevated (the likeliest v1.0 setup). preflight's real report refuses it;
    the tile shows the refusal with its advice, not the notice (that is for
    a copy the launcher can install)."""
    game = tmp_path / "Program Files (x86)" / "Beach Life"
    game.mkdir(parents=True)
    from conftest import accept_v10_exe
    exe = b"MZ" + b"1" * 100
    (game / "BeachLife.exe").write_bytes(exe)
    accept_v10_exe(monkeypatch, exe)
    monkeypatch.setattr(preflight, "writable", lambda folder: False)
    report = preflight._v10(game, preflight.EDITIONS[5])
    assert report.needs_update and not report.ok
    assert report.state is preflight.State.NOT_WRITABLE
    views[str(game)] = View(Kind.REFUSED, report.reason, "", "restart-elevated",
                            report=report)
    win = make(game)
    text = tile_text(win, "folder")
    assert text.endswith("Use Restart as administrator, or move the game out "
                         "of Program Files.")
    assert report.reason in text
    assert preflight.V10_NOTICE not in text
    assert main(win) == ("RESTART AS ADMINISTRATOR", True)


def test_an_unprotected_v10_copy_shows_its_folder_in_the_dock(make, views):
    views[FOUND] = v10(protected=False)
    win = make(FOUND)
    assert tile_text(win, "folder").endswith(preflight.V10_NOTICE)
    assert dock(win)[1].endswith("Beach Life")


def test_a_refused_disc_says_why_and_greys_install(make, views, monkeypatch):
    views.disc_view = View(Kind.REFUSED, "This is not the Beach Life disc.",
                           "", "choose-folder")
    win = make("")
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **k: ISO)
    win.named["disc-choose"].invoke()
    assert settle(win)
    assert dock(win)[0] == "This is not the Beach Life disc."
    assert main(win) == ("INSTALL", False)
    assert "This is not the Beach Life disc." in tile_text(win, "disc")
    assert label(win, "disc-choose") == "Other image…"


def test_a_refused_disc_logs_its_other_lines(make, views, monkeypatch):
    views.disc_view = View(Kind.REFUSED, "First line.", "", "choose-folder",
                           log=["The languages.", "Where else to play it."])
    win = make("")
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **k: ISO)
    win.named["disc-choose"].invoke()
    assert settle(win)
    assert "The languages." in win.log_lines
    assert "Where else to play it." in win.log_lines


def test_choosing_a_folder_after_a_disc_goes_back_to_the_folder(
        make, views, monkeypatch, tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    views[str(game)] = original(str(game))
    win = make("")
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **k: ISO)
    win.named["disc-choose"].invoke()
    assert settle(win)
    monkeypatch.setattr(filedialog, "askdirectory", lambda **k: str(game))
    win.named["folder-choose"].invoke()
    assert settle(win)
    assert dock(win)[0] == "Not remastered yet"
    assert win.selected_tile == "folder"


# --- the settings file ---------------------------------------------------------------

def test_the_chosen_folder_is_saved_and_reopened(make, views, platform,
                                                 monkeypatch, tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    views[str(game)] = original(str(game))
    win = make("")
    monkeypatch.setattr(filedialog, "askdirectory", lambda **k: str(game))
    win.named["folder-choose"].invoke()
    assert settle(win)
    saved = launcher_state.load_settings(platform.data)
    assert Path(saved.game_dir) == game
    again = make("")
    assert Path(again.dir_var.get()) == game
    assert dock(again)[0] == "Not remastered yet"


def test_a_saved_folder_that_is_gone_opens_on_the_search(make, views, platform,
                                                         tmp_path):
    launcher_state.save_settings(
        platform.data, Settings(game_dir=str(tmp_path / "unplugged drive")))
    platform.found = Path(FOUND)
    views[FOUND] = original()
    win = make("")
    assert win.dir_var.get() == FOUND
    assert win.tiles_shown and win.selected_tile == "folder"
    assert "✓ Found it: " in tile_text(win, "folder")


def test_an_unreadable_settings_file_opens_on_the_tiles(make, platform):
    platform.data.mkdir(parents=True)
    (platform.data / launcher_state.SETTINGS_NAME).write_bytes(b"\xff{not json")
    win = make("")
    assert win.tiles_shown
    assert dock(win)[0] == "Where is your Beach Life?"


def test_a_read_only_settings_folder_never_crashes(make, views, monkeypatch,
                                                   tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    views[str(game)] = original(str(game))

    def refuse(data_dir, s):
        raise PermissionError("read-only")
    monkeypatch.setattr(gui.launcher_state, "save_settings", refuse)
    win = make("")
    monkeypatch.setattr(filedialog, "askdirectory", lambda **k: str(game))
    win.named["folder-choose"].invoke()
    assert settle(win)
    assert dock(win)[0] == "Not remastered yet"
    assert any("settings" in line.lower() for line in win.log_lines)


# --- long and non-ASCII paths (Review Focus 4) -----------------------------------------

LONG = (r"C:\Users\Ünïcødé Spíeler\Documents\Games and Other Things\Deep Red "
        r"Games Collection\Virtual Resort Spring Break\Beach Life")


def _inside(win, items, box):
    x0, y0, x1, y1 = box
    for i in items:
        bx = win.canvas.bbox(i)
        assert x0 <= bx[0] and bx[2] <= x1 and y0 <= bx[1] and bx[3] <= y1, (
            win.canvas.itemcget(i, "text"))


def test_a_long_path_is_shortened_from_the_left_in_the_tile(make, views):
    views[LONG] = original(LONG)
    win = make(LONG)
    text = tile_text(win, "folder")
    assert "✓ Found it: …" in text
    assert "Spring Break\\Beach Life" in text
    _inside(win, win.canvas.find_withtag("tile-folder"),
            win.box(gui_layout.TILES[0]))


def test_a_long_path_is_shortened_from_the_left_in_the_dock(make, views):
    views[LONG] = ready(LONG)
    win = make(LONG)
    detail = dock(win)[1]
    assert detail.startswith("Remaster 1.2 · Game v1.1 English · 1920x1080 · …")
    assert detail.endswith("Beach Life")
    assert win.canvas.bbox(win.dock_detail_id)[2] < win.named["main"].box[0]


def test_fit_lines_breaks_a_path_over_two_lines(tk_root):
    from tkinter import font as tkfont
    font = tkfont.Font(root=tk_root, family="Arial", size=-13)
    lines = gui_layout._fit_lines(font, FOUND, [120, 280])
    assert "".join(lines) == FOUND
    assert all(font.measure(s) <= w for s, w in zip(lines, [120, 280]))
    short = gui_layout._fit_lines(font, LONG, [60, 200])
    assert short[0].startswith("…") or short[0] == ""
    assert "".join(short).endswith("Beach Life")
    assert all(font.measure(s) <= w for s, w in zip(short, [60, 200]))


# --- refresh, focus ---------------------------------------------------------------

def test_refresh_classifies_off_the_tk_thread(make, views):
    views[FOUND] = original()
    win = make(FOUND)
    views.calls.clear()
    views[FOUND] = ready(FOUND)
    win.refresh()
    assert settle(win)
    (game, thread), = views.calls
    assert game == FOUND and thread is not threading.main_thread()
    assert dock(win)[0] == "Ready to play" and not win.tiles_shown


def test_a_refresh_does_not_steal_the_focus(make, views):
    views[FOUND] = original()
    win = make(FOUND)
    win.focus_on("About")
    win.refresh()
    assert settle(win)
    assert win.focused is win.named["About"]
    win.set_main("PLAY", lambda: None)
    assert win.focused is win.named["About"]


def test_set_main_keeps_the_focus_on_main(make, views):
    views[FOUND] = original()
    win = make(FOUND)
    assert win.focused is win.named["main"]
    win.set_main("PLAY", lambda: None)
    assert win.focused is win.named["main"]
    win.set_main("UPDATE", lambda: None)
    assert win.focused is win.named["main"]


def test_details_stays_open_through_a_refresh(make, views):
    views[FOUND] = original()
    win = make(FOUND)
    win.log("a line")
    win.process_messages()
    win.toggle_details()
    win.refresh()
    assert settle(win)
    assert win.details_open
    assert "a line" in win.canvas.itemcget(win.log_text_id, "text")


def test_a_panel_over_the_tiles_hides_them(make):
    win = make("")
    win.show_panel("options")
    assert not [n for n in win.named if n.startswith(("folder-", "disc-"))]
    assert not win.canvas.find_withtag("tile-disc")
    win.close_panel()
    assert "disc-choose" in win.named


# --- the command line -------------------------------------------------------------

def test_no_argument_opens_the_window(monkeypatch):
    seen = []
    monkeypatch.setattr(gui, "main", lambda d="": seen.append(("window", d)) or 0)
    monkeypatch.setattr(gui.cli, "main", lambda argv=None: seen.append(argv) or 0)
    assert gui.entry([]) == 0
    assert gui.entry(["--window", "--game-dir", FOUND]) == 0
    assert gui.entry(["--window"]) == 0
    assert gui.entry(["--game-dir", FOUND, "--check"]) == 0
    assert seen == [("window", ""), ("window", FOUND), ("window", ""),
                    ["--game-dir", FOUND, "--check"]]


def test_a_drive_is_named_by_its_letter(make, views):
    win = make("")
    win.set_disc("D:\\")
    assert settle(win)
    assert "✓ D:\\ · Beach Life, English disc" in tile_text(win, "disc")


# --- the Linux states (stage 4, Task 5) ------------------------------------------

class Probe:
    """A stand-in `WineProbe`: counts `forget()`."""

    def __init__(self):
        self.forgotten = 0

    def forget(self):
        self.forgotten += 1


@pytest.fixture
def linux(monkeypatch, platform, views):
    """The window on Linux: the platform says so, and classify takes (and
    records) the window's one probe."""
    platform.NAME = "linux"
    platform.screen_size = lambda: (1920, 1080)
    seen = []

    def classify(game_dir, wine_probe=None):
        seen.append(wine_probe)
        views.calls.append((game_dir, threading.current_thread()))
        return views.get(str(game_dir)) or no_game()
    monkeypatch.setattr(gui.launcher_state, "classify", classify)
    return seen


def no_wine():
    b = launch.Blocked("no-wine", "Wine 10.0 or newer is needed.")
    return View(Kind.BLOCKED, "Wine is needed to play", b.detail, "get-wine",
                made=made("1.2"), blocked=b)


def windows_copy():
    b = launch.Blocked("windows-copy", "Remastered for Windows.")
    return View(Kind.BLOCKED, "Remastered for Windows",
                "Install again here to play it on Linux.", "install-here",
                made=made("1.2"), blocked=b)


def small_screen():
    b = launch.Blocked("small-screen", "This screen is 1366x768.")
    return View(Kind.BLOCKED, "This screen needs gamescope",
                "Install gamescope.", "none", made=made("1.2"), blocked=b,
                facts={"screen": (1366, 768)})


def test_the_window_asks_with_one_probe_on_linux(make, views, linux):
    views[TARGET] = ready()
    win = make(TARGET)
    win.refresh()
    assert settle(win)
    assert len(linux) >= 2 and linux[0] is linux[1] is win.wine_probe
    assert isinstance(win.wine_probe, launcher_state.WineProbe)


def test_no_wine_shows_download_wine_and_check_again(make, views, linux):
    views[TARGET] = no_wine()
    win = make(TARGET)
    assert dock(win)[0] == "Wine is needed to play"
    assert main(win) == ("DOWNLOAD WINE", True)
    assert win.named["play-old"].label == "Check again"
    assert win.dock_dot.colour == W.AMBER


def test_download_wine_starts_the_get_wine_run(make, views, linux, monkeypatch):
    views[TARGET] = no_wine()
    win = make(TARGET)
    runs = []
    monkeypatch.setattr(win, "run", lambda kind, options=None: runs.append(kind))
    win.named["main"].invoke()
    assert runs == ["get-wine"]


def test_check_again_forgets_the_probe(make, views, linux):
    views[TARGET] = no_wine()
    win = make(TARGET)
    win.wine_probe = probe = Probe()
    before = len(views.calls)
    win.named["play-old"].invoke()
    assert probe.forgotten == 1
    assert settle(win)
    assert len(views.calls) == before + 1
    assert linux[-1] is probe


def test_a_windows_copy_shows_install_here_and_runs_repair(
        make, views, linux, monkeypatch):
    views[TARGET] = windows_copy()
    win = make(TARGET)
    assert main(win) == ("INSTALL HERE", True)
    assert "play-old" not in win.named
    runs = []
    monkeypatch.setattr(win, "run", lambda kind, options=None: runs.append(kind))
    win.named["main"].invoke()
    assert runs == ["repair"]


def test_small_screen_greys_play_and_names_gamescope(make, views, linux):
    views[TARGET] = small_screen()
    win = make(TARGET)
    assert dock(win)[0] == "This screen needs gamescope"
    assert main(win) == ("PLAY", False)


def test_the_labels_are_the_fixed_copy():
    assert gui_layout.GET_WINE == "DOWNLOAD WINE"
    assert gui_layout.CHECK_AGAIN == "Check again"
    assert gui_layout.INSTALL_HERE == "INSTALL HERE"
    assert gui_layout.MAIN_LABELS["get-wine"] == "DOWNLOAD WINE"
    assert gui_layout.MAIN_LABELS["install-here"] == "INSTALL HERE"


def test_windows_asks_without_a_probe(make, views, monkeypatch):
    """On Windows the stand-in classify takes the folder alone: nothing
    else is passed."""
    views[TARGET] = ready()
    win = make(TARGET)
    assert dock(win)[0] == "Ready to play"


def _log_window(win, lines=60):
    win.log_lines[:] = [f"line {i}" for i in range(lines)]
    win.toggle_details()
    return win


def _event(win, delta=0):
    x0, y0, x1, y1 = win._panel_box
    return types.SimpleNamespace(x=(x0 + x1) // 2, y=(y0 + y1) // 2,
                                 delta=delta)


def test_the_wheel_scrolls_the_log_on_x11(make, linux):
    """X11 sends buttons 4 (up, toward older lines) and 5 (down), bound to
    the same step as one MouseWheel notch. The test window is never mapped,
    so a generated event would not arrive: the bindings are checked, and
    the handler they call is run."""
    win = _log_window(make(""))
    bound = win.canvas.bind()
    assert "<Button-4>" in bound and "<Button-5>" in bound
    assert "<MouseWheel>" in bound
    e = _event(win)
    win._wheel_step(e, +3)                 # what <Button-4> does
    assert win.log_scroll == 3
    win._wheel_step(e, -3)                 # <Button-5>
    assert win.log_scroll == 0
    win._wheel(_event(win, delta=120))     # <MouseWheel>, up
    assert win.log_scroll == 3


def test_windows_binds_only_the_mouse_wheel(make):
    """M12: buttons 4 and 5 are X11's wheel; on Windows they are mouse
    buttons, so they are bound only off Windows."""
    bound = make("").canvas.bind()
    assert "<MouseWheel>" in bound
    assert "<Button-4>" not in bound and "<Button-5>" not in bound


def test_the_x11_wheel_outside_the_log_does_nothing(make):
    win = _log_window(make(""))
    win._wheel_step(types.SimpleNamespace(x=2, y=2, delta=0), +3)
    assert win.log_scroll == 0


def test_the_log_font_is_consolas_on_windows_and_fixed_elsewhere(make):
    win = make("")
    assert gui._log_family(win.root, "win32") == "Consolas"
    fixed = gui._log_family(win.root, "linux")
    assert fixed == tkfont.nametofont("TkFixedFont", root=win.root).actual("family")


# --- the small-screen warning before an install (stage 4, Task 6) ----------------

def _no_gamescope(view, screen=(1366, 768), gamescope=False):
    view.facts.update({"screen": screen, "gamescope": gamescope})
    return view


def test_no_warning_with_gamescope_a_big_screen_or_on_windows(
        make, views, linux, monkeypatch):
    monkeypatch.setattr(launch.shutil, "which", lambda n: "/usr/bin/gamescope")
    views[FOUND] = _no_gamescope(original(), gamescope=True)
    win = make(FOUND)
    assert dock(win)[1] == ORIGINAL_DETAIL and "play-old" not in win.named
    monkeypatch.setattr(launch.shutil, "which", lambda n: None)
    views[FOUND] = _no_gamescope(original(), screen=(1920, 1080))
    win.refresh()
    assert settle(win)
    assert dock(win)[1] == ORIGINAL_DETAIL and "play-old" not in win.named
    views[FOUND] = original()                    # no facts: as on Windows
    win.refresh()
    assert settle(win)
    assert dock(win)[1] == ORIGINAL_DETAIL and "play-old" not in win.named
    assert not any("sudo apt install gamescope" in l for l in win.log_lines)


# --- the real classify on a faked Linux (the final fix wave) ---------------------

REAL_CLASSIFY = launcher_state.classify      # before any fixture replaces it


@pytest.fixture
def real_linux(tmp_path, platform, views, monkeypatch):
    """The window on a faked Linux with the real `classify` and a
    remastered (Wine target) game in tmp: no Wine unless a test gives one,
    a 1920x1080 screen and no gamescope unless a test says otherwise."""
    from installer import manifest, steps, wine
    game = tmp_path / "game"
    game.mkdir()
    (game / "BeachLife.exe").write_bytes(b"MZ")
    (game / "ijl15.dll").write_bytes(b"loader")          # a loader install
    (game / "ijl15_game.dll").write_bytes(b"jpeg")
    (game / "BeachLifeRemaster.blp").write_bytes(b"patch")
    manifest.write(game, manifest.Manifest(
        version=steps.REMASTER_VERSION, installed_at="now", source_md5="x",
        edition="English",
        loader=__import__("hashlib").sha256(b"loader").hexdigest(),
        options={"target": "wine", "resolution": "1920x1080"}))
    platform.NAME = "linux"
    platform.screen = (1920, 1080)
    platform.screen_size = lambda: platform.screen
    platform.game_running = lambda g, processes=None: False
    platform.live_ini = lambda g: (Path(g) / "BeachLife.ini", None)
    platform.gamescope = None
    platform.found = (None, "none")
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.setattr(launcher_state.shutil, "which",
                        lambda n: platform.gamescope)
    monkeypatch.setattr(launch.shutil, "which", lambda n: platform.gamescope)
    monkeypatch.setattr(wine, "find_wine", lambda data, **kw: platform.found)
    monkeypatch.setattr(gui.launcher_state, "classify", REAL_CLASSIFY)
    platform.game = game
    return platform


def test_no_wine_paints_one_sentence_through_the_real_classify(make, real_linux):
    """I2: "no Wine found The launcher can…" was painted from explain's
    lower-case words; the dock now reads two sentences."""
    win = make(real_linux.game)
    assert win.view.kind is Kind.BLOCKED
    assert dock(win) == ("Wine is needed to play",
                         "No Wine found. The launcher can download it for "
                         "you (about 70 MB).")
    assert main(win) == ("DOWNLOAD WINE", True)


def test_too_old_a_wine_paints_a_sentence(make, real_linux):
    real_linux.found = (None, "too-old:9.0")
    win = make(real_linux.game)
    assert dock(win)[1].startswith("Wine 9.0 is too old; 10.0 or newer is "
                                   "needed. The launcher can download it")


def test_play_finding_wine_gone_paints_a_sentence(make, real_linux, monkeypatch):
    """I2: PLAY's own check (Wine removed since the folder was checked)
    showed the raw lower-case words as the dock title."""
    from installer import wine
    real_linux.found = (wine.Wine(("wine",), (11, 0), "system"), None)
    win = make(real_linux.game)
    assert win.view.kind is Kind.READY
    monkeypatch.setattr(launch, "start", lambda *a, **k: pytest.fail("started"))
    real_linux.found = (None, "none")
    win.play()
    end = time.monotonic() + 5
    while win.playing and time.monotonic() < end:
        win.process_messages()
        time.sleep(0.01)
    assert dock(win)[0] == "No Wine found."


# I3: the small-screen advice, one line in the dock and the commands in Details

APT = "Debian/Ubuntu `sudo apt install gamescope`"


def _apt_lines(win):
    return [l for l in win.log_lines if APT in l]


def test_after_an_install_a_small_screen_paints_one_line_and_a_link(
        make, real_linux):
    from installer import wine
    real_linux.screen = (1280, 800)
    real_linux.found = (wine.Wine(("wine",), (11, 0), "system"), None)
    win = make(real_linux.game)
    assert dock(win) == ("This screen needs gamescope",
                         "This screen is 1280x800. Beach Life needs "
                         "1920x1080, or gamescope to fit it.")
    assert main(win) == ("PLAY", False)
    assert label(win, "play-old") == "How to install it"
    assert len(_apt_lines(win)) == 1         # in Details on the first check
    assert not win.details_open
    win.named["play-old"].invoke()
    assert win.details_open
    win.named["play-old"].invoke()           # opens, never closes
    assert win.details_open
    # the focus re-check (every return to the window) adds nothing
    win.refresh()
    assert settle(win)
    assert len(_apt_lines(win)) == 1


def _original_on_linux(real_linux, monkeypatch):
    from installer import manifest
    manifest.remove(real_linux.game)
    monkeypatch.setattr(launcher_state.preflight, "check",
                        lambda g: preflight.Report(
                            state=preflight.State.FRESH, game_dir=str(g),
                            messages=["Beach Life v1.1, original."]))


def test_before_an_install_a_small_screen_keeps_the_detail_and_links_details(
        make, views, real_linux, monkeypatch):
    _original_on_linux(real_linux, monkeypatch)
    real_linux.screen = (1280, 800)
    win = make(real_linux.game)
    assert win.view.kind is Kind.ORIGINAL
    assert dock(win) == ("Not remastered yet", ORIGINAL_DETAIL)
    assert main(win) == ("INSTALL REMASTER", True)     # never refused for it
    assert label(win, "play-old") == "Needs gamescope"
    assert len(_apt_lines(win)) == 1
    win.named["play-old"].invoke()
    assert win.details_open
    # the disc image's dock says the same, and its advice is the same text
    views.disc_view = disc_ready()
    views.disc_view.facts.update(launcher_state._linux_facts())
    win.set_disc(ISO)
    assert settle(win)
    assert dock(win)[1] == DISC_DETAIL
    assert main(win) == ("INSTALL", True)
    assert label(win, "play-old") == "Needs gamescope"


def test_the_advice_is_logged_again_when_it_changes(make, real_linux,
                                                    monkeypatch):
    _original_on_linux(real_linux, monkeypatch)
    real_linux.screen = (1280, 800)
    win = make(real_linux.game)
    real_linux.screen = (1366, 768)
    win.refresh()
    assert settle(win)
    assert len(_apt_lines(win)) == 2
    assert "This screen is 1366x768" in _apt_lines(win)[-1]


# I8: on Linux the dialogs start at the nearest existing folder, else home

def _record(monkeypatch, name):
    asked = []
    monkeypatch.setattr(filedialog, name, lambda **k: asked.append(k) or "")
    return asked


def test_linux_dialogs_start_at_the_nearest_existing_folder(
        make, views, linux, platform, monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / "Games").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    target = home / "Games" / "beach-life"            # not made yet
    platform.default_game_dir = lambda: target
    win = make("")
    folders = _record(monkeypatch, "askdirectory")
    files = _record(monkeypatch, "askopenfilename")
    win.browse()                       # no folder: the default's parent
    assert folders[-1]["initialdir"] == str(home / "Games")
    win.dir_var.set(str(home / "Games" / "gone" / "deeper"))
    win.browse()                       # a folder that went: its parent
    assert folders[-1]["initialdir"] == str(home / "Games")
    win.browse_target()                # the disc's target: the default's
    assert folders[-1]["initialdir"] == str(home / "Games")
    win.disc_target = str(home / "elsewhere" / "bl")
    win.browse_target()
    assert folders[-1]["initialdir"] == str(home)
    win.browse_disc()                  # nothing chosen yet: home
    assert files[-1]["initialdir"] == str(home)
    win.disc_path = str(home / "Games" / "gone" / "Beachlife.iso")
    win.browse_disc()
    assert files[-1]["initialdir"] == str(home / "Games")
    win.disc_path = None
    win.browse_drive()
    assert folders[-1]["initialdir"] == str(home)


def test_windows_dialogs_start_where_they_did(make, views, monkeypatch):
    win = make("")
    win.disc_target = None
    folders = _record(monkeypatch, "askdirectory")
    files = _record(monkeypatch, "askopenfilename")
    win.browse_drive()
    win.browse_target()
    win.browse_disc()
    assert [k["initialdir"] for k in folders] == [None, None]
    assert files[-1]["initialdir"] is None


# M2: an unknown screen, or facts that could not be read, are logged once

UNKNOWN = "Screen size unknown; the game starts normally."


def test_an_unknown_screen_is_logged_once(make, real_linux):
    from installer import wine
    real_linux.screen = None
    real_linux.found = (wine.Wine(("wine",), (11, 0), "system"), None)
    win = make(real_linux.game)
    assert win.view.kind is Kind.READY             # PLAY is allowed
    win.refresh()
    assert settle(win)
    assert win.log_lines.count(UNKNOWN) == 1


def test_facts_that_could_not_be_read_are_logged_once(make, real_linux):
    def boom():
        raise RuntimeError("no X")
    real_linux.screen_size = boom
    win = make(real_linux.game)
    win.refresh()
    assert settle(win)
    line = "Could not read the screen size or look for gamescope: no X"
    assert win.log_lines.count(line) == 1


def test_windows_logs_no_screen_line(make, views):
    views[TARGET] = ready()
    win = make(TARGET)
    assert UNKNOWN not in win.log_lines
