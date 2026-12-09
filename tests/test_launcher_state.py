"""launcher_state: the window's states from the folder, settings, disc check."""
import json
import ntpath
from pathlib import Path
from types import SimpleNamespace

import pytest

from installer import (disc, launch, launcher_state as ls, manifest,
                       preflight, steps)

# The launcher's own version, read before the rig replaces it with "1.2".
RELEASED = steps.REMASTER_VERSION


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
                        lambda g, **kw: r.blocked or launch.Ready(Path(g), None, None))
    monkeypatch.setattr(ls.steps, "REMASTER_VERSION", "1.2")
    r.report = preflight.Report(preflight.State.FRESH, str(r.game))
    return r


def make(rig, version="1.2", **kw):
    kw.setdefault("loader", "ab" * 32)      # a loader install, by default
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


def test_a_protected_copy_says_so_in_the_detail(rig):
    """The dock's one line: the protected advisory, whole (the folder tile
    has the v1.0 notice; the two together do not fit one dock line)."""
    for needs_update in (False, True):
        rig.report = preflight.Report(preflight.State.FRESH, str(rig.game),
                                      protected=True, needs_update=needs_update)
        v = ls.classify(rig.game)
        assert v.kind is ls.Kind.ORIGINAL
        assert v.detail == preflight.PROTECTED_ADVISORY


def test_a_v10_copy_has_no_backup_promise_in_the_detail(rig):
    """A v1.0 copy's update stays after Uninstall, so "one click puts them
    back" would not be true: the detail is the folder (the window's default),
    and the notice is the tile's line."""
    rig.report = preflight.Report(preflight.State.FRESH, str(rig.game),
                                  needs_update=True,
                                  messages=[preflight.V10_STATE,
                                            preflight.V10_NOTICE],
                                  advisories=[preflight.V10_NOTICE])
    v = ls.classify(rig.game)
    assert (v.kind, v.detail) == (ls.Kind.ORIGINAL, "")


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


def test_a_manifest_without_a_loader_is_outdated_at_the_current_version(rig):
    """1.2 to 1.4 installs patched the exe: outdated even at the launcher's
    own version number, so the loader decides."""
    rig.platform.NAME = "windows"
    make(rig, "1.2", loader="")
    v = ls.classify(rig.game)
    assert (v.kind, v.action) == (ls.Kind.OUTDATED, "update")
    make(rig, "1.2")
    assert ls.classify(rig.game).kind is ls.Kind.READY


@pytest.mark.parametrize("old", ["1.2", "1.3", "1.4"])
def test_a_pre_loader_install_is_offered_the_update(rig, monkeypatch, old):
    """With the launcher's real version: a 1.2 to 1.4 manifest (no loader) is
    OUTDATED by its number too, and the title names both versions."""
    monkeypatch.setattr(ls.steps, "REMASTER_VERSION", RELEASED)
    assert ls._version(RELEASED) > ls._version("1.4")
    make(rig, old, loader="")
    v = ls.classify(rig.game)
    assert (v.kind, v.action) == (ls.Kind.OUTDATED, "update")
    assert v.title == (f"Remaster {old} installed; this launcher has "
                       f"{RELEASED}")


def test_loader_missing_view(rig):
    make(rig)
    rig.blocked = launch.Blocked("loader-missing", "gone")
    v = ls.classify(rig.game)
    assert v.kind is ls.Kind.BLOCKED
    assert v.title == "The remaster's files are incomplete"
    assert v.detail == "gone"
    assert v.action == "choose-folder"      # the damaged-record view's action
    assert v.blocked is rig.blocked


def test_language_not_remastered_view(rig):
    make(rig)
    rig.blocked = launch.Blocked(
        "language-not-remastered",
        "BeachLife.ini sets German, which this remaster does not cover. "
        "Choose a language in Options.")
    v = ls.classify(rig.game)
    assert v.kind is ls.Kind.BLOCKED
    assert v.title == "This language is not remastered"
    assert v.detail == rig.blocked.detail
    assert v.action == "choose-folder"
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
    # preflight's real order: the state's own line first, the refusal after
    rig.report = preflight.Report(
        preflight.State.NOT_WRITABLE, str(rig.game),
        messages=["Beach Life v1.1, original and unmodified.",
                  "Cannot write here."],
        refusal="Cannot write here.")
    rig.elevate = True
    v = ls.classify(rig.game)
    assert (v.kind, v.title, v.action) == (
        ls.Kind.REFUSED, "Cannot write here.", "restart-elevated")


