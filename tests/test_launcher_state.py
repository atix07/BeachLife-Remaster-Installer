"""launcher_state: the window's states from the folder, settings, disc check."""
import json
import ntpath
from pathlib import Path
from types import SimpleNamespace

import pytest

from installer import (disc, launch, launcher_state as ls, manifest,
                       preflight, steps)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = SimpleNamespace(game=tmp_path / "game", data=tmp_path / "data",
                        report=None, blocked=None, elevate=False,
                        ini=None)
    r.game.mkdir()
    (r.game / "BeachLife.exe").write_bytes(b"MZ")
    r.platform = SimpleNamespace(
        NAME="windows", data_dir=lambda: r.data,
        can_elevate=lambda: r.elevate,
        live_ini=lambda g: (r.ini or Path(g) / "BeachLife.ini", None))
    monkeypatch.setattr(ls.platforms, "current", lambda: r.platform)
    monkeypatch.setattr(ls.preflight, "check", lambda g: r.report)
    monkeypatch.setattr(ls.launch, "check",
                        lambda g: r.blocked or launch.Ready(Path(g), None, None))
    monkeypatch.setattr(ls.steps, "REMASTER_VERSION", "1.2")
    r.report = preflight.Report(preflight.State.FRESH, str(r.game))
    return r


def make(rig, version="1.2", **kw):
    manifest.write(rig.game, manifest.Manifest(
        version=version, installed_at="now", source_md5="x",
        options={"resolution": "1920x1080"}, **kw))


def test_none_and_empty_folder(rig, tmp_path):
    for g in (None, tmp_path / "empty", tmp_path / "missing"):
        (tmp_path / "empty").mkdir(exist_ok=True)
        v = ls.classify(g)
        assert (v.kind, v.title, v.action) == (
            ls.Kind.NO_GAME, "Where is your Beach Life?", "none")


def test_original(rig):
    v = ls.classify(rig.game)
    assert v.kind is ls.Kind.ORIGINAL
    assert v.title == "Not remastered yet"
    assert v.detail == ("Your original files are backed up first, and one "
                        "click puts them back.")
    assert v.action == "install-remaster"
    assert v.report is rig.report


def test_ready_uses_manifest_resolution(rig):
    make(rig)
    v = ls.classify(rig.game)
    assert v.kind is ls.Kind.READY
    assert v.title == "Ready to play"
    assert v.detail == (f"Remaster 1.2 · Game v1.1 English · 1920x1080 · "
                        f"{rig.game}")
    assert v.action == "play"
    assert v.made.version == "1.2"


def test_ready_prefers_live_ini_resolution(rig, tmp_path):
    make(rig)
    ini = tmp_path / "live.ini"
    ini.write_text("[Video]\nResWidth=2560\nResHeight=1440\n")
    rig.ini = ini
    assert "2560x1440" in ls.classify(rig.game).detail


def test_blocked(rig):
    make(rig)
    rig.blocked = launch.Blocked("running", "Beach Life is already running.")
    v = ls.classify(rig.game)
    assert v.kind is ls.Kind.BLOCKED
    assert v.title == "Beach Life is already running."
    assert v.action == "none"
    assert v.blocked is rig.blocked


def test_outdated(rig):
    make(rig, "1.1")
    v = ls.classify(rig.game)
    assert v.kind is ls.Kind.OUTDATED
    assert v.title == "Remaster 1.1 installed; this launcher has 1.2"
    assert v.action == "update"


def test_version_compare_is_numeric(rig):
    make(rig, "1.10")
    assert ls.classify(rig.game).kind is ls.Kind.REFUSED


@pytest.mark.parametrize("have, mine", [("1.2.0", "1.2"), ("1.2", "1.2.0"),
                                        ("1.2", "1.2")])
def test_versions_of_unequal_length_compare_padded(rig, monkeypatch, have,
                                                   mine):
    monkeypatch.setattr(ls.steps, "REMASTER_VERSION", mine)
    make(rig, have)
    assert ls.classify(rig.game).kind is ls.Kind.READY


def test_version_parts_compare_as_numbers():
    assert ls._version("1.10") > ls._version("1.2")
    assert ls._version("1.2") == ls._version("1.2.0")
    assert ls._version(" 1.3 ") == ls._version("1.3")


@pytest.mark.parametrize("bad", ["1.3-rc1", "", "one", "1..2", "1.²"])
def test_a_version_that_is_not_digits_is_a_clear_refusal(bad):
    assert ls._version(bad) is None


@pytest.mark.parametrize("have, mine", [("1.3-rc1", "1.2"), ("1.2", "1.3-rc1")])
def test_a_non_numeric_version_refuses_with_its_reason(rig, monkeypatch,
                                                       have, mine):
    monkeypatch.setattr(ls.steps, "REMASTER_VERSION", mine)
    make(rig, have)
    v = ls.classify(rig.game)
    assert v.kind is ls.Kind.REFUSED
    assert "invalid literal" not in v.title
    assert "1.3-rc1" in v.title
    assert v.made is not None                   # Uninstall stays possible
    assert "Uninstall remaster" in v.detail


def test_newer(rig):
    make(rig, "1.9")
    v = ls.classify(rig.game)
    assert v.kind is ls.Kind.REFUSED
    assert v.title == "This game was remastered by a newer launcher (1.9)."
    assert v.action == "none"


