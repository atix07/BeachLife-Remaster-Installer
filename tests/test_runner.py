"""The runner sequences steps, reports progress, and rolls back on failure.

The rollback is the part that matters. Everything the installer touches is
someone's game, and a step that fails halfway through leaves a folder that is
neither the original nor the remaster -- an exe patched but scripts not, or
sprites imported against a header that has been replaced. Restoring on any
exception is what makes an install safe to attempt.
"""
import shutil
import sys
from pathlib import Path

import pytest

from installer import backup, manifest, runner, steps

from paths import GAME_ROOT, ROOT


def quiet(_msg):
    pass


def make_payload(tmp_path, with_ble=True, with_fonts=True):
    payload = tmp_path / "payload"
    (payload / "scripts").mkdir(parents=True)
    (payload / "screens").mkdir()
    (payload / "islands").mkdir()
    (payload / "config").mkdir()
    (payload / "wrapper").mkdir()
    if with_ble:
        (payload / "ble").mkdir()
        for name in ("MainMenu.ble", "Intro.ble", "gamewon.ble"):
            (payload / "ble" / f"{name}.diff").write_text("", encoding="latin-1")
    if with_fonts:
        add_fonts(payload)
    return payload


def add_fonts(payload):
    """The stand-in fonts every real payload carries (build_payload.copy_fonts).
    The runner refuses a Linux install without them; Windows never reads them."""
    (payload / "fonts" / "Fonts").mkdir(parents=True)
    for name in ("arial.ttf", "arialbd.ttf", "tahomabd.ttf"):
        (payload / "fonts" / "Fonts" / name).write_bytes(b"stand-in")


# --- options and the plan --------------------------------------------------

def test_options_defaults():
    o = steps.Options()
    assert o.resolution == "1920x1080"
    assert o.controls and o.cursors and o.wrapper


