"""runner.reconfigure(): the quick apply for resolution, HUD size, picture
scaling and multi-core, and runner.apply_kind(): which apply a change needs."""
import shutil
from pathlib import Path

import pytest

from installer import manifest, platforms, runner, steps

from paths import ROOT

PAYLOAD = ROOT / "payload"
TOUCHED = ("BeachLife.ini", "DDrawCompat-BeachLife.ini", "ddraw.dll",
           "BeachLifeRender.dll", "BeachLifeRender.ini")

X = steps.Options(resolution="1920x1080", hud_scale="1", display_filter="pixel",
                  multicore=False, target="windows")
X2 = steps.Options(resolution="1920x1080", hud_scale="1",
                   display_filter="smooth", multicore=False)
Y = steps.Options(resolution="2560x1440", hud_scale="1.25",
                  display_filter="sharp", multicore=True, target="windows")


def quiet(_msg):
    pass


def opts_dict(o):
    return {"resolution": o.resolution, "controls": o.controls,
            "cursors": o.cursors, "wrapper": o.wrapper,
            "multicore": o.multicore, "hud_scale": o.hud_scale,
            "display_filter": o.display_filter, "target": o.target}


@pytest.fixture(autouse=True)
def not_running(monkeypatch):
    monkeypatch.setattr(runner.platforms.current(), "game_running",
                        lambda game_dir: False, raising=False)
    monkeypatch.setattr(runner.platforms.current(), "live_ini",
                        lambda game_dir: (Path(game_dir) / "BeachLife.ini",
                                          None), raising=False)


def make_game(tmp, options=None, with_manifest=True):
    game = tmp
    game.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PAYLOAD / "config" / "BeachLife.ini", game / "BeachLife.ini")
    if with_manifest:
        manifest.write(game, manifest.Manifest(
            version="1", installed_at="2026-01-01T00:00:00", source_md5="x",
            options=opts_dict(options or X)))
    return game


def run_plan(game, options):
    for step in steps.reconfigure_plan(game, PAYLOAD, options):
        step.run()


@pytest.mark.skipif(not (PAYLOAD / "render").is_dir(),
                    reason="payload not built")
def test_reconfigure_equals_a_fresh_config_for_the_files_it_touches(tmp_path):
    a = make_game(tmp_path / "a", with_manifest=False)
    b = make_game(tmp_path / "b", with_manifest=False)
    run_plan(a, X)
    run_plan(a, Y)
    run_plan(b, Y)
    # X2 -> Y as well: the smooth filter writes no DDrawCompat edit
    c = make_game(tmp_path / "c", with_manifest=False)
    run_plan(c, X2)
    run_plan(c, Y)
    for name in TOUCHED:
        fc, fb = c / name, b / name
        assert fc.exists() == fb.exists(), name
        if fc.exists():
            assert fc.read_bytes() == fb.read_bytes(), name
    for name in TOUCHED:
        fa, fb = a / name, b / name
        assert fa.exists() == fb.exists(), name
        if fa.exists():
            assert fa.read_bytes() == fb.read_bytes(), name


def test_reconfigure_plan_is_two_steps():
    plan = steps.reconfigure_plan("g", PAYLOAD, Y)
    assert [s.label for s in plan] == ["Installing the multi-core renderer",
                                       "Writing the configuration"]
    off = steps.reconfigure_plan("g", PAYLOAD, X)
    assert off[0].label == "Removing any old renderer files"


@pytest.mark.skipif(not (PAYLOAD / "render").is_dir(),
                    reason="payload not built")
def test_reconfigure_updates_the_manifest_options(tmp_path):
    game = make_game(tmp_path / "g")
    before = manifest.read(game)
    seen = []
    assert runner.reconfigure(game, PAYLOAD, Y, quiet,
                              lambda i, n, label: seen.append((i, n, label)))
    after = manifest.read(game)
    assert after.options == opts_dict(Y)
    assert after.installed_at == before.installed_at
    assert after.version == before.version
    assert [s[:2] for s in seen] == [(1, 2), (2, 2)]


def test_reconfigure_without_a_manifest_refuses(tmp_path):
    game = make_game(tmp_path / "g", with_manifest=False)
    log = []
    assert runner.reconfigure(game, PAYLOAD, Y, log.append,
                              lambda *a: None) is False
    assert any("not remastered" in m for m in log)


def test_reconfigure_refuses_while_running(tmp_path, monkeypatch):
    game = make_game(tmp_path / "g")
    monkeypatch.setattr(runner.platforms.current(), "game_running",
                        lambda game_dir: True, raising=False)
    log = []
    assert runner.reconfigure(game, PAYLOAD, Y, log.append,
                              lambda *a: None) is False
    assert runner.RUNNING in log
    assert manifest.read(game).options == opts_dict(X)


def test_reconfigure_failure_keeps_the_old_manifest(tmp_path, monkeypatch):
    game = make_game(tmp_path / "g")

    def boom(*a, **k):
        def run():
            raise OSError("disk full")
        return [steps.Step("Writing the configuration", run)]
    monkeypatch.setattr(steps, "reconfigure_plan", boom)
    log = []
    assert runner.reconfigure(game, PAYLOAD, Y, log.append,
                              lambda *a: None) is False
    assert "Apply failed. Use Repair in Game files." in log
    assert manifest.read(game).options == opts_dict(X)


def test_reconfigure_never_changes_the_target(tmp_path):
    wine = steps.Options(target="wine")
    game = make_game(tmp_path / "g", options=wine)
    # the caller passes the default target ("windows") by mistake
    assert runner.reconfigure(game, PAYLOAD, steps.Options(
        resolution="2560x1440"), quiet, lambda *a: None)
    for name in steps.DDRAWCOMPAT_FILES:
        assert not (game / name).exists(), name
    after = manifest.read(game).options
    assert after["target"] == "wine"
    assert after["resolution"] == "2560x1440"


def test_apply_kind_table():
    old = opts_dict(X)
    same = steps.Options(**{**X.__dict__})
    assert runner.apply_kind(old, same) == "none"
    for change in ({"resolution": "2560x1440"}, {"hud_scale": "auto"},
                   {"display_filter": "sharp"}, {"multicore": True}):
        assert runner.apply_kind(old, steps.Options(**{**X.__dict__, **change})) \
            == "reconfigure", change
    for change in ({"controls": False}, {"cursors": False},
                   {"wrapper": False}, {"target": "wine"}):
        assert runner.apply_kind(old, steps.Options(**{**X.__dict__, **change})) \
            == "reinstall", change
    # reinstall wins over reconfigure
    both = steps.Options(**{**X.__dict__, "controls": False,
                            "resolution": "2560x1440"})
    assert runner.apply_kind(old, both) == "reinstall"
    # a key missing from an older manifest counts as different
    older = {k: v for k, v in old.items() if k != "multicore"}
    assert runner.apply_kind(older, same) == "reconfigure"
    no_target = {k: v for k, v in old.items() if k != "target"}
    assert runner.apply_kind(no_target, same) == "reinstall"
