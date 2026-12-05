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


def block_of(n, idx):
    return biz.decode_block(biz.load(map_path(n)), idx % 32, idx // 32)[0]


@functools.lru_cache(maxsize=None)
def kinds_of(n):
    """(left, right) row kinds of map n, True = sea, as choose() decides them."""
    data = biz.load(map_path(n))
    return tuple(sea_fill.row_kinds([sea_fill.sea_fraction(biz.decode_block(data, edge, by)[0])
                                     for by in range(32)])
                 for edge in (0, 31))


@needs_game
@pytest.mark.slow
def test_every_choice_is_open_sea_or_plain_land_as_its_row_needs():
    for n in range(1, 13):
        rows = rows_of(n)
        assert len(rows) == 32
        for side in (0, 1):
            for by, kind in enumerate(kinds_of(n)[side]):
                f = sea_fill.sea_fraction(block_of(n, rows[by][side]))
                if kind:
                    assert f >= sea_fill.SEA_MIN, (n, side, by, f)
                else:
                    assert f <= sea_fill.LAND_MAX, (n, side, by, f)


@needs_game
@pytest.mark.slow
def test_the_fill_runs_on_from_row_to_row():
    """The mismatched-water fix: a row's block is, nearly always, the block
    just BELOW the previous row's in the map, so the fill is one continuous
    strip of real map instead of 32 unrelated tiles. Jumps are allowed where
    the edge turns from sea to land, and a few elsewhere."""
    jumps = same = 0
    for n in range(1, 13):
        rows = rows_of(n)
        for side in (0, 1):
            kinds = kinds_of(n)[side]
            for by in range(31):
                if kinds[by] != kinds[by + 1]:
                    continue
                if rows[by + 1][side] == rows[by][side] + 32:
                    same += 1
                else:
                    jumps += 1
    assert jumps <= 0.1 * (jumps + same), (jumps, same)


@needs_game
def test_a_sea_edge_gets_a_continuous_sea_strip():
    """Scenario 11's right edge is all sea. Chosen row by row it changed
    block 27 times in 31 rows -- the stripes. Now it is a strip of real map
    with at most two joins."""
    right = [r for _, r in rows_of(11)]
    assert sum(b != a + 32 for a, b in zip(right, right[1:])) <= 2, right


@needs_game
def test_a_land_edge_gets_plain_land():
    """Scenario 11's whole left edge is land, and its top rows are a road and
    rocks. The fill is land, and calmer than the edge it replaces -- mirrored
    rocks and roads were the kaleidoscope."""
    left = [l for l, _ in rows_of(11)]
    assert not any(kinds_of(11)[0])
    for by, idx in enumerate(left):
        assert sea_fill.sea_fraction(block_of(11, idx)) <= sea_fill.LAND_MAX, by
    calm = [sea_fill.busyness(block_of(11, idx)) for idx in left[:4]]
    edge = [sea_fill.busyness(block_of(11, by * 32)) for by in range(4)]
    assert sum(calm) < 0.5 * sum(edge), (calm, edge)


@needs_game
def test_a_lone_rock_on_a_sea_edge_stays_sea():
    """Scenario 7's bottom-left corner block and scenario 9's row 30 are rock
    on an otherwise sea edge: too short a run to be a coast, so sea."""
    assert all(kinds_of(7)[0])
    assert all(kinds_of(9)[0])
    assert sea_fill.sea_fraction(block_of(7, rows_of(7)[31][0])) >= sea_fill.SEA_MIN


def test_dark_weedy_water_is_water():
    """The deep water's dark weed patches are barely bluer than red, (57, 85,
    72); land never is (grass, sand, rock, road all have blue <= red)."""
    import numpy as np
    rgb = np.zeros((128, 128, 3), np.uint8)
    rgb[:32] = (57, 85, 72)              # dark weedy water
    rgb[32:64] = (49, 100, 90)           # open water
    rgb[64:96] = (90, 110, 50)           # grass
    rgb[96:] = (90, 90, 90)              # grey rock
    assert sea_fill.sea_fraction(rgb) == 0.5


def test_short_land_runs_count_as_sea():
    s, l = 0.9, 0.1
    assert sea_fill.row_kinds([s] * 30 + [l, l]) == [True] * 32
    assert sea_fill.row_kinds([s] * 10 + [l] * 3 + [s] * 19) == \
        [True] * 10 + [False] * 3 + [True] * 19
    assert sea_fill.row_kinds([l] * 32) == [False] * 32
    assert sea_fill.row_kinds([s, l, s] + [s] * 29) == [True] * 32


def test_best_path_prefers_continuity_to_greed():
    """Three rows, three candidates. Candidate 0 is cheapest in rows 0 and 2
    but leaving it and coming back costs two jumps; staying on 1 is cheaper."""
    import numpy as np
    unary = np.array([[0.0, 1.0, 9.0],
                      [9.0, 1.0, 9.0],
                      [0.0, 1.0, 9.0]])
    pair = np.full((3, 3), 5.0)
    np.fill_diagonal(pair, 0.0)
    assert sea_fill.best_path(unary, pair) == [1, 1, 1]
    pair[:] = 0.0
    assert sea_fill.best_path(unary, pair) == [0, 1, 0]


def test_best_path_skips_forbidden_candidates():
    import numpy as np
    inf = float("inf")
    unary = np.array([[inf, 2.0], [0.0, inf]])
    assert sea_fill.best_path(unary, np.zeros((2, 2))) == [1, 0]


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


@needs_game
@pytest.mark.slow
def test_the_stock_table_is_what_choose_gives():
    """build_table() ships the twelve stock maps' choices precomputed (a full
    decode is ~5 s a map at install). They must be what choose() gives now."""
    for n, key in enumerate(sea_fill.MAP_KEYS, 1):
        assert sea_fill.stock_rows(str(GAME_ROOT), key) == rows_of(n), key


@needs_game
def test_build_table_uses_the_stock_rows_without_decoding(monkeypatch):
    def no(*a, **k):
        raise AssertionError("decoded a stock map")
    monkeypatch.setattr(sea_fill, "choose", no)
    sea_fill._build_table.cache_clear()
    try:
        assert len(sea_fill.build_table(str(GAME_ROOT))) == sea_fill.TABLE_LEN
    finally:
        sea_fill._build_table.cache_clear()


def test_a_modded_map_is_computed(tmp_path, monkeypatch):
    """A map whose fingerprint is not a stock one goes through choose()."""
    monkeypatch.setattr(sea_fill, "map_fingerprint", lambda root, key: (1, 2))
    monkeypatch.setattr(sea_fill, "choose", lambda path: [(5, 6)] * 32)
    assert sea_fill.stock_rows(str(tmp_path), "scenario1.biz") is None
    assert sea_fill.rows_for(str(tmp_path), "scenario1.biz") == [(5, 6)] * 32
