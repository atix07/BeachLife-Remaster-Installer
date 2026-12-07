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


# --- the launcher: layered art, the scene, frosted panels ------------------

from PIL import Image                                          # noqa: E402

LAUNCHER = ROOT / "assets" / "launcher"
SKY_BLUE = (40, 120, 220)
FIGURE_RED = (200, 30, 30)
LOGO_GREEN = (20, 180, 60)


def _layers(d, logo=True):
    """A tiny launcher art folder: a flat sky, a red block figure, a green
    block logo, each opaque inside its own bounds."""
    Image.new("RGB", (64, 36), SKY_BLUE).save(d / "sky.jpg", quality=95)
    Image.new("RGBA", (20, 60), FIGURE_RED + (255,)).save(d / "figure.png")
    if logo:
        Image.new("RGBA", (30, 30), LOGO_GREEN + (255,)).save(d / "logo.png")
    return d


def _near(px, colour, tol=24):
    return all(abs(a - b) <= tol for a, b in zip(px[:3], colour))


def test_launcher_dirs_prefers_payload():
    dirs = gui_art.launcher_dirs()
    assert dirs == [cli.default_payload_dir() / "launcher", LAUNCHER]


def test_layer_is_rgba_at_the_requested_size(tmp_path):
    _layers(tmp_path)
    img = gui_art.layer("figure", (10, 30), dirs=[tmp_path])
    assert img.mode == "RGBA" and img.size == (10, 30)


def test_layer_is_none_when_missing_or_broken(tmp_path):
    assert gui_art.layer("figure", (10, 30), dirs=[tmp_path]) is None
    (tmp_path / "figure.png").write_bytes(b"not a png")
    assert gui_art.layer("figure", (10, 30), dirs=[tmp_path]) is None


def test_scene_has_the_requested_size_and_falls_back(tmp_path):
    img = gui_art.scene((320, 180), "big", dirs=[tmp_path])
    assert img.size == (320, 180)
    assert _same(img, gui_art.gradient((320, 180)))
    # the figure and logo alone do not make a scene: no sky, the gradient
    Image.new("RGBA", (20, 60), FIGURE_RED + (255,)).save(tmp_path / "figure.png")
    assert _same(gui_art.scene((320, 180), "none", dirs=[tmp_path]),
                 gui_art.gradient((320, 180)))