def test_build_produces_labelled_steps(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    plan = steps.build(game, make_payload(tmp_path), steps.Options())

    assert len(plan) > 20, "the sequence is ~40 invocations"
    assert all(s.label and callable(s.run) for s in plan)
    labels = " ".join(s.label for s in plan).lower()
    for expected in ("loader", "cursor", "font", "screens", "sprite",
                     "verif", "configuration"):
        assert expected in labels, f"no step mentions {expected}"


def test_every_sprite_is_installed(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    labels = " ".join(s.label for s in
                      steps.build(game, make_payload(tmp_path), steps.Options()))
    for name in (steps.ISLAND_SPRITES + steps.CAMERA_SPRITES +
                 steps.BUTTON_SPRITES):
        assert name in labels, f"{name} is never imported"
    assert "scenario photos" in labels


def test_options_off_removes_their_steps(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    payload = make_payload(tmp_path)
    full = steps.build(game, payload, steps.Options())
    bare = steps.build(game, payload, steps.Options(
        controls=False, cursors=False, wrapper=False))
    assert len(bare) < len(full)
    assert "cursor" not in " ".join(s.label for s in bare).lower()


def test_the_patch_files_are_built_with_the_documented_arguments():
    """No install step patches the exe any more: the patch files are built
    by tools/build_patch_file.py with steps.patch_kwargs, which carries the
    shipping command from TODO.md."""
    kw = steps.patch_kwargs(cursors=True, controls=True)
    assert kw["zoom_fix"] == 0 and kw["camera_fix"] and kw["photo_mode"]
    assert kw["controls"] and kw["fast_render"]
    assert kw["frontend"] == (1920, 1080)
    assert kw["loading_screens"] == 6
    assert kw["cursors"] == 48
    assert kw["credits_font"] == (5, 6, 21)
    off = steps.patch_kwargs(cursors=False, controls=False)
    assert off["cursors"] is None and off["controls"] is False


def test_no_step_patches_the_exe(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    plan = steps.build(game, make_payload(tmp_path), steps.Options())
    assert [s.label for s in plan[:2]] == [
        "Putting the original game executable back",
        "Installing the remaster loader"]
    assert not [s for s in plan if s.tool == "patch_beachlife.py"]


def test_the_patch_files_carry_wide_zoom():
    """Zoom level 2 at 2560x1440 ships on: centred map, sea past the sides.
    It needs the two flags whose code it builds on."""
    for c in (False, True):
        for k in (False, True):
            kw = steps.patch_kwargs(cursors=c, controls=k)
            assert kw["wide_zoom"] is True
            assert kw["zoom_fix"] == 0 and kw["camera_fix"] is True


# --- running tools ---------------------------------------------------------

def test_run_tool_calls_main_from_the_game_folder(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "probe.py").write_text(
        "import os, sys\n"
        "def main():\n"
        "    print('cwd=' + os.getcwd())\n"
        "    print('argv=' + ' '.join(sys.argv[1:]))\n"
        "    return 0\n", encoding="utf-8")
    game = tmp_path / "game"
    game.mkdir()

    lines = []
    before = Path.cwd()
    runner.run_tool("probe.py", ["--flag", "value"], game, scripts, lines.append)

    assert Path.cwd() == before, "the runner must restore the directory"
    assert any(str(game.resolve()).lower() in line.lower() for line in lines)
    assert any("--flag value" in line for line in lines)


def test_run_tool_restores_argv_even_on_failure(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "boom.py").write_text(
        "def main():\n    raise ValueError('nope')\n", encoding="utf-8")
    game = tmp_path / "game"
    game.mkdir()

    original = list(sys.argv)
    with pytest.raises(ValueError):
        runner.run_tool("boom.py", [], game, scripts, quiet)
    assert sys.argv == original


@pytest.mark.parametrize("body, message", [
    ("import sys\ndef main():\n    sys.exit('something went wrong')\n",
     "something went wrong"),
    ("def main():\n    return 3\n", "returned 3"),
])
def test_a_failing_tool_raises_with_its_message(tmp_path, body, message):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "bad.py").write_text(body, encoding="utf-8")
    game = tmp_path / "game"
    game.mkdir()

    with pytest.raises(RuntimeError, match=message):
        runner.run_tool("bad.py", [], game, scripts, quiet)


def test_a_tool_exiting_zero_is_success(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "fine.py").write_text(
        "import sys\ndef main():\n    sys.exit(0)\n", encoding="utf-8")
    game = tmp_path / "game"
    game.mkdir()
    runner.run_tool("fine.py", [], game, scripts, quiet)


# --- the install sequence --------------------------------------------------

def make_installable(tmp_path):
    """A folder preflight will accept, with a pristine exe."""
    pristine = GAME_ROOT / "BeachLife-backup.exe"
    game = tmp_path / "game"
    for sub in ("Screens", "Fonts", "Sprites", "Script/GUI"):
        (game / "Data" / sub).mkdir(parents=True)
    (game / "Data" / "text_uk.ble").write_bytes(b"text")
    (game / "Data" / "Sprites" / "BLSprite.hdr").write_bytes(b"hdr")
    (game / "Data" / "Sprites" / "BLSprite.dat").write_bytes(b"dat")
    (game / "BeachLife.exe").write_bytes(pristine.read_bytes())
    (game / "BeachLife.ini").write_bytes(b"[Video]\r\nResWidth=800\r\n")
    return game


needs_pristine = pytest.mark.skipif(
    not (GAME_ROOT / "BeachLife-backup.exe").is_file(),
    reason="no pristine exe to build a fixture from")


@needs_pristine
def test_install_refuses_an_unrecognised_build(tmp_path):
    """I3: this folder (an unknown exe, a text without the v1.1 key) reads
    as v1.0. It once went on to the update and downloaded a patch into the
    launcher's real data folder; now preflight refuses it, before any
    download (C1), and the conftest keeps every test off the network and
    out of the real data folder."""
    from installer import platforms, preflight
    game = make_installable(tmp_path)
    (game / "BeachLife.exe").write_bytes(b"not the game")
    logged, refused = [], []
    ok = runner.install(game, make_payload(tmp_path), steps.Options(),
                        logged.append, lambda *a: None,
                        on_refused=refused.append)
    assert ok is False
    assert [r.reason for r in refused] == [preflight.V10_NOT_COVERED]
    assert not backup.exists(game), "nothing should have been written"
    assert not (platforms.current().data_dir() / "patches").exists()


def test_the_tests_launcher_data_is_on_the_basetemp(tmp_path_factory):
    """I3: the launcher's data folder in a test is a fresh one under the
    pytest basetemp, never %LOCALAPPDATA% or ~/.local."""
    from installer import platforms
    data = platforms.current().data_dir()
    assert tmp_path_factory.getbasetemp() in data.parents
    assert not data.exists()


def test_no_test_can_reach_the_network(network_attempts):
    """I3: a name lookup or a connection off the loopback raises, and is
    recorded: the conftest then fails the test that tried, even when the
    code under test swallowed the error (emptied here, once checked)."""
    import socket
    with pytest.raises(OSError, match="may not reach the network"):
        socket.getaddrinfo("www.patches-scrolls.de", 443)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(OSError, match="may not reach the network"):
            s.connect(("93.184.216.34", 443))
    finally:
        s.close()
    assert network_attempts == ["www.patches-scrolls.de", "93.184.216.34"]
    network_attempts.clear()
    # the loopback is allowed
    assert socket.getaddrinfo("127.0.0.1", 80)
    assert network_attempts == []


def test_the_default_opener_cannot_reach_the_site(network_attempts):
    """The launcher's own opener, as patch_fetch uses it: refused before a
    byte leaves the machine."""
    from installer import net
    with pytest.raises(OSError, match="may not reach the network"):
        net.default_opener()("https://www.patches-scrolls.de/", timeout=5)
    assert network_attempts       # the site, or a proxy the system names
    network_attempts.clear()


@needs_pristine
def test_failure_rolls_back(tmp_path, monkeypatch):
    game = make_installable(tmp_path)
    marker = game / "Data" / "text_uk.ble"
    original = marker.read_bytes()
    calls = []

    def fake_build(game_dir, payload_dir, options, log=None, **_):
        def good():
            marker.write_bytes(b"changed by the install")
            calls.append("good")

        def bad():
            calls.append("bad")
            raise RuntimeError("step exploded")

        return [steps.Step("good step", good), steps.Step("bad step", bad)]

    monkeypatch.setattr(steps, "build", fake_build)

    logged = []
    ok = runner.install(game, make_payload(tmp_path), steps.Options(),
                        logged.append, lambda *a: None)

    assert ok is False
    assert calls == ["good", "bad"]
    assert marker.read_bytes() == original, "the change was not rolled back"
    assert any("bad step" in m for m in logged)
    assert any("rolled back" in m.lower() for m in logged)
    assert manifest.read(game) is None, "a failed install must leave no manifest"


@needs_pristine
def test_success_writes_a_manifest_and_makes_no_backup_exe(tmp_path, monkeypatch):
    """The exe is never written, so a new install keeps no copy of it."""
    game = make_installable(tmp_path)
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])

    told = []
    ok = runner.install(game, make_payload(tmp_path), steps.Options(),
                        quiet, lambda *a: None,
                        on_updated=lambda: told.append(1))
    assert ok is True
    assert told == [], "a v1.1 copy is not updated"
    assert not (game / "BeachLife-backup.exe").exists()

    got = manifest.read(game)
    assert got is not None
    assert got.source_md5 == "e1ba27d63a379b83093abc1c67a31bea"
    assert got.options["resolution"] == "1920x1080"
    assert got.loader == ""                  # no ijl15.dll: these steps put none in


@needs_pristine
def test_the_manifest_records_the_installed_loader(tmp_path, monkeypatch):
    import hashlib
    game = make_installable(tmp_path)

    def put_in():
        (game / "ijl15.dll").write_bytes(b"a loader")
    monkeypatch.setattr(steps, "build",
                        lambda *a, **k: [steps.Step("loader", put_in)])
    assert runner.install(game, make_payload(tmp_path), steps.Options(),
                          quiet, lambda *a: None) is True
    assert manifest.read(game).loader == hashlib.sha256(b"a loader").hexdigest()


@needs_pristine
def test_a_reinstall_extends_an_old_backup(tmp_path, monkeypatch):
    """runner._install calls backup.extend right after the restore: a 1.2
    to 1.4 backup's index gains the loader's names."""
    import json
    game = make_installable(tmp_path)
    (game / "ijl15.dll").write_bytes(b"library")
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])
    payload = make_payload(tmp_path)
    assert runner.install(game, payload, steps.Options(), quiet, lambda *a: None)
    index_file = backup.backup_root(game) / backup.INDEX_NAME
    index = json.loads(index_file.read_text(encoding="utf-8"))
    for key in ("present", "absent"):
        index[key] = [r for r in index[key] if not r.startswith(("ijl15", "BeachLifeRemaster"))]
    index_file.write_text(json.dumps(index), encoding="utf-8")
    (backup.backup_root(game) / "ijl15.dll").unlink()
    assert runner.install(game, payload, steps.Options(), quiet, lambda *a: None)
    index = json.loads(index_file.read_text(encoding="utf-8"))
    assert "ijl15.dll" in index["present"]
    assert (backup.backup_root(game) / "ijl15.dll").read_bytes() == b"library"


