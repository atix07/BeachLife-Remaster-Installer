"""Choose the sea blocks drawn past the map's side edges at zoom level 2.

At 2560x1440 the furthest zoom shows 5120 world units of a 4096-unit map. The
patched exe (`patch_beachlife.py --wide-zoom`) centres the map and fills each
block column outside it with a real sea block from the same map. This decides
WHICH block, from the player's own `scenarioN.biz`, so the fill matches the
water at that edge:

    for each block row, left  = the in-map block nearest the LEFT edge that
                                is at least SEA_MIN sea
                        right = the same, nearest the RIGHT edge
    no such block in the row -> the map's most uniform all-sea block
    the edge block is LAND   -> that edge block itself (under LAND_EDGE_MAX
                                sea): the exe mirrors it, so the coast carries
                                on past the edge instead of meeting sea

Chosen from the PIXELS, not from `scenarioNgrid.dat`: that grid is in
isometric world coordinates and does not line up with the screen-space blocks.

    python installer/scripts/sea_fill.py --check      (from the game root)
"""
import argparse
import functools
import os
import struct
import sys

import numpy as np

import biz

SEA_MIN = 0.99
LAND_EDGE_MAX = 0.5          # an edge block with less sea than this is land
MAP_KEYS = [f"scenario{n}.biz" for n in range(1, 13)]
TABLE_LEN = len(MAP_KEYS) * biz.BLOCKS * 4          # 1536


def sea_fraction(rgb: np.ndarray) -> float:
    """Share of pixels that read as water: blue clearly above red."""
    return float((rgb[..., 2].astype(int) > rgb[..., 0].astype(int) + 20).mean())


def choose(biz_path) -> list[tuple[int, int]]:
    """32 rows of (left_index, right_index), each index by*32 + bx."""
    data = biz.load(biz_path)
    cache = {}

    def block(bx, by):
        if (bx, by) not in cache:
            cache[(bx, by)] = biz.decode_block(data, bx, by)[0]
        return cache[(bx, by)]

    def is_sea(bx, by):
        return sea_fraction(block(bx, by)) >= SEA_MIN

    fallback = None

    def best_all_sea():
        nonlocal fallback
        if fallback is None:
            scored = []
            for by in range(biz.BLOCKS):
                for bx in range(biz.BLOCKS):
                    if is_sea(bx, by):
                        scored.append((float(block(bx, by).std(axis=(0, 1)).mean()),
                                       by * biz.BLOCKS + bx))
            if not scored:
                raise ValueError(f"{biz_path}: no block is {SEA_MIN:.0%} sea")
            fallback = min(scored)[1]
        return fallback

    rows = []
    n = biz.BLOCKS
    def is_land(bx, by):
        return sea_fraction(block(bx, by)) < LAND_EDGE_MAX

    for by in range(n):
        if is_land(0, by):
            left = by * n
        else:
            left = next((by * n + bx for bx in range(n) if is_sea(bx, by)), None)
        if is_land(n - 1, by):
            right = by * n + n - 1
        else:
            right = next((by * n + bx for bx in reversed(range(n)) if is_sea(bx, by)), None)
        rows.append((left if left is not None else best_all_sea(),
                     right if right is not None else best_all_sea()))
    return rows


def table_bytes(tables: dict) -> bytes:
    """MAP_KEYS order, 32 rows each of (u16 left, u16 right): 1536 bytes."""
    out = bytearray()
    for key in MAP_KEYS:
        rows = tables[key]
        if len(rows) != biz.BLOCKS:
            raise ValueError(f"{key}: {len(rows)} rows, expected {biz.BLOCKS}")
        for left, right in rows:
            out += struct.pack("<HH", left, right)
    assert len(out) == TABLE_LEN
    return bytes(out)


def map_path(game_root, key) -> str:
    stem = key[:-4]                                   # "scenario3"
    return os.path.join(game_root, "Data", "Scenario", stem.capitalize(), key)


@functools.lru_cache(maxsize=4)
def _build_table(root) -> bytes:
    return table_bytes({k: choose(map_path(root, k)) for k in MAP_KEYS})


def build_table(game_root=".") -> bytes:
    """The whole table, from the twelve maps under `game_root`. ~25 s, so it
    is remembered per folder for the life of the process."""
    return _build_table(os.path.abspath(game_root))


def key_bytes(game_root=".") -> bytes:
    """MAP_KEYS order, (u32 size[0], u32 size[1023]) of each map's block table:
    96 bytes. The patched exe finds the loaded map by comparing these with the
    .biz reader's in-memory size table -- unique per map, and the same whether
    or not a table is stored transposed (entries 0 and 1023 are its corners)."""
    out = bytearray()
    for key in MAP_KEYS:
        with open(map_path(game_root, key), "rb") as f:
            head = f.read(biz.TABLE_BYTES)
        if len(head) < biz.TABLE_BYTES:
            raise ValueError(f"{key}: truncated block table")
        n = biz.BLOCKS * biz.BLOCKS
        out += struct.pack("<II", *struct.unpack_from("<I", head, n * 4),
                           *struct.unpack_from("<I", head, n * 4 + (n - 1) * 4))
    if len(set(bytes(out[i:i + 8]) for i in range(0, len(out), 8))) != len(MAP_KEYS):
        raise ValueError("two maps share a fingerprint")
    return bytes(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Choose the sea blocks drawn past the map's side edges.")
    ap.add_argument("--check", action="store_true",
                    help="print each map's choices and their sea fractions")
    a = ap.parse_args(argv)
    if not os.path.isdir(os.path.join("Data", "Scenario")):
        print("run this from the game root; Data/Scenario not found")
        return 1
    if not a.check:
        ap.print_help()
        return 0
    for key in MAP_KEYS:
        rows = choose(map_path(".", key))
        inward = sum(1 for by, (l, r) in enumerate(rows)
                     if l != by * 32 or r != by * 32 + 31)
        print(f"{key:16} rows using an inner block: {inward:2}/32   "
              f"row 0 -> L{rows[0][0] % 32},{rows[0][0] // 32} "
              f"R{rows[0][1] % 32},{rows[0][1] // 32}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
