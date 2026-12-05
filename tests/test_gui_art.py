"""gui_art: the remaster's own screens as the installer's backdrop, with a
gradient standing in whenever a file is missing or will not decode -- the
window must open even if the art did not."""
from pathlib import Path

import pytest
from PIL import ImageChops

from installer import cli, gui_art

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets" / "screens"


def _same(a, b):
    return ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox() is None


@pytest.mark.skipif(not (ASSETS / "mainmenu.tga").is_file(), reason="no assets")
def test_load_scales_the_real_art():
    img = gui_art.load("mainmenu", dirs=[ASSETS])
    assert img.size == (1120, 630)
    assert img.mode == "RGB"
    assert not _same(img, gui_art.gradient(gui_art.SCREEN_SIZE))


def test_missing_art_falls_back_to_gradient(tmp_path):
    img = gui_art.load("nope", dirs=[tmp_path])
    assert _same(img, gui_art.gradient(gui_art.SCREEN_SIZE))


def test_unreadable_art_falls_back(tmp_path):
    (tmp_path / "mainmenu.tga").write_bytes(b"0123456789")
    img = gui_art.load("mainmenu", dirs=[tmp_path])
    assert _same(img, gui_art.gradient(gui_art.SCREEN_SIZE))


def test_load_honours_size(tmp_path):
    assert gui_art.load("nope", size=(200, 100), dirs=[tmp_path]).size == (200, 100)


def test_gradient_endpoints():
    g = gui_art.gradient((40, 100))
    top, bottom = g.getpixel((0, 0)), g.getpixel((0, 99))
    assert all(abs(a - b) <= 1 for a, b in zip(top, (0x4A, 0x8A, 0xCE)))
    assert all(abs(a - b) <= 1 for a, b in zip(bottom, (0x0B, 0x3F, 0x6B)))


def test_dimmed_darkens():
    g = gui_art.gradient((10, 10))
    d = gui_art.dimmed(g, 0.5)
    assert sum(d.getpixel((0, 0))) < sum(g.getpixel((0, 0)))


def test_art_dirs_prefers_payload():
    dirs = gui_art.art_dirs()
    assert dirs[0] == cli.default_payload_dir() / "screens"
    assert ASSETS in dirs


def test_names():
    assert gui_art.MAIN == "mainmenu" and gui_art.DONE == "FrontScreen"
    assert gui_art.LOADING == [f"loading_{i}" for i in range(1, 7)]