def test_not_writable_no_elevate(rig):
    rig.report = preflight.Report(preflight.State.NOT_WRITABLE, str(rig.game),
                                  messages=["Found a backup.",
                                            "Cannot write here."],
                                  refusal="Cannot write here.")
    v = ls.classify(rig.game)
    assert (v.title, v.action) == ("Cannot write here.", "choose-folder")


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


def test_can_restore_is_part_of_the_view(rig, monkeypatch, tmp_path):
    """M6: Uninstall is possible with a backup (after a failed run) or a
    remaster; the window reads it from the View, not from backup itself."""
    backups = {}
    monkeypatch.setattr(ls.backup, "exists",
                        lambda g: backups.get(str(g), False))
    assert ls.classify(rig.game).can_restore is False         # original
    backups[str(rig.game)] = True
    assert ls.classify(rig.game).can_restore is True          # failed run
    backups.clear()
    make(rig)
    assert ls.classify(rig.game).can_restore is True          # remastered
    assert ls.classify(None).can_restore is False
    assert ls.classify(tmp_path / "missing").can_restore is False


def test_can_restore_never_raises(rig, monkeypatch):
    def boom(g):
        raise OSError("gone")
    monkeypatch.setattr(ls.backup, "exists", boom)
    v = ls.classify(rig.game)
    assert v.kind is ls.Kind.ORIGINAL and v.can_restore is False


def test_classify_never_raises(rig, monkeypatch):
    def boom(g):
        raise RuntimeError("boom")
    monkeypatch.setattr(ls.preflight, "check", boom)
    v = ls.classify(rig.game)
    assert v.kind is ls.Kind.REFUSED
    assert v.title == "Could not check this folder: boom"
    assert v.action == "choose-folder"


# the pre-run check: refused, nothing changed, why, and what to press

WRITES = ("install", "repair", "update", "uninstall", "apply",
          "apply-reinstall", "install-disc")


@pytest.fixture
def run_rig(rig, monkeypatch):
    rig.running = False
    rig.can_write = True
    rig.platform.game_running = lambda g, processes=None: rig.running
    rig.platform.unwritable_advice = lambda: "Use Restart as administrator."
    monkeypatch.setattr(ls.preflight, "writable", lambda f: rig.can_write)
    monkeypatch.setattr(ls.backup, "exists", lambda g: True)
    make(rig)
    return rig


@pytest.mark.parametrize("kind", WRITES)
def test_a_run_on_a_good_folder_is_not_refused(run_rig, kind):
    assert ls.check_run(kind, run_rig.game, target=run_rig.game) is None


@pytest.mark.parametrize("kind", WRITES)
def test_a_running_game_refuses_every_run(run_rig, kind):
    run_rig.running = True
    r = ls.check_run(kind, run_rig.game, target=run_rig.game)
    assert (r.code, r.title, r.action) == ("running", "Close the game first",
                                           "none")


@pytest.mark.parametrize("kind", WRITES)
@pytest.mark.parametrize("elevate, action", [(True, "restart-elevated"),
                                             (False, "none")])
def test_an_unwritable_folder_refuses_every_run(run_rig, kind, elevate,
                                                action):
    run_rig.can_write, run_rig.elevate = False, elevate
    r = ls.check_run(kind, run_rig.game, target=run_rig.game)
    assert (r.code, r.title, r.action) == (
        "unwritable", "This folder cannot be written to.", action)
    assert r.detail == "Use Restart as administrator."


