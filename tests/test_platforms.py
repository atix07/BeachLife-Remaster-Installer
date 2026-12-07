"""The platform layer, and the runner's fonts hook on Linux."""
import ntpath
import os
import sys
from pathlib import Path

import pytest

from installer import backup, platforms, runner, steps
from installer.platforms import linux, windows

from test_runner import make_installable, make_payload, needs_pristine

XRANDR_PRIMARY = """\
Screen 0: minimum 320 x 200, current 4480 x 1440, maximum 16384 x 16384
HDMI-1 connected 1920x1080+0+0 (normal left inverted right x axis y axis) 527mm x 296mm
   1920x1080     60.00*+
DP-1 connected primary 2560x1440+1920+0 (normal left inverted right x axis y axis) 597mm x 336mm
   2560x1440    144.00*+
DP-2 disconnected (normal left inverted right x axis y axis)
"""
XRANDR_NO_PRIMARY = XRANDR_PRIMARY.replace(" primary", "")
XRANDR_SCREEN_ONLY = """\
Screen 0: minimum 320 x 200, current 1366 x 768, maximum 8192 x 8192
VGA-1 disconnected (normal left inverted right x axis y axis)
"""


def test_current_matches_the_system():
    mod = platforms.current()
    assert mod is (windows if sys.platform == "win32" else linux)
    assert mod.NAME == ("windows" if sys.platform == "win32" else "linux")
    assert mod.DEFAULT_TARGET == ("windows" if sys.platform == "win32" else "wine")


@pytest.mark.parametrize("env, expected", [
    ({"XDG_DATA_HOME": "/xdg"}, Path("/xdg") / "beachlife-remaster"),
    ({}, Path("/h") / ".local" / "share" / "beachlife-remaster"),
    ({"XDG_DATA_HOME": ""}, Path("/h") / ".local" / "share" / "beachlife-remaster"),
    ({"XDG_DATA_HOME": "share"}, Path("/h") / ".local" / "share" / "beachlife-remaster"),
    ({"XDG_DATA_HOME": "~/data"}, Path("/h") / ".local" / "share" / "beachlife-remaster"),
])
def test_linux_data_dir_follows_xdg(env, expected):
    assert linux.data_dir(env=env, home="/h") == expected


def test_linux_default_game_dir():
    assert linux.default_game_dir(home="/h") == Path("/h") / "Games" / "beach-life"


def test_linux_find_game(tmp_path):
    assert linux.find_game(home=tmp_path) is None
    game = tmp_path / "Games" / "beach-life"
    game.mkdir(parents=True)
    assert linux.find_game(home=tmp_path) is None
    (game / "BeachLife.exe").write_bytes(b"x")
    assert linux.find_game(home=tmp_path) == game


def test_linux_find_game_needs_the_exact_name(tmp_path):
    """One rule, preflight's: the exe is called BeachLife.exe."""
    game = tmp_path / "Games" / "beach-life"
    game.mkdir(parents=True)
    (game / "beachlife.exe").write_bytes(b"x")
    assert linux.find_game(home=tmp_path) is None
    (game / "beachlife.exe").unlink()          # a case-folding disk keeps the old name
    (game / "BeachLife.exe").write_bytes(b"x")
    assert linux.find_game(home=tmp_path) == game


def test_xrandr_primary_wins():
    assert linux.screen_size(run=lambda: XRANDR_PRIMARY) == (2560, 1440)


def test_xrandr_without_primary_takes_the_first_connected():
    assert linux.screen_size(run=lambda: XRANDR_NO_PRIMARY) == (1920, 1080)


def test_xrandr_screen_line_is_the_last_resort():
    assert linux.screen_size(run=lambda: XRANDR_SCREEN_ONLY) == (1366, 768)


def test_xrandr_missing_or_failing_is_none():
    def missing():
        raise FileNotFoundError("xrandr")
    assert linux.screen_size(run=missing) is None
    assert linux.screen_size(run=lambda: "") is None
    assert linux.screen_size(run=lambda: "garbage") is None


def test_windows_has_no_tool_fonts(tmp_path):
    assert windows.tool_fonts_dir(tmp_path) is None


def test_linux_tool_fonts_dir(tmp_path):
    assert linux.tool_fonts_dir(tmp_path) == tmp_path / "fonts"


