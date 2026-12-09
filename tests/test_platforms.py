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


@pytest.mark.windows_only
def test_windows_game_running_matches_a_relative_folder(tmp_path, monkeypatch):
    """`--game-dir ..` reaches game_running as typed (the CLI passes it on to
    runner and launch.check unresolved); process images are absolute."""
    game = tmp_path / "Beach Life"
    (game / "sub").mkdir(parents=True)
    monkeypatch.chdir(game / "sub")
    procs = lambda: [str(game / "BeachLife.exe")]
    assert windows.game_running("..", processes=procs) is True
    assert windows.game_running(".", processes=procs) is False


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


def _needs_elevation(*a, **k):
    exc = OSError("The requested operation requires elevation")
    exc.winerror = 740
    raise exc


def test_start_game_falls_back_to_the_shell_when_the_exe_needs_elevation(
        monkeypatch):
    """A BeachLife.exe flagged "Run as administrator": CreateProcess fails
    with WinError 740; the shell's start (explorer) shows the UAC prompt and
    keeps the working folder."""
    monkeypatch.setattr(windows, "is_elevated", lambda: False)
    handed = []
    monkeypatch.setattr(windows, "launch_as_player",
                        lambda exe, cwd: handed.append((str(exe), str(cwd))))
    assert windows.start_game(GAME, popen=_needs_elevation) is None
    assert [(ntpath.normpath(e), ntpath.normpath(c)) for e, c in handed] == [
        (GAME + r"\BeachLife.exe", GAME)]


def test_start_game_raises_other_errors(monkeypatch):
    monkeypatch.setattr(windows, "is_elevated", lambda: False)
    monkeypatch.setattr(windows, "launch_as_player",
                        lambda exe, cwd: pytest.fail("no fallback"))

    def missing(*a, **k):
        raise FileNotFoundError(2, "not found")
    with pytest.raises(FileNotFoundError):
        windows.start_game(GAME, popen=missing)


class Dll:
    """kernel32's DLL-directory calls, recorded."""

    def __init__(self, current=r"C:\BLR\_internal"):
        self.current = current
        self.calls = []

    def GetDllDirectoryW(self, size, buf):              # noqa: N802
        self.calls.append(("get",))
        if self.current is None:
            return 0
        buf.value = self.current
        return len(self.current)

    def SetDllDirectoryW(self, path):                    # noqa: N802
        self.calls.append(("set", path))
        self.current = path
        return 1