def test_the_disc_install_checks_its_target(run_rig, tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(ls.preflight, "writable",
                        lambda f: seen.append(Path(f)) or True)
    target = tmp_path / "Games" / "Beach Life"
    assert ls.check_run("install-disc", None, target=target) is None
    assert seen == [target]


@pytest.mark.parametrize("kind", ["repair", "update", "apply",
                                  "apply-reinstall"])
def test_a_run_on_a_remaster_needs_one(run_rig, kind):
    manifest.remove(run_rig.game)
    r = ls.check_run(kind, run_rig.game)
    assert r.code == "not-remastered" and r.action == "none"
    path = manifest.path_for(run_rig.game)
    path.write_text("{")
    r = ls.check_run(kind, run_rig.game)
    assert (r.code, r.title) == ("refused", ls.DAMAGED)


def test_uninstall_needs_a_backup(run_rig, monkeypatch):
    monkeypatch.setattr(ls.backup, "exists", lambda g: False)
    r = ls.check_run("uninstall", run_rig.game)
    assert r.code == "refused" and "nothing to undo" in r.title.lower()


def test_check_run_never_raises(run_rig):
    def boom(g, processes=None):
        raise RuntimeError("boom")
    run_rig.platform.game_running = boom
    # the runner is the last word; a check that cannot run lets it decide
    assert ls.check_run("repair", run_rig.game) is None


@pytest.mark.parametrize("code, reason, title, action", [
    ("running", "Close the game first", "Close the game first", "none"),
    ("unwritable", "Could not write: [WinError 5]",
     "This folder cannot be written to.", "restart-elevated"),
    ("refused", "Only Beach Life v1.1 is supported.",
     "Only Beach Life v1.1 is supported.", "none"),
])
def test_the_runners_refusal_in_the_players_words(run_rig, code, reason,
                                                  title, action):
    from installer import runner
    run_rig.elevate = True
    r = ls.explain(runner.Refused(code, reason))
    assert (r.code, r.title, r.action) == (code, title, action)


def test_a_refusal_after_the_update_keeps_its_detail(run_rig):
    """The runner's detail ("updated to 1.1, and stays so") is the dock's
    detail line."""
    from installer import runner
    r = ls.explain(runner.Refused("refused", "Why not.", runner.UPDATED_ONLY))
    assert (r.title, r.detail) == ("Why not.", runner.UPDATED_ONLY)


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
                        lambda s, m: disc.DiscReport(
                            True, ["Beach Life, English disc"], layout=disc.UK,
                            version="1.1", languages=["English"],
                            files={"English": known}))
    return payload


def test_check_disc_ready(discrig, monkeypatch):
    # on Windows the facts are the disc's alone (Linux adds the screen's)
    monkeypatch.setattr(ls.platforms, "current",
                        lambda: SimpleNamespace(NAME="windows"))
    v = ls.check_disc("D:\\", "E:\\Games\\Beach Life", discrig)
    assert v.kind is ls.Kind.DISC_READY
    assert v.title == "Ready to install"
    assert v.detail == ("The game is unpacked from your disc image and "
                        "checked file by file, then remastered.")
    assert v.action == "install"
    assert v.facts == {"disc": "Beach Life, English disc", "needs_gb": 1.2,
                       "target": "E:\\Games\\Beach Life",
                       "languages": ["English"], "language": "English",
                       "version": "1.1", "protected": False}
    assert v.log == []


def test_check_disc_ready_for_a_european_disc(discrig, monkeypatch):
    """The languages to choose from, the one taken when none is chosen, the
    version and the protection go to the window; the notices to Details.
    The space is the default language's."""
    monkeypatch.setattr(ls.platforms, "current",
                        lambda: SimpleNamespace(NAME="windows"))
    monkeypatch.setattr(ls.disc, "system_language", lambda: "German")
    files = {name: disc.Manifest(name, "ab", (("a", 1, "00"),), ())
             for name in ("French", "German")}
    sized = []
    monkeypatch.setattr(ls.disc, "space_needed",
                        lambda m: sized.append(m.title) or 2_000_000_000)
    messages = ["Beach Life, European disc, version 1.0",
                "Its languages: French, German.", preflight.V10_NOTICE,
                preflight.PROTECTED_ADVISORY]
    monkeypatch.setattr(ls.disc, "recognise", lambda s, m: disc.DiscReport(
        True, messages, layout=disc.EURO, version="1.0",
        languages=["French", "German"], protected=True, files=files))
    v = ls.check_disc("D:\\", "t", discrig)
    assert v.kind is ls.Kind.DISC_READY
    assert v.facts == {"disc": messages[0], "needs_gb": 2.0, "target": "t",
                       "languages": ["French", "German"], "language": "German",
                       "version": "1.0", "protected": True}
    assert v.log == messages[1:] and sized == ["German"]


