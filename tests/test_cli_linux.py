"""The command line on Linux: --play, --get-wine and the default folders.

Nothing here starts a real Wine, reaches the network or writes outside
tmp_path: the platform is a stub, Wine is tests/fakewine.py and Popen is a
recorder.
"""
import hashlib
import json
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from installer import cli, manifest, runner, wine
from installer.wine import Pinned, Wine

FAKE = str(Path(__file__).with_name("fakewine.py"))
FOLDER = "wine-11.0-amd64-wow64"


class FakeProc:
    """The game's process: still running, unless `code` is set."""

    def __init__(self, code=None):
        self.code = code

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired("game", timeout)
        return self.code


class Rig:
    """A stub platform plus the recorders the tests read."""

    def __init__(self, tmp_path, monkeypatch, name="linux", screen=(1920, 1080)):
        self.tmp = tmp_path
        self.data = tmp_path / "data"
        self.game = tmp_path / "game"
        self.game.mkdir()
        self.found = None
        self.screen = screen
        self.popen_calls = []
        self.exit_code = None            # set: the game exits at once with it
        self.platform = SimpleNamespace(
            NAME=name, DEFAULT_TARGET="wine" if name == "linux" else "windows",
            default_game_dir=lambda: tmp_path / "default-game",
            find_game=lambda: self.found,
            data_dir=lambda: self.data,
            screen_size=lambda: self.screen,
            game_running=lambda game_dir: False,
            live_ini=lambda g: (Path(g) / "BeachLife.ini", None),
            start_game=lambda game_dir, popen=None: popen(
                [str(game_dir / "BeachLife.exe")], cwd=str(game_dir)))
        monkeypatch.setattr(cli.platforms, "current", lambda: self.platform)
        monkeypatch.setattr(cli, "_popen", self._popen)
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        monkeypatch.setattr(cli.shutil, "which", lambda n: None)
        self.log = tmp_path / "calls.jsonl"
        monkeypatch.setenv("FAKEWINE_LOG", str(self.log))
        monkeypatch.setattr(wine, "find_wine", lambda data, **kw: (
            Wine((sys.executable, FAKE), (11, 0), "system"), ""))
        monkeypatch.setattr(wine, "load_pinned", lambda path=None: Pinned(
            "11.0", ("https://example.invalid/w.tar.xz",), 73144724, "0" * 64, FOLDER))

    def _popen(self, argv, **kw):
        self.popen_calls.append((argv, kw))
        return FakeProc(self.exit_code)

    def remaster(self, folder=None, target="wine"):
        options = {"target": target} if target else {}
        manifest.write(folder or self.game, manifest.Manifest(
            version="1", installed_at="now", source_md5="x", options=options))

    def wine_calls(self):
        if not self.log.exists():
            return []
        return [json.loads(l) for l in self.log.read_text().splitlines()]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return Rig(tmp_path, monkeypatch)


def play(rig, capsys, *extra):
    code = cli.main(["--game-dir", str(rig.game), "--play", *extra])
    return code, capsys.readouterr().out


def test_play_refuses_an_unremastered_folder(rig, capsys):
    code, out = play(rig, capsys)
    assert code == 1
    assert f"{rig.game} is not remastered yet. Install first." in out
    assert rig.popen_calls == []


def test_play_without_a_display_says_so(rig, capsys, monkeypatch):
    rig.remaster()
    monkeypatch.delenv("DISPLAY")
    code, out = play(rig, capsys)
    assert code == 1
    assert "No display found. Start the game from your desktop session." in out
    assert rig.popen_calls == []


def test_play_without_wine_offers_the_download(rig, capsys, monkeypatch):
    rig.remaster()
    monkeypatch.setattr(wine, "find_wine", lambda data, **kw: (None, "none"))
    code, out = play(rig, capsys)
    assert code == 1
    assert "No Wine found." in out
    assert "--get-wine" in out and "11.0" in out and "70 MB" in out
    assert "Wine 10.0 or newer from your distribution" in out
    assert rig.popen_calls == []


def test_play_starts_the_game(rig, capsys):
    rig.remaster()
    code, out = play(rig, capsys)
    assert code == 0
    argv, kw = rig.popen_calls[0]
    assert argv == [sys.executable, FAKE, "BeachLife.exe"]
    assert kw["cwd"] == str(rig.game)
    assert f"Started. Wine's output goes to {rig.data / 'logs' / 'wine.log'}." in out
    assert (rig.data / "prefix" / "system.reg").exists()


def test_play_small_screen_uses_gamescope(rig, capsys, monkeypatch):
    rig.remaster()
    rig.screen = (1280, 800)
    monkeypatch.setattr(cli.shutil, "which", lambda n: "/usr/bin/gamescope")
    code, out = play(rig, capsys)
    assert code == 0
    argv = rig.popen_calls[0][0]
    assert argv[:11] == ["gamescope", "-w", "1920", "-h", "1080", "-W", "1280",
                         "-H", "800", "-f", "--"]