@needs_pristine
def test_runner_points_the_tools_at_the_fonts_on_linux(tmp_path, monkeypatch):
    game = make_installable(tmp_path)
    payload = make_payload(tmp_path, with_fonts=False)
    fonts = payload / "fonts"
    (fonts / "Fonts").mkdir(parents=True)
    for name in ("arial.ttf", "arialbd.ttf", "tahomabd.ttf"):
        (fonts / "Fonts" / name).write_bytes(b"x")
    monkeypatch.setattr(platforms, "current", lambda: linux)
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])
    monkeypatch.setenv("WINDIR", "untouched")          # restored afterwards

    ok = runner.install(game, payload, steps.Options(), lambda m: None,
                        lambda *a: None)
    assert ok is True
    assert os.environ["WINDIR"] == str(fonts)


@needs_pristine
def test_runner_refuses_without_the_fonts_on_linux(tmp_path, monkeypatch):
    game = make_installable(tmp_path)
    payload = make_payload(tmp_path, with_fonts=False)
    monkeypatch.setattr(platforms, "current", lambda: linux)
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])
    monkeypatch.setenv("WINDIR", "untouched")
    before = sorted(p.relative_to(game).as_posix() for p in game.rglob("*"))
    logged = []

    ok = runner.install(game, payload, steps.Options(), logged.append,
                        lambda *a: None)
    assert ok is False
    assert any(f"The installer's fonts are missing from {payload / 'fonts'}."
               in m for m in logged)
    assert not backup.exists(game)
    assert sorted(p.relative_to(game).as_posix() for p in game.rglob("*")) == before
    assert os.environ["WINDIR"] == "untouched"


# --- the interface, the running check, the INI the game reads ---------------

def test_both_platforms_offer_the_same_names():
    assert windows.INTERFACE == linux.INTERFACE
    for name in windows.INTERFACE:
        assert hasattr(windows, name), name
        assert hasattr(linux, name), name
    for name in ("NAME", "DEFAULT_TARGET", "game_running", "live_ini",
                 "unwritable_advice"):
        assert name in windows.INTERFACE


def test_windows_game_running_matches_the_exe_path():
    procs = lambda: [r"C:\Other\x.exe", r"c:\games\beach life\BEACHLIFE.EXE"]
    assert windows.game_running(r"C:\Games\Beach Life", processes=procs) is True
    assert windows.game_running(r"C:\Games\Other", processes=procs) is False


