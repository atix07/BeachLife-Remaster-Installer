"""The scenario photo generator must reproduce the shipped 346x200 set.

"Reproduce" here means *through the sprite palette*, not byte-for-byte. The
shipped set was made by hand with a different Pillow build, and the output is
quantised onto a 256-colour palette at import anyway -- so the meaningful
question is whether the same palette indices come out the other end, not
whether two PNGs hash alike.

One shipped frame is deliberately NOT reproduced. Frame 0 was resized in `P`
mode, where Pillow silently ignores the filter argument and does NEAREST, so
it shipped visibly blocky next to the other eleven. The generator fixes it,
and `test_frame0_is_no_longer_a_nearest_neighbour_upscale` is what stops that
bug coming back.
"""

import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from paths import GAME_ROOT, ROOT

TOOL = ROOT / "scripts" / "make_scenario_pics.py"
SRC = GAME_ROOT / "modding" / "scenario_pics"
# The hand-made set, kept as the reference this generator is measured against.
# modding/scenario_pics_big/ is now the generator's own output, so comparing
# against it would be circular.
SHIPPED = GAME_ROOT / "modding" / "attic" / "scenario_pics_handmade"
SPRITE = "ui3_fe_is_pics_large"
OUT_SIZE = (346, 200)

# Frames the shipped set got right, and the one it did not.
GOOD_FRAMES = list(range(1, 12))
NEAREST_FRAME = 0

# Mean per-pixel RGB error through the sprite palette, over opaque pixels.
# Measured at 0.57-0.67 for every good frame; the palette's own quantisation
# error on this art is ~1.7 (docs/reference/scenario-select.md), so this is well
# inside the noise the import introduces regardless.
MAX_MEAN_DRGB = 1.0
MAX_ALPHA_PIXELS_DIFFERING = 8

pytestmark = pytest.mark.skipif(
    not SRC.is_dir() or not any(SRC.glob("*.png")),
    reason=f"no exported originals in {SRC}")


def frame_file(frame):
    return f"{SPRITE}__UI3_fe_is_pics_large__c0_f{frame}.png"


def run(*args):
    res = subprocess.run([sys.executable, str(TOOL), *args],
                         cwd=GAME_ROOT, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    return res.stdout


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    out = tmp_path_factory.mktemp("pics")
    run("--outdir", str(out))
    return out


def test_check_reports_the_shipped_geometry():
    out = run("--check")
    assert "206x119" in out and "346x200" in out
    assert "shared by all frames" in out


def test_check_derives_the_target_size_rather_than_hardcoding_it():
    """The size follows from the documented 1.6814x scenarioscreen factor."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("make_scenario_pics", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert (round(mod.SRC_SIZE[0] * mod.SCALE),
            round(mod.SRC_SIZE[1] * mod.SCALE)) == OUT_SIZE == mod.OUT_SIZE


def test_generates_every_source_at_the_target_size(generated):
    produced = sorted(p.name for p in generated.glob("*.png"))
    expected = sorted(p.name for p in SRC.glob("*.png"))
    assert produced == expected

    for name in produced:
        im = Image.open(generated / name)
        assert im.size == OUT_SIZE, f"{name} is {im.size}"
        assert im.mode == "RGBA", f"{name} is {im.mode}, alpha must survive"


def test_alpha_stays_binary(generated):
    """blsprite re-keys index 0 below alpha 128, so a soft edge is thrown away."""
    for path in generated.glob("*.png"):
        levels = np.unique(np.array(Image.open(path))[..., 3])
        assert set(levels.tolist()) <= {0, 255}, (
            f"{path.name} has soft alpha {levels[:8]}; it would erode at import")


def test_no_magenta_bled_into_the_edge(generated):
    """Index 0's palette entry is magenta; resampling through it stains the border."""
    for path in generated.glob("*.png"):
        a = np.array(Image.open(path)).astype(int)
        opaque = a[..., 3] == 255
        rgb = a[..., :3][opaque]
        magenta = (rgb[:, 0] > 200) & (rgb[:, 1] < 60) & (rgb[:, 2] > 200)
        assert magenta.sum() == 0, (
            f"{path.name}: {magenta.sum()} opaque pixels are the magenta key")


# --- fidelity against the shipped set -------------------------------------

pal_available = (GAME_ROOT / "Data" / "Sprites" / "BLSprite.hdr").is_file()


def palette_indices(path, pal):
    import blsprite
    return np.frombuffer(
        blsprite._to_indices(Image.open(path), pal, *OUT_SIZE, Image), np.uint8)


@pytest.fixture(scope="module")
def sprite_palette():
    """Explicit paths, so the test does not depend on the current directory."""
    import blsprite
    ar = blsprite.Archive(
        hdr=str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.hdr"),
        dat=str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.dat"))
    return ar.find(SPRITE).palettes[0]


@pytest.mark.skipif(not pal_available, reason="no sprite archive to read the palette from")
@pytest.mark.parametrize("frame", GOOD_FRAMES)
def test_reproduces_the_correctly_made_shipped_frames(frame, generated, sprite_palette):
    pal = np.frombuffer(sprite_palette, np.uint8).reshape(256, 3).astype(int)
    a = palette_indices(SHIPPED / frame_file(frame), sprite_palette)
    b = palette_indices(generated / frame_file(frame), sprite_palette)

    alpha_diff = int(((a == 0) != (b == 0)).sum())
    assert alpha_diff <= MAX_ALPHA_PIXELS_DIFFERING, (
        f"f{frame}: silhouette moved by {alpha_diff} pixels")

    opaque = (a != 0) & (b != 0)
    mean = np.abs(pal[a] - pal[b]).max(axis=1)[opaque].mean()
    assert mean <= MAX_MEAN_DRGB, f"f{frame}: mean colour error {mean:.3f}/255"


@pytest.mark.skipif(not pal_available, reason="no sprite archive to read the palette from")
def test_frame0_is_no_longer_a_nearest_neighbour_upscale(generated, sprite_palette):
    """The shipped f0 was resized in P mode, which silently means NEAREST.

    A 1.68x nearest upscale duplicates roughly half of all columns. Properly
    resampled art duplicates almost none. Measured: shipped f0 56%, the other
    eleven ~18%, this generator 3%.
    """
    def duplicate_column_rate(path):
        arr = np.array(Image.open(path).convert("RGB")).astype(int)
        return float((np.abs(np.diff(arr, axis=1)).max(axis=2) == 0).mean())

    shipped = duplicate_column_rate(SHIPPED / frame_file(NEAREST_FRAME))
    ours = duplicate_column_rate(generated / frame_file(NEAREST_FRAME))
    good = duplicate_column_rate(SHIPPED / frame_file(GOOD_FRAMES[0]))

    assert shipped > 0.40, (
        "the shipped f0 is no longer the blocky one -- if it has been "
        "regenerated, this test and its comment are out of date")
    assert ours < good, (
        f"generated f0 duplicates {ours:.1%} of columns against {good:.1%} for a "
        f"correctly-made frame; it looks like a nearest-neighbour upscale again")
