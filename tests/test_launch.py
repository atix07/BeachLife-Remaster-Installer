"""launch.check / launch.start: the start decision, shared by CLI and window."""
import hashlib
import subprocess
import sys
from pathlib import Path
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
                        reason="", which=None, live_ini=None)
    r.game.mkdir()
    r.platform = SimpleNamespace(
        NAME="linux", data_dir=lambda: r.data, screen_size=lambda: r.screen,
        game_running=lambda g: r.running,
        start_game=lambda g, popen=None: r.started.append(g),
        live_ini=lambda g: (r.live_ini or Path(g) / "BeachLife.ini", None))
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


def loader_install(rig, **over):
    """A loader install: the loader as ijl15.dll, the player's library renamed,
    the patch file, and a manifest that records the loader's hash."""
    rig.platform.NAME = "windows"
    (rig.game / "ijl15.dll").write_bytes(b"the loader")
    (rig.game / "ijl15_game.dll").write_bytes(b"the game's own")
    (rig.game / "BeachLifeRemaster.blp").write_bytes(b"patch")
    fields = dict(version="1.4", installed_at="now", source_md5="x",
                  options={"target": "windows"},
                  loader=hashlib.sha256(b"the loader").hexdigest())
    fields.update(over)
    manifest.write(rig.game, manifest.Manifest(**fields))


LOADER_MISSING = launch.Blocked(
    "loader-missing",
    "The remaster's loader files are missing or were replaced; an antivirus "
    "may have removed them. Use Repair in Game files.")


def test_an_intact_loader_install_is_ready(rig):
    loader_install(rig)
    assert isinstance(launch.check(rig.game), launch.Ready)


def test_the_loader_hash_compares_without_case(rig):
    loader_install(rig, loader=hashlib.sha256(b"the loader").hexdigest().upper())
    assert isinstance(launch.check(rig.game), launch.Ready)


@pytest.mark.parametrize("name", ["ijl15.dll", "ijl15_game.dll",
                                  "BeachLifeRemaster.blp"])
def test_a_missing_loader_file_blocks_play(rig, name):
    loader_install(rig)
    (rig.game / name).unlink()
    assert launch.check(rig.game) == LOADER_MISSING


def test_the_original_library_put_back_blocks_play(rig):
    """An antivirus restore or a player's hand: ijl15.dll is the game's own
    again while ijl15_game.dll stays, and the game would start unpatched."""
    loader_install(rig)
    (rig.game / "ijl15.dll").write_bytes(b"the game's own")
    assert launch.check(rig.game) == LOADER_MISSING


def test_a_manifest_without_a_loader_is_not_blocked_here(rig):
    rig.remaster()          # 1.2 to 1.4: loader == ""
    assert isinstance(launch.check(rig.game), launch.Ready)
    loader_install(rig, loader="")
    assert isinstance(launch.check(rig.game), launch.Ready)


def _language_install(rig, languages, edition="English"):
    loader_install(rig, languages=languages, edition=edition)


def _set_language(path, text):
    path.write_text(text, encoding="latin-1")


def _not_remastered(shown):
    return launch.Blocked(
        "language-not-remastered",
        f"BeachLife.ini sets {shown}, which this remaster does not cover. "
        "Choose a language in Options.")


def test_a_hand_set_language_outside_the_install_blocks_play(rig):
    _language_install(rig, ["English", "French"])
    ini = rig.game / "BeachLife.ini"
    _set_language(ini, "[Video]\nResWidth=1920\n[Language]\nLanguage=3\n")
    assert launch.check(rig.game) == _not_remastered("German")
    # On Linux the live INI is the prefix's copy, not the folder's.
    _set_language(ini, "[Language]\nLanguage=0\n")
    live = rig.game.parent / "live.ini"
    _set_language(live, "[Language]\nLanguage=4\n")
    rig.live_ini = live
    assert launch.check(rig.game) == _not_remastered("Spanish")


@pytest.mark.parametrize("value", ["7", "", "abc", "-1", "99"])
def test_an_unmapped_language_is_english_as_the_game_reads_it(rig, value):
    """The game's text switch sends an out-of-range, empty or non-numeric
    value to English: it plays on an English install and blocks, showing the
    raw value, on a European one that has no English."""
    ini = rig.game / "BeachLife.ini"
    _set_language(ini, f"[Language]\nLanguage={value}\n")
    _language_install(rig, ["English"])
    assert isinstance(launch.check(rig.game), launch.Ready)
    _language_install(rig, ["French", "Italian", "German", "Spanish", "Polish"],
                      "French")
    assert launch.check(rig.game) == _not_remastered(f"Language={value}")
    _language_install(rig, ["English", "French"])
    assert isinstance(launch.check(rig.game), launch.Ready)


def test_a_remastered_language_plays(rig):
    _language_install(rig, ["English", "French", "Polish"], "French")
    ini = rig.game / "BeachLife.ini"
    for value in ("0", "1", " 5 "):
        _set_language(ini, f"[language]\n language = {value}\n")
        assert isinstance(launch.check(rig.game), launch.Ready), value
    # Names match without case.
    _language_install(rig, ["english", "FRENCH"])
    _set_language(ini, "[Language]\nLanguage=1\n")
    assert isinstance(launch.check(rig.game), launch.Ready)


def test_no_language_setting_is_the_games_default_and_plays(rig):
    _language_install(rig, ["French"], "French")
    assert isinstance(launch.check(rig.game), launch.Ready)     # no INI
    ini = rig.game / "BeachLife.ini"
    _set_language(ini, "[Video]\nResWidth=1920\n")             # no section
    assert isinstance(launch.check(rig.game), launch.Ready)
    _set_language(ini, "[Language]\nOther=1\n")                # no key
    assert isinstance(launch.check(rig.game), launch.Ready)


def test_an_old_manifest_counts_as_english(rig):
    ini = rig.game / "BeachLife.ini"
    _language_install(rig, [])                  # written by v2.0 before languages
    _set_language(ini, "[Language]\nLanguage=0\n")
    assert isinstance(launch.check(rig.game), launch.Ready)
    _set_language(ini, "[Language]\nLanguage=2\n")
    assert launch.check(rig.game) == _not_remastered("Italian")
    # With the edition set, that one is the install's language.
    _language_install(rig, [], "Italian")
    assert isinstance(launch.check(rig.game), launch.Ready)
    _set_language(ini, "[Language]\nLanguage=0\n")
    assert launch.check(rig.game) == _not_remastered("English")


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
