"""patch_image: the patcher as a function on bytes (the in-memory entry point
the patch-file builder uses), and steps.patch_kwargs, the install's arguments
as keyword arguments."""
import hashlib

import pytest

from paths import GAME_ROOT, PRISTINE_EXE, have_game

import patch_beachlife as pb
from installer import steps

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")

SHIPPING_MD5 = "05a5f775ce4ef57e2e71a3966419bf41"
SEA_LO, SEA_HI = 0x18B000, 0x18B660


@pytest.fixture(scope="module")
def pristine():
    return PRISTINE_EXE.read_bytes()


@pytest.fixture(scope="module")
def shipping(pristine):
    """The shipping build, the sea chosen from the maps (about 25 s)."""
    return pb.patch_image(pristine, **steps.patch_kwargs(True, True),
                          maps_root=str(GAME_ROOT))


def test_patch_kwargs_pins_the_four_variants():
    base = {
        "targets": {0: (1280, 720), 1: (1366, 768), 2: (1920, 1080),
                    3: (2560, 1440)},
        "zoom_fix": 0, "camera_fix": True,
        "frontend": (1920, 1080), "loading_bar": (1920, 1080),
        "loading_screens": 6, "photo_mode": True,
        "credits_font": (5, 6, 21),
        "wide_zoom": True, "hud_scale": True, "fast_render": True,
    }
    for cursors in (False, True):
        for controls in (False, True):
            assert steps.patch_kwargs(cursors, controls) == {
                **base, "cursors": 48 if cursors else None,
                "controls": controls}


@needs_game
def test_the_shipping_build_has_the_shipping_md5(shipping):
    assert hashlib.md5(shipping).hexdigest() == SHIPPING_MD5


@needs_game
def test_a_zero_sea_differs_only_in_the_sea_slot(pristine, shipping):
    zero = pb.patch_image(pristine, **steps.patch_kwargs(True, True),
                          sea=(bytes(0x600), bytes(96)))
    assert len(zero) == len(shipping)
    diff = [i for i in range(len(zero)) if zero[i] != shipping[i]]
    assert diff and SEA_LO <= diff[0] and diff[-1] < SEA_HI


@needs_game
def test_a_changed_byte_is_refused_unless_the_check_is_off(pristine):
    bad = bytearray(pristine)
    bad[0x5000] ^= 1
    kw = dict(**steps.patch_kwargs(False, False), sea=(bytes(0x600), bytes(96)))
    with pytest.raises(ValueError, match="expected pristine"):
        pb.patch_image(bytes(bad), **kw)
    assert pb.patch_image(bytes(bad), check_md5=False, **kw)


@needs_game
def test_a_dummy_section_moves_the_three_sections(pristine):
    kw = dict(**steps.patch_kwargs(True, True), sea=(bytes(0x600), bytes(96)))
    plain = pb.patch_image(pristine, **kw)
    dummy = bytearray(pristine)
    pb.add_section(dummy, b".dummy", 0x10000)
    moved = pb.patch_image(bytes(dummy), check_md5=False, **kw)

    def sections(img):
        import struct
        pe = struct.unpack_from("<I", img, 0x3C)[0]
        n = struct.unpack_from("<H", img, pe + 6)[0]
        t = pe + 24 + struct.unpack_from("<H", img, pe + 20)[0]
        return {bytes(img[t + 40 * i:t + 40 * i + 8]).rstrip(b"\0"):
                struct.unpack_from("<II", img, t + 40 * i + 12) for i in range(n)}

    a, b = sections(plain), sections(moved)
    assert b[b".dummy"][0] == 0x0060E000 - 0x400000   # RVA
    for name in (b".wzoom", b".hudsc", b".fastr"):
        assert b[name][0] == a[name][0] + 0x10000      # RVA
    assert len(moved) == len(plain) + 0x10000


@needs_game
def test_patch_on_files_writes_what_patch_image_returns(tmp_path, shipping):
    dst = tmp_path / "BeachLife.exe"
    kw = steps.patch_kwargs(True, True)
    assert pb.patch(str(PRISTINE_EXE), str(dst), **kw)
    assert dst.read_bytes() == shipping


@needs_game
def test_patch_prints_the_refusal_and_returns_false(tmp_path, pristine, capsys):
    src = tmp_path / "x.exe"
    src.write_bytes(pristine[:-1] + b"\x01")
    assert pb.patch(str(src), str(tmp_path / "o.exe"),
                    steps.patch_kwargs(False, False)["targets"]) is False
    out = capsys.readouterr().out
    assert "expected pristine" in out and "Patch from the untouched" in out