def test_scene_places_the_figure_and_the_logo(tmp_path):
    """mockups.html: the logo at left 9%, top 9%, 58% high; the figure 96%
    high, standing on the bottom edge, 7% in from the right."""
    _layers(tmp_path)
    w, h = 1000, 600
    big = gui_art.scene((w, h), "big", dirs=[tmp_path])
    none = gui_art.scene((w, h), "none", dirs=[tmp_path])
    assert big.size == none.size == (w, h) and big.mode == "RGB"
    fig_w = round(20 * 0.96 * h / 60)
    fig_x = w - round(w * 0.07) - fig_w
    for img in (big, none):
        assert _near(img.getpixel((fig_x + fig_w // 2, h - 2)), FIGURE_RED)
        assert _near(img.getpixel((fig_x + fig_w // 2, round(h * 0.06))), FIGURE_RED)
        assert _near(img.getpixel((fig_x + fig_w // 2, round(h * 0.02))), SKY_BLUE)
        assert _near(img.getpixel((w - 5, h // 2)), SKY_BLUE)
    logo_px = (round(w * 0.09) + 5, round(h * 0.09) + 5)
    assert _near(big.getpixel(logo_px), LOGO_GREEN)
    assert _near(big.getpixel((round(w * 0.09) + 5, round(h * 0.72))), SKY_BLUE)
    assert _near(none.getpixel(logo_px), SKY_BLUE)


def test_scene_without_a_logo_file_still_draws(tmp_path):
    _layers(tmp_path, logo=False)
    img = gui_art.scene((400, 225), "big", dirs=[tmp_path])
    assert _near(img.getpixel((40, 25)), SKY_BLUE)


def test_scene_refuses_an_unknown_logo(tmp_path):
    with pytest.raises(ValueError):
        gui_art.scene((40, 20), "small", dirs=[tmp_path])


def test_frosted_rounds_and_whitens():
    src = Image.new("RGB", (200, 120), (20, 60, 140))
    out = gui_art.frosted(src, (20, 10, 180, 110), 16)
    assert out.mode == "RGBA" and out.size == (160, 100)
    assert out.getpixel((0, 0))[3] == 0
    assert out.getpixel((159, 99))[3] == 0
    centre = out.getpixel((80, 50))
    assert centre[3] == 255
    assert sum(centre[:3]) > sum(src.getpixel((100, 60)))
    # white=0.62 toward white, so the flat source lands at a known colour
    assert all(abs(c - round(s + (255 - s) * 0.62)) <= 2
               for c, s in zip(centre[:3], (20, 60, 140)))


def test_frosted_blurs_and_has_no_dark_edge():
    """The blur reads past the box, so a flat source stays flat to the edge
    rather than darkening where the crop ends."""
    src = Image.new("RGB", (100, 100), (255, 255, 255))
    src.paste((0, 0, 0), (0, 0, 50, 100))
    out = gui_art.frosted(src, (30, 20, 70, 80), 0, white=0.0)
    left, right = out.getpixel((19, 30)), out.getpixel((21, 30))
    assert 0 < left[0] < right[0] < 255          # blurred across the edge
    flat = gui_art.frosted(Image.new("RGB", (60, 60), (100, 100, 100)),
                           (0, 0, 60, 60), 0, white=0.0)
    assert flat.getpixel((0, 0))[:3] == (100, 100, 100)


def test_loading_scene_prefers_the_full_colour_jpg(tmp_path):
    jpg_dir, tga_dir, empty = (tmp_path / n for n in ("jpg", "tga", "none"))
    for d in (jpg_dir, tga_dir, empty):
        d.mkdir()
    Image.new("RGB", (32, 18), (250, 200, 0)).save(jpg_dir / "loading_3.jpg")
    Image.new("RGB", (32, 18), (0, 200, 0)).save(tga_dir / "loading_3.tga")
    img = gui_art.loading_scene(2, (64, 36), dirs=[jpg_dir], tga_dirs=[tga_dir])
    assert img.size == (64, 36) and _near(img.getpixel((5, 5)), (250, 200, 0))
    img = gui_art.loading_scene(2, (64, 36), dirs=[empty], tga_dirs=[tga_dir])
    assert _near(img.getpixel((5, 5)), (0, 200, 0))
    img = gui_art.loading_scene(2, (64, 36), dirs=[empty], tga_dirs=[empty])
    assert _same(img, gui_art.gradient((64, 36)))


@pytest.mark.skipif(not (LAUNCHER / "sky.jpg").is_file(), reason="no launcher art")
def test_the_committed_launcher_art():
    assert Image.open(LAUNCHER / "sky.jpg").size == (2240, 1260)
    for name in ("figure", "logo", "logomark"):
        assert Image.open(LAUNCHER / f"{name}.png").mode == "RGBA", name
    assert Image.open(LAUNCHER / "logomark.png").size == (128, 128)
    for k in range(6):
        assert (LAUNCHER / f"loading_{k + 1}.jpg").is_file()
    img = gui_art.scene((1120, 630), "big", dirs=[LAUNCHER])
    assert img.size == (1120, 630)
    assert not _same(img, gui_art.gradient((1120, 630)))


def test_the_tile_icons():
    """The first-start tiles' folder and disc, drawn (Tk has no colour
    emoji): RGBA at the asked size, opaque in the middle, clear in a
    corner, amber and lavender."""
    for name, hue in (("folder", (250, 190, 60)), ("disc", (214, 204, 236))):
        img = gui_art.icon(name, 36)
        assert img.mode == "RGBA" and img.size == (36, 36)
        assert img.getpixel((0, 0))[3] == 0
        r, g, b, a = img.getpixel((10, 20) if name == "folder" else (9, 18))
        assert a == 255
        assert max(abs(c - h) for c, h in zip((r, g, b), hue)) < 60
    with pytest.raises(ValueError):
        gui_art.icon("cd", 36)