def test_frozen_start_game_resets_pyinstallers_dll_directory(monkeypatch):
    """The frozen launcher's bootloader points the DLL search at _internal
    (64-bit runtime DLLs); the game must not inherit that. Reset around the
    start, put back after."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(windows, "is_elevated", lambda: False)
    dll = Dll()
    seen = []
    windows.start_game(GAME, popen=lambda *a, **k: seen.append(dll.current),
                       dll=dll)
    assert seen == [None]                  # reset while the game starts
    assert dll.calls[1] == ("set", None)
    assert dll.calls[-1] == ("set", r"C:\BLR\_internal")
    assert dll.current == r"C:\BLR\_internal"


def test_frozen_start_game_restores_the_directory_after_a_failure(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(windows, "is_elevated", lambda: False)
    dll = Dll()

    def missing(*a, **k):
        raise FileNotFoundError(2, "not found")
    with pytest.raises(FileNotFoundError):
        windows.start_game(GAME, popen=missing, dll=dll)
    assert dll.current == r"C:\BLR\_internal"


def test_frozen_start_game_survives_a_failing_dll_call(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(windows, "is_elevated", lambda: False)

    class Broken:
        def GetDllDirectoryW(self, *a):                  # noqa: N802
            raise OSError("no kernel32")
        SetDllDirectoryW = GetDllDirectoryW
    calls = []
    windows.start_game(GAME, popen=lambda *a, **k: calls.append(a), dll=Broken())
    assert len(calls) == 1


def test_start_game_from_source_leaves_the_dll_directory(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(windows, "is_elevated", lambda: False)
    dll = Dll()
    windows.start_game(GAME, popen=lambda *a, **k: None, dll=dll)
    assert dll.calls == []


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


def test_linux_elevation_and_start(tmp_path):
    assert linux.can_elevate() is False
    assert linux.restart_elevated([]) is False
    assert linux.restart_elevated([], cwd=str(tmp_path)) is False
    with pytest.raises(NotImplementedError):
        linux.start_game(tmp_path)


# --- the config folder, the menu entry --------------------------------------

@pytest.mark.parametrize("env, expected", [
    ({"XDG_CONFIG_HOME": "/xdg"}, Path("/xdg") / "beachlife-remaster"),
    ({}, Path("/h") / ".config" / "beachlife-remaster"),
    ({"XDG_CONFIG_HOME": ""}, Path("/h") / ".config" / "beachlife-remaster"),
    ({"XDG_CONFIG_HOME": "cfg"}, Path("/h") / ".config" / "beachlife-remaster"),
])
def test_linux_config_dir_follows_xdg(env, expected):
    assert linux.config_dir(env=env, home="/h") == expected


def test_windows_config_dir_is_the_data_dir():
    assert windows.config_dir() == windows.data_dir()


def parse_exec(line):
    """The inverse of what the entry writes, by the Desktop Entry
    Specification: the value's string escapes (\\\\ -> \\), then the Exec
    quoting (a backslash escapes " ` $ \\ inside double quotes), then %% -> %.
    Returns the argument list."""
    assert line.startswith("Exec=")
    value = line[len("Exec="):]
    out, i = [], 0
    while i < len(value):                      # the string type's escapes
        if value[i] == "\\":
            out.append({"\\": "\\", "s": " ", "n": "\n", "t": "\t",
                        "r": "\r"}[value[i + 1]])
            i += 2
        else:
            out.append(value[i])
            i += 1
    value = "".join(out)
    args, cur, quoted, started, i = [], [], False, False, 0
    while i < len(value):
        c = value[i]
        if c == "%":
            assert value[i + 1] == "%"         # no field code is ever written
            cur.append("%")
            i += 2
            continue
        if quoted:
            if c == "\\":
                assert value[i + 1] in '"`$\\'
                cur.append(value[i + 1])
                i += 2
                continue
            if c == '"':
                quoted = False
            else:
                assert c not in "`$"           # reserved, must have been escaped
                cur.append(c)
        elif c == '"':
            quoted, started = True, True
        elif c == " ":
            if started or cur:
                args.append("".join(cur))
                cur, started = [], False
        else:
            cur.append(c)
        i += 1
    assert not quoted
    if started or cur:
        args.append("".join(cur))
    return args


def entry_lines(home):
    path = home / ".local" / "share" / "applications" / "beachlife-remaster.desktop"
    return path, path.read_text(encoding="utf-8").splitlines()


def test_linux_desktop_entry_quotes_the_path(tmp_path):
    target = '/home/a b/$x/ü "q"/Beach`Life\\Remaster/100%/BeachLifeRemaster'
    icon = tmp_path / "logomark.png"
    icon.write_bytes(b"\x89PNG")
    home = tmp_path / "home"
    made = linux.ensure_shortcut(target, icon=icon, env={}, home=home)
    path, lines = entry_lines(home)
    assert made == path
    exec_line = next(l for l in lines if l.startswith("Exec="))
    assert parse_exec(exec_line) == [target]
    for want in ("[Desktop Entry]", "Type=Application", "Name=Beach Life",
                 "Comment=Beach Life Remaster launcher", "Categories=Game;",
                 "Icon=beachlife-remaster", "Terminal=false"):
        assert want in lines
    # M3: the logomark is 128x128, so it goes under 128x128
    copied = (home / ".local" / "share" / "icons" / "hicolor" / "128x128"
              / "apps" / "beachlife-remaster.png")
    assert copied.read_bytes() == b"\x89PNG"
    assert not (home / ".local" / "share" / "icons" / "hicolor"
                / "256x256").exists()


def test_linux_desktop_entry_is_rewritten_for_a_new_target(tmp_path):
    home = tmp_path / "home"
    linux.ensure_shortcut("/old/place/Launcher", env={}, home=home)
    linux.ensure_shortcut("/new place/Launcher", env={}, home=home)
    path, lines = entry_lines(home)
    execs = [l for l in lines if l.startswith("Exec=")]
    assert len(execs) == 1 and parse_exec(execs[0]) == ["/new place/Launcher"]
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_linux_shortcut_failure_has_a_reason(tmp_path):
    blocker = tmp_path / "home"
    blocker.write_text("a file where a folder is needed")
    assert linux.ensure_shortcut("/x/L", env={}, home=blocker) is None
    assert linux.shortcut_failure()
    linux.ensure_shortcut("/x/L", env={}, home=tmp_path / "ok")
    assert linux.shortcut_failure() is None


def test_linux_remove_shortcut_removes_only_ours(tmp_path):
    home = tmp_path / "home"
    icon = tmp_path / "logomark.png"
    icon.write_bytes(b"png")
    assert linux.remove_shortcut(env={}, home=home) is False
    linux.ensure_shortcut("/x/L", icon=icon, env={}, home=home)
    path, _ = entry_lines(home)
    other = path.parent / "other.desktop"
    other.write_text("[Desktop Entry]\n")
    other_icon = home / ".local" / "share" / "icons" / "hicolor" / "128x128" / "apps" / "other.png"
    other_icon.write_bytes(b"x")
    assert linux.remove_shortcut(env={}, home=home) is True
    assert not path.exists()
    assert other.exists() and other_icon.exists()
    assert not (other_icon.parent / "beachlife-remaster.png").exists()
    assert linux.remove_shortcut(env={}, home=home) is False


def test_linux_remove_shortcut_also_removes_an_older_256_icon(tmp_path):
    """M3: an older build put the 128x128 logomark under 256x256."""
    home = tmp_path / "home"
    old = (home / ".local" / "share" / "icons" / "hicolor" / "256x256"
           / "apps")
    old.mkdir(parents=True)
    (old / "beachlife-remaster.png").write_bytes(b"png")
    (old / "other.png").write_bytes(b"x")
    assert linux.remove_shortcut(env={}, home=home) is True
    assert not (old / "beachlife-remaster.png").exists()
    assert (old / "other.png").exists()


def test_linux_open_folder_is_detached():
    seen = []
    linux.open_folder("/games/bl", popen=lambda args, **kw: seen.append((args, kw)))
    args, kw = seen[0]
    assert args == ["xdg-open", "/games/bl"]
    assert kw["stdin"] is linux.subprocess.DEVNULL
    assert kw["stdout"] is linux.subprocess.DEVNULL
    assert kw["stderr"] is linux.subprocess.DEVNULL
    assert kw["start_new_session"] is True


def test_xrandr_output_without_a_mode_gives_none():
    text = ("HDMI-1 connected primary (normal left inverted right x axis y axis)\n"
            "   1920x1080     60.00 +\n")
    assert linux.screen_size(run=lambda: text) is None


def test_windows_shortcut_extras(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    windows.ensure_shortcut(tmp_path / "x.exe", icon=tmp_path / "i.png",
                            run=lambda *a, **k: None)

    def boom(*a, **k):
        raise OSError("no powershell")
    assert windows.ensure_shortcut(tmp_path / "x.exe", run=boom) is None
    assert "no powershell" in windows.shortcut_failure()
    windows.ensure_shortcut(tmp_path / "x.exe", run=lambda *a, **k: None)
    assert windows.shortcut_failure() is None


@pytest.mark.windows_only       # the link's path is built with ntpath: a Windows folder
def test_windows_remove_shortcut(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    lnk = (tmp_path / "Microsoft" / "Windows" / "Start Menu" / "Programs"
           / "Beach Life Remaster.lnk")
    assert windows.remove_shortcut() is False
    lnk.parent.mkdir(parents=True)
    lnk.write_bytes(b"x")
    (lnk.parent / "Other.lnk").write_bytes(b"x")
    assert windows.remove_shortcut() is True
    assert not lnk.exists() and (lnk.parent / "Other.lnk").exists()


def test_open_folder_per_platform(monkeypatch):
    seen = []
    linux.open_folder("/games/bl", popen=lambda args, **kw: seen.append(args))
    assert seen == [["xdg-open", "/games/bl"]]
    if hasattr(windows.os, "startfile"):
        monkeypatch.setattr(windows.os, "startfile", seen.append)
        windows.open_folder(r"C:\Games\BL")
        assert seen[-1] == r"C:\Games\BL"


# --- I4: every program the frozen build starts gets a clean environment ----------

BUNDLE = {"LD_LIBRARY_PATH": "/tmp/_MEI/_internal", "PATH": "/usr/bin"}


def test_child_env_unfrozen_is_the_environment(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    env = linux.child_env({**BUNDLE, "LD_LIBRARY_PATH_ORIG": "/x"})
    assert env == {**BUNDLE, "LD_LIBRARY_PATH_ORIG": "/x"}


def test_child_env_frozen_restores_or_drops_the_library_path(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    env = linux.child_env({**BUNDLE, "LD_LIBRARY_PATH_ORIG": "/usr/lib/mine"})
    assert env == {"LD_LIBRARY_PATH": "/usr/lib/mine", "PATH": "/usr/bin"}
    assert linux.child_env(dict(BUNDLE)) == {"PATH": "/usr/bin"}
    base = dict(BUNDLE)
    linux.child_env(base)
    assert base == BUNDLE                       # the caller's copy is kept


def test_child_env_defaults_to_os_environ(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/bundle")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/orig")
    assert linux.child_env()["LD_LIBRARY_PATH"] == "/orig"
    assert os.environ["LD_LIBRARY_PATH"] == "/bundle"


@pytest.fixture
def frozen_bundle(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/bundle")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/orig")


def test_xrandr_runs_with_the_clean_environment(monkeypatch, frozen_bundle):
    seen = []

    def run(argv, **kw):
        seen.append((argv, kw))
        return linux.subprocess.CompletedProcess(argv, 0, XRANDR_PRIMARY, "")
    monkeypatch.setattr(linux.subprocess, "run", run)
    assert linux.screen_size() == (2560, 1440)
    assert seen[0][0] == ["xrandr", "--current"]
    assert seen[0][1]["env"]["LD_LIBRARY_PATH"] == "/orig"


def test_open_folder_and_open_url_run_xdg_open_cleanly(frozen_bundle):
    seen = []
    popen = lambda args, **kw: seen.append((args, kw))       # noqa: E731
    linux.open_folder("/games/bl", popen=popen)
    linux.open_url("https://example.org", popen=popen)
    assert [a for a, _ in seen] == [["xdg-open", "/games/bl"],
                                    ["xdg-open", "https://example.org"]]
    for _, kw in seen:
        assert kw["env"]["LD_LIBRARY_PATH"] == "/orig"
        assert "LD_LIBRARY_PATH_ORIG" not in kw["env"]
        assert kw["start_new_session"] is True
        assert kw["stdout"] is linux.subprocess.DEVNULL


def test_windows_open_url_is_the_browser(monkeypatch):
    import webbrowser
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: opened.append(url))
    windows.open_url("https://example.org")
    assert opened == ["https://example.org"]
