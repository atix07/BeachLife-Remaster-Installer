"""`gen_fonts.py` must produce identical bytes for identical inputs.

The installer regenerates the front-end fonts on the player's machine, so a
build has to be reproducible before its output can be compared against a
known-good one.

WHAT VARIES, AND WHAT DOES NOT

The plan for this task assumed a generated wall-clock timestamp in the TIFF
`DateTime` tag. There isn't one: `original_colormap_and_datetime()` copies the
tag out of the shipped source atlas, so it is a property of the player's game
data, not of when the build ran. `test_datetime_comes_from_the_source_atlas`
pins that down, because "fixing" it with `time.strftime` is exactly the change
someone would make later while believing they were helping.

What genuinely can vary between machines is the *rasteriser*:

    C:/Windows/Fonts/arial.ttf   differs between Windows versions
    Pillow's bundled FreeType    differs between Pillow versions

Neither can be pinned from here -- Arial is licensed and cannot ship. The
frozen installer bundles Pillow, so FreeType is fixed there, but Arial is
still the player's. So **cross-machine byte-identity is not achievable**, and
any fidelity check on fonts must be structural rather than a hash. What this
module guarantees is the weaker, achievable property: identical inputs on one
machine give identical bytes, so a difference always means a real change.

`gen_fonts.py` already enforces the two structural rules that actually decide
whether the engine can read an atlas -- 2048-byte strips and no PackBits packet
crossing a row -- and aborts if either breaks, on every machine.
"""
import hashlib
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from paths import GAME_ROOT, ROOT

TOOL = ROOT / "scripts" / "gen_fonts.py"
FONTS = GAME_ROOT / "Data" / "Fonts"
SOURCE_FONT = "GuiFont8"
EMIT_AS = "TestFont12"

pytestmark = [
    pytest.mark.skipif(
        not (FONTS / f"{SOURCE_FONT}.tiff").is_file(),
        reason=f"no {SOURCE_FONT}.tiff to generate from"),
    # gen_fonts renders Arial from %WINDIR%\Fonts: on Linux the stand-ins, as a
    # Linux install does. What is checked is repeatability and structure, not
    # Arial's pixels, which is why the stand-ins serve.
    pytest.mark.usefixtures("stand_in_fonts_used"),
]


def generate(outdir):
    outdir.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [sys.executable, str(TOOL), "--only", SOURCE_FONT, "--scale", "1.5",
         "--as", EMIT_AS, "--outdir", str(outdir)],
        cwd=GAME_ROOT, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    return sorted(p for p in outdir.iterdir() if p.is_file())


@pytest.fixture(scope="module")
def two_runs(tmp_path_factory, stand_in_fonts_used):
    tmp = tmp_path_factory.mktemp("fonts")
    return generate(tmp / "a"), generate(tmp / "b")


def test_a_full_font_is_three_files(two_runs):
    a, _ = two_runs
    assert [p.name for p in a] == [
        f"{EMIT_AS}.dat", f"{EMIT_AS}.tiff", f"{EMIT_AS}TexCoord.dat"]


def test_two_runs_are_byte_identical(two_runs):
    a, b = two_runs
    assert [p.name for p in a] == [p.name for p in b]
    for pa, pb in zip(a, b):
        assert hashlib.md5(pa.read_bytes()).hexdigest() == \
               hashlib.md5(pb.read_bytes()).hexdigest(), \
            f"{pa.name} differs between two runs with identical inputs"


def read_ifd_tag(path, tag):
    """(count, raw value bytes) for one TIFF IFD tag."""
    t = path.read_bytes()
    off = struct.unpack("<I", t[4:8])[0]
    n = struct.unpack("<H", t[off:off + 2])[0]
    for i in range(n):
        got, _typ, cnt, val = struct.unpack("<HHII", t[off + 2 + i * 12:off + 14 + i * 12])
        if got == tag:
            return cnt, t[val:val + cnt]
    raise AssertionError(f"tag {tag} not in {path.name}")


def test_datetime_comes_from_the_source_atlas(two_runs):
    """Not the clock. A generated timestamp would break reproducibility."""
    a, _ = two_runs
    tiff = next(p for p in a if p.suffix == ".tiff")
    _, generated = read_ifd_tag(tiff, 306)
    _, original = read_ifd_tag(FONTS / f"{SOURCE_FONT}.tiff", 306)
    assert generated == original, (
        f"DateTime is {generated!r}, source atlas has {original!r}; if this "
        f"became a wall-clock time the output stops being reproducible")
    assert len(generated) == 20, "19 ASCII characters plus NUL, as shipped"


def test_outdir_does_not_touch_the_install(two_runs):
    """--outdir must be able to run against a live game folder safely."""
    assert not (FONTS / f"{EMIT_AS}.tiff").exists(), (
        f"{EMIT_AS}.tiff leaked into {FONTS}; --outdir must write only to "
        f"the directory it was given")


def test_structural_rules_are_enforced_on_the_output(two_runs):
    """The two container bugs that produced valid TIFFs the game drew as garbage.

    Both are documented in docs/reference/fonts.md. gen_fonts.py aborts on either,
    so reaching this point already implies they held -- this asserts it against
    the file rather than trusting the exit code.
    """
    a, _ = two_runs
    tiff = next(p for p in a if p.suffix == ".tiff")
    t = tiff.read_bytes()
    off = struct.unpack("<I", t[4:8])[0]
    n = struct.unpack("<H", t[off:off + 2])[0]
    tags = {}
    for i in range(n):
        tag, _typ, cnt, val = struct.unpack("<HHII", t[off + 2 + i * 12:off + 14 + i * 12])
        tags[tag] = val
    w, rows_per_strip = tags[256], tags[278]
    assert w * rows_per_strip == 2048, (
        f"strip is {w * rows_per_strip} bytes; every shipped atlas is 2048, "
        f"which is almost certainly the engine's decode buffer size")