def test_load_tool_is_public(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "loadme_probe.py").write_text("VALUE = 7\n", encoding="utf-8")
    assert runner.load_tool("loadme_probe.py", scripts).VALUE == 7


FAKE_RADAR_ART = '''
import os
def clear_cache():
    open(os.environ["RADAR_CLEARED"], "a").write("cleared\\n")
    return 75 * 2 ** 20
'''


@needs_pristine
@pytest.mark.parametrize("fails", [False, True])
def test_install_removes_the_minimap_cache(tmp_path, monkeypatch, fails):
    """make_hud_tier's minimap cache (radar_art.CACHE_DIR, about 75 MB in
    %TEMP%) only speeds up the runs of one install: it is removed when the
    install ends, whether it succeeded or rolled back (m4 / T10e)."""
    game = make_installable(tmp_path)
    payload = make_payload(tmp_path)
    (payload / "scripts" / "radar_art.py").write_text(FAKE_RADAR_ART)
    marker = tmp_path / "cleared.txt"
    monkeypatch.setenv("RADAR_CLEARED", str(marker))

    def bad():
        raise RuntimeError("step exploded")
    monkeypatch.setattr(steps, "build", lambda *a, **k: [steps.Step("s", bad)] if fails else [])
    logged = []
    ok = runner.install(game, payload, steps.Options(), logged.append, lambda *a: None)
    assert ok is not fails
    assert marker.read_text() == "cleared\n"
    assert any("minimap cache" in m and "75 MB" in m for m in logged)


@needs_pristine
def test_install_without_a_radar_tool_still_succeeds(tmp_path, monkeypatch):
    game = make_installable(tmp_path)
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])
    assert runner.install(game, make_payload(tmp_path), steps.Options(),
                          quiet, lambda *a: None) is True


@needs_pristine
def test_reinstall_restores_before_installing(tmp_path, monkeypatch):
    """Otherwise a second run compounds its own work on the sprite art."""
    game = make_installable(tmp_path)
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])
    payload = make_payload(tmp_path)

    runner.install(game, payload, steps.Options(), quiet, lambda *a: None)
    (game / "Data" / "text_uk.ble").write_bytes(b"modified by the first run")

    logged = []
    assert runner.install(game, payload, steps.Options(),
                          logged.append, lambda *a: None) is True
    assert (game / "Data" / "text_uk.ble").read_bytes() == b"text"
    assert any("restoring the original files first" in m.lower() for m in logged)


