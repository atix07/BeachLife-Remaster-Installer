"""Choose the blocks drawn past the map's side edges at zoom level 2.

At 2560x1440 the furthest zoom shows 5120 world units of a 4096-unit map. The
patched exe (`patch_beachlife.py --wide-zoom`) centres the map and fills each
block column outside it with a real block from the same map, mirrored at odd
distances. This decides WHICH block, one per row and side, from the player's
own `scenarioN.biz`:

    each edge row is SEA or LAND     its edge block is at least LAND_EDGE_MAX
                                     water; a land run shorter than
                                     MIN_LAND_RUN rows (a rock on a sea edge)
                                     counts as sea
    a sea row takes open sea         a block at least SEA_MIN water
    a land row takes plain land      a block at most LAND_MAX water
    among those, the 32 rows of a side are chosen TOGETHER (best_path):
        calm         little large-scale detail -- mirrored rocks, roads and
                     weed patches are what made the fill a kaleidoscope
        tone         close to the colour of the edge it continues
        continuity   a row's block is free if it is the block just below the
                     previous row's in the map, so the fill is one continuous
                     strip; anything else pays JUMP_COST plus how badly the two
                     blocks' facing edges match. Picking rows one at a time
                     gave each row an unrelated block: the mismatched stripes

Chosen from the PIXELS, not from `scenarioNgrid.dat`: that grid is in
isometric world coordinates and does not line up with the screen-space blocks.

Decoding a whole map takes ~5 s, so the twelve stock maps' choices are stored
below (STOCK) and used when a map's fingerprint matches; a modded map is
computed. tests/test_sea_fill.py keeps STOCK equal to what choose() gives.

    python installer/scripts/sea_fill.py --check      (from the game root)
    python installer/scripts/sea_fill.py --stock      print STOCK afresh
"""
import argparse
import functools
import os
import struct
import sys

import numpy as np

import biz

WATER_MARGIN = 4             # water: blue above red by more than this
SEA_MIN = 0.99               # a sea row's block is at least this much water
LAND_MAX = 0.01              # a land row's block is at most this much water
LAND_EDGE_MAX = 0.5          # an edge block with less water than this is land
MIN_LAND_RUN = 3             # shorter land runs on an edge count as sea
TONE_WEIGHT = 1.0
CALM_WEIGHT = 3.0
PAIR_WEIGHT = 1.0
JUMP_COST = 25.0
EDGE_COLS = 32               # how much of the edge block sets the tone
SEGMENT = 8                  # facing edges are compared in 8-pixel segments
MAP_KEYS = [f"scenario{n}.biz" for n in range(1, 13)]
TABLE_LEN = len(MAP_KEYS) * biz.BLOCKS * 4          # 1536


def water_mask(rgb: np.ndarray) -> np.ndarray:
    """Pixels that read as water: blue above red. Even the deep water's dark
    weed patches are a little bluer than red; grass, sand, rock and road
    never are."""
    return rgb[..., 2].astype(int) > rgb[..., 0].astype(int) + WATER_MARGIN


def sea_fraction(rgb: np.ndarray) -> float:
    """Share of pixels that read as water."""
    return float(water_mask(rgb).mean())


def busyness(rgb: np.ndarray) -> float:
    """Large-scale detail: the spread of brightness over 8x8-pixel cells.
    Fine texture averages out; rocks, roads, beach and weed patches do not."""
    n = rgb.shape[0] // 8
    lum = rgb.astype(np.float64).mean(-1).reshape(n, 8, n, 8).mean((1, 3))
    return float(lum.std())


def row_kinds(fractions) -> list[bool]:
    """True (sea) or False (land) per edge row, from each edge block's water
    fraction. Land runs shorter than MIN_LAND_RUN become sea: a lone rock on a
    sea edge would otherwise turn its rows into a strip of land."""
    kinds = [f >= LAND_EDGE_MAX for f in fractions]
    by = 0
    while by < len(kinds):
        if kinds[by]:
            by += 1
            continue
        end = by
        while end < len(kinds) and not kinds[end]:
            end += 1
        if end - by < MIN_LAND_RUN:
            kinds[by:end] = [True] * (end - by)
        by = end
    return kinds