@pytest.mark.parametrize("version, protected, detail", [
    ("1.0", True, ls.DISC_V10 + " " + ls.DISC_PROTECTED),
    ("1.0", False, ls.DISC_V10),
    ("1.1", True, preflight.PROTECTED_ADVISORY),
    ("", False, ls.DISC_DETAIL),
])
def test_a_v10_or_protected_disc_says_so_before_install(discrig, monkeypatch,
                                                        version, protected,
                                                        detail):
    """The dock's detail line before INSTALL (pre-review Fix A): a v1.0
    disc is updated with Eidos' official patch, internet needed; a protected
    disc asks for itself. Both, when both, on the one line."""
    monkeypatch.setattr(ls.platforms, "current",
                        lambda: SimpleNamespace(NAME="windows"))
    files = {"French": disc.Manifest("French", "ab", (("a", 1, "00"),), ())}
    monkeypatch.setattr(ls.disc, "recognise", lambda s, m: disc.DiscReport(
        True, ["Beach Life, European disc"], layout=disc.EURO,
        version=version, languages=["French"], protected=protected,
        files=files))
    v = ls.check_disc("D:\\", "t", discrig)
    assert (v.kind, v.detail) == (ls.Kind.DISC_READY, detail)


def test_the_short_disc_notices_keep_their_facts():
    assert ls.DISC_V10 == ("Version 1.0: updated to 1.1 with Eidos' official "
                           "patch (internet needed).")
    for fact in ("1.0", "Eidos' official", "1.1", "internet needed"):
        assert fact in ls.DISC_V10
    for fact in ("Copy-protected", "SecuROM", "asks for its disc"):
        assert fact in ls.DISC_PROTECTED


def test_check_disc_not_recognised(discrig, monkeypatch):
    monkeypatch.setattr(ls.disc, "recognise",
                        lambda s, m: disc.DiscReport(False, ["Wrong disc."]))
    v = ls.check_disc("D:\\", "t", discrig)
    assert (v.kind, v.title) == (ls.Kind.REFUSED, "Wrong disc.")


def test_check_disc_keeps_every_refusal_line_for_details(discrig, monkeypatch):
    """The tile shows the first line; the rest (the languages, the version
    needed, OpenBeach) must still reach the Details log."""
    monkeypatch.setattr(ls.disc, "recognise", lambda s, m: disc.DiscReport(
        False, ["First.", "Second.", "Third."]))
    v = ls.check_disc("D:\\", "t", discrig)
    assert (v.kind, v.title, v.log) == (ls.Kind.REFUSED, "First.",
                                        ["Second.", "Third."])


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


@pytest.mark.parametrize("kind", [k for k in WRITES if k != "install-disc"])
def test_another_launcher_on_the_folder_refuses_every_run(run_rig, kind):
    from installer import lock
    with lock.hold(run_rig.game / ".remaster" / "lock", "install"):
        r = ls.check_run(kind, run_rig.game, target=run_rig.game)
    assert (r.code, r.title, r.action) == (
        "busy", "Another launcher is working on this folder.", "none")


def test_another_launcher_on_a_disc_target_refuses_the_disc_install(run_rig, tmp_path):
    from installer import lock
    target = tmp_path / "Games" / "BL"
    with lock.hold(tmp_path / "Games" / "BL.lock", "install"):
        r = ls.check_run("install-disc", None, target=target)
    assert r.code == "busy"
    assert not (tmp_path / "Games" / "BL").exists()


# --- Linux: the states of stage 4, and one Wine probe per window ----------------

@pytest.fixture
def linux(rig, monkeypatch):
    from installer.wine import Wine
    rig.platform.NAME = "linux"
    rig.screen = (1920, 1080)
    rig.screen_calls = 0

    def screen():
        rig.screen_calls += 1
        return rig.screen
    rig.platform.screen_size = screen
    rig.wine = Wine(("wine",), (11, 0), "downloaded")
    rig.probe_calls = 0

    def probe():
        rig.probe_calls += 1
        return rig.wine, ""
    rig.probe = probe
    rig.gamescope = None
    monkeypatch.setattr(ls.shutil, "which", lambda n: rig.gamescope)
    make(rig)
    return rig