@needs_pristine
def test_progress_counts_every_step(tmp_path, monkeypatch):
    game = make_installable(tmp_path)
    monkeypatch.setattr(steps, "build", lambda *a, **k: [
        steps.Step(f"step {i}", lambda: None) for i in range(5)])

    seen = []
    runner.install(game, make_payload(tmp_path), steps.Options(),
                   quiet, lambda i, n, label: seen.append((i, n)))
    assert seen == [(1, 5), (2, 5), (3, 5), (4, 5), (5, 5)]


# --- undo ------------------------------------------------------------------

@needs_pristine
def test_restore_undoes_an_install(tmp_path, monkeypatch):
    game = make_installable(tmp_path)
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])
    runner.install(game, make_payload(tmp_path), steps.Options(),
                   quiet, lambda *a: None)
    (game / "Data" / "text_uk.ble").write_bytes(b"remastered")

    assert runner.restore(game, quiet) is True
    assert (game / "Data" / "text_uk.ble").read_bytes() == b"text"
    assert manifest.read(game) is None


def test_restore_without_an_install_says_so(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    logged = []
    assert runner.restore(game, logged.append) is False
    assert any("nothing to undo" in m.lower() for m in logged)


def _remastered_folder(tmp_path, monkeypatch):
    """A folder with a manifest and (as far as the runner can tell) a
    backup; backup.restore is the test's."""
    game = tmp_path / "game"
    game.mkdir()
    manifest.write(game, manifest.Manifest(version="1.2", installed_at="now",
                                           source_md5="x"))
    monkeypatch.setattr(runner.backup, "exists", lambda g: True)
    monkeypatch.setattr(runner.platforms.current(), "game_running",
                        lambda g, processes=None: False)
    return game


def test_restore_removes_the_manifest_before_the_files(tmp_path, monkeypatch):
    """The rule _roll_back keeps: no manifest on a folder that is only
    partly restored, so a restore that stops half way never leaves PLAY."""
    game = _remastered_folder(tmp_path, monkeypatch)
    seen = []
    monkeypatch.setattr(runner.backup, "restore",
                        lambda g, log: seen.append(manifest.read(game)))
    assert runner.restore(game, quiet) is True
    assert seen == [None]
    assert manifest.read(game) is None


def test_a_restore_that_fails_half_way_leaves_no_manifest(tmp_path,
                                                          monkeypatch):
    game = _remastered_folder(tmp_path, monkeypatch)

    def half(g, log):
        (game / "restored-one.txt").write_text("x")
        raise PermissionError(13, "Access is denied", str(game / "Data"))
    monkeypatch.setattr(runner.backup, "restore", half)
    logged = []
    assert runner.restore(game, logged.append) is False   # no exception
    assert manifest.read(game) is None
    assert any("Access is denied" in m for m in logged)
    assert any("partly restored" in m for m in logged)


# --- the INI ---------------------------------------------------------------

@pytest.mark.parametrize("before, width, height", [
    ("[Video]\r\nResWidth=800\r\nResHeight=600\r\n", "1920", "1080"),
    ("[Video]\r\nResWidth=800\r\n", "1920", "1080"),
    ("[Sound]\r\nMusicVol=0.7\r\n[Video]\r\nResWidth=640\r\nResHeight=480\r\n",
     "2560", "1440"),
    ("[Sound]\r\nMusicVol=0.7\r\n", "1280", "720"),
])
def test_set_resolution(tmp_path, before, width, height):
    ini = tmp_path / "BeachLife.ini"
    ini.write_text(before, encoding="latin-1")
    steps.set_resolution(ini, f"{width}x{height}")
    text = ini.read_bytes().decode("latin-1")
    assert f"ResWidth={width}" in text
    assert f"ResHeight={height}" in text
    assert text.count("ResWidth=") == 1
    assert text.count("[Video]") == 1


def test_set_resolution_keeps_other_settings(tmp_path):
    ini = tmp_path / "BeachLife.ini"
    ini.write_text("[Sound]\r\nMusicVol=0.700000\r\n"
                   "[Video]\r\nResWidth=800\r\nResHeight=600\r\n"
                   "[Mouse]\r\nSystemCursor=1\r\n", encoding="latin-1")
    steps.set_resolution(ini, "1920x1080")
    text = ini.read_bytes().decode("latin-1")
    assert "MusicVol=0.700000" in text
    assert "SystemCursor=1" in text
    assert text.endswith("\r\n")


def test_a_payload_without_ble_patches_is_refused(tmp_path):
    """Silently skipping them would leave the front end crashing on startup."""
    game = tmp_path / "game"
    game.mkdir()
    payload = make_payload(tmp_path, with_ble=False)
    with pytest.raises(FileNotFoundError, match="ble patches"):
        steps.build(game, payload, steps.Options())


@needs_pristine
def test_a_read_only_folder_fails_cleanly_not_with_a_raw_oserror(tmp_path, monkeypatch,
                                                                as_windows):
    """The real bug report: [WinError 5] escaped as "Unexpected error".

    backup.create() runs before the step loop, so its failure had no
    friendly path. It must return False with an actionable message instead.
    """
    game = make_installable(tmp_path)
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])

    real_mkdir = Path.mkdir

    def deny(self, *args, **kwargs):
        if ".remaster" in str(self):
            raise PermissionError(13, "Access is denied")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", deny)

    logged = []
    ok = runner.install(game, make_payload(tmp_path), steps.Options(),
                        logged.append, lambda *a: None)
    assert ok is False
    joined = " ".join(logged).lower()
    assert "administrator" in joined
    assert "nothing has been changed" in joined


