"""The runner sequences steps, reports progress, and rolls back on failure.

The rollback is the part that matters. Everything the installer touches is
someone's game, and a step that fails halfway through leaves a folder that is
neither the original nor the remaster -- an exe patched but scripts not, or
sprites imported against a header that has been replaced. Restoring on any
exception is what makes an install safe to attempt.
"""
import sys
from pathlib import Path

import pytest

from installer import backup, manifest, runner, steps

from paths import GAME_ROOT, ROOT


def quiet(_msg):
    pass


def make_payload(tmp_path, with_ble=True):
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
    return payload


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
    for expected in ("patch", "cursor", "font", "screens", "sprite",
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


def test_the_patch_command_matches_the_documented_rebuild(tmp_path):
    """The exe arguments are the shipping command from TODO.md, verbatim."""
    game = tmp_path / "game"
    game.mkdir()
    recorded = []

    import installer.runner as runner_mod
    real = runner_mod.run_tool
    runner_mod.run_tool = lambda s, argv, *a, **k: recorded.append((s, argv))
    try:
        plan = steps.build(game, make_payload(tmp_path), steps.Options())
        plan[0].run()
    finally:
        runner_mod.run_tool = real

    script, argv = recorded[0]
    assert script == "patch_beachlife.py"
    for flag in ("--zoom-fix", "--camera-fix", "--photo-mode", "--controls"):
        assert flag in argv
    assert argv[argv.index("--frontend") + 1] == "1920x1080"
    assert argv[argv.index("--loading-screens") + 1] == "6"
    assert argv[argv.index("--cursors") + 1] == "48"
    assert argv[argv.index("--credits-font") + 1] == "5,6,21"
    assert argv[argv.index("--src") + 1] == "BeachLife-backup.exe"


def test_patch_step_passes_wide_zoom(tmp_path):
    """Zoom level 2 at 2560x1440 ships on: centred map, sea past the sides.
    It needs the two flags whose code it builds on."""
    game = tmp_path / "game"
    game.mkdir()
    recorded = []

    import installer.runner as runner_mod
    real = runner_mod.run_tool
    runner_mod.run_tool = lambda s, argv, *a, **k: recorded.append((s, argv))
    try:
        steps.build(game, make_payload(tmp_path), steps.Options())[0].run()
    finally:
        runner_mod.run_tool = real

    script, argv = recorded[0]
    assert script == "patch_beachlife.py"
    assert "--wide-zoom" in argv
    assert "--zoom-fix" in argv and "--camera-fix" in argv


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
    game = make_installable(tmp_path)
    (game / "BeachLife.exe").write_bytes(b"not the game")
    logged = []
    ok = runner.install(game, make_payload(tmp_path), steps.Options(),
                        logged.append, lambda *a: None)
    assert ok is False
    assert not backup.exists(game), "nothing should have been written"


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
def test_success_writes_a_manifest_and_keeps_the_pristine_exe(tmp_path, monkeypatch):
    game = make_installable(tmp_path)
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])

    ok = runner.install(game, make_payload(tmp_path), steps.Options(),
                        quiet, lambda *a: None)
    assert ok is True
    assert (game / "BeachLife-backup.exe").is_file()

    got = manifest.read(game)
    assert got is not None
    assert got.source_md5 == "e1ba27d63a379b83093abc1c67a31bea"
    assert got.options["resolution"] == "1920x1080"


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
def test_a_read_only_folder_fails_cleanly_not_with_a_raw_oserror(tmp_path, monkeypatch):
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
