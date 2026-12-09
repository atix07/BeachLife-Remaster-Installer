"""The launcher window's frame: the backdrop, the frosted dock, the pills,
the panel, keyboard and focus, the worker queue, closing while busy.

Every test builds a real window (on a Toplevel of one hidden Tk root) and
drives it the way the player would, through its focus / activate protocol.
Skipped where Tk cannot open a display.
"""
import sys
import time
import types

import pytest

tk = pytest.importorskip("tkinter")       # no tkinter in the Linux test Python

from installer import gui, preflight, steps
from installer import gui_layout
from installer import runner
from installer.launcher_state import Kind, View
from installer.platforms import windows
from installer import gui_widgets as W


@pytest.fixture
def root(tk_root):
    return tk_root


@pytest.fixture
def platform(monkeypatch, tmp_path):
    """The platform layer with no game to find and the launcher's settings
    in tmp: no test reads or writes the real settings file."""
    real = gui.platforms.current()
    fake = types.SimpleNamespace(**{n: getattr(real, n) for n in real.INTERFACE})
    fake.NAME = "windows"      # these tests are the Windows window's; the Linux
    # ones set NAME = "linux" on top
    fake.found = None
    fake.find_game = lambda: fake.found
    fake.data_dir = lambda: tmp_path / "launcher-data"
    fake.config_dir = lambda: tmp_path / "launcher-data"
    monkeypatch.setattr(gui.platforms, "current", lambda: fake)
    return fake