# --- HUD scale tiers -------------------------------------------------------

def _plan(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    return steps.build(game, make_payload(tmp_path), steps.Options())


def test_the_patch_files_carry_the_hud_scale():
    for c in (False, True):
        for k in (False, True):
            assert steps.patch_kwargs(cursors=c, controls=k)["hud_scale"] is True


def test_plan_builds_both_tiers_after_the_script_patches(tmp_path):
    """The tier tool reads the finished stock scripts and the fonts' backups,
    and appends to the sprite archive, so it runs after the .ble patches, the
    font steps and every sprite import, and before the verification."""
    plan = _plan(tmp_path)
    labels = [s.label for s in plan]
    tiers = [i for i, s in enumerate(plan) if s.tool == "make_hud_tier.py"]
    assert len(tiers) == 3, "tier 15, tier 20 and the --check"
    t15, t20, chk = tiers
    last = lambda pred: max(i for i, l in enumerate(labels) if pred(l))
    assert t15 < t20 < chk
    assert t15 > last(lambda l: l.startswith("Updating "))
    assert t15 > last(lambda l: "front-end font" in l)
    assert t15 > last(lambda l: l.startswith("Installing "))
    gui = next(i for i, s in enumerate(plan) if s.tool == "check_gui.py")
    sprites = next(i for i, s in enumerate(plan)
                   if s.tool == "blsprite.py" and "Verifying" in s.label)
    assert t20 < gui and t20 < sprites and chk > t20


def test_tier_steps_pass_the_tier_argument(tmp_path):
    recorded = []
    import installer.runner as runner_mod
    real = runner_mod.run_tool
    runner_mod.run_tool = lambda s, argv, *a, **k: recorded.append((s, argv))
    try:
        for s in _plan(tmp_path):
            if s.tool == "make_hud_tier.py":
                s.run()
    finally:
        runner_mod.run_tool = real
    assert [a for _, a in recorded] == [["--tier", "15"], ["--tier", "20"],
                                        ["--check"]]


def test_config_writer_adds_hudscale_auto_and_keeps_an_existing_value(tmp_path):
    ini = tmp_path / "BeachLife.ini"
    ini.write_bytes(b"[Video]\r\nResWidth=800\r\nResHeight=600\r\n[Sound]\r\nVol=1\r\n")
    steps.set_resolution(ini, "1920x1080")
    steps.set_hud_scale(ini)
    text = ini.read_bytes()
    assert b"\r\n\r\n" not in text and b"\r\r" not in text
    video = text.split(b"[Sound]")[0]
    assert b"HudScale=auto\r\n" in video and b"Vol=1" in text
    # a player's own value is never touched, and it is not added twice
    ini.write_bytes(text.replace(b"HudScale=auto", b"HudScale=1.5"))
    steps.set_hud_scale(ini)
    steps.set_resolution(ini, "2560x1440")
    assert ini.read_bytes().count(b"HudScale") == 1
    assert b"HudScale=1.5" in ini.read_bytes()


def test_config_writer_adds_a_video_section_if_missing(tmp_path):
    ini = tmp_path / "BeachLife.ini"
    ini.write_bytes(b"[Sound]\r\nVol=1\r\n")
    steps.set_hud_scale(ini)
    assert b"[Video]\r\nHudScale=auto\r\n" in ini.read_bytes()


def test_backup_covers_the_tier_files():
    """Tier scripts live in Data/Script/GUI, tier fonts in Data/Fonts, and the
    tier sprites are appended to the archive whose header is backed up, so
    restore removes the files and points the header back."""
    assert "Data/Script/GUI" in backup.BACKED_UP
    assert "Data/Fonts" in backup.BACKED_UP
    assert "Data/Sprites/BLSprite.hdr" in backup.BACKED_UP


# --- HUD size and picture scaling (the installer's options screen) ----------

def test_set_hud_scale_value_replaces_existing(tmp_path):
    ini = tmp_path / "BeachLife.ini"
    ini.write_bytes(b"[Video]\r\nResWidth=800\r\nHudScale=1.75\r\n[Sound]\r\nVol=1\r\n")
    steps.set_hud_scale(ini, "1")
    data = ini.read_bytes()
    assert data == b"[Video]\r\nResWidth=800\r\nHudScale=1\r\n[Sound]\r\nVol=1\r\n"


def test_set_hud_scale_value_adds_when_absent(tmp_path):
    ini = tmp_path / "BeachLife.ini"
    ini.write_bytes(b"[Video]\r\nResWidth=800\r\n")
    steps.set_hud_scale(ini, "1.25")
    assert ini.read_bytes() == b"[Video]\r\nResWidth=800\r\nHudScale=1.25\r\n"


@pytest.mark.parametrize("raw, want", [
    (b"auto", "auto"), (b"1", "1"), (b"1.25", "1.25"), (b" 1.25 ", "1.25"),
    (b"1.5", "1.25"),                    # the first build's alias of tier 15
    (b"1.75", "auto"), (b"2", "auto"),   # the top tier: the same as auto
    (b"1.250", "auto"), (b"1.50", "auto"), (b"big", "auto"),  # matched exactly
])
def test_read_hud_scale_is_what_the_game_would_do(tmp_path, raw, want):
    ini = tmp_path / "BeachLife.ini"
    ini.write_bytes(b"[Video]\r\nHudScale=" + raw + b"\r\n")
    assert steps.read_hud_scale(ini) == want


def test_read_hud_scale_absent(tmp_path):
    assert steps.read_hud_scale(tmp_path / "missing.ini") is None
    ini = tmp_path / "BeachLife.ini"
    ini.write_bytes(b"[Video]\r\nResWidth=800\r\n[Other]\r\nHudScale=1\r\n")
    assert steps.read_hud_scale(ini) is None


def test_hud_scale_labels():
    assert list(steps.HUD_SCALES) == ["auto", "1.25", "1"]
    assert list(steps.HUD_SCALES.values()) == ["Auto", "Up to 1.25x", "Classic (1x)"]


def _shipped_ddraw_ini():
    for d in (ROOT / "payload" / "config", ROOT / "assets" / "config"):
        if (d / "DDrawCompat-BeachLife.ini").is_file():
            return d / "DDrawCompat-BeachLife.ini"
    pytest.skip("no shipped DDrawCompat ini")


@pytest.mark.parametrize("key, value", [
    ("smooth", "bilinear(50)"), ("sharp", "bicubic"), ("pixel", "integer")])
def test_set_display_filter_each_choice(tmp_path, key, value):
    src = _shipped_ddraw_ini()
    ini = tmp_path / "DDrawCompat-BeachLife.ini"
    shutil.copy2(src, ini)
    steps.set_display_filter(ini, key)
    before = src.read_bytes().split(b"\n")
    after = ini.read_bytes().split(b"\n")
    assert len(before) == len(after)
    changed = [(a, b) for a, b in zip(before, after) if a != b]
    assert all(a.startswith(b"DisplayFilter = ") for a, _ in changed)
    lines = [ln for ln in after if ln.startswith(b"DisplayFilter")]
    assert lines == [f"DisplayFilter = {value}".encode() + (b"\r" if lines[0].endswith(b"\r") else b"")]


def test_set_display_filter_needs_the_line(tmp_path):
    ini = tmp_path / "DDrawCompat-BeachLife.ini"
    ini.write_bytes(b"# DisplayFilter = point\r\n")
    with pytest.raises(ValueError):
        steps.set_display_filter(ini, "sharp")


def test_filter_labels():
    assert list(steps.FILTER_LABELS) == list(steps.DISPLAY_FILTERS) == ["smooth", "sharp", "pixel"]
    assert list(steps.FILTER_LABELS.values()) == ["Smooth", "Sharp", "Pixel-perfect"]


def _payload_like(tmp_path):
    payload = tmp_path / "payload"
    (payload / "config").mkdir(parents=True)
    shutil.copy2(_shipped_ddraw_ini(), payload / "config" / "DDrawCompat-BeachLife.ini")
    (payload / "config" / "BeachLife.ini").write_bytes(b"[Video]\r\nResWidth=800\r\nResHeight=600\r\n")
    game = tmp_path / "game"
    game.mkdir()
    return game, payload


def test_default_options_write_the_shipped_files(tmp_path):
    game, payload = _payload_like(tmp_path)
    steps._config_writer(game, payload, steps.Options(
        wrapper=False, multicore=False))()
    assert (game / "DDrawCompat-BeachLife.ini").read_bytes() == \
        (payload / "config" / "DDrawCompat-BeachLife.ini").read_bytes()
    assert b"HudScale=auto" in (game / "BeachLife.ini").read_bytes()


def test_chosen_options_reach_the_files(tmp_path):
    game, payload = _payload_like(tmp_path)
    (game / "BeachLife.ini").write_bytes(b"[Video]\r\nHudScale=1\r\n")
    steps._config_writer(game, payload, steps.Options(
        wrapper=False, hud_scale="1.25", display_filter="sharp"))()
    assert b"HudScale=1.25\r\n" in (game / "BeachLife.ini").read_bytes()
    assert b"DisplayFilter = bicubic" in (game / "DDrawCompat-BeachLife.ini").read_bytes()


def test_cli_passes_the_new_options(tmp_path, monkeypatch):
    from installer import cli
    seen = {}
    monkeypatch.setattr(cli.runner, "install",
                        lambda game, payload, options, log, progress, **k:
                        seen.setdefault("o", options) and True)
    (tmp_path / "payload").mkdir()
    cli.main(["--game-dir", str(tmp_path), "--payload-dir", str(tmp_path / "payload"),
              "--hud-scale", "1.25", "--scaling", "sharp", "--quiet"])
    assert seen["o"].hud_scale == "1.25" and seen["o"].display_filter == "sharp"
    seen.clear()
    cli.main(["--game-dir", str(tmp_path), "--payload-dir", str(tmp_path / "payload"), "--quiet"])
    assert seen["o"].hud_scale is None and seen["o"].display_filter == "smooth"


@needs_pristine
def test_the_manifest_records_hud_size_and_scaling(tmp_path, monkeypatch):
    """Support needs every choice the player made (deferred minor 9)."""
    game = make_installable(tmp_path)
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])
    runner.install(game, make_payload(tmp_path),
                   steps.Options(hud_scale="1.25", display_filter="sharp"),
                   quiet, lambda *a: None)
    got = manifest.read(game).options
    assert got["hud_scale"] == "1.25" and got["display_filter"] == "sharp"


