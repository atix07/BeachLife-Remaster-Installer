"""biz.py: the scenario map archive (scenarioN.biz) decoder.

Layout: u32 offset[1024] at 0, u32 size[1024] at 4096, index by*32+bx; each
block is one RefPack stream that decodes to 128x128 RGB565 then 128x128 u16
depth (65536 bytes).
"""
import struct

import pytest

from paths import GAME_ROOT, have_game

import biz

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")


def map_path(n):
    return GAME_ROOT / "Data" / "Scenario" / f"Scenario{n}" / f"scenario{n}.biz"


@needs_game
@pytest.mark.slow
def test_every_block_of_every_map_decodes():
    for n in range(1, 13):
        data = biz.load(map_path(n))
        for by in range(biz.BLOCKS):
            for bx in range(biz.BLOCKS):
                rgb, depth = biz.decode_block(data, bx, by)
                assert rgb.shape == (128, 128, 3), (n, bx, by)
                assert depth.shape == (128, 128), (n, bx, by)


@needs_game
def test_scenario1_corner_is_sea():
    rgb = biz.decode_block(biz.load(map_path(1)), 0, 0)[0]
    blue = (rgb[..., 2].astype(int) > rgb[..., 0].astype(int) + 20).mean()
    assert blue > 0.99


def _archive_with_one_block(stream):
    """A 1024-entry archive whose every entry points at `stream`."""
    head = bytearray(8192)
    for i in range(1024):
        struct.pack_into("<I", head, i * 4, 8192)
        struct.pack_into("<I", head, 4096 + i * 4, len(stream))
    return bytes(head) + stream


def test_bad_header_raises():
    data = _archive_with_one_block(b"\x00\x00\x01\x00\x00\xfc")
    with pytest.raises(ValueError):
        biz.decode_block(data, 0, 0)


def test_wrong_decoded_size_raises():
    # valid header claiming 65536 bytes, then an immediate stop: 0 bytes out
    data = _archive_with_one_block(b"\x10\xfb\x01\x00\x00\xfc")
    with pytest.raises(ValueError):
        biz.decode_block(data, 0, 0)


def test_table_entry_out_of_range_raises():
    head = bytearray(8192)
    struct.pack_into("<I", head, 0, 999_999)          # offset past the end
    struct.pack_into("<I", head, 4096, 10)
    with pytest.raises(ValueError):
        biz.decode_block(bytes(head), 0, 0)
