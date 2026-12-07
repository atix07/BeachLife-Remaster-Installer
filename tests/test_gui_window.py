"""The installer window: screens, options, and the hand-off to the runner.

Every test builds a real window (on a Toplevel of one hidden Tk root) and
drives it the way the player would, through its focus / activate protocol.
Skipped where Tk cannot open a display.
"""
import sys
import time

import pytest

tk = pytest.importorskip("tkinter")       # no tkinter in the Linux test Python

from installer import gui, preflight, steps
from installer.platforms import windows
from installer import gui_widgets as W


@pytest.fixture
def root(tk_root):
    return tk_root


@pytest.fixture
def make(root, monkeypatch):
    monkeypatch.setattr(gui.finder, "find_game_dirs", lambda: [])
    tops = []

    def build(initial_dir):
        top = tk.Toplevel(root)
        tops.append(top)
        return gui.InstallerWindow(top, str(initial_dir))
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
    """A window whose folder preflight accepts, with the runner recorded."""
    seen = {}
    monkeypatch.setattr(gui.preflight, "check", lambda game, *a, **k: ok_report(game))
    monkeypatch.setattr(gui.backup, "exists", lambda game: False)

    def install(game, payload, options, log, progress):
        seen["options"] = options
        progress(1, 2, "Step one")
        log("did a thing")
        return seen.get("result", True)
    monkeypatch.setattr(gui.runner, "install", install)
    w = make(tmp_path)
    return w, seen


def test_starts_on_main_with_four_rows_and_folder_row(win, tmp_path):
    assert win.screen == "main"
    for name in ("folder", "INSTALL MOD", "OPTIONS", "UNINSTALL MOD", "QUIT"):
        assert name in win.named
    label = win.canvas.itemcget(win.named["folder"].text_id, "text")
    # a long path is shortened from the left, with an ellipsis
    assert label.endswith(str(tmp_path)[-20:])
    assert str(tmp_path) in label or "…" in label


def test_bad_folder_disables_install(win, monkeypatch):
    def boom(*a, **k):
        pytest.fail("install must not run on a refused folder")
    monkeypatch.setattr(gui.runner, "install", boom)
    assert win.named["INSTALL MOD"].enabled is False
    win.focus_on("INSTALL MOD")
    win.activate()
    win.root.update()
    assert win.screen == "main" and not win.busy
    status = win.canvas.itemcget(win.status_id, "text")
    assert status and win.canvas.itemcget(win.status_id, "fill") == gui.W.RED


def test_install_is_focused_once_allowed(ready):
    win, _ = ready
    assert win.focused is win.named["INSTALL MOD"]


def test_status_text_has_its_shadow(win):
    text = win.canvas.itemcget(win.status_id, "text")
    assert text and win.canvas.itemcget(win.status_shadow, "text") == text


def test_options_and_back(win):
    win.show_options()
    assert win.screen == "options"
    win.back()
    assert win.screen == "main"


def test_options_change_the_vars(win):
    win.show_options()
    before = win.res_var.get()
    win.named["resolution"].invoke()
    i = steps.SLOTS.index(before)
    assert win.res_var.get() == steps.SLOTS[(i + 1) % len(steps.SLOTS)]
    win.named["controls"].invoke()
    assert win.controls_var.get() is False


def test_install_passes_the_options(ready):
    win, seen = ready
    assert win.named["INSTALL MOD"].enabled
    win.focus_on("INSTALL MOD")
    win.activate()
    assert pump(win, lambda: win.screen == "done")
    assert seen["options"] == steps.Options(
        resolution=win.res_var.get(), controls=True, cursors=True,
        wrapper=True, hud_scale="auto", display_filter="smooth")


def test_hud_and_scaling_reach_options(ready):
    win, seen = ready
    win.hud_scale_var.set("Up to 1.25x")
    win.display_filter_var.set("Sharp")
    win.install()
    assert pump(win, lambda: win.screen == "done")
    assert seen["options"].hud_scale == "1.25"
    assert seen["options"].display_filter == "sharp"


def test_progress_moves_art_and_bar(win):
    win.messages.put(("progress", (22, 44, "Building the 1.25x HUD")))
    win.drain()
    assert win.screen == "installing"
    assert win.art_index == 3
    assert "22/44" in win.canvas.itemcget(win.step_id, "text")


def test_failure_opens_details_and_back_works(ready):
    win, seen = ready
    seen["result"] = False
    win.install()
    assert pump(win, lambda: win.screen == "failed")
    assert win.details_open
    win.back()
    assert win.screen == "main" and not win.details_open


def test_close_is_refused_while_busy(win):
    win.busy = True
    win.on_close()
    assert win.root.winfo_exists()
    win.busy = False
    win.on_close()
    assert not win.root.winfo_exists()


