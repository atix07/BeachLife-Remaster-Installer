"""The Wine target: the same remaster minus DDrawCompat.

DDrawCompat crashes the game under Wine (a page fault at address 0 in the
spec's test); Wine's built-in DirectDraw works without it.
"""
import json

import pytest

from installer import cli, manifest, platforms, steps

from test_install_render import make_payload

DDRAW_FILES = ("ddraw.dll", "DDrawCompat-LICENSE.txt",
               "DDrawCompat-BeachLife.ini")


def plan_for(tmp_path, **opts):
    game = tmp_path / "game"
    game.mkdir(exist_ok=True)
    payload = tmp_path / "payload"
    if not payload.exists():
        make_payload(tmp_path)
        (payload / "wrapper" / "LICENSE.txt").write_bytes(b"licence")
    return game, payload, steps.build(game, payload, steps.Options(**opts))


def config_step(plan):
    found = [s for s in plan if s.label == "Writing the configuration"]
    assert len(found) == 1
    return found[0]


def test_the_wine_target_writes_no_ddrawcompat_files(tmp_path):
    game, _, plan = plan_for(tmp_path, target="wine", resolution="2560x1440")
    config_step(plan).run()
    for name in DDRAW_FILES:
        assert not (game / name).exists(), name
    ini = (game / "BeachLife.ini").read_bytes()
    assert b"ResWidth=2560" in ini and b"ResHeight=1440" in ini


def test_the_wine_target_ignores_wrapper_and_filter(tmp_path):
    game, _, plan = plan_for(tmp_path, target="wine", wrapper=True,
                             display_filter="pixel")
    config_step(plan).run()
    for name in DDRAW_FILES:
        assert not (game / name).exists(), name


def test_the_wine_target_removes_leftover_ddrawcompat_files(tmp_path):
    game, _, plan = plan_for(tmp_path, target="wine")
    for name in DDRAW_FILES:
        (game / name).write_bytes(b"old")
    config_step(plan).run()
    for name in DDRAW_FILES:
        assert not (game / name).exists(), name


def test_the_wine_target_logs_what_it_removes(tmp_path):
    game, payload, _ = plan_for(tmp_path, target="wine")
    (game / "ddraw.dll").write_bytes(b"old")
    (game / "DDrawCompat-BeachLife.ini").write_bytes(b"old")
    lines = []
    steps._config_writer(game, payload, steps.Options(target="wine"),
                         log=lines.append)()
    assert len(lines) == 1
    assert "ddraw.dll" in lines[0] and "DDrawCompat-BeachLife.ini" in lines[0]
    assert "DDrawCompat-LICENSE.txt" not in lines[0]


def test_the_wine_target_logs_nothing_when_there_was_nothing(tmp_path):
    game, payload, _ = plan_for(tmp_path, target="wine")
    lines = []
    steps._config_writer(game, payload, steps.Options(target="wine"),
                         log=lines.append)()
    assert lines == []


def test_both_targets_patch_the_exe_with_the_same_arguments(tmp_path,
                                                            monkeypatch):
    import installer.runner as runner_mod
    seen = {}
    for target in ("windows", "wine"):
        recorded = []
        monkeypatch.setattr(runner_mod, "run_tool",
                            lambda s, argv, *a, **k: recorded.append((s, argv)))
        sub = tmp_path / target
        sub.mkdir()
        _, _, plan = plan_for(sub, target=target)
        plan[0].run()
        assert recorded[0][0] == "patch_beachlife.py"
        seen[target] = recorded[0]
    assert seen["windows"] == seen["wine"]


def test_the_windows_target_is_unchanged(tmp_path):
    assert steps.Options().target == "windows"
    game, _, plan = plan_for(tmp_path)
    config_step(plan).run()
    for name in DDRAW_FILES:
        assert (game / name).is_file(), name
    assert (game / "ddraw.dll").read_bytes() == b"wrapper"


def test_the_manifest_records_the_target(tmp_path, monkeypatch):
    from installer import runner
    from test_runner import make_installable, needs_pristine
    if needs_pristine.args[0]:
        pytest.skip("pristine exe not available")
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])
    game = make_installable(tmp_path)
    ok = runner.install(game, make_payload(tmp_path),
                        steps.Options(target="wine"),
                        lambda m: None, lambda *a: None)
    assert ok is True
    assert manifest.read(game).options["target"] == "wine"
    assert steps.TARGETS == ("windows", "wine")


def test_cli_target_defaults_by_system():
    args = cli.build_parser().parse_args(["--game-dir", "x"])
    assert args.target == platforms.current().DEFAULT_TARGET
    args = cli.build_parser().parse_args(["--game-dir", "x", "--target", "wine"])
    assert args.target == "wine"
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--game-dir", "x", "--target", "mac"])


def test_build_rejects_an_unknown_target(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    with pytest.raises(ValueError, match="TARGETS"):
        steps.build(game, tmp_path / "payload", steps.Options(target="wndows"))
