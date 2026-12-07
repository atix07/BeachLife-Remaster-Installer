"""The platform layer, and the runner's fonts hook on Linux."""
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
    (game / "beachlife.exe").write_bytes(b"x")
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
    (fonts / "Fonts" / "arial.ttf").write_bytes(b"x")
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