def test_play_small_screen_without_gamescope_refuses(rig, capsys):
    rig.remaster()
    rig.screen = (1920, 1000)
    code, out = play(rig, capsys)
    assert code == 1
    assert ("This screen is 1920x1000. Beach Life needs 1920x1080, or gamescope "
            "to scale it: install gamescope and run this again.") in out
    assert rig.popen_calls == []
    assert rig.wine_calls() == []          # refused before any wineboot
    assert not (rig.data / "prefix").exists()


def test_play_unknown_screen_starts_anyway(rig, capsys):
    rig.remaster()
    rig.screen = None
    code, out = play(rig, capsys)
    assert code == 0
    assert "Screen size unknown; starting normally." in out
    assert rig.popen_calls[0][0] == [sys.executable, FAKE, "BeachLife.exe"]


def test_play_ignores_the_players_wineprefix(rig, capsys, monkeypatch):
    rig.remaster()
    monkeypatch.setenv("WINEPREFIX", str(rig.tmp / "home" / ".wine"))
    code, _ = play(rig, capsys)
    assert code == 0
    calls = rig.wine_calls()
    assert calls
    assert all(c["env"]["WINEPREFIX"] == str(rig.data / "prefix") for c in calls)
    assert rig.popen_calls[0][1]["env"]["WINEPREFIX"] == str(rig.data / "prefix")


def test_play_that_exits_at_once_fails_with_its_code_and_log(rig, capsys):
    rig.remaster()
    rig.exit_code = 3
    log = rig.data / "logs"
    log.mkdir(parents=True)
    (log / "wine.log").write_text(
        "\n".join(f"line {i}" for i in range(30)) + "\n", encoding="utf-8")
    code, out = play(rig, capsys)
    assert code == 1
    assert "stopped right away (exit code 3)" in out
    assert str(log / "wine.log") in out
    assert "line 29" in out and "line 11" in out and "line 10" not in out
    assert "start: [" in out          # the header line start() wrote
    assert "Started." not in out


def test_play_that_keeps_running_says_started(rig, capsys, monkeypatch):
    rig.remaster()
    seen = []
    orig = FakeProc.wait
    monkeypatch.setattr(FakeProc, "wait",
                        lambda self, timeout=None: seen.append(timeout)
                        or orig(self, timeout))
    code, out = play(rig, capsys)
    assert code == 0 and "Started." in out
    assert seen == [cli.PLAY_CHECK_SECONDS] == [5]


def test_play_advises_the_own_wine_only_for_a_system_wine(rig, capsys, monkeypatch):
    rig.remaster()
    rig.exit_code = 1
    code, out = play(rig, capsys)
    assert code == 1 and "--play --get-wine" in out
    monkeypatch.setattr(wine, "find_wine", lambda data, **kw: (
        Wine((sys.executable, FAKE), (11, 0), "downloaded"), ""))
    code, out = play(rig, capsys)
    assert code == 1 and "stopped right away" in out
    assert "--get-wine" not in out


def test_play_refuses_a_windows_copy(rig, capsys):
    for target in ("windows", None):          # None: a stage 1 manifest
        rig.remaster(target=target)
        code, out = play(rig, capsys)
        assert code == 1
        assert "remastered for Windows" in out
        assert "run the installer" in out.lower()
        assert "Windows will then need its own installer run again" in out
        assert rig.popen_calls == []


def test_play_refuses_a_folder_holding_ddraw_dll(rig, capsys):
    rig.remaster()
    (rig.game / "DDraw.DLL").write_bytes(b"x")
    code, out = play(rig, capsys)
    assert code == 1 and "remastered for Windows" in out
    assert rig.popen_calls == []


def test_play_on_windows_starts_the_exe(tmp_path, monkeypatch, capsys):
    r = Rig(tmp_path, monkeypatch, name="windows")
    r.remaster(target=None)
    code, out = play(r, capsys)
    assert code == 0 and "Started." in out
    argv, kw = r.popen_calls[0]
    assert argv == [str(r.game / "BeachLife.exe")]
    assert kw == {"cwd": str(r.game)}


def _archive(tmp_path):
    src = tmp_path / "src"
    (src / FOLDER / "bin").mkdir(parents=True)
    (src / FOLDER / "bin" / "wine").write_bytes(b"#!/bin/sh\n")
    path = tmp_path / "pack" / f"{FOLDER}.tar.xz"
    path.parent.mkdir()
    with tarfile.open(path, "w:xz") as tar:
        tar.add(src / FOLDER, arcname=FOLDER)
    return path