def settle(win, timeout=5.0):
    """Until the worker's classify has come back and been drawn."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        win.process_messages()
        if not win.refreshing:
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def make(root, platform):
    tops = []

    def build(initial_dir):
        top = tk.Toplevel(root)
        tops.append(top)
        w = gui.LauncherWindow(top, str(initial_dir))
        assert settle(w)
        return w
    yield build
    for top in tops:
        if top.winfo_exists():
            top.destroy()


@pytest.fixture
def win(make, tmp_path):
    return make(tmp_path)


def ok_report(game):
    return preflight.Report(state=preflight.State.FRESH, game_dir=str(game),
                            messages=["Ready to install: English edition."])


def original(game):
    return View(Kind.ORIGINAL, "Not remastered yet", "", "install-remaster",
                report=ok_report(game))


def pump(win, until, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        win.root.update()
        if until():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def ready(make, tmp_path, monkeypatch):
    """A window on an original game, with the runner recorded."""
    seen = {}
    monkeypatch.setattr(gui.launcher_state, "classify",
                        lambda game: original(game))
    monkeypatch.setattr(gui.launcher_state, "check_run",
                        lambda kind, game_dir, target=None: None)

    def install(game, payload, options, log, progress, on_refused=None,
                pick_patch=None, on_updated=None):
        seen["options"] = options
        progress(1, 2, "Step one")
        log("did a thing")
        return seen.get("result", True)
    monkeypatch.setattr(runner, "install", install)
    w = make(tmp_path)
    return w, seen


def scaled(win, box):
    return tuple(win.px(v) for v in box)


def texts(win):
    return [win.canvas.itemcget(i, "text") for i in win.canvas.find_all()
            if win.canvas.type(i) == "text"]


def brightness(img, box):
    """The mean of R, G and B over `box` of a PIL image."""
    from PIL import ImageStat
    return sum(ImageStat.Stat(img.crop(box).convert("RGB")).mean) / 3


# --- the frame --------------------------------------------------------------

def test_window_opens_with_dock_pills_and_main_button(win):
    for name in ("Options", "Game files", "About", "main"):
        assert name in win.named
    assert int(win.canvas["width"]) == round(1120 * win.s) == win.width
    assert int(win.canvas["height"]) == round(630 * win.s) == win.height
    assert win.screen == "home" and win.panel is None


def test_the_geometry_follows_the_mockup():
    """mockups.html, 1 cqw = 11.2 base px: the dock 2.2 cqw in from the
    sides and the bottom, 9 cqw tall; the panel 45 % wide, 5.2 cqw from
    the top, 13.2 cqw from the bottom; the pills 2.4 cqw in, 1.6 cqw down."""
    x0, y0, x1, y1 = gui_layout.DOCK
    assert (x0, 1120 - x1, 630 - y1) == (25, 25, 25)
    assert y1 - y0 == 100
    px0, py0, px1, py1 = gui_layout.PANEL
    assert px1 == x1 and px1 - px0 == 504
    assert (py0, 630 - py1) == (58, 148)
    assert py1 < y0                          # the dock stays visible
    boxes = [gui_layout.PILLS[name] for name in ("Options", "Game files", "About")]
    assert boxes[-1][2] == 1120 - 27 and all(b[1] == 18 for b in boxes)
    for a, b in zip(boxes, boxes[1:]):
        assert b[0] - a[2] == 9              # gap .8 cqw
    assert max(b[3] for b in boxes) < py0    # the pills sit above the panel


def test_the_dock_is_frosted_into_the_backdrop(win):
    dock = scaled(win, gui_layout.DOCK)
    inner = (dock[0] + win.px(40), dock[1] + win.px(20),
             dock[0] + win.px(200), dock[3] - win.px(20))
    assert brightness(win.backdrop, inner) > 200
    kinds = {win.canvas.type(i) for i in win.canvas.find_withtag("backdrop")}
    assert kinds == {"image"}


def test_the_dock_shows_a_dot_a_title_a_detail_and_the_main_button(win):
    win.set_dock("Ready to play", "Remaster 1.2 · C:\\Games\\Beach Life",
                 "green")
    assert win.canvas.itemcget(win.dock_title_id, "text") == "Ready to play"
    assert "Remaster 1.2" in win.canvas.itemcget(win.dock_detail_id, "text")
    assert win.dock_dot.colour == W.GREEN
    dock = scaled(win, gui_layout.DOCK)
    for item in (win.dock_title_id, win.dock_detail_id):
        x0, y0, x1, y1 = win.canvas.bbox(item)
        assert dock[0] < x0 and dock[1] < y0 and y1 < dock[3]
        assert x0 < dock[0] + (dock[2] - dock[0]) // 2   # on the left
    main = win.named["main"]
    assert main.box[2] > dock[0] + (dock[2] - dock[0]) * 3 // 4  # on the right
    assert dock[1] < main.box[1] and main.box[3] < dock[3]


def test_set_main_relabels_rewires_and_greys(win):
    hits = []
    win.set_main("PLAY", lambda: hits.append("play"))
    play = win.named["main"]
    assert win.canvas.itemcget(play.text_id, "text") == "PLAY"
    play.invoke()
    assert hits == ["play"]
    win.set_main("INSTALL REMASTER", lambda: hits.append("install"))
    wide = win.named["main"]
    assert (wide.box[2] - wide.box[0]) > (play.box[2] - play.box[0])
    assert wide.box[2] == play.box[2]               # the right edge stays
    win.set_main("INSTALL", lambda: hits.append("no"), enabled=False)
    win.named["main"].invoke()
    assert hits == ["play"]
    assert not win.named["main"].enabled
    win.set_main(None)
    assert "main" not in win.named


def test_panel_opens_over_the_right_side_and_the_dock_stays(win):
    before = brightness(win.backdrop, scaled(win, (700, 200, 900, 300)))
    win.show_panel("options")
    assert win.panel == "options"
    panel = scaled(win, gui_layout.PANEL)
    assert panel[0] > win.width // 2
    # frosted: the art under the panel turns near white
    after = brightness(win.backdrop, scaled(win, (700, 200, 900, 300)))
    assert after > 200 and after > before
    assert "Options" in texts(win)
    assert win.named["Options"].active
    assert not win.named["Game files"].active
    # the dock and its button stay, in reach
    main = win.named["main"]
    assert not main.covered
    assert W._HitMap.of(win.canvas).at(
        (main.box[0] + main.box[2]) // 2, (main.box[1] + main.box[3]) // 2) is main
    assert win.dock_title_id in win.canvas.find_all()


def test_each_pill_opens_its_panel_and_again_closes_it(win):
    for pill, name, title in (("Options", "options", "Options"),
                              ("Game files", "files", "Game files"),
                              ("About", "about", "About")):
        win.named[pill].invoke()
        assert win.panel == name and win.named[pill].active
        assert title in texts(win)
    win.named["About"].invoke()
    assert win.panel is None and win.screen == "home"


def test_unknown_panel_is_refused(win):
    with pytest.raises(ValueError):
        win.show_panel("help")


def test_escape_closes_the_panel(win):
    win.show_panel("about")
    win.root.focus_force()
    win.root.update()
    win.root.event_generate("<Escape>")
    win.root.update()
    assert win.panel is None
    assert not any(p.active for p in
                   (win.named["Options"], win.named["Game files"], win.named["About"]))


def test_the_panel_has_a_close_button(win):
    win.show_panel("files")
    close = win.named["Close"]
    x0, y0, x1, y1 = close.box
    panel = scaled(win, gui_layout.PANEL)
    assert panel[0] <= x0 and x1 <= panel[2] and panel[1] <= y0 and y1 <= panel[3]
    close.invoke()
    assert win.panel is None


def test_keyboard_moves_focus_through_the_frame(win):
    win.set_main("PLAY", lambda: None)
    assert win.focused is win.named["main"]
    seen = set()
    for _ in range(len(win.focusables)):
        win.move_focus(+1)
        seen.add(win.focused)
    assert {win.named[n] for n in ("Options", "Game files", "About", "main")} <= seen


def test_return_activates_the_focused_pill(win):
    win.focus_on("Game files")
    win.activate()
    assert win.panel == "files"
    # focus moves into the panel
    frame = [win.named[n] for n in ("Options", "Game files", "About", "main")]
    assert win.focused is not None and win.focused not in frame


def test_close_refused_while_busy(win):
    win.busy = True
    win.on_close()
    assert win.root.winfo_exists()
    win.busy = False
    win.on_close()
    assert not win.root.winfo_exists()


def test_the_window_uses_the_bundled_font(win):
    assert W.family() == win.family
    assert win.canvas.itemcget(win.dock_title_id, "font").startswith(
        ("Nunito", "{Nunito", win.family, "{" + win.family))


# --- busy, done, failed (the runs themselves: tests/test_gui_install.py) -------

def test_busy_hides_the_pills_and_shows_a_bar(win):
    win.busy = True
    win.show_installing("install")
    win.messages.put(("progress", (22, 44, "Building the 1.25x HUD")))
    win.drain()
    assert win.screen == "installing"
    for name in ("Options", "Game files", "About"):
        assert name not in win.named
    assert win.bar is not None and abs(win.bar.fraction - 0.5) < 1e-9
    assert "Building the 1.25x HUD" in win.canvas.itemcget(win.step_id, "text")
    assert "22" in win.canvas.itemcget(win.step_count_id, "text")
    win.busy = False


def test_a_stray_progress_message_is_ignored(win):
    win.messages.put(("progress", (22, 44, "Building the 1.25x HUD")))
    win.drain()
    assert win.screen == "home" and "Options" in win.named


def test_install_passes_the_options(ready):
    win, seen = ready
    main = win.named["main"]
    assert main.enabled
    assert win.canvas.itemcget(main.text_id, "text") == "INSTALL REMASTER"
    win.focus_on("main")
    win.activate()
    assert pump(win, lambda: not win.busy and "options" in seen)
    assert seen["options"] == steps.Options(
        resolution=win.res_var.get(), controls=True, cursors=True,
        wrapper=True, hud_scale="auto", display_filter="smooth",
        target=gui.platforms.current().DEFAULT_TARGET)
    assert win.screen == "home"


def test_hud_and_scaling_reach_options(ready):
    win, seen = ready
    win.hud_scale_var.set("Up to 1.25x")
    win.display_filter_var.set("Sharp")
    win.run("install")
    assert pump(win, lambda: not win.busy and "options" in seen)
    assert seen["options"].hud_scale == "1.25"
    assert seen["options"].display_filter == "sharp"


def test_scaling_is_not_written_without_ddrawcompat(ready):
    win, seen = ready
    win.display_filter_var.set("Sharp")
    win.wrapper_var.set(False)
    win.run("install")
    assert pump(win, lambda: not win.busy and "options" in seen)
    assert seen["options"].display_filter == "smooth"


def test_failure_opens_details_and_back_works(ready):
    win, seen = ready
    seen["result"] = False
    win.run("install")
    assert pump(win, lambda: win.screen == "failed")
    assert win.details_open
    assert win.dock_dot.colour == W.RED
    shown = (win.canvas.itemcget(win.dock_title_id, "text") + " "
             + win.canvas.itemcget(win.dock_detail_id, "text"))
    assert shown == gui_layout.FAILED["install"]
    win.back()                     # first Escape closes Details
    assert not win.details_open
    win.back()
    assert win.screen == "home" and not win.details_open


def test_back_after_a_failure_keeps_the_hud_choice(ready):
    """BACK re-checks the folder quietly; it must not reset what the player
    picked from the INI the rollback put back (v1.2 deferred minor 5)."""
    win, seen = ready
    seen["result"] = False
    win.hud_scale_var.set("Classic (1x)")
    win.display_filter_var.set("Sharp")
    win.run("install")
    assert pump(win, lambda: win.screen == "failed")
    win.named["main"].invoke()
    assert win.screen == "home"
    assert win.hud_scale_var.get() == "Classic (1x)"
    assert win.display_filter_var.get() == "Sharp"


def test_a_failing_message_does_not_stop_the_loop(win, monkeypatch):
    """An error while handling one message must not end the drain loop: a
    lost "done" would leave the window busy and unclosable (v1.2 I4)."""
    def boom(*a):
        raise tk.TclError("image gone")
    monkeypatch.setattr(win, "_progress", boom)
    win.busy = True
    win.messages.put(("progress", (1, 2, "x")))
    win.messages.put(("done", (True, "install")))
    win.drain()
    assert not win.busy and win.screen == "home"
    assert win._after is not None


# --- the window's placement and the folder it opens on ---------------------------
# (the dock's readout for each state: tests/test_gui_states.py)

def test_window_is_placed_inside_the_work_area(root, platform, monkeypatch):
    """At 150 % the window is nearly the screen's height; it must be centred
    in the work area, not left where Windows cascades it, under the taskbar
    (v1.2 final review, 11)."""
    monkeypatch.setattr(gui, "work_area", lambda r: (0, 0, 1920, 1032))
    top = tk.Toplevel(root)
    try:
        w = gui.LauncherWindow(top, "")
        geo = top.geometry()                       # "WxH+X+Y" once applied
        size, x, y = geo.split("+")[0], int(geo.split("+")[1]), int(geo.split("+")[2])
        width, height = map(int, size.split("x"))
        assert width == w.width and height == w.height
        assert 0 <= x and x + width <= 1920
        assert 0 <= y and y + height + 40 <= 1032    # 40: room for the title bar
    finally:
        top.destroy()


def test_found_folder_prefills(root, platform, tmp_path):
    platform.found = tmp_path
    top = tk.Toplevel(root)
    try:
        w = gui.LauncherWindow(top, "")
        assert w.dir_var.get() == str(tmp_path)
    finally:
        top.destroy()


def test_the_title_names_the_remaster(win):
    assert win.root.title() == "Beach Life Remaster"


def test_hud_preselects_from_the_ini(win, tmp_path):
    (tmp_path / "BeachLife.ini").write_bytes(b"[Video]\r\nHudScale=1\r\n")
    win.set_folder(tmp_path)
    assert win.hud_scale_var.get() == "Classic (1x)"
    (tmp_path / "BeachLife.ini").write_bytes(b"[Video]\r\n")
    win.set_folder(tmp_path)
    assert win.hud_scale_var.get() == "Auto"


def test_multicore_preselects_from_the_folder(win, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(steps, "read_multicore",
                        lambda game: calls.append(game) or False)
    win.set_folder(tmp_path)
    assert win.multicore_var.get() is False
    assert [str(c) for c in calls] == [str(tmp_path)]
    monkeypatch.setattr(steps, "read_multicore", lambda game: True)
    win.set_folder(tmp_path)
    assert win.multicore_var.get() is True
    # a quiet re-check keeps what the player picked
    win.multicore_var.set(False)
    win.refresh()
    assert settle(win)
    assert win.multicore_var.get() is False


def test_scaling_preselects_from_the_ddraw_ini(win, tmp_path):
    (tmp_path / "DDrawCompat-BeachLife.ini").write_bytes(b"DisplayFilter = integer\r\n")
    win.set_folder(tmp_path)
    assert win.display_filter_var.get() == "Pixel-perfect"


# --- the Options panel (its rows and Apply: tests/test_gui_panels.py) -----------

def test_options_panel_changes_the_vars(win):
    win.show_panel("options")
    before = win.res_var.get()
    win.named["resolution"].invoke()
    i = steps.SLOTS.index(before)
    assert win.res_var.get() == steps.SLOTS[(i + 1) % len(steps.SLOTS)]
    win.named["controls"].invoke()
    assert win.controls_var.get() is False
    win.named["multicore"].invoke()
    assert win.multicore_var.get() is False


def test_scaling_greyed_without_wrapper(win):
    win.show_panel("options")
    win.wrapper_var.set(False)
    before = win.display_filter_var.get()
    win.named["scaling"].invoke()
    assert win.display_filter_var.get() == before
    win.wrapper_var.set(True)
    win.named["scaling"].invoke()
    assert win.display_filter_var.get() != before


def test_options_rows_fit_inside_the_panel(win):
    win.show_panel("options")
    win.named["advanced"].invoke()          # DDrawCompat, under the fold
    panel = scaled(win, gui_layout.PANEL)
    close = win.named["Close"].box
    for name in ("resolution", "hud", "scaling", "controls", "cursors",
                 "multicore", "wrapper"):
        x0, y0, x1, y1 = win.named[name].box
        assert panel[0] <= x0 and x1 <= panel[2]
        assert panel[1] <= y0 and y1 <= close[1]


# --- the log --------------------------------------------------------------------

def test_log_reaches_details(win):
    win.log("hello")
    win.drain()
    win.toggle_details()
    assert win.details_open
    assert "hello" in win.canvas.itemcget(win.log_text_id, "text")
    kinds = {win.canvas.type(i) for i in win.canvas.find_withtag("details")}
    assert "image" in kinds                     # frosted, over the art
    win.back()
    assert not win.details_open


def test_the_log_scrolls_back(win):
    for i in range(300):
        win.log(f"line {i}")
    win.drain()
    win.toggle_details()
    shown = win.canvas.itemcget(win.log_text_id, "text")
    assert "line 299" in shown and "line 0\n" not in shown
    win.scroll_log(+400)
    assert "line 0" in win.canvas.itemcget(win.log_text_id, "text")


def test_the_open_log_covers_what_is_under_it(win):
    """Details over an open panel: its widgets are out of reach by mouse or
    keyboard while it is hidden (v1.2 deferred minor 6)."""
    win.show_panel("options")
    res = win.named["resolution"]
    x0, y0, x1, y1 = res.box
    hit = W._HitMap.of(win.canvas)
    win.toggle_details()
    assert hit.at((x0 + x1) // 2, (y0 + y1) // 2) is None
    for _ in range(len(win.focusables) + 1):
        win.move_focus(+1)
        assert win.focused is not res
    win.toggle_details()
    assert hit.at((x0 + x1) // 2, (y0 + y1) // 2) is res


def test_keyboard_focus_clears_the_mouse_hover(win):
    """One lit control at a time (v1.2 deferred minor 7)."""
    hit = W._HitMap.of(win.canvas)
    about = win.named["About"]
    hit._set(about)
    assert win.focused is about             # the keyboard follows the mouse
    win.move_focus(+1)
    assert win.focused is not about
    assert not about.hovering and about.fill != W.PILL_LIT


# --- the platform's launcher hand-off (the window plays through launch.py) ---

@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell")
def test_launch_as_player_runs_in_the_game_folder(tmp_path):
    """explorer.exe alone starts a program in System32, and the game finds
    its INI and Data relative to its working folder (final review, C1). The
    launcher must start it in the game folder. A .bat stands in for the exe:
    it writes the folder it was started in."""
    folder = tmp_path / "Beach Life (x86)"
    folder.mkdir()
    bat = folder / "where.bat"
    bat.write_text('@cd > "%~dp0cwd.txt"\r\n', encoding="ascii")
    windows.launch_as_player(bat, folder)
    out = folder / "cwd.txt"
    end = time.monotonic() + 15
    while time.monotonic() < end and not (out.is_file() and out.stat().st_size):
        time.sleep(0.1)
    assert out.read_text(encoding="mbcs").strip().lower() == str(folder).lower()


def test_launch_falls_back_to_a_direct_start(tmp_path, monkeypatch):
    """If the shortcut cannot be made, the game is started directly, in its
    folder (elevated, like the installer, but working)."""
    calls = []

    def run(*a, **k):
        raise OSError("no powershell")
    monkeypatch.setattr(windows.subprocess, "run", run)
    monkeypatch.setattr(windows.subprocess, "Popen",
                        lambda args, **k: calls.append((args, k.get("cwd"))))
    windows.launch_as_player(tmp_path / "BeachLife.exe", tmp_path)
    assert calls == [([str(tmp_path / "BeachLife.exe")], str(tmp_path))]


def test_launcher_runs_system_programs_by_full_path(tmp_path, monkeypatch):
    """Elevated, a bare "powershell.exe" is looked up in the installer's own
    folder first; both programs come from the Windows folder by full path
    (security review of v1.2)."""
    import ntpath       # the Windows module builds Windows paths, here too
    seen = []

    def run(args, **k):
        seen.append(args[0])
        (tmp_path / "BeachLifeRemaster-play.lnk").write_bytes(b"x")
    monkeypatch.setattr(windows.subprocess, "run", run)
    monkeypatch.setattr(windows.subprocess, "Popen", lambda args, **k: seen.append(args[0]))
    monkeypatch.setattr(windows.tempfile, "gettempdir", lambda: str(tmp_path))
    windows.launch_as_player(tmp_path / "BeachLife.exe", tmp_path)
    wdir = windows.windows_dir().lower()
    assert len(seen) == 2
    for exe, name in zip(seen, ("powershell.exe", "explorer.exe")):
        assert ntpath.isabs(exe) and exe.lower().startswith(wdir)
        assert exe.lower().endswith(name)
