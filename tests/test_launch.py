"""launch.check / launch.start: the start decision, shared by CLI and window."""
import subprocess
import sys
from types import SimpleNamespace

import pytest

from installer import launch, manifest, wine
from installer.wine import Wine


class Proc:
    def __init__(self, code=None):
        self.code = code
        self.waited = []

    def wait(self, timeout=None):
        self.waited.append(timeout)
        if self.code is None:
            raise subprocess.TimeoutExpired("game", timeout)
        return self.code


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = SimpleNamespace(game=tmp_path / "game", data=tmp_path / "data",
                        screen=(1920, 1080), running=False, started=[],
                        found=Wine(("wine",), (11, 0), "system"),
                        reason="", which=None)
    r.game.mkdir()
    r.platform = SimpleNamespace(
        NAME="linux", data_dir=lambda: r.data, screen_size=lambda: r.screen,
        game_running=lambda g: r.running,
        start_game=lambda g, popen=None: r.started.append(g))
    monkeypatch.setattr(launch.platforms, "current", lambda: r.platform)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(launch.shutil, "which", lambda n: r.which)
    monkeypatch.setattr(wine, "find_wine",
                        lambda data, **kw: (r.found, r.reason))
    r.remaster = lambda target="wine": manifest.write(
        r.game, manifest.Manifest(version="1", installed_at="now",
                                  source_md5="x",
                                  options={"target": target} if target else {}))
    return r


def test_not_remastered(rig):
    b = launch.check(rig.game)
    assert (b.code, "not remastered" in b.detail) == ("not-remastered", True)


def test_running_game_blocks_play(rig):
    rig.remaster()
    rig.running = True
    b = launch.check(rig.game)
    assert b == launch.Blocked("running", "Beach Life is already running.")


def test_windows_copy(rig):
    for target in ("windows", None):
        rig.remaster(target)
        assert launch.check(rig.game).code == "windows-copy"
    rig.remaster()
    (rig.game / "DDraw.DLL").write_bytes(b"x")
    assert launch.check(rig.game).code == "windows-copy"


def test_no_display(rig, monkeypatch):
    rig.remaster()
    monkeypatch.delenv("DISPLAY")
    assert launch.check(rig.game).code == "no-display"


def test_no_wine(rig):
    rig.remaster()
    rig.found, rig.reason = None, "none"
    b = launch.check(rig.game)
    assert b.code == "no-wine" and b.detail == "No Wine found."
    rig.reason = "too-old:9.0"
    assert launch.check(rig.game).detail == (
        "Wine 9.0 is too old; 10.0 or newer is needed.")
    rig.reason = ""
    assert "Wine 10.0 or newer" in launch.check(rig.game).detail


@pytest.mark.parametrize("text,want", [
    ("no Wine found", "No Wine found."),
    ("could not create the Wine prefix (exit 1):", "Could not create the Wine "
     "prefix (exit 1)."),
    ("Already a sentence.", "Already a sentence."),
    ("/w does not run", "/w does not run."),
    ("", ""), (None, "")])
def test_sentence(text, want):
    assert launch.sentence(text) == want


def test_a_given_probe_and_screen_replace_the_lookups(rig, monkeypatch):
    rig.remaster()
    monkeypatch.setattr(wine, "find_wine",
                        lambda *a, **k: pytest.fail("probed again"))
    rig.platform.screen_size = lambda: pytest.fail("read again")
    other = Wine(("w",), (10, 0), "system")
    r = launch.check(rig.game, lambda: (other, ""), (1920, 1080))
    assert r.wine is other
    b = launch.check(rig.game, lambda: (None, "none"), (1920, 1080))
    assert b.code == "no-wine"


def test_small_screen_without_gamescope(rig):
    rig.remaster()
    rig.screen = (1280, 800)
    b = launch.check(rig.game)
    assert b.code == "small-screen"
    assert b.detail == ("This screen is 1280x800. Beach Life needs 1920x1080, "
                        "or gamescope to scale it. If your desktop is scaled, "
                        "the size above is after scaling.")
    assert "--" not in b.detail


def test_ready_on_windows(rig):
    rig.platform.NAME = "windows"
    rig.remaster(None)
    assert launch.check(rig.game) == launch.Ready(rig.game, None, None)


def test_ready_on_linux_with_gamescope(rig):
    rig.remaster()
    rig.screen = (1280, 800)
    rig.which = "/usr/bin/gamescope"
    assert launch.check(rig.game) == launch.Ready(rig.game, rig.found,
                                                  (1280, 800))


def test_ready_on_linux_big_or_unknown_screen(rig):
    rig.remaster()
    for screen in ((1920, 1080), None):
        rig.screen = screen
        r = launch.check(rig.game)
        assert isinstance(r, launch.Ready) and r.gamescope is None


def test_check_never_sets_up_the_prefix(rig, monkeypatch):
    rig.remaster()
    monkeypatch.setattr(wine, "ensure_prefix",
                        lambda *a, **k: pytest.fail("slow"))
    assert isinstance(launch.check(rig.game), launch.Ready)


def _linux_start(rig, monkeypatch, proc, source="system"):
    calls = []
    monkeypatch.setattr(wine, "ensure_prefix",
                        lambda w, d, log: calls.append("prefix"))
    monkeypatch.setattr(wine, "start",
                        lambda w, g, d, gamescope=None, popen=None:
                        calls.append(("start", gamescope)) or proc)
    ready = launch.Ready(rig.game, Wine(("wine",), (11, 0), source), None)
    return calls, ready


def test_start_on_linux_stopped_at_once(rig, monkeypatch):
    logs = rig.data / "logs"
    logs.mkdir(parents=True)
    (logs / "wine.log").write_text("a\nb\n")
    calls, ready = _linux_start(rig, monkeypatch, Proc(3))
    out = launch.start(ready, print)
    assert calls == ["prefix", ("start", None)]
    assert out == launch.Stopped(3, logs / "wine.log", ["a", "b"], True)


def test_start_on_linux_keeps_running(rig, monkeypatch):
    proc = Proc()
    calls, ready = _linux_start(rig, monkeypatch, proc, "downloaded")
    out = launch.start(ready, print, wait=2)
    assert out == launch.Started(rig.data / "logs" / "wine.log")
    assert proc.waited == [2]


def test_start_on_windows_calls_start_game_once(rig):
    rig.platform.NAME = "windows"
    out = launch.start(launch.Ready(rig.game, None, None), print)
    assert out == launch.Started(None)
    assert rig.started == [rig.game]


def test_gamescope_advice_is_small_screen_advices_words(rig):
    """I3: the window takes the words from `View.facts` (no look for
    gamescope on the Tk thread); the CLI's `small_screen_advice` keeps
    looking for itself."""
    assert launch.gamescope_advice((1280, 800)) == launch.small_screen_advice(
        (1280, 800))
    assert "sudo apt install gamescope" in launch.gamescope_advice((1280, 800))
    for size in (None, (1920, 1080), (2560, 1440)):
        assert launch.gamescope_advice(size) is None
    rig.which = "/usr/bin/gamescope"
    assert launch.small_screen_advice((1280, 800)) is None
