"""sea_fill.py: which in-map sea block fills each row past each side edge."""
import functools
import re
import struct

import pytest

from paths import GAME_ROOT, have_game

import biz
import sea_fill

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")


def map_path(n):
    return GAME_ROOT / "Data" / "Scenario" / f"Scenario{n}" / f"scenario{n}.biz"


@functools.lru_cache(maxsize=None)
def rows_of(n):
    return sea_fill.choose(map_path(n))


@needs_game
@pytest.mark.slow
def test_every_choice_is_sea_or_the_edge_itself():
    for n in range(1, 13):
        data = biz.load(map_path(n))
        rows = rows_of(n)
        assert len(rows) == 32
        for by, (left, right) in enumerate(rows):
            for idx, edge in ((left, 0), (right, 31)):
                rgb = biz.decode_block(data, idx % 32, idx // 32)[0]
                if idx == by * 32 + edge:
                    continue                  # the row's own edge block: any terrain
                assert sea_fill.sea_fraction(rgb) >= sea_fill.SEA_MIN, (n, idx)


@needs_game
def test_sea_edged_map_uses_its_edge():
    for by, (left, right) in enumerate(rows_of(1)):
        assert (left % 32, left // 32) == (0, by)
        assert (right % 32, right // 32) == (31, by)


@needs_game
def test_a_land_edge_continues_as_land():
    """A row whose edge block is mostly land reuses that block -- the exe
    mirrors it, so the coast carries on past the edge instead of meeting sea.
    Scenario 11's whole left edge is land."""
    for by, (left, _) in enumerate(rows_of(11)):
        assert left == by * 32 + 0, by


@needs_game
def test_a_beach_edge_still_moves_inward_to_open_water():
    """Mostly water but not open sea (beach, shallows): still the nearest
    open-water block, as before -- island maps are unchanged."""
    data = biz.load(map_path(11))
    moved = 0
    for by, (_, right) in enumerate(rows_of(11)):
        f = sea_fill.sea_fraction(biz.decode_block(data, 31, by)[0])
        if sea_fill.LAND_EDGE_MAX <= f < sea_fill.SEA_MIN:
            assert right != by * 32 + 31, by
            moved += 1
    assert moved > 0


def test_sea_fraction_counts_blue_pixels():
    import numpy as np
    rgb = np.zeros((128, 128, 3), np.uint8)
    rgb[:64, :, 2] = 200                  # top half blue, bottom half black
    assert sea_fill.sea_fraction(rgb) == 0.5


def test_table_layout():
    t = {k: [(i, 1000 + i) for i in range(32)] for k in sea_fill.MAP_KEYS}
    t["scenario1.biz"] = [(7, 9)] + [(0, 0)] * 31
    blob = sea_fill.table_bytes(t)
    assert len(blob) == 1536
    assert struct.unpack_from("<HH", blob, 0) == (7, 9)
    assert struct.unpack_from("<HH", blob, 128 + 4 * 3) == (3, 1003)   # scenario2 row 3


def test_table_requires_every_map():
    with pytest.raises(KeyError):
        sea_fill.table_bytes({"scenario1.biz": [(0, 0)] * 32})


@needs_game
def test_keys_cover_sandbox():
    pis = sorted((GAME_ROOT / "Data" / "Scenario").glob("*/*.pis"))
    assert len(pis) >= 24
    for p in pis:
        m = re.search(rb"WORLD_MAPFILENAME\W+([^\"\s]+)", p.read_bytes(), re.I)
        assert m, p
        name = m.group(1).decode().replace("\\", "/").split("/")[-1].lower()
        assert name in sea_fill.MAP_KEYS, (p, name)


@needs_game
def test_key_bytes_fingerprint_each_map():
    """size[0] and size[1023] of each map's block table, MAP_KEYS order: what
    the patched exe compares against the loaded .biz reader's size table."""
    keys = sea_fill.key_bytes(str(GAME_ROOT))
    assert len(keys) == 12 * 8
    pairs = [struct.unpack_from("<II", keys, n * 8) for n in range(12)]
    assert len(set(pairs)) == 12                       # unique per map
    for n, pair in enumerate(pairs, 1):
        raw = map_path(n).read_bytes()
        assert pair == struct.unpack_from("<I", raw, 4096)[0:1] + \
            struct.unpack_from("<I", raw, 4096 + 1023 * 4)[0:1]