@pytest.mark.parametrize("line, want", [
    (b"DisplayFilter = bilinear(50)", "smooth"), (b"DisplayFilter = bicubic", "sharp"),
    (b"DisplayFilter = integer", "pixel"), (b"DisplayFilter=bicubic", "sharp"),
    (b"DisplayFilter = lanczos(lobes=3)", None)])
def test_read_display_filter(tmp_path, line, want):
    ini = tmp_path / "DDrawCompat-BeachLife.ini"
    ini.write_bytes(b"# DisplayFilter = point\r\n" + line + b"\r\n")
    assert steps.read_display_filter(ini) == want


def test_read_display_filter_absent(tmp_path):
    assert steps.read_display_filter(tmp_path / "nope.ini") is None


@needs_pristine
def test_a_missing_tahoma_font_stops_the_linux_install(tmp_path, monkeypatch):
    from installer import platforms
    from installer.platforms import linux
    game = make_installable(tmp_path)
    payload = make_payload(tmp_path)
    (payload / "fonts" / "Fonts" / "tahomabd.ttf").unlink()
    monkeypatch.setattr(platforms, "current", lambda: linux)
    logged = []
    ok = runner.install(game, payload, steps.Options(), logged.append,
                        lambda *a: None)
    assert ok is False
    assert any("tahomabd.ttf" in m for m in logged)
    assert not backup.exists(game)