def test_get_wine_reports_wine_ok(tmp_path, monkeypatch, capsys):
    real = wine.find_wine
    r = Rig(tmp_path, monkeypatch)
    arc = _archive(tmp_path)
    raw = arc.read_bytes()
    pin = Pinned("11.0", (arc.as_uri(),), len(raw), hashlib.sha256(raw).hexdigest(),
                 FOLDER)
    monkeypatch.setattr(wine, "load_pinned", lambda path=None: pin)
    monkeypatch.setattr(wine, "find_wine",
                        lambda data, **kw: real(data, pinned=pin,
                                                which=lambda n: None))
    code = cli.main(["--get-wine"])
    out = capsys.readouterr().out
    assert code == 0
    assert "state: wine-ok 11.0" in out
    assert (r.data / "wine" / FOLDER / "bin" / "wine").is_file()
    # a second run does not download again
    arc.unlink()
    assert cli.main(["--get-wine"]) == 0
    assert "state: wine-ok 11.0" in capsys.readouterr().out


def test_get_wine_failure_says_so(tmp_path, monkeypatch, capsys):
    Rig(tmp_path, monkeypatch)
    monkeypatch.setattr(wine, "find_wine", lambda data, **kw: (None, ""))

    def boom(*a, **k):
        raise wine.WineError("the Wine download failed: no network")
    monkeypatch.setattr(wine, "download", boom)
    code = cli.main(["--get-wine"])
    out = capsys.readouterr().out
    assert code == 1
    assert "state: wine-failed" in out and "no network" in out


def test_get_wine_while_another_launcher_downloads_says_so(rig, monkeypatch, capsys):
    from installer import lock
    monkeypatch.setattr(wine, "find_wine", lambda data, **kw: (None, ""))
    with lock.hold(cli.platforms.current().data_dir() / "wine" / "lock", "x"):
        code = cli._get_wine(print)
    out = capsys.readouterr().out
    assert code == 1 and out.count("Another launcher is downloading Wine.") == 1
    assert "state: wine-busy" in out
    assert "Traceback" not in out