def test_linux_game_running_by_cwd_or_cmdline(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    # a shell or the launcher sitting in the folder is not the game
    assert linux.game_running(game, processes=lambda: [(str(game), "bash\0")]) is False
    # a wine process with the folder as cwd and a Windows-path argv is
    wine = r"wine" + "\0" + r"C:\x\BeachLife.exe" + "\0"
    assert linux.game_running(game, processes=lambda: [(str(game), wine)]) is True
    # the cmdline holds <game>/BeachLife.exe, cwd elsewhere
    cmd = f"wine\0{game.as_posix()}/BeachLife.exe\0"
    assert linux.game_running(game, processes=lambda: [(str(other), cmd)]) is True
    # beachlife.exe from another folder, cwd elsewhere
    assert linux.game_running(game, processes=lambda: [(str(other), wine)]) is False
    assert linux.game_running(game, processes=lambda: [(None, "")]) is False


def _strs(pair):
    return tuple(None if p is None else str(p) for p in pair)


def test_windows_live_ini_follows_virtualstore():
    local = r"C:\Users\p\AppData\Local"
    env = {"ProgramFiles(x86)": r"C:\Program Files (x86)", "LOCALAPPDATA": local}
    game = r"C:\Program Files (x86)\Beach Life"
    copy = local + r"\VirtualStore\Program Files (x86)\Beach Life\BeachLife.ini"
    ini = game + r"\BeachLife.ini"
    assert _strs(windows.live_ini(game, env=env, exists=lambda p: False)) == (ini, copy)
    assert _strs(windows.live_ini(game, env=env, exists=lambda p: p == copy)) == (copy, copy)
    outside = windows.live_ini(r"C:\Games\Beach Life", env=env, exists=lambda p: True)
    assert _strs(outside) == (r"C:\Games\Beach Life\BeachLife.ini", None)


def test_windows_virtualstore_rule_roots_and_no_localappdata():
    env = {"SystemRoot": r"C:\Windows", "ProgramData": r"C:\ProgramData",
           "LOCALAPPDATA": r"C:\Users\u\AppData\Local"}
    for game, rest in ((r"C:\Windows\Beach", r"Windows\Beach"),
                       (r"C:\ProgramData\Beach", r"ProgramData\Beach")):
        ini, copy = _strs(windows.live_ini(game, env=env))
        assert ini == game + r"\BeachLife.ini"
        assert copy == (r"C:\Users\u\AppData\Local\VirtualStore" + "\\"
                        + rest + r"\BeachLife.ini")
    env.pop("LOCALAPPDATA")
    assert _strs(windows.live_ini(r"C:\Windows\Beach", env=env)) == (
        r"C:\Windows\Beach\BeachLife.ini", None)


def test_linux_live_ini_is_the_folder_ini(tmp_path):
    assert linux.live_ini(tmp_path) == (tmp_path / "BeachLife.ini", None)


def test_windows_find_game_and_data_dir(tmp_path, monkeypatch):
    from installer import finder
    monkeypatch.setattr(finder, "find_game_dirs", lambda: [])
    assert windows.find_game() is None
    monkeypatch.setattr(finder, "find_game_dirs", lambda: [Path("A"), Path("B")])
    assert windows.find_game() == Path("A")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert windows.data_dir() == tmp_path / "BeachLifeRemaster"


def test_unwritable_advice_per_platform():
    assert "administrator" in windows.unwritable_advice()
    assert "administrator" not in linux.unwritable_advice().lower()


# --- elevation, starting the game, the Start-menu shortcut ------------------

GAME = r"C:\Games\Beach Life"


def test_start_game_unelevated_starts_the_exe_in_its_folder(monkeypatch):
    monkeypatch.setattr(windows, "is_elevated", lambda: False)
    calls = []
    windows.start_game(GAME, popen=lambda *a, **k: calls.append((a, k)) or "proc")
    assert calls == [(([GAME + r"\BeachLife.exe"],), {"cwd": GAME})]


def test_start_game_elevated_hands_off_to_the_player(monkeypatch):
    monkeypatch.setattr(windows, "is_elevated", lambda: True)
    calls = []
    monkeypatch.setattr(windows, "launch_as_player",
                        lambda exe, cwd: calls.append((str(exe), str(cwd))))
    windows.start_game(GAME)
    assert [(ntpath.normpath(e), ntpath.normpath(c)) for e, c in calls] == [
        (GAME + r"\BeachLife.exe", GAME)]


def test_restart_elevated_uses_runas(monkeypatch):
    import types
    seen = []

    def make(ret):
        def shell_execute(*a):
            seen.append(a)
            return ret
        return types.SimpleNamespace(
            shell32=types.SimpleNamespace(ShellExecuteW=shell_execute))
    monkeypatch.setattr(windows.ctypes, "windll", make(42), raising=False)
    assert windows.restart_elevated(["a b", "--x"]) is True
    assert seen == [(None, "runas", sys.executable,
                     windows.subprocess.list2cmdline(["a b", "--x"]), None, 1)]
    monkeypatch.setattr(windows.ctypes, "windll", make(5), raising=False)
    assert windows.restart_elevated([]) is False
    # a working folder goes to ShellExecuteW as lpDirectory: from source,
    # `python -m installer.gui` must start where the package is
    seen.clear()
    monkeypatch.setattr(windows.ctypes, "windll", make(42), raising=False)
    assert windows.restart_elevated(["-m", "x"], cwd=r"E:\proj") is True
    assert seen[0][4] == r"E:\proj"


def test_ensure_shortcut_writes_the_start_menu_link(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    seen = []
    exe = tmp_path / "launcher" / "BeachLifeRemaster.exe"
    link = windows.ensure_shortcut(
        exe, run=lambda argv, **k: seen.append((argv, k["env"])))
    argv, env = seen[0]
    assert argv[0].lower().endswith("powershell.exe")
    assert env["BLR_LNK"].endswith(
        ntpath.join("Microsoft", "Windows", "Start Menu", "Programs",
                    "Beach Life Remaster.lnk"))
    assert env["BLR_LNK"].startswith(str(tmp_path))
    assert env["BLR_EXE"] == str(exe)
    assert env["BLR_CWD"] == str(exe.parent)
    assert str(link) == env["BLR_LNK"]


def test_ensure_shortcut_failure_is_none(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))

    def boom(*a, **k):
        raise OSError("no powershell")
    assert windows.ensure_shortcut(tmp_path / "x.exe", run=boom) is None


def test_linux_elevation_and_shortcut(tmp_path):
    assert linux.can_elevate() is False
    assert linux.restart_elevated([]) is False
    assert linux.restart_elevated([], cwd=str(tmp_path)) is False
    assert linux.ensure_shortcut(tmp_path / "x") is None
    with pytest.raises(NotImplementedError):
        linux.start_game(tmp_path)


def test_open_folder_per_platform(monkeypatch):
    seen = []
    linux.open_folder("/games/bl", popen=lambda args: seen.append(args))
    assert seen == [["xdg-open", "/games/bl"]]
    if hasattr(windows.os, "startfile"):
        monkeypatch.setattr(windows.os, "startfile", seen.append)
        windows.open_folder(r"C:\Games\BL")
        assert seen[-1] == r"C:\Games\BL"