def test_no_wine_offers_the_download(linux):
    linux.blocked = launch.Blocked("no-wine", "Wine 10.0 or newer is needed.")
    v = ls.classify(linux.game, linux.probe)
    assert v.kind is ls.Kind.BLOCKED
    assert (v.title, v.action) == ("Wine is needed to play", "get-wine")
    assert v.detail == ("Wine 10.0 or newer is needed. The launcher can "
                        "download it for you (about 70 MB).")
    assert "wine" not in v.facts


def test_small_screen_names_gamescope(linux):
    """I3: one line for the dock; the install commands go to Details."""
    linux.screen = (1280, 800)
    linux.blocked = launch.Blocked("small-screen", "x")
    v = ls.classify(linux.game, linux.probe)
    assert (v.title, v.detail, v.action) == (
        "This screen needs gamescope", "This screen is 1280x800. Beach Life "
        "needs 1920x1080, or gamescope to fit it.", "none")
    assert v.facts["screen"] == (1280, 800)
    assert v.facts["gamescope"] is False


def test_a_windows_copy_offers_install_here(linux):
    linux.blocked = launch.Blocked("windows-copy", "x")
    v = ls.classify(linux.game, linux.probe)
    assert (v.title, v.action) == ("Remastered for Windows", "install-here")
    assert v.detail == ("Install again here to play it on Linux. Windows will "
                        "need its own install run again.")


def test_running_keeps_its_own_words(linux):
    linux.blocked = launch.Blocked("running", "Beach Life is already running.")
    v = ls.classify(linux.game, linux.probe)
    assert (v.title, v.detail, v.action) == (
        "Beach Life is already running.", "", "none")


def test_ready_on_linux_names_the_wine(linux, monkeypatch):
    linux.gamescope = "/usr/bin/gamescope"
    monkeypatch.setattr(ls.launch, "check", lambda g, **kw: launch.Ready(
        Path(g), linux.wine, None))
    v = ls.classify(linux.game, linux.probe)
    assert v.kind is ls.Kind.READY
    assert v.facts["wine"] == "11.0 (downloaded)"
    assert v.facts["screen"] == (1920, 1080)
    assert v.facts["gamescope"] is True


def test_the_screen_is_read_once_per_classify(linux, monkeypatch):
    seen = []
    monkeypatch.setattr(ls.launch, "check",
                        lambda g, **kw: seen.append(kw) or
                        launch.Ready(Path(g), linux.wine, None))
    ls.classify(linux.game, linux.probe)
    assert linux.screen_calls == 1 and seen[0]["screen"] == (1920, 1080)


def test_original_carries_the_screen_on_linux(linux):
    manifest.remove(linux.game)
    linux.screen = (1280, 800)
    v = ls.classify(linux.game, linux.probe)
    assert v.kind is ls.Kind.ORIGINAL
    assert v.facts["screen"] == (1280, 800) and v.facts["gamescope"] is False


def test_disc_ready_carries_the_screen_on_linux(linux, discrig):
    v = ls.check_disc("D:\\", "/games/bl", discrig)
    assert v.kind is ls.Kind.DISC_READY
    assert v.facts["screen"] == (1920, 1080) and v.facts["gamescope"] is False
    assert v.facts["target"] == "/games/bl"


def test_windows_sets_neither_screen_nor_gamescope(rig):
    make(rig)
    assert not {"screen", "gamescope", "wine"} & set(ls.classify(rig.game).facts)


def test_the_probe_is_asked_once_until_forgotten(monkeypatch):
    from installer import wine
    calls = []
    monkeypatch.setattr(wine, "find_wine",
                        lambda data, **kw: calls.append(data) or (None, "none"))
    monkeypatch.setattr(ls.platforms, "current",
                        lambda: SimpleNamespace(data_dir=lambda: "D"))
    probe = ls.WineProbe()
    assert probe() == (None, "none") and probe() == (None, "none")
    assert calls == ["D"]
    probe.forget()
    probe()
    assert calls == ["D", "D"]


def test_failed_linux_facts_say_why(linux):
    """M2: a failed read of the screen or gamescope dropped the facts
    without a word; the reason rides in the facts for the window's log."""
    def boom():
        raise RuntimeError("no X")
    linux.platform.screen_size = boom
    v = ls.classify(linux.game, linux.probe)
    assert "screen" not in v.facts
    assert v.facts["facts_error"] == (
        "Could not read the screen size or look for gamescope: no X")