def test_get_wine_cancelled_says_so(rig, monkeypatch, capsys):
    monkeypatch.setattr(wine, "find_wine", lambda data, **kw: (None, ""))

    def interrupt(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(wine, "download", interrupt)
    code = cli._get_wine(print)
    assert code == 1 and "Cancelled." in capsys.readouterr().out


def test_get_wine_on_windows_is_refused(tmp_path, monkeypatch, capsys):
    Rig(tmp_path, monkeypatch, name="windows")
    code = cli.main(["--get-wine"])
    assert code == 1
    assert "Wine is only used on Linux." in capsys.readouterr().out


def test_from_disc_defaults_the_game_dir(rig):
    args = cli.parse_args(["--from-disc", "disc.iso"])
    assert args.game_dir == str(rig.tmp / "default-game")


def test_play_defaults_to_the_found_game_else_the_default(rig):
    rig.found = rig.game
    assert cli.parse_args(["--play"]).game_dir == str(rig.game)
    rig.found = None
    assert cli.parse_args(["--play"]).game_dir == str(rig.tmp / "default-game")


def test_game_dir_still_required_for_a_plain_install(rig, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.parse_args([])
    assert exc.value.code == 2
    assert "--game-dir is required" in capsys.readouterr().err


WARNING_START = "This screen is 1280x800. Beach Life's menus need 1920x1080"


def _install(rig, monkeypatch, capsys, *extra):
    seen = []
    monkeypatch.setattr(runner, "install",
                        lambda *a, **k: seen.append("install") or True)
    monkeypatch.setattr(runner, "install_from_disc",
                        lambda *a, **k: seen.append("disc") or True)
    payload = rig.tmp / "payload"
    payload.mkdir()
    code = cli.main(["--game-dir", str(rig.tmp / "new"), "--payload-dir",
                     str(payload), *extra])
    return code, capsys.readouterr().out, seen


def test_install_on_a_small_screen_warns_and_proceeds(rig, monkeypatch, capsys):
    rig.screen = (1280, 800)
    code, out, seen = _install(rig, monkeypatch, capsys)
    assert code == 0 and seen == ["install"]
    assert out.count(WARNING_START) == 2
    assert "sudo apt install gamescope" in out
    assert "A Steam Deck already has it." in out


def test_install_from_disc_on_a_small_screen_warns_twice(rig, monkeypatch, capsys):
    rig.screen = (1280, 800)
    code, out, seen = _install(rig, monkeypatch, capsys, "--from-disc", "d.iso")
    assert code == 0 and seen == ["disc"]
    assert out.count(WARNING_START) == 2


def test_install_warning_comes_back_after_a_failure(rig, monkeypatch, capsys):
    rig.screen = (1280, 800)
    monkeypatch.setattr(runner, "install", lambda *a, **k: False)
    (rig.tmp / "payload").mkdir()
    code = cli.main(["--game-dir", str(rig.tmp / "new"), "--payload-dir",
                     str(rig.tmp / "payload")])
    assert code == 1
    assert capsys.readouterr().out.count(WARNING_START) == 2


def test_the_small_screen_warning_comes_before_the_run_and_again_after_it(
        rig, monkeypatch, capsys):
    """The player sees it before the long run starts, and again at the end,
    where the run's output has pushed it out of sight: first and last."""
    rig.screen = (1280, 800)

    def run_installing(*args, **kw):
        args[-2]("INSTALLING")                 # the runner's `log`, then `progress`
        return True
    monkeypatch.setattr(runner, "install", run_installing)
    monkeypatch.setattr(runner, "install_from_disc", run_installing)
    (rig.tmp / "payload").mkdir()
    for extra in ([], ["--from-disc", "d.iso"]):
        code = cli.main(["--game-dir", str(rig.tmp / "new"), "--payload-dir",
                         str(rig.tmp / "payload"), *extra])
        assert code == 0
        lines = [l for l in capsys.readouterr().out.splitlines() if l.strip()]
        warnings = [i for i, l in enumerate(lines) if WARNING_START in l]
        installing = [i for i, l in enumerate(lines) if "INSTALLING" in l]
        assert len(installing) == 1, extra
        assert len(warnings) == 2 and warnings[0] < installing[0] < warnings[1], (
            extra, lines)
        assert warnings[1] == len(lines) - 1, "the warning is the last line"


def test_install_on_a_small_screen_with_gamescope_says_nothing(rig, monkeypatch, capsys):
    rig.screen = (1280, 800)
    monkeypatch.setattr(cli.shutil, "which", lambda n: "/usr/bin/gamescope")
    code, out, seen = _install(rig, monkeypatch, capsys)
    assert code == 0 and seen == ["install"]
    assert "gamescope" not in out


def test_install_on_a_big_screen_says_nothing_about_gamescope(rig, monkeypatch, capsys):
    code, out, _ = _install(rig, monkeypatch, capsys)
    assert code == 0 and "gamescope" not in out


def test_install_on_an_unknown_screen_says_nothing(rig, monkeypatch, capsys):
    rig.screen = None
    code, out, _ = _install(rig, monkeypatch, capsys)
    assert code == 0 and "gamescope" not in out


def test_install_on_windows_says_nothing_about_gamescope(tmp_path, monkeypatch, capsys):
    r = Rig(tmp_path, monkeypatch, name="windows", screen=(1280, 800))
    code, out, _ = _install(r, monkeypatch, capsys)
    assert code == 0 and "gamescope" not in out


@pytest.mark.parametrize("argv", [
    ["--play", "--check"], ["--play", "--restore"],
    ["--play", "--from-disc", "d.iso"],
    ["--get-wine", "--check"], ["--get-wine", "--restore"],
    ["--get-wine", "--from-disc", "d.iso"],
])
def test_combinations_the_cli_cannot_honour_are_refused(rig, argv):
    with pytest.raises(SystemExit) as exc:
        cli.parse_args(argv + ["--game-dir", str(rig.game)])
    assert exc.value.code == 2


def test_get_wine_with_a_plain_game_dir_is_refused(rig, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.parse_args(["--get-wine", "--game-dir", str(rig.game), "--res",
                        "2560x1440"])
    assert exc.value.code == 2
    assert "--get-wine with --game-dir" in capsys.readouterr().err
    assert cli.parse_args(["--get-wine"]).game_dir is None


def test_get_wine_with_play_is_accepted(rig):
    assert cli.parse_args(["--get-wine", "--play"]).game_dir


def test_play_on_windows_reports_a_failed_start(tmp_path, monkeypatch, capsys):
    r = Rig(tmp_path, monkeypatch, name="windows")
    r.remaster()

    def boom(argv, **kw):
        raise OSError(740, "The requested operation requires elevation")
    monkeypatch.setattr(cli, "_popen", boom)
    code, out = play(r, capsys)
    assert code == 1
    assert "could not start" in out and "elevation" in out


def test_get_wine_with_an_unusable_data_dir_fails_cleanly(tmp_path, monkeypatch, capsys):
    real = wine.find_wine
    r = Rig(tmp_path, monkeypatch)
    monkeypatch.setattr(wine, "find_wine",
                        lambda data, **kw: real(data, pinned=wine.load_pinned(),
                                                which=lambda n: None))
    r.data.write_bytes(b"i am a file")
    code = cli.main(["--get-wine"])
    out = capsys.readouterr().out
    assert code == 1 and "state: wine-failed" in out