def best_path(unary: np.ndarray, pair: np.ndarray) -> list[int]:
    """The candidate per row minimising sum(unary[r, c_r]) + sum(pair[c_r,
    c_r+1]): Viterbi. unary is (rows, K), inf where forbidden; every row needs
    one finite entry."""
    cost = unary[0].copy()
    back = []
    cols = np.arange(unary.shape[1])
    for r in range(1, len(unary)):
        total = cost[:, None] + pair
        arg = total.argmin(0)
        back.append(arg)
        cost = total[arg, cols] + unary[r]
    path = [int(cost.argmin())]
    for arg in reversed(back):
        path.append(int(arg[path[-1]]))
    return path[::-1]


def _tone(rgb, mask, want_water):
    m = mask if want_water else ~mask
    px = rgb[m] if m.sum() >= 64 else rgb.reshape(-1, 3)
    return px.astype(np.float64).mean(0)


def _profile(line):
    """(128, 3) pixels -> 48 values: 16 segments' mean colour."""
    return line.astype(np.float64).reshape(-1, SEGMENT, 3).mean(1).ravel()


def choose(biz_path) -> list[tuple[int, int]]:
    """32 rows of (left_index, right_index), each index by*32 + bx."""
    data = biz.load(biz_path)
    n = biz.BLOCKS
    k = n * n
    sea = np.empty(k)
    calm = np.empty(k)
    tone = np.empty((2, k, 3))                 # [land, water] mean colour
    tops = np.empty((k, 3 * biz.BLOCK_PX // SEGMENT))
    bots = np.empty_like(tops)
    edge_tone = {}                             # (side, by) -> [land, water]
    for i in range(k):
        bx, by = i % n, i // n
        rgb = biz.decode_block(data, bx, by)[0]
        mask = water_mask(rgb)
        sea[i] = mask.mean()
        calm[i] = busyness(rgb)
        tone[0, i], tone[1, i] = _tone(rgb, mask, False), _tone(rgb, mask, True)
        tops[i] = _profile(rgb[:2].mean(0))
        bots[i] = _profile(rgb[-2:].mean(0))
        for side, edge, cols in ((0, 0, slice(0, EDGE_COLS)),
                                 (1, n - 1, slice(-EDGE_COLS, None))):
            if bx == edge:
                edge_tone[side, by] = [_tone(rgb[:, cols], mask[:, cols], w)
                                       for w in (False, True)]

    # facing-edge mismatch, RMS over the profile, via |a|^2 + |b|^2 - 2ab
    d2 = ((bots ** 2).sum(1)[:, None] + (tops ** 2).sum(1)[None, :]
          - 2.0 * bots @ tops.T)
    pair = PAIR_WEIGHT * np.sqrt(np.maximum(d2, 0.0) / tops.shape[1]) + JUMP_COST
    below = np.arange(k - n)
    pair[below, below + n] = 0.0               # the true neighbour: seamless

    sides = []
    for side, edge in ((0, 0), (1, n - 1)):
        kinds = row_kinds([sea[by * n + edge] for by in range(n)])
        unary = np.empty((n, k))
        for by, water in enumerate(kinds):
            ok = sea >= SEA_MIN if water else sea <= LAND_MAX
            u = (TONE_WEIGHT * np.abs(tone[int(water)] - edge_tone[side, by][int(water)]).mean(1)
                 + CALM_WEIGHT * calm)
            u[~ok] = np.inf
            if not ok.any():                   # no such block anywhere: the edge
                u[by * n + edge] = 0.0
            unary[by] = u
        sides.append(best_path(unary, pair))
    return list(zip(*sides))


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


def map_fingerprint(game_root, key) -> tuple[int, int]:
    """(size[0], size[1023]) of a map's block table: unique per stock map."""
    with open(map_path(game_root, key), "rb") as f:
        head = f.read(biz.TABLE_BYTES)
    if len(head) < biz.TABLE_BYTES:
        raise ValueError(f"{key}: truncated block table")
    n = biz.BLOCKS * biz.BLOCKS
    return (struct.unpack_from("<I", head, n * 4)[0],
            struct.unpack_from("<I", head, n * 4 + (n - 1) * 4)[0])


def stock_rows(game_root, key):
    """STOCK's rows for this map if it is the stock map, else None."""
    entry = STOCK.get(key)
    if entry is None or map_fingerprint(game_root, key) != entry[0]:
        return None
    raw = bytes.fromhex(entry[1])
    return [struct.unpack_from("<HH", raw, by * 4) for by in range(biz.BLOCKS)]


def rows_for(game_root, key) -> list[tuple[int, int]]:
    rows = stock_rows(game_root, key)
    return rows if rows is not None else choose(map_path(game_root, key))


@functools.lru_cache(maxsize=4)
def _build_table(root) -> bytes:
    return table_bytes({k: rows_for(root, k) for k in MAP_KEYS})


def build_table(game_root=".") -> bytes:
    """The whole table for the twelve maps under `game_root`: STOCK where a
    map is the stock one, computed (~5 s) where not. Remembered per folder
    for the life of the process."""
    return _build_table(os.path.abspath(game_root))


def key_bytes(game_root=".") -> bytes:
    """MAP_KEYS order, (u32 size[0], u32 size[1023]) of each map's block table:
    96 bytes. The patched exe finds the loaded map by comparing these with the
    .biz reader's in-memory size table -- unique per map, and the same whether
    or not a table is stored transposed (entries 0 and 1023 are its corners)."""
    out = bytearray()
    for key in MAP_KEYS:
        out += struct.pack("<II", *map_fingerprint(game_root, key))
    if len(set(bytes(out[i:i + 8]) for i in range(0, len(out), 8))) != len(MAP_KEYS):
        raise ValueError("two maps share a fingerprint")
    return bytes(out)


def stock_source(game_root=".") -> str:
    """The STOCK literal for the maps under game_root, computed afresh."""
    lines = ["STOCK = {"]
    for key in MAP_KEYS:
        rows = choose(map_path(game_root, key))
        raw = b"".join(struct.pack("<HH", l, r) for l, r in rows).hex()
        lines.append(f'    "{key}": ({map_fingerprint(game_root, key)},')
        lines += [f'        "{raw[i:i + 64]}"' for i in range(0, len(raw), 64)]
        lines[-1] += "),"
    lines.append("}")
    return "\n".join(lines)


# The twelve stock maps' choices, (fingerprint, 32 rows of u16 left, right as
# hex). Regenerate with --stock after any change to choose() or its weights;
# test_the_stock_table_is_what_choose_gives fails until you do.
STOCK = {
    "scenario1.biz": ((14089, 14607),
        "00001f0020003f0040005f0060007f0080009f00a000bf006300df008300ff00"
        "a3001f01c3003f01e3005f0103017f0123010e0043012e00da024e00fa026e00"
        "1a038e003a03c2025a03e2022a0002034a0022036a0042038a006203e0028203"
        "0003a20320033f0340035f0360037f0380039f03a003bf03c003df03e003ff03"),
    "scenario2.biz": ((35215, 33115),
        "110031003100510051007100710091009100b100b100d100d100f100f1006101"
        "b7008101d700a101f7007402170194023701b4025701d4027701df01fc02ff01"
        "1c031f023c033f02e7025f0207037f0227039f024703bf02c002df02e002ff02"
        "00031f0320033f0340035f0360037f0380039f03a003bf03c003df03e003ff03"),
    "scenario3.biz": ((30690, 21425),
        "5602180176023801960258015602d7007602f70096021701b602df009902ff00"
        "b9021f01d9023f0156025f0176027f0196029f01b602bf01d602df01f6020400"
        "16032400ea0244000a0364000d0384002d0375024d0395026d03b5028d03d502"
        "7a03f5029a031503ba039a03da03ba03fa03da03a003fa03c003df03e003ff03"),
    "scenario4.biz": ((16829, 21189),
        "0000000020002000400040006000600080005000a0007000c0000903e0002903"
        "0001490320016903400189036001380280019f01a001bf01c001df01e001ff01"
        "00021f0220023f0240025f0260027f0280029f02a002bf02c0025701e0027701"
        "000397017b00b7012903d7014903f7016903170289033702a9032803c9034803"),
    "scenario5.biz": ((13272, 9228),
        "00001f0020003f0040005f0060007f0080009f00a000bf00c000df00e000ff00"
        "00011f0120013f0140015f0160017f0180019f01a001bf01c001df01e001ff01"
        "00020d0324032d0344035f0264037f0244039f026403bf0284038d03a403ad03"
        "c403cd03e403ed031f003e003f005e005f007e007f009e009f00be00bf00de00"),
    "scenario6.biz": ((24048, 17281),
        "5d021f007d023f009d025f00bd027f00dd029f00fd02bf00c000df00e000ff00"
        "00011f0120013f0140015f0160017f0180019f01a001bf01c001df01e001ff01"
        "00021f0220023f0240025f0260027f0280029f02a002bf02c002df02e002ff02"
        "00031f0320033f0340035f0360037f0380039f03a003bf03c003df03e003ff03"),
    "scenario7.biz": ((17490, 17656),
        "00001f0020003f0040005f0060007f0080009f00a000bf00c000df00e000ff00"
        "00011f0120013f01400115006001350080015500a0017500c0017d03e0019d03"
        "0002bd032002dd03400215006002350080025500a0027500c0029500c001ff02"
        "e0011f0300023f035c035f037c037f039c039f03bc03bf03dc03df03fc03ff03"),
    "scenario8.biz": ((14251, 14772),
        "00001f0020003f0040005f0060007f0080009f00a000bf007700df009700ff00"
        "b7001f01d7003f01f7005f0117017f0137019f01a001bf01c001df01e001ff01"
        "00021f0220023f0240025f0260027f0280029f02a002bf02c002df02e002ff02"
        "00031f0320033f0340035f0360037f0380031600a0033600c0035600e0037600"),
    "scenario9.biz": ((17103, 13398),
        "00001f0020003f0040005f0060007f0080009f00a000bf00c000df00e000ff00"
        "00011f0120013f0140015f0160017f0180019f01a001bf01c001df01e001ff01"
        "00021f0220023f0240025f0260027f0280029f02a002bf02c002df02e002ff02"
        "00031f0320033f0340035f0360037f0380039f03a503bf03c503df03e503ff03"),
    "scenario10.biz": ((12746, 14105),
        "00001f0020003f0040005f0060007f0080009f00a000bf00c000df00e000ff00"
        "00011f0120013f0140015f0160017f0180019f01a001bf01c001df01e001ff01"
        "00021f0220023f0240025f0260027f0280029f02a002bf02c002df02e002ff02"
        "00031f0320033f0340035f0360037f0380039f03a003bf03c003df03e003ff03"),
    "scenario11.biz": ((38546, 18513),
        "cc001f00ec003f000c015f002c017f006e009f008e00bf00ae00df00ce00ff00"
        "ee001f010e013f012e013f0269015f0289017f02a9019f02c901bf02e901df02"
        "e800ff0208013f0228015f0248017f0268019f028801bf02a801df02c801ff02"
        "4e001f036e003f038e005f03ae007f03ce009f03ee00bf030e01df032e01ff03"),
    "scenario12.biz": ((38565, 15658),
        "8c011f00ac013f00cc018c01ec01ac010c02cc012c02ec014c020c028c012c02"
        "ac014c02cc016c02ec018c020c02ac022c02cc024c02ec026c020c038c022c03"
        "ac023d0266023f0286025f02a6027f02c6029f02e602bf020603df022603ff02"
        "7d001f039d003f03bd005f0365037f0385039f03a503bf03c503df03e503ff03"),
}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Choose the blocks drawn past the map's side edges.")
    ap.add_argument("--check", action="store_true",
                    help="print each map's row kinds and how continuous its fill is")
    ap.add_argument("--stock", action="store_true",
                    help="print the STOCK table for the maps under the game root")
    a = ap.parse_args(argv)
    if not os.path.isdir(os.path.join("Data", "Scenario")):
        print("run this from the game root; Data/Scenario not found")
        return 1
    if a.stock:
        print(stock_source("."))
        return 0
    if not a.check:
        ap.print_help()
        return 0
    for key in MAP_KEYS:
        rows = choose(map_path(".", key))
        jumps = [sum(1 for by in range(31) if rows[by + 1][s] != rows[by][s] + 32)
                 for s in (0, 1)]
        stock = "matches STOCK" if stock_rows(".", key) == rows else "DIFFERS from STOCK"
        print(f"{key:16} jumps L{jumps[0]:2} R{jumps[1]:2}   {stock}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