def test_get_wine_downloads_under_the_lock_and_returns_the_wine(tmp_path, monkeypatch):
    import hashlib
    import tarfile
    from types import SimpleNamespace
    from installer import platforms, wine
    folder = "wine-11.0-amd64-wow64"
    src = tmp_path / "src" / folder / "bin"
    src.mkdir(parents=True)
    (src / "wine").write_bytes(b"#!/bin/sh\n")
    arc = tmp_path / "pack" / (folder + ".tar.xz")
    arc.parent.mkdir()
    with tarfile.open(arc, "w:xz") as tar:
        tar.add(tmp_path / "src" / folder, arcname=folder)
    raw = arc.read_bytes()
    pin = wine.Pinned("11.0", (arc.as_uri(),), len(raw),
                      hashlib.sha256(raw).hexdigest(), folder)
    data = tmp_path / "data"
    monkeypatch.setattr(platforms, "current",
                        lambda: SimpleNamespace(NAME="linux", data_dir=lambda: data))
    monkeypatch.setattr(wine, "load_pinned", lambda path=None: pin)
    real = wine.download
    monkeypatch.setattr(wine, "download", lambda d, p, log, progress=None, **kw:
                        real(d, p, log, progress, opener=lambda u, timeout=None:
                             open(arc, "rb")))
    from installer import lock
    seen, held = [], []
    got = runner.get_wine(lambda m: None,
                          lambda *a: (seen.append(a),
                                      held.append(lock.held(data / "wine" / "lock"))))
    assert held and all(held)
    assert got.source == "downloaded" and (data / "wine" / folder / "bin" / "wine").is_file()
    assert seen and seen[-1][0] == "unpack"
    # a second call finds it and does not download again
    monkeypatch.setattr(wine, "download", lambda *a, **k: 1 / 0)
    assert runner.get_wine(lambda m: None) == got


# --- one lock per folder, one for the Wine download -------------------------

def _tree(root):
    return sorted((str(p.relative_to(root)), p.read_bytes() if p.is_file() else None)
                  for p in root.rglob("*") if p.name != "lock")


@needs_pristine
def test_install_refuses_while_another_run_holds_the_folder(tmp_path):
    from installer import lock
    game = make_installable(tmp_path)
    payload = make_payload(tmp_path)
    before = _tree(game)
    refused, logged = [], []
    with lock.hold(game / ".remaster" / "lock", "install"):
        ok = runner.install(game, payload, steps.Options(), logged.append,
                            lambda *a: None, on_refused=refused.append)
    assert ok is False
    assert refused == [runner.Refused("busy", "Another launcher is working on this folder.")]
    assert logged == ["Another launcher is working on this folder."]
    after = [e for e in _tree(game) if e[0] != ".remaster"]
    assert after == [e for e in before if e[0] != ".remaster"]
    assert not backup.exists(game) and manifest.read(game) is None
    assert not (game / ".remaster" / "lock").exists()