def test_play_hands_the_game_folder_to_the_launcher(win, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(gui, "launch_as_player",
                        lambda exe, cwd: calls.append((exe, cwd)))
    win.play()
    assert calls == [(tmp_path / "BeachLife.exe", tmp_path)]
    assert not win.root.winfo_exists()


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


def test_long_folder_fits_on_one_row(win):
    """The usual install folders are long; the row must stay one line on its
    rule (final review, I2)."""
    win.dir_var.set(r"C:\Program Files (x86)\Deep Red Games\Beach Life")
    win._refresh_main()
    row = win.named["folder"]
    x0, y0, x1, y1 = win.canvas.bbox(row.text_id)
    line = win.canvas.bbox(win.named["QUIT"].text_id)
    assert (y1 - y0) <= (line[3] - line[1]) * 1.2
    label = win.canvas.itemcget(row.text_id, "text")
    assert label.endswith("Beach Life")


def test_a_failing_message_does_not_stop_the_loop(win, monkeypatch):
    """An error while handling one message must not end the drain loop: a
    lost "done" would leave the window busy and unclosable (final review, I4)."""
    def boom(*a):
        raise tk.TclError("image gone")
    monkeypatch.setattr(win, "_progress", boom)
    win.busy = True
    win.messages.put(("progress", (1, 2, "x")))
    win.messages.put(("done", (True, "Install")))
    win.drain()
    assert not win.busy and win.screen == "done"
    assert win._after is not None


def test_window_is_placed_inside_the_work_area(root, monkeypatch):
    """At 150 % the window is nearly the screen's height; it must be centred
    in the work area, not left where Windows cascades it, under the taskbar
    (final review, 11)."""
    monkeypatch.setattr(gui.finder, "find_game_dirs", lambda: [])
    monkeypatch.setattr(gui, "work_area", lambda r: (0, 0, 1920, 1032))
    top = tk.Toplevel(root)
    try:
        w = gui.InstallerWindow(top, "")
        geo = top.geometry()                       # "WxH+X+Y" once applied
        size, x, y = geo.split("+")[0], int(geo.split("+")[1]), int(geo.split("+")[2])
        width, height = map(int, size.split("x"))
        assert width == w.width and height == w.height
        assert 0 <= x and x + width <= 1920
        assert 0 <= y and y + height + 40 <= 1032    # 40: room for the title bar
    finally:
        top.destroy()


def test_log_reaches_details(win):
    win.log("hello")
    win.drain()
    win.toggle_details()
    assert win.details_open
    assert "hello" in win.canvas.itemcget(win.log_text_id, "text")
    win.back()
    assert not win.details_open


def test_hud_preselects_from_the_ini(win, tmp_path):
    (tmp_path / "BeachLife.ini").write_bytes(b"[Video]\r\nHudScale=1\r\n")
    win.run_preflight()
    assert win.hud_scale_var.get() == "Classic (1x)"
    (tmp_path / "BeachLife.ini").write_bytes(b"[Video]\r\n")
    win.run_preflight()
    assert win.hud_scale_var.get() == "Auto"


def test_multicore_preselects_from_the_folder(win, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(steps, "read_multicore",
                        lambda game: calls.append(game) or False)
    win.run_preflight()
    assert win.multicore_var.get() is False
    assert [str(c) for c in calls] == [str(tmp_path)]
    monkeypatch.setattr(steps, "read_multicore", lambda game: True)
    win.run_preflight()
    assert win.multicore_var.get() is True
    # a quiet re-check keeps what the player picked
    win.multicore_var.set(False)
    win.run_preflight(quiet=True)
    assert win.multicore_var.get() is False


def test_scaling_greyed_without_wrapper(win):
    win.show_options()
    win.wrapper_var.set(False)
    before = win.display_filter_var.get()
    win.named["scaling"].invoke()
    assert win.display_filter_var.get() == before
    win.wrapper_var.set(True)
    win.named["scaling"].invoke()
    assert win.display_filter_var.get() != before


def test_keyboard_moves_focus_and_escape_goes_back(win):
    win.show_options()
    first = win.focused
    win.move_focus(+1)
    assert win.focused is not first
    win.back()
    assert win.screen == "main"


def test_found_folder_prefills(root, tmp_path, monkeypatch):
    monkeypatch.setattr(gui.finder, "find_game_dirs", lambda: [tmp_path])
    top = tk.Toplevel(root)
    try:
        w = gui.InstallerWindow(top, "")
        assert w.dir_var.get() == str(tmp_path)
    finally:
        top.destroy()


def test_it_says_it_installs_a_mod(win):
    """It installs a mod into the player's game, not the game itself."""
    assert "Mod" in win.root.title()
    texts = [win.canvas.itemcget(i, "text") for i in win.canvas.find_all()
             if win.canvas.type(i) == "text"]
    assert any("REMASTER MOD" in t for t in texts)


def test_resolution_note_says_it_can_change_in_game():
    assert "in the game" in gui.RES_NOTE and "any time" in gui.RES_NOTE


def test_launcher_runs_system_programs_by_full_path(tmp_path, monkeypatch):
    """Elevated, a bare "powershell.exe" is looked up in the installer's own
    folder first; both programs come from the Windows folder by full path
    (security review of v1.2)."""
    import os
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
        assert os.path.isabs(exe) and exe.lower().startswith(wdir)
        assert exe.lower().endswith(name)


# --- the deferred minors of the v1.2 final review ---------------------------

def test_back_after_a_failure_keeps_the_hud_choice(ready):
    """BACK re-checks the folder quietly; it must not reset what the player
    picked from the INI the rollback put back (deferred minor 5)."""
    win, seen = ready
    seen["result"] = False
    win.hud_scale_var.set("Classic (1x)")
    win.display_filter_var.set("Sharp")
    win.install()
    assert pump(win, lambda: win.screen == "failed")
    win.back()
    assert win.hud_scale_var.get() == "Classic (1x)"
    assert win.display_filter_var.get() == "Sharp"


def test_the_open_log_covers_what_is_under_it(win, monkeypatch):
    """Details over the finish screen: PLAY must not be reachable by mouse or
    keyboard while it is hidden (deferred minor 6)."""
    launched = []
    monkeypatch.setattr(gui, "launch_as_player", lambda *a: launched.append(a))
    win.show_done("Install")
    play = win.named["PLAY BEACH LIFE"]
    x0, y0, x1, y1 = play.box
    hit = W._HitMap.of(win.canvas)
    win.toggle_details()
    assert hit.at((x0 + x1) // 2, (y0 + y1) // 2) is None
    for _ in range(len(win.focusables) + 1):
        win.move_focus(+1)
        assert win.focused is not play
    win._set_focus(play)             # even if focus is left on it
    win.activate()
    assert launched == [] and win.root.winfo_exists()
    win.toggle_details()
    assert hit.at((x0 + x1) // 2, (y0 + y1) // 2) is play


def test_keyboard_focus_clears_the_mouse_hover(win):
    """One yellow row at a time (deferred minor 7)."""
    win.show_options()
    hit = W._HitMap.of(win.canvas)
    back = win.named["BACK"]
    hit._set(back)
    win.move_focus(+1)
    assert not back.hovering
    assert win.canvas.itemcget(back.text_id, "fill") == W.WHITE


def test_scaling_preselects_from_the_ddraw_ini(win, tmp_path):
    """A reinstall shows the scaling the player chose last time (minor 8)."""
    (tmp_path / "DDrawCompat-BeachLife.ini").write_bytes(b"DisplayFilter = integer\r\n")
    win.run_preflight()
    assert win.display_filter_var.get() == "Pixel-perfect"


def test_scaling_is_not_written_without_ddrawcompat(ready):
    """Greyed means it does not apply: the shipped value is kept (minor 8)."""
    win, seen = ready
    win.display_filter_var.set("Sharp")
    win.wrapper_var.set(False)
    win.install()
    assert pump(win, lambda: win.screen == "done")
    assert seen["options"].display_filter == "smooth"


def test_status_has_a_dot_in_its_colour(win):
    """The status line carries an icon, as the design asked (minor 10)."""
    assert win.canvas.itemcget(win.status_dot, "fill") == W.RED


def test_the_log_panel_shows_the_art_through_it(win):
    """A see-through panel: the log is drawn over a darkened copy of the
    backdrop, not in an opaque box (minor 10)."""
    win.log("hello")
    win.drain()
    win.toggle_details()
    kinds = {win.canvas.type(i) for i in win.canvas.find_withtag("details")}
    assert "image" in kinds
    assert "hello" in win.canvas.itemcget(win.log_text_id, "text")


def test_the_log_scrolls_back(win):
    for i in range(300):
        win.log(f"line {i}")
    win.drain()
    win.toggle_details()
    shown = win.canvas.itemcget(win.log_text_id, "text")
    assert "line 299" in shown and "line 0\n" not in shown
    win.scroll_log(+400)
    assert "line 0" in win.canvas.itemcget(win.log_text_id, "text")


def test_multicore_option_defaults_on_with_its_note(ready):
    win, seen = ready
    assert win.multicore_var.get() is True
    win.show_options()
    box = win.named["multicore"]
    assert win.canvas.itemcget(box.text_id, "text") == gui.MULTICORE_LABEL
    texts = [win.canvas.itemcget(i, "text") for i in win.canvas.find_all()
             if win.canvas.type(i) == "text"]
    assert gui.MULTICORE_NOTE in texts
    win.install()
    assert pump(win, lambda: win.screen == "done")
    assert seen["options"].multicore is True

    win.show_options()
    win.named["multicore"].invoke()
    assert win.multicore_var.get() is False
    win.install()
    assert pump(win, lambda: win.screen == "done")
    assert seen["options"].multicore is False


def test_the_options_rows_fit_above_back(win):
    """The fourth tick box and its note end above the BACK row, and the
    note sits clear of the SCALING note above the rows."""
    win.show_options()
    texts = {win.canvas.itemcget(i, "text"): i for i in win.canvas.find_all()
             if win.canvas.type(i) == "text"}
    note = win.canvas.bbox(texts[gui.MULTICORE_NOTE])
    scaling = win.canvas.bbox(texts[gui.SCALING_NOTE])
    first = win.canvas.bbox(win.named["controls"].text_id)
    back = win.canvas.bbox(win.named["BACK"].text_id)
    assert scaling[3] <= first[1]
    assert note[3] <= back[1]