def test_unreadable_manifest(rig):
    path = manifest.path_for(rig.game)
    path.parent.mkdir(parents=True)
    path.write_text("{")
    v = ls.classify(rig.game)
    assert v.kind is ls.Kind.REFUSED
    # a plain title and the way out; the raw path and JSON error for Details
    assert v.title == "This folder's remaster record is damaged."
    assert v.detail == ("In Game files, use Uninstall remaster, then install "
                        "again.")
    assert len(v.log) == 1 and "could not be read" in v.log[0]
    assert str(path) in v.log[0]
    assert v.action == "choose-folder"


def test_not_writable_elevate(rig):
    rig.report = preflight.Report(preflight.State.NOT_WRITABLE, str(rig.game),
                                  messages=["Cannot write here.", "more"])
    rig.elevate = True
    v = ls.classify(rig.game)
    assert (v.kind, v.title, v.action) == (
        ls.Kind.REFUSED, "Cannot write here.", "restart-elevated")


def test_not_writable_no_elevate(rig):
    rig.report = preflight.Report(preflight.State.NOT_WRITABLE, str(rig.game),
                                  messages=["Cannot write here."])
    assert ls.classify(rig.game).action == "choose-folder"


def test_refused_otherwise(rig):
    rig.report = preflight.Report(preflight.State.UNKNOWN_BUILD, str(rig.game),
                                  messages=["Unknown build."])
    v = ls.classify(rig.game)
    assert (v.kind, v.title, v.action) == (
        ls.Kind.REFUSED, "Unknown build.", "choose-folder")


def test_remastered_and_unwritable_still_ready(rig):
    make(rig)
    rig.report = preflight.Report(preflight.State.NOT_WRITABLE, str(rig.game),
                                  messages=["Cannot write here."])
    v = ls.classify(rig.game)
    assert (v.kind, v.action) == (ls.Kind.READY, "play")


def test_classify_never_raises(rig, monkeypatch):
    def boom(g):
        raise RuntimeError("boom")
    monkeypatch.setattr(ls.preflight, "check", boom)
    v = ls.classify(rig.game)
    assert v.kind is ls.Kind.REFUSED
    assert v.title == "Could not check this folder: boom"
    assert v.action == "choose-folder"


# the disc

class FakeSource:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def discrig(monkeypatch, tmp_path):
    payload = tmp_path / "payload"
    (payload / "disc").mkdir(parents=True)
    (payload / "disc" / "english.json").write_text("{}")
    known = disc.Manifest("t", "ab", (("a", 1_200_000_000, "00"),), ())
    monkeypatch.setattr(ls.disc, "load_manifest", lambda p: known)
    monkeypatch.setattr(ls.disc, "open_source", lambda p: FakeSource())
    monkeypatch.setattr(ls.disc, "space_needed", lambda m: 1_234_000_000)
    monkeypatch.setattr(ls.disc, "recognise",
                        lambda s, m: disc.DiscReport(True, ["ok"]))
    return payload


def test_check_disc_ready(discrig):
    v = ls.check_disc("D:\\", "E:\\Games\\Beach Life", discrig)
    assert v.kind is ls.Kind.DISC_READY
    assert v.title == "Ready to install"
    assert v.detail == ("The game is unpacked from your disc image and "
                        "checked file by file, then remastered.")
    assert v.action == "install"
    assert v.facts == {"disc": "Beach Life, English disc", "needs_gb": 1.2,
                       "target": "E:\\Games\\Beach Life"}


def test_check_disc_not_recognised(discrig, monkeypatch):
    monkeypatch.setattr(ls.disc, "recognise",
                        lambda s, m: disc.DiscReport(False, ["Wrong disc."]))
    v = ls.check_disc("D:\\", "t", discrig)
    assert (v.kind, v.title) == (ls.Kind.REFUSED, "Wrong disc.")


def test_check_disc_error(discrig, monkeypatch):
    def bad(p):
        raise disc.DiscError("no such disc")
    monkeypatch.setattr(ls.disc, "open_source", bad)
    v = ls.check_disc("D:\\", "t", discrig)
    assert (v.kind, v.title) == (ls.Kind.REFUSED, "no such disc")


def test_check_disc_missing_manifest(tmp_path):
    v = ls.check_disc("D:\\", "t", tmp_path)
    assert v.kind is ls.Kind.REFUSED


# settings

def test_settings_round_trip(tmp_path):
    s = ls.Settings(game_dir=ntpath.join("E:\\", "Games"),
                    shortcut_target="x")
    ls.save_settings(tmp_path / "d", s)
    assert ls.load_settings(tmp_path / "d") == s
    assert (tmp_path / "d" / ls.SETTINGS_NAME).is_file()


def test_settings_absent_or_broken(tmp_path):
    assert ls.load_settings(tmp_path) == ls.Settings()
    (tmp_path / ls.SETTINGS_NAME).write_text("{")
    assert ls.load_settings(tmp_path) == ls.Settings()
    (tmp_path / ls.SETTINGS_NAME).write_text("[1]")
    assert ls.load_settings(tmp_path) == ls.Settings()


def test_settings_missing_folder_loads_as_is(tmp_path):
    (tmp_path / ls.SETTINGS_NAME).write_text(
        json.dumps({"game_dir": str(tmp_path / "gone")}))
    assert ls.load_settings(tmp_path).game_dir == str(tmp_path / "gone")


def test_read_resolution(tmp_path):
    ini = tmp_path / "a.ini"
    assert steps.read_resolution(ini) is None
    ini.write_text("[Video]\nResWidth = 1920\nResHeight=1080\n")
    assert steps.read_resolution(ini) == "1920x1080"
    ini.write_text("[Video]\nResWidth=1920\n")
    assert steps.read_resolution(ini) is None
    ini.write_text("[Video]\nResWidth=abc\nResHeight=1\n")
    assert steps.read_resolution(ini) is None