@needs_pristine
def test_a_lock_left_by_a_dead_run_does_not_block_an_install(tmp_path):
    import json
    import subprocess
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    game = make_installable(tmp_path)
    (game / ".remaster").mkdir()
    (game / ".remaster" / "lock").write_text(
        json.dumps({"pid": proc.pid, "what": "install", "started": "x"}))
    refused = []
    runner.install(game, make_payload(tmp_path), steps.Options(), lambda m: None,
                   lambda *a: None, on_refused=refused.append)
    assert not [r for r in refused if r.code == "busy"]
    assert not (game / ".remaster" / "lock").exists()


def test_restore_reconfigure_and_the_disc_install_refuse_while_held(tmp_path):
    from installer import lock
    game = tmp_path / "game"
    (game / ".remaster").mkdir(parents=True)
    payload = make_payload(tmp_path)
    busy = runner.Refused("busy", "Another launcher is working on this folder.")
    for call in (
            lambda r: runner.restore(game, lambda m: None, on_refused=r),
            lambda r: runner.reconfigure(game, payload, steps.Options(),
                                         lambda m: None, lambda *a: None, r)):
        with lock.hold(game / ".remaster" / "lock", "x"):
            seen = []
            assert call(seen.append) is False
            assert seen == [busy]
    target = tmp_path / "Games" / "BL"
    with lock.hold(tmp_path / "Games" / "BL.lock", "x"):
        seen = []
        assert runner.install_from_disc(tmp_path / "d.iso", target, payload,
                                        steps.Options(), lambda m: None,
                                        lambda *a: None, on_refused=seen.append) is False
        assert seen == [busy]
    assert not target.exists()


def _fake_wine_env(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from installer import platforms
    data = tmp_path / "data"
    monkeypatch.setattr(platforms, "current",
                        lambda: SimpleNamespace(NAME="linux", data_dir=lambda: data))
    return data


def test_get_wine_refuses_a_second_download(tmp_path, monkeypatch):
    from installer import lock, wine
    data = _fake_wine_env(tmp_path, monkeypatch)
    monkeypatch.setattr(wine, "find_wine", lambda d, **k: (None, "none"))
    monkeypatch.setattr(wine, "load_pinned", lambda path=None: object())
    inner = []

    def download(d, pin, log, progress=None):
        assert lock.held(data / "wine" / "lock")
        try:
            runner.get_wine(lambda m: None)
        except runner.RefusedRun as exc:
            inner.append(exc.refused)
        raise wine.WineError("stop here")

    monkeypatch.setattr(wine, "download", download)
    with pytest.raises(wine.WineError):
        runner.get_wine(lambda m: None)
    assert inner == [runner.Refused("busy", "Another launcher is downloading Wine.")]
    assert not lock.held(data / "wine" / "lock")      # released on the failure


# --- I6: a refused run on a missing folder leaves no folder behind ----------------

def test_refused_runs_on_a_missing_folder_leave_no_folder(tmp_path):
    """"Refused before it writes anything": the lock's folder and its
    missing ancestors went with a refusal only one level deep."""
    payload = make_payload(tmp_path)
    game = tmp_path / "typo" / "deeper" / "Beach Life"
    logged = []
    assert runner.install(game, payload, steps.Options(), logged.append,
                          lambda *a: None) is False
    assert any("BeachLife.exe" in m for m in logged)
    assert not (tmp_path / "typo").exists()
    assert runner.restore(game, lambda m: None) is False
    assert not (tmp_path / "typo").exists()
    assert runner.install_from_disc(tmp_path / "no.iso", game, payload,
                                    steps.Options(), lambda m: None,
                                    lambda *a: None) is False
    assert not (tmp_path / "typo").exists()


def test_a_disc_install_keeps_the_folders_it_filled(tmp_path, monkeypatch):
    from installer import disc
    payload = make_payload(tmp_path)
    (payload / "disc").mkdir(exist_ok=True)
    (payload / "disc" / "english.json").write_text("{}")
    game = tmp_path / "Games" / "deeper" / "Beach Life"

    class Source:
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(disc, "manifest_path",
                        lambda p: Path(p) / "disc" / "english.json")
    monkeypatch.setattr(disc, "open_source", lambda p: Source())
    monkeypatch.setattr(disc, "load_manifest", lambda f: {})
    monkeypatch.setattr(disc, "recognise", lambda s, k: disc.DiscReport(
        True, [], layout=disc.UK, languages=["English"], files={"English": k}))
    monkeypatch.setattr(steps, "build", lambda *a: [])

    def unpack(source, target, report, language, log, progress):
        target.mkdir(parents=True)
        (target / "BeachLife.exe").write_bytes(b"MZ")
    monkeypatch.setattr(disc, "unpack", unpack)
    monkeypatch.setattr(runner, "install", lambda *a, **k: True)
    assert runner.install_from_disc(tmp_path / "d.iso", game, payload,
                                    steps.Options(), lambda m: None,
                                    lambda *a: None) is True
    assert (game / "BeachLife.exe").is_file()
    assert not (tmp_path / "Games" / "deeper" / "Beach Life.lock").exists()
