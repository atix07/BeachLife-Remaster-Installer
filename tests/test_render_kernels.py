"""The fast-render C kernels write exactly the bytes the 2002 code writes.

Each test runs the ORIGINAL x86 code of the pristine exe in the unicorn
emulator (`emu.py`) and the C port through the x64 test library
(`render_lib.py`) on the same seeded random inputs, and compares the whole
destination buffer, untouched bytes (pre-filled 0xAB) included.

- 0x00401350, the zoom-2 background copy: called whole, 11 cdecl arguments.
- 0x00401550, the zoom 0/1 background copy (1:1): the same, kind 1 of the queue.
- 0x0040FB60, the conversion pass: only its pixel loops are replaced, so the
  test runs just the loop region, 0x0040FBD1 (`cmp [esi+0x44], 1`) to
  0x0040FDA0 (`rdtsc`), on a fake frame. The slots, read from the code:
  [ebp-0x1c] work buffer, [ebp-0x18] rows, [ebp-0x14] destination,
  [ebp-0x10] width, [ebp-0xc] LUT (256 x 128 words), [ebp-8] pitch,
  [ebp-4] light map; esi = this, [esi+0x44] == 1 selects the 555 loop.
- 0x0040FE10, the zoom-0 lit conversion: the same, 0x0040FE83 to 0x004100FF.
  Slots: [ebp-0x24] pitch, [ebp-0x18] work buffer, [ebp-0x14] work rows,
  [ebp-0x10] destination, [ebp-0xc] halfW, [ebp-8] LUT, [ebp-4] light map.
- 0x004106C0, the heat haze at zoom 1/2: the same, 0x00410753 to 0x0041091F
  (pitch in ecx). 0x00410170, the heat haze at zoom 0: 0x00410206 to
  0x0041046D. Their slots are in _haze_want.
- 0x004073A0 / 0x00407110, the night-light stamps (zoom 2 / zoom 0-1): called
  whole, 12 cdecl arguments, on a light map with slack before and after it;
  and the light queue (lightqueue.c), against the original applying stamps
  and sync writes (plain 2 / 4 / 0 stores) in call order.
- 0x00405B20, the zoom-2 sprite blitter, and 0x00403F60 / 0x00402880, the
  zoom 0/1 ones (the second with keylines): called whole, 14 cdecl
  arguments, on a work buffer with slack before and after it; every dword
  and the return value compared.

docs/superpowers/specs/2026-12-06-fast-render-design.md, "Hooks".
"""
import random
import struct

import pytest

from emu import STACK_TOP, Emu
from paths import PRISTINE_EXE, have_game

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")
pytestmark = needs_game

BG_COPY = 0x00401350
BG1_COPY = 0x00401550          # the zoom 0/1 copy: 1:1, the same 11 arguments
CONV_LOOPS = 0x0040FBD1
CONV_END = 0x0040FDA0
CONV0_LOOPS = 0x0040FE83       # the zoom-0 lit conversion 0x0040FE10: `cmp [esi+0x44], 1`
CONV0_END = 0x004100FF         # its closing `rdtsc`
HAZE_SITE = 0x00410753         # the zoom 1/2 haze 0x004106C0: `cmp [esi+0x44], 1`
HAZE_END = 0x0041091F          # its closing `rdtsc`
HAZE0_SITE = 0x00410206        # the zoom-0 haze 0x00410170: `cmp [esi+0x44], 1`
HAZE0_END = 0x0041046D         # its closing `rdtsc` (the light-map clear follows)

MASKS_VA = 0x005881CC          # word mask_quart, then word mask_half
TINTS_VA = 0x0058881A          # word tint_1a, dword tint_1c (its high word is tint_1e)
HEAP = 0x00400000              # 4 MB: the LUT alone is 64 KB
FILL = 0xAB


@pytest.fixture(scope="module")
def pristine():
    return PRISTINE_EXE.read_bytes()


def _colours(emu, rng):
    """Random colour globals, written into the emulator, and the BlrColours
    tuple the DLL would read back from those same addresses. The dword at
    0x0058881C overlaps the word at 0x0058881E, so they are read, not drawn."""
    emu.write(MASKS_VA, bytes(rng.randrange(256) for _ in range(4)))
    emu.write(TINTS_VA, bytes(rng.randrange(256) for _ in range(6)))
    quart, half = struct.unpack("<HH", emu.read(MASKS_VA, 4))
    t1a, t1c = struct.unpack("<HI", emu.read(TINTS_VA, 6))
    t1e = struct.unpack("<H", emu.read(TINTS_VA + 4, 2))[0]
    return (half, quart, t1c, t1e, t1a)


def _eip(emu):
    from unicorn.x86_const import UC_X86_REG_EIP
    return emu.uc.reg_read(UC_X86_REG_EIP)


def _src_pixels(rng, n, special=0.1):
    """Source dwords: random, about `special` of them with bit 0x10000 set."""
    out = []
    for _ in range(n):
        v = rng.getrandbits(32) & ~0x10000
        if rng.random() < special:
            v |= 0x10000
        out.append(v)
    return struct.pack(f"<{n}I", *out)


def _bg_original(emu, src, sstride, dst0, dstride, sx, sy, dx, dy, w, h, table,
                 kind=0):
    """Run 0x00401350 (kind 0) or 0x00401550 (kind 1) in the emulator on a
    destination holding `dst0`; return (its output, the table's address)."""
    src_va = 0
    if src is not None:
        src_va = emu.alloc(len(src))
        emu.write(src_va, src)
    table_va = 0
    if table is not None:
        table_va = emu.alloc(len(table))
        emu.write(table_va, table)
    dst_va = emu.alloc(len(dst0))
    emu.write(dst_va, dst0)
    emu.call(BG1_COPY if kind else BG_COPY,
             args=(src_va, sstride, dst_va, dstride, sx, sy, dx, dy, w, h,
                   table_va))
    assert _eip(emu) == 0x30000000, "the original did not return"
    return emu.read(dst_va, len(dst0)), table_va


def _bg_both(emu, lib, colours, src, sstride, dst_dwords, dstride,
             sx, sy, dx, dy, w, h, table, nthreads=1, kind=0):
    """Run 0x00401350 (kind 0) or 0x00401550 (kind 1) in the emulator and the
    C kernel; return both outputs."""
    dst0 = bytes([FILL]) * (4 * dst_dwords)
    want, table_va = _bg_original(emu, src, sstride, dst0, dstride, sx, sy, dx,
                                  dy, w, h, table, kind)
    if kind:
        got = lib.bg1(src, sstride, dst0, dstride, sx, sy, dx, dy, w, h, table,
                      colours, nthreads, table_low16=table_va & 0xFFFF)
    else:
        got = lib.bg(src, sstride, dst0, dstride, sx, sy, dx, dy, w, h, table,
                     colours, nthreads)
    return want, got, dst0


def _diff(want, got, unit=4):
    for i in range(0, len(want), unit):
        if want[i:i + unit] != got[i:i + unit]:
            return f"first difference at byte {i}: original {want[i:i + unit].hex()} C {got[i:i + unit].hex()}"
    return "identical"


# ---------------------------------------------------------------- background
SW, SH = 48, 20                 # source pixels
DSTRIDE = 30                    # destination dwords per row


def _bg_case(pristine, render_lib, seed, modes, *, table=True, sx=0, sy=0,
             dx=0, dy=0, w=SW, h=SH, nthreads=1):
    rng = random.Random(seed)
    emu = Emu(pristine, heap_size=HEAP)
    colours = _colours(emu, rng)
    src = _src_pixels(rng, SW * SH)
    tbl = bytes(rng.choice(modes) for _ in range(SW * SH)) if table else None
    want, got, dst0 = _bg_both(emu, render_lib, colours, src, SW, DSTRIDE * 16,
                               DSTRIDE, sx, sy, dx, dy, w, h, tbl, nthreads)
    assert want != dst0, "the original wrote nothing: a vacuous test"
    assert got == want, _diff(want, got)


def test_bg_plain_matches_original(pristine, render_lib):
    _bg_case(pristine, render_lib, 1, None, table=False)


def test_bg_tinted_matches_original(pristine, render_lib):
    _bg_case(pristine, render_lib, 2, range(5))


def test_bg_tinted_high_modes_match_original(pristine, render_lib):
    # modes above 4 write the previous pixel's value, carried across rows
    # and starting as argument 3 (the destination stride)
    _bg_case(pristine, render_lib, 3, range(256))


@pytest.mark.parametrize("table", [False, True], ids=["plain", "tinted"])
@pytest.mark.parametrize("w,h", [(40, 14), (41, 15)], ids=["even", "odd"])
def test_bg_offsets_match_original(pristine, render_lib, table, w, h):
    _bg_case(pristine, render_lib, 4 + w, range(8), table=table,
             sx=3, sy=2, dx=5, dy=3, w=w, h=h)


@pytest.mark.parametrize("nthreads", [2, 3, 7])
def test_bg_tinted_bands_match_original(pristine, render_lib, nthreads):
    """Split into bands, each started from blr_bg_stale_before(row0): the
    seam rows must carry the same stale value the single pass carries."""
    _bg_case(pristine, render_lib, 5, range(256), sx=1, sy=1, w=45, h=19,
             nthreads=nthreads)


@pytest.mark.parametrize("case", [
    dict(h=1, table=False), dict(h=1, table=True),
    dict(w=0, table=False), dict(w=0, table=True),
    dict(src=False, table=False)],
    ids=["h1-plain", "h1-tinted", "w0-plain", "w0-tinted", "src0"])
def test_bg_degenerate_sizes(pristine, render_lib, case):
    rng = random.Random(6)
    emu = Emu(pristine, heap_size=HEAP)
    colours = _colours(emu, rng)
    src = _src_pixels(rng, SW * SH) if case.get("src", True) else None
    tbl = bytes(rng.randrange(5) for _ in range(SW * SH)) if case["table"] else None
    want, got, dst0 = _bg_both(emu, render_lib, colours, src, SW, DSTRIDE * 16,
                               DSTRIDE, 0, 0, 0, 0, case.get("w", SW),
                               case.get("h", SH), tbl)
    assert want == dst0, "the original wrote: not a degenerate case"
    assert got == dst0, _diff(dst0, got)


# ----------------------------------------------- 0x00401550, the 1:1 copy
B1_DSTRIDE = 64                 # destination dwords per row
B1_DROWS = 44


def _fixed_hi(src, hi):
    """`src` with every dword's high 16 bits set to `hi` (bit 0x10000 kept)."""
    return b"".join(struct.pack("<I", (struct.unpack_from("<I", src, i)[0]
                                       & 0x1FFFF) | (hi << 16))
                    for i in range(0, len(src), 4))


def _bg1_case(pristine, render_lib, seed, modes, *, table=True, sx=0, sy=0,
              dx=0, dy=0, w=SW, h=SH, sstride=SW, nthreads=1, special=0.1,
              fixed_hi=None, expect_write=True):
    """One random 0x00401550 call, the original against the kernel. `w` and
    `h` may carry junk above bit 15 (the original masks them); `fixed_hi`
    forces the source's high 16 bits (to see them kept)."""
    rng = random.Random(seed)
    emu = Emu(pristine, heap_size=HEAP)
    colours = _colours(emu, rng)
    src = _src_pixels(rng, SW * SH, special)
    if fixed_hi is not None:
        src = _fixed_hi(src, fixed_hi)
    tbl = bytes(rng.choice(modes) for _ in range(SW * SH)) if table else None
    want, got, dst0 = _bg_both(emu, render_lib, colours, src, sstride,
                               B1_DSTRIDE * B1_DROWS, B1_DSTRIDE, sx, sy, dx,
                               dy, w, h, tbl, nthreads, kind=1)
    if expect_write:
        assert want != dst0, "the original wrote nothing: a vacuous test"
    assert got == want, _diff(want, got)
    return want, dst0


def test_bg1_plain_matches_original(pristine, render_lib):
    _bg1_case(pristine, render_lib, 30, None, table=False, w=40, h=17)


def test_bg1_plain_offsets_match_original(pristine, render_lib):
    _bg1_case(pristine, render_lib, 31, None, table=False, sx=3, sy=2, dx=5,
              dy=3, w=41, h=15)


@pytest.mark.parametrize("mode", range(8))
def test_bg1_every_tint_mode_matches_original(pristine, render_lib, mode):
    """One mode at a time (5..7 are the carried-pixel modes), with 0x10000
    flagged pixels mixed in (whole pixel copied, carry kept)."""
    _bg1_case(pristine, render_lib, 40 + mode, [mode], w=40, h=17, sx=1, sy=1,
              dx=2, dy=1)


def test_bg1_tinted_mixed_modes_match_original(pristine, render_lib):
    _bg1_case(pristine, render_lib, 50, range(256), w=45, h=19, sx=1, sy=1)


def test_bg1_keeps_high_bits_unlike_the_halving_copy(pristine, render_lib):
    """A tinted pixel keeps the source's high 16 bits (0x00401350 clears
    them), a flagged one is copied whole."""
    want, _ = _bg1_case(pristine, render_lib, 51, range(5), w=40, h=17,
                        fixed_hi=0xA5A4, special=0.0)
    assert struct.unpack_from("<I", want, 0)[0] >> 16 == 0xA5A4


@pytest.mark.parametrize("sx,sy,sstride", [(0, 0, SW), (5, 3, SW), (7, 2, SW + 3)])
def test_bg1_initial_carry_is_the_table_address(pristine, render_lib, sx, sy,
                                                sstride):
    """Every mode above 4 leaves the carried pixel alone, so the whole output
    is the carry's initial value: (table + s0) & 0xFFFF."""
    want, _ = _bg1_case(pristine, render_lib, 52, [7], w=30, h=10, sx=sx,
                        sy=sy, sstride=sstride, special=0.0)
    row = [struct.unpack_from("<I", want, 4 * x)[0] & 0xFFFF for x in range(30)]
    assert len(set(row)) == 1, "carry is not constant: a vacuous test"


def test_bg1_masks_its_16_bit_arguments(pristine, render_lib):
    """sstride, sx, sy, w and h are masked to 16 bits by the original."""
    for table in (False, True):
        _bg1_case(pristine, render_lib, 53, range(8), table=table,
                  sstride=SW | 0x30000, sx=3 | 0x10000, sy=2 | 0x20000,
                  w=33 | 0x40000, h=11 | 0x80000, dx=1, dy=1)


@pytest.mark.parametrize("nthreads", [1, 2, 4, 8])
@pytest.mark.parametrize("table", [False, True], ids=["plain", "tinted"])
def test_bg1_bands_match_original(pristine, render_lib, nthreads, table):
    """Bands of whole rows, each tinted band started from
    blr_bg1_stale_before(row0): the seam rows carry what the single pass
    carries (mode bytes up to 255, so the carry matters)."""
    _bg1_case(pristine, render_lib, 54, range(256), table=table, sx=1, sy=1,
              w=45, h=19, nthreads=nthreads)


@pytest.mark.parametrize("case", [
    dict(h=1, table=True, write=True), dict(h=1, table=False, write=True),
    dict(w=0, table=False), dict(w=0, table=True),
    dict(w=0x10000, table=True), dict(h=0x20000, table=False),
    dict(h=0, table=True), dict(src=False, table=False)],
    ids=["h1-tinted", "h1-plain", "w0-plain", "w0-tinted", "w16-0",
         "h16-0", "h0-tinted", "src0"])
def test_bg1_degenerate_sizes(pristine, render_lib, case):
    rng = random.Random(55)
    emu = Emu(pristine, heap_size=HEAP)
    colours = _colours(emu, rng)
    src = _src_pixels(rng, SW * SH) if case.get("src", True) else None
    tbl = bytes(rng.randrange(8) for _ in range(SW * SH)) if case["table"] else None
    want, got, dst0 = _bg_both(emu, render_lib, colours, src, SW,
                               B1_DSTRIDE * B1_DROWS, B1_DSTRIDE, 0, 0, 0, 0,
                               case.get("w", 20), case.get("h", 10), tbl,
                               kind=1)
    assert (want != dst0) == case.get("write", False)
    assert got == want, _diff(want, got)


@pytest.mark.parametrize("dstride,w", [(0, 30), (12, 30)],
                         ids=["dstride0", "w-over-dstride"])
def test_bg1_plain_overlapping_rows_are_bottom_up(pristine, render_lib, dstride, w):
    """The plain path copies rows from the bottom up, so where destination
    rows overlap the UPPER row wins. Direct kernel call, then the same call
    through the queue (whose unsafe-banding fallback runs it sequentially)."""
    rng = random.Random(70)
    emu = Emu(pristine, heap_size=HEAP)
    colours = _colours(emu, rng)
    src = _src_pixels(rng, SW * SH)
    want, got, dst0 = _bg_both(emu, render_lib, colours, src, SW,
                               B1_DSTRIDE * B1_DROWS, dstride, 2, 1, 3, 2, w, 8,
                               None, kind=1)
    assert want != dst0
    assert got == want, _diff(want, got)
    for nthreads in (1, 8):
        call = (0, src, SW, 2, 1, 3, 2, w, 8, None, colours)
        out = render_lib.bg_batch_kinds([dst0], dstride, [call], [1], nthreads)[0]
        assert out == want, f"queue, {nthreads} threads: " + _diff(want, out)


# ------------------------------------------ the background cache's kernels
# blr_bgc_rows copies a zoom-2 call (0x00401350) from a tile's 64 x 64 block;
# blr_bg1_sea_rows runs a tinted 1:1 call (0x00401550) whose modes are 0 / 1
# with SSE2. Both hand a row with any mode above 1 to the exact port.
# docs/superpowers/specs/2026-12-06-background-cache-design.md.
TILE = 128                      # a ground tile's side, dwords
BGC_SIDE = 64                   # its block's side
BGC_DSTRIDE = 72                # destination dwords per row
BGC_DROWS = 70
BGC_CLIPS = [(0, 0, 128, 128), (2, 0, 126, 128), (0, 4, 128, 60),
             (34, 18, 41, 33), (0, 0, 1, 1), (126, 126, 2, 2)]


def _sea_table(rng, n, high=0.0):
    """Mode bytes as the sea's: 0 and 1, and about `high` of them 2..255."""
    return bytes(rng.randrange(2, 256) if rng.random() < high else rng.randrange(2)
                 for _ in range(n))


CARRY_LEAD = 3                  # leading pixels of a carry row that output the carry


def _force_carry(rng, src, tbl, starts, step):
    """Make the first CARRY_LEAD pixels read from each source index in
    `starts` (`step` dwords apart) non-flagged with a mode in 5..255: each
    then writes the carried pixel, so the row is handed back and its output
    is the carry it starts with (blr_bg*_stale_before's value)."""
    src, tbl = bytearray(src), bytearray(tbl)
    for s in starts:
        for i in range(CARRY_LEAD):
            j = s + step * i
            tbl[j] = rng.randrange(5, 256)
            struct.pack_into("<I", src, 4 * j,
                             struct.unpack_from("<I", src, 4 * j)[0] & ~0x10000)
    return bytes(src), bytes(tbl)


def _band_edges(total, nbands):
    """The first rows of bands 1.. of test_api.c's band split."""
    return [total * k // nbands for k in range(1, nbands)]


def _bgc_case(pristine, render_lib, seed, *, table=True, high=0.0, sx=0, sy=0,
              w=TILE, h=TILE, dx=4, dy=6, nbands=1, carry_rows=()):
    """One 0x00401350 call on a 128 x 128 tile (sstride 128), the original
    against blr_bgc_rows on the tile's block. `carry_rows` are output rows
    that begin with pixels writing the carry (_force_carry). Returns the rows
    handed back."""
    rng = random.Random(seed)
    emu = Emu(pristine, heap_size=HEAP)
    colours = _colours(emu, rng)
    src = _src_pixels(rng, TILE * TILE)
    tbl = _sea_table(rng, TILE * TILE, high) if table else None
    if carry_rows:
        src, tbl = _force_carry(rng, src, tbl,
                                [TILE * (sy + 2 * r) + sx for r in carry_rows], 2)
    dst0 = bytes([FILL]) * (4 * BGC_DSTRIDE * BGC_DROWS)
    want, _ = _bg_original(emu, src, TILE, dst0, BGC_DSTRIDE, sx, sy, dx, dy, w,
                           h, tbl)
    got, handed = render_lib.bgc(src, dst0, BGC_DSTRIDE, sx, sy, dx, dy, w, h,
                                 tbl, colours, nbands)
    if h >= 2:
        assert want != dst0, "the original wrote nothing: a vacuous test"
    assert got == want, _diff(want, got)
    return handed


def test_bgc_plain_matches_original(pristine, render_lib):
    assert _bgc_case(pristine, render_lib, 80, table=False) == 0


def test_bgc_sea_matches_original(pristine, render_lib):
    assert _bgc_case(pristine, render_lib, 81) == 0


def test_bgc_high_modes_match_original(pristine, render_lib):
    """About 1% of the modes above 1 (the carried pixel included): those rows
    go to blr_bg_rows, started from blr_bg_stale_before; the rest do not."""
    handed = _bgc_case(pristine, render_lib, 82, high=0.01)
    assert 0 < handed < TILE // 2


@pytest.mark.parametrize("table", [False, True], ids=["plain", "sea"])
@pytest.mark.parametrize("sx,sy,w,h", BGC_CLIPS)
def test_bgc_clipped_matches_original(pristine, render_lib, table, sx, sy, w, h):
    assert _bgc_case(pristine, render_lib, 83 + sx + sy, table=table, sx=sx,
                     sy=sy, w=w, h=h) == 0


@pytest.mark.parametrize("nbands", [2, 3, 7])
def test_bgc_bands_match_original(pristine, render_lib, nbands):
    handed = _bgc_case(pristine, render_lib, 84, high=0.01, sx=2, sy=4, w=121,
                       h=117, nbands=nbands)
    assert handed > 0


@pytest.mark.parametrize("nbands", [1, 3, 7])
def test_bgc_carry_matches_original(pristine, render_lib, nbands):
    """Handed-back rows whose first pixels write the carried pixel: at row 0
    (the carry is argument 3, dstride), mid-call (the last carry-setting pixel
    of an earlier row) and at every band edge (a band's first row). Only
    those rows are handed back, and their output is blr_bg_stale_before's."""
    rows = sorted({0, 11, 40} | set(_band_edges(117 >> 1, nbands)))
    handed = _bgc_case(pristine, render_lib, 90 + nbands, sx=2, sy=4, w=121,
                       h=117, nbands=nbands, carry_rows=rows)
    assert handed == len(rows)


PAGE = 0x1000


class _Guarded:
    """`size` bytes that end exactly where a PAGE_NOACCESS page begins: a
    read one byte past them raises (ctypes turns the access violation into
    OSError)."""

    def __init__(self, data):
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t,
                                     wintypes.DWORD, wintypes.DWORD]
        k32.VirtualAlloc.restype = ctypes.c_void_p
        k32.VirtualProtect.argtypes = [ctypes.c_void_p, ctypes.c_size_t,
                                       wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        k32.VirtualProtect.restype = wintypes.BOOL
        k32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
        k32.VirtualFree.restype = wintypes.BOOL
        self._k32 = k32
        pages = (len(data) + PAGE - 1) // PAGE
        self.base = k32.VirtualAlloc(None, (pages + 1) * PAGE, 0x3000, 0x04)
        assert self.base
        old = wintypes.DWORD()
        assert k32.VirtualProtect(self.base + pages * PAGE, PAGE, 0x01,  # NOACCESS
                                  ctypes.byref(old))
        self.at = self.base + pages * PAGE - len(data)
        ctypes.memmove(self.at, bytes(data), len(data))

    def free(self):
        self._k32.VirtualFree(self.base, 0, 0x8000)


def _bgc_rows_at(render_lib, src_at, tbl_at, dst0, sx, sy, dx, dy, w, h, colours):
    """blr_bgc_rows (through blr_test_bgc_rows, one band) with the tile and
    the table at the given addresses. Returns (destination, rows handed
    back)."""
    import ctypes
    from render_lib import BlrBgArgs, BlrColours
    d = (ctypes.c_uint8 * len(dst0)).from_buffer_copy(dst0)
    args = BlrBgArgs(src_at, TILE, ctypes.addressof(d), BGC_DSTRIDE, sx, sy, dx, dy,
                     w, h, tbl_at)
    c = BlrColours(*colours)
    fn = render_lib.dll.blr_test_bgc_rows
    fn.argtypes = [ctypes.POINTER(BlrBgArgs), ctypes.POINTER(BlrColours),
                   ctypes.c_uint32]
    fn.restype = ctypes.c_uint32
    handed = fn(ctypes.byref(args), ctypes.byref(c), 1)
    return bytes(d), handed


@pytest.mark.parametrize("w", [7, 127])
def test_bgc_last_sse_group_reads_inside_the_tile(pristine, render_lib, w):
    """blr_bgc_rows reads pixel i's mode as tp[2i] with 8-byte loads, so a
    row's last SSE group (n = (w + 1) / 2 a multiple of 4) reaches tp[w] when
    w is odd, one byte past the bytes the original reads. w = 7 (n = 4, one
    group) and w = 127 (n = 64, the last group at i = 60), with sx = 127 - w:
    tp[w] is then byte 127 of its tile row, the row's last. The table is cut
    right after that byte of the last row read (row 126) and a no-access page
    follows; the pixel tile ends at another. The call faults on nothing and
    writes what the original writes; the same table one byte earlier (tp[w]
    on the guard page) faults, which shows the guard is live."""
    rng = random.Random(110 + w)
    emu = Emu(pristine, heap_size=HEAP)
    colours = _colours(emu, rng)
    src = _src_pixels(rng, TILE * TILE)
    tbl = _sea_table(rng, TILE * TILE)
    sx, sy, h, dx, dy = 127 - w, 0, TILE, 4, 6
    assert (w + 1) // 2 % 4 == 0 and sx + w == 127
    last = TILE * (sy + 2 * ((h >> 1) - 1)) + sx + w    # tp[w] of the last row
    assert last == 126 * TILE + 127
    dst0 = bytes([FILL]) * (4 * BGC_DSTRIDE * BGC_DROWS)
    want, _ = _bg_original(emu, src, TILE, dst0, BGC_DSTRIDE, sx, sy, dx, dy, w, h,
                           tbl)
    assert want != dst0
    gsrc = _Guarded(src)
    gtbl = _Guarded(tbl[:last + 1])
    short = _Guarded(tbl[:last])
    try:
        got, handed = _bgc_rows_at(render_lib, gsrc.at, gtbl.at, dst0, sx, sy, dx,
                                   dy, w, h, colours)
        assert handed == 0                          # the SSE path ran every row
        assert got == want, _diff(want, got)
        with pytest.raises(OSError, match="access violation"):
            _bgc_rows_at(render_lib, gsrc.at, short.at, dst0, sx, sy, dx, dy, w, h,
                         colours)
    finally:
        for g in (gsrc, gtbl, short):
            g.free()


def test_bgc_usable_rules(render_lib):
    for sx, sy, w, h in BGC_CLIPS:
        assert render_lib.bgc_usable(TILE, sx, sy, w, h), (sx, sy, w, h)
    for sstride, sx, sy, w, h in [
            (TILE, 1, 0, 10, 10),               # sx odd
            (TILE, 0, 1, 10, 10),               # sy odd
            (127, 0, 0, 10, 10),                # not a tile's stride
            (TILE, 0, 0, 0, 10),                # w 0
            (TILE, 2, 0, 127, 10),              # sx + w == 129
            (TILE, 0, 2, 10, 127),              # sy + h == 129
            (TILE, 2, 0, 0xFFFFFFFE, 10),       # sx + w wraps to 0
            (TILE, 0, 2, 10, 0xFFFFFFFE)]:      # sy + h wraps to 0
        assert not render_lib.bgc_usable(sstride, sx, sy, w, h), (sstride, sx, sy, w, h)


def _bgc_build(tile, tinted):
    """The block of `tile`, from its definition: the dwords at even x of even
    rows; tinted, a dword without 0x10000 keeps its low 16 bits only."""
    px = struct.unpack(f"<{TILE * TILE}I", tile)
    out = []
    for r in range(BGC_SIDE):
        for x in range(BGC_SIDE):
            v = px[2 * r * TILE + 2 * x]
            out.append(v if not tinted or v & 0x10000 else v & 0xFFFF)
    return struct.pack(f"<{len(out)}I", *out)


@pytest.mark.parametrize("tinted", [0, 1], ids=["plain", "tinted"])
def test_bgc_check_detects_and_repairs(render_lib, tinted):
    rng = random.Random(85 + tinted)
    tile = bytearray(_src_pixels(rng, TILE * TILE))
    blk = _bgc_build(tile, tinted)
    assert render_lib.bgc_check(blk, tile, tinted) == (0, blk)
    at = 4 * (2 * 17 * TILE + 2 * 23)           # row 34, x 46: block (17, 23)
    struct.pack_into("<I", tile, at, struct.unpack_from("<I", tile, at)[0] ^ 0xFFFFFFFF)
    fresh = _bgc_build(tile, tinted)
    assert fresh != blk
    changed, repaired = render_lib.bgc_check(blk, tile, tinted)
    assert changed == 1
    assert repaired == fresh
    assert render_lib.bgc_check(repaired, tile, tinted) == (0, fresh)


def _bg1_sea_case(pristine, render_lib, seed, *, table=True, high=0.0, nbands=1,
                  sx=1, sy=1, dx=2, dy=1, w=45, h=19, carry_rows=()):
    """One 0x00401550 call, the original against blr_bg1_sea_rows, the
    source's high 16 bits fixed (a tinted pixel keeps them). `carry_rows` as
    _bgc_case's. Returns the rows handed back."""
    rng = random.Random(seed)
    emu = Emu(pristine, heap_size=HEAP)
    colours = _colours(emu, rng)
    src = _fixed_hi(_src_pixels(rng, SW * SH), 0xA5A4)
    tbl = _sea_table(rng, SW * SH, high) if table else None
    if carry_rows:
        src, tbl = _force_carry(rng, src, tbl,
                                [SW * (sy + r) + sx for r in carry_rows], 1)
    dst0 = bytes([FILL]) * (4 * B1_DSTRIDE * B1_DROWS)
    want, table_va = _bg_original(emu, src, SW, dst0, B1_DSTRIDE, sx, sy, dx, dy,
                                  w, h, tbl, kind=1)
    got, handed = render_lib.bg1_sea(src, SW, dst0, B1_DSTRIDE, sx, sy, dx, dy, w,
                                     h, tbl, colours, nbands,
                                     table_low16=table_va & 0xFFFF)
    assert want != dst0, "the original wrote nothing: a vacuous test"
    assert got == want, _diff(want, got)
    return handed


def test_bg1_sea_matches_original(pristine, render_lib):
    assert _bg1_sea_case(pristine, render_lib, 86) == 0


def test_bg1_sea_high_modes_match_original(pristine, render_lib):
    handed = _bg1_sea_case(pristine, render_lib, 87, high=0.01)
    assert 0 < handed < 19


@pytest.mark.parametrize("nbands", [2, 3, 7])
def test_bg1_sea_bands_match_original(pristine, render_lib, nbands):
    handed = _bg1_sea_case(pristine, render_lib, 88, high=0.01, nbands=nbands)
    assert handed > 0


@pytest.mark.parametrize("nbands", [1, 3, 7])
def test_bg1_sea_carry_matches_original(pristine, render_lib, nbands):
    """As test_bgc_carry_matches_original, for the 1:1 copy: at row 0 the
    carry is (table + s0) & 0xFFFF, later the last carry-setting pixel of an
    earlier row (blr_bg1_stale_before)."""
    rows = sorted({0, 4, 15} | set(_band_edges(19, nbands)))
    handed = _bg1_sea_case(pristine, render_lib, 95 + nbands, nbands=nbands,
                           carry_rows=rows)
    assert handed == len(rows)


def test_bg1_sea_plain_is_bg1(pristine, render_lib):
    """No table: the call goes whole to blr_bg1_rows, nothing handed back."""
    assert _bg1_sea_case(pristine, render_lib, 89, table=False) == 0


# ---------------------------------------------------------------- conversion
CW, CROWS = 48, 12
PITCH = 2 * CW + 20             # bytes; wider than a row, so the gap shows


def _conv_case(pristine, render_lib, seed, is555, width=CW, rows=CROWS,
               pitch=PITCH, nthreads=1, hook=False):
    """The original loops against the port, at `nthreads`; with `hook`, at
    the thread count dll.c's blr_convert would use (blr_conv_threads)."""
    rng = random.Random(seed)
    emu = Emu(pristine, heap_size=HEAP)
    n = width * rows
    work = [rng.getrandbits(32) for _ in range(n)]
    work[:4] = [0, 0xFFFF, 0xFFFF0000, 0xFFFFFFFF]      # channel extremes
    src = struct.pack(f"<{n}I", *work)
    light = bytearray(rng.randrange(256) for _ in range(n))
    every = list(range(256))
    rng.shuffle(every)
    light[:min(256, n)] = bytes(every[:n])            # every light value
    light = bytes(light)
    lut = struct.pack("<32768H", *(rng.getrandbits(16) for _ in range(32768)))
    # the last row ends at pitch * (rows - 1) + 2 * width: past pitch * rows
    # when the rows overlap
    dst0 = bytes([FILL]) * (max(pitch * rows, pitch * (rows - 1) + 2 * width) + 16)

    src_va, light_va, lut_va, dst_va = (emu.alloc(len(b)) for b in (src, light, lut, dst0))
    for va, b in ((src_va, src), (light_va, light), (lut_va, lut), (dst_va, dst0)):
        emu.write(va, b)
    frame = emu.alloc(0x100)
    ebp = frame + 0x80
    for off, v in ((-0x1C, src_va), (-0x18, rows), (-0x14, dst_va), (-0x10, width),
                   (-0xC, lut_va), (-0x8, pitch), (-0x4, light_va)):
        emu.w32(ebp + off, v)
    this = emu.alloc(0x100)
    emu.w32(this + 0x44, 1 if is555 else 0)
    emu.run_range(CONV_LOOPS, CONV_END,
                  {"ebp": ebp, "esi": this, "esp": STACK_TOP - 0x100})
    want = emu.read(dst_va, len(dst0))
    assert want != dst0, "the original wrote nothing: a vacuous test"
    run = render_lib.conv_hook if hook else render_lib.conv
    got = run(dst0, pitch, src, light, lut, width, rows, 1 if is555 else 0,
              nthreads)
    assert got == want, _diff(want, got, 2)


def test_conv565_matches_original(pristine, render_lib):
    _conv_case(pristine, render_lib, 7, False)


def test_conv555_matches_original(pristine, render_lib):
    _conv_case(pristine, render_lib, 8, True)


@pytest.mark.parametrize("is555", [False, True], ids=["565", "555"])
def test_conv_bands_match_original(pristine, render_lib, is555):
    _conv_case(pristine, render_lib, 9, is555, width=22, rows=13, nthreads=3)


@pytest.mark.parametrize("is555", [False, True], ids=["565", "555"])
@pytest.mark.parametrize("overlap", ["one-pixel", "half-row", "zero-pitch"])
def test_conv_overlapping_rows_match_original(pristine, render_lib, is555, overlap):
    """pitch < 2 * width: each output row overwrites the end of the one above
    (or, at pitch 0, all of it), which the original does top-down without
    faulting. The hook has no gate, so blr_conv_threads runs it on one
    thread: the original's bytes, at 8 threads and over
    BLR_MIN_PARALLEL_PIXELS (a banded run would race at the band seams)."""
    width, rows = 256, 260                  # 66560 pixels
    assert width * rows > 65536
    pitch = {"one-pixel": 2 * width - 2, "half-row": width, "zero-pitch": 0}[overlap]
    _conv_case(pristine, render_lib, 10, is555, width=width, rows=rows,
               pitch=pitch, nthreads=8, hook=True)


# ------------------------------------------- zoom-0 lit conversion (0x0040FE10)
def _conv0_inputs(rng, halfw, rows):
    """Work pixels, light map and LUT for the zoom-0 pass. Both buffers use a
    row stride of 2 * halfw (the original's), so that is their row length."""
    stride = 2 * halfw
    n = stride * rows
    work = [rng.getrandbits(32) for _ in range(n)]
    work[:4] = [0, 0xFFFF, 0xFFFF0000, 0xFFFFFFFF][:n]      # channel extremes
    light = bytearray(rng.randrange(256) for _ in range(n))
    every = list(range(256))
    rng.shuffle(every)
    light[:min(256, n)] = bytes(every[:n])                  # every light value
    lut = struct.pack("<32768H", *(rng.getrandbits(16) for _ in range(32768)))
    return struct.pack(f"<{n}I", *work), bytes(light), lut, rng.getrandbits(32)


def _conv0_want(pristine, pitch, src, prev, light, lut, halfw, rows, is555, dst0):
    """The original loops, run in the emulator; the destination afterwards."""
    emu = Emu(pristine, heap_size=HEAP)
    src_va = emu.alloc(len(src) + 16) + 8
    emu.w32(src_va - 4, prev)                               # row 0 reads this
    emu.write(src_va, src)
    light_va, lut_va, dst_va = (emu.alloc(len(b) + 16) for b in (light, lut, dst0))
    for va, b in ((light_va, light), (lut_va, lut), (dst_va, dst0)):
        emu.write(va, b)
    frame = emu.alloc(0x100)
    ebp = frame + 0x80
    for off, v in ((-0x24, pitch), (-0x18, src_va), (-0x14, rows), (-0x10, dst_va),
                   (-0xC, halfw), (-0x8, lut_va), (-0x4, light_va)):
        emu.w32(ebp + off, v)
    this = emu.alloc(0x100)
    emu.w32(this + 0x44, 1 if is555 else 0)
    emu.run_range(CONV0_LOOPS, CONV0_END,
                  {"ebp": ebp, "esi": this, "esp": STACK_TOP - 0x100})
    want = emu.read(dst_va, len(dst0))
    assert want != dst0, "the original wrote nothing: a vacuous test"
    return want


def _conv0_case(pristine, seed, halfw, rows, is555, pad=20):
    rng = random.Random(seed)
    pitch = 4 * halfw + pad                 # bytes; wider than a row: the gap shows
    src, light, lut, prev = _conv0_inputs(rng, halfw, rows)
    dst0 = bytes([FILL]) * (pitch * 2 * rows + 16)
    want = _conv0_want(pristine, pitch, src, prev, light, lut, halfw, rows,
                       is555, dst0)
    return pitch, src, prev, light, lut, dst0, want


C0_FORMATS = [pytest.param(False, id="565"), pytest.param(True, id="555")]


@pytest.mark.parametrize("is555", C0_FORMATS)
@pytest.mark.parametrize("halfw", [1, 2, 3, 5, 22, 23, 27])
def test_conv0_matches_original(pristine, render_lib, is555, halfw):
    """Odd widths, widths not a multiple of 4, an odd row count. Covers the
    WB[-1] read on row 0, the L[i+1] light offset, the averaged left pixel and
    the 565 last-pixel-of-even-rows quirk (the whole buffer is compared)."""
    pitch, src, prev, light, lut, dst0, want = _conv0_case(
        pristine, 31 + halfw, halfw, 5, is555)
    got = render_lib.conv0(dst0, pitch, src, prev, light, lut, halfw, 5,
                           1 if is555 else 0)
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", C0_FORMATS)
def test_conv0_typical_width_matches_original(pristine, render_lib, is555):
    """halfW 1280, the zoom-0 work width at 2560 output (a zero pitch gap too)."""
    pitch, src, prev, light, lut, dst0, want = _conv0_case(
        pristine, 41, 1280, 6, is555, pad=0)
    got = render_lib.conv0(dst0, pitch, src, prev, light, lut, 1280, 6,
                           1 if is555 else 0)
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", C0_FORMATS)
def test_conv0_row0_reads_the_dword_before_the_buffer(pristine, render_lib, is555):
    """Guards against a port that matches by accident: the dword before the
    work buffer changes the first output pixel of work row 0's two output
    rows (bytes 0-1 and pitch .. pitch + 1), and nothing else."""
    pitch, src, prev, light, lut, dst0, _ = _conv0_case(pristine, 43, 9, 3, is555)
    a = render_lib.conv0(dst0, pitch, src, prev, light, lut, 9, 3, int(is555))
    b = render_lib.conv0(dst0, pitch, src, prev ^ 0xFFFF, light, lut, 9, 3,
                         int(is555))
    changed = {i for i in range(len(a)) if a[i] != b[i]}
    assert changed, "the dword before the buffer changed nothing"
    assert changed <= {0, 1, pitch, pitch + 1}, sorted(changed)


@pytest.mark.parametrize("nthreads", [1, 2, 4, 8])
@pytest.mark.parametrize("is555", C0_FORMATS)
def test_conv0_bands_match_original(pristine, render_lib, is555, nthreads):
    """The pool splits 13 work rows into bands starting on odd and even rows
    (8 threads: 0, 1, 3, 4, 6, 8, 9, 11); each reads its predecessor's input
    pixel for column 0, never an output."""
    rows, halfw = 13, 23
    pitch, src, prev, light, lut, dst0, want = _conv0_case(
        pristine, 51, halfw, rows, is555)
    got = render_lib.conv0(dst0, pitch, src, prev, light, lut, halfw, rows,
                           int(is555), nthreads)
    assert got == want, f"{nthreads} threads: " + _diff(want, got, 2)


@pytest.mark.parametrize("is555", C0_FORMATS)
def test_conv0_bands_in_any_order_match_original(pristine, render_lib, is555):
    """Bands one row wide and odd, run in reverse order, one call each on the
    SAME destination: the result must not depend on order or on the split."""
    rows, halfw = 9, 17
    pitch, src, prev, light, lut, dst0, want = _conv0_case(
        pristine, 52, halfw, rows, is555)
    got = dst0
    for row0, row1 in [(7, 9), (3, 4), (0, 1), (4, 7), (1, 3)]:
        part = render_lib.conv0_band(got, pitch, src, prev, light, lut, halfw,
                                     rows, int(is555), row0, row1)
        got = bytes(part)
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", C0_FORMATS)
def test_conv0_large_multithreaded_matches_original(pristine, render_lib, is555):
    """Over BLR_MIN_PARALLEL_PIXELS (65536) work pixels, so the DLL's own
    thread-count rule would not drop it to one thread."""
    halfw, rows = 1281, 26                  # 2 * 1281 * 26 = 66612 strided pixels
    assert 2 * halfw * rows > 65536
    pitch, src, prev, light, lut, dst0, want = _conv0_case(
        pristine, 53, halfw, rows, is555)
    got = render_lib.conv0(dst0, pitch, src, prev, light, lut, halfw, rows,
                           int(is555), 8)
    assert got == want, _diff(want, got, 2)


# ------------------------------------ the unlit conversions (LightEffects off)
# 0x004104D0 (zoom 1/2) and the inline loops of 0x0040F820 (zoom 0): the lit
# loops with the light byte fixed at 0 (docs/superpowers/plans/
# 2026-12-07-unlit-conversion.md, "As read"). The tests run the pristine loops
# from the hook site (`cmp dword [esi+0x44],1`) to the closing rdtsc on a fake
# frame, as _conv_case / _conv0_want do for the lit loops.
CONVU_SITE = 0x00410538        # 0x004104D0: `cmp [esi+0x44], 1` / jne 0x004105E3
CONVU_END = 0x0041067F         # its closing `rdtsc`
CONV0U_SITE = 0x0040F8F7       # 0x0040F820's zoom-0 loops: `cmp [esi+0x44], 1`
CONV0U_END = 0x0040FB0C        # their closing `rdtsc`
MAX_ROWS = 0x8000              # config.h BLR_MAX_ROWS


def _convu_inputs(rng, n):
    """n work pixels (channel extremes first, then random: about half with
    bit 15 set, which reaches the 555 red index, 32..63) and a random LUT."""
    work = [rng.getrandbits(32) for _ in range(n)]
    work[:6] = [0, 0xFFFF, 0xFFFF0000, 0xFFFFFFFF, 0x8000, 0x7FFF][:n]
    lut = struct.pack("<32768H", *(rng.getrandbits(16) for _ in range(32768)))
    return struct.pack(f"<{n}I", *work), lut


def _convu_want(pristine, pitch, src, lut, width, rows, is555, dst0):
    """0x004104D0's loops in the emulator. Frame: [ebp-0x18] src, [ebp-0x14]
    rows, [ebp-0x10] dst, [ebp-0xc] width, [ebp-8] LUT, [ebp-4] pitch."""
    emu = Emu(pristine, heap_size=HEAP)
    src_va, lut_va, dst_va = (emu.alloc(len(b) + 16) for b in (src, lut, dst0))
    for va, b in ((src_va, src), (lut_va, lut), (dst_va, dst0)):
        emu.write(va, b)
    frame = emu.alloc(0x100)
    ebp = frame + 0x80
    for off, v in ((-0x18, src_va), (-0x14, rows), (-0x10, dst_va), (-0xC, width),
                   (-0x8, lut_va), (-0x4, pitch)):
        emu.w32(ebp + off, v)
    this = emu.alloc(0x100)
    emu.w32(this + 0x44, 1 if is555 else 0)
    emu.run_range(CONVU_SITE, CONVU_END,
                  {"ebp": ebp, "esi": this, "esp": STACK_TOP - 0x100})
    want = emu.read(dst_va, len(dst0))
    assert want != dst0, "the original wrote nothing: a vacuous test"
    return want


def _convu_case(pristine, seed, is555, width=CW, rows=CROWS, pitch=PITCH):
    rng = random.Random(seed)
    src, lut = _convu_inputs(rng, width * rows)
    # the last row ends at pitch * (rows - 1) + 2 * width: past pitch * rows
    # when the rows overlap
    dst0 = bytes([FILL]) * (max(pitch * rows, pitch * (rows - 1) + 2 * width) + 16)
    want = _convu_want(pristine, pitch, src, lut, width, rows, is555, dst0)
    return src, lut, dst0, want


U_FORMATS = [pytest.param(False, id="565"), pytest.param(True, id="555")]


@pytest.mark.parametrize("is555", U_FORMATS)
@pytest.mark.parametrize("width", [2, 22, 48, 66])
def test_convu_matches_original(pristine, render_lib, is555, width):
    src, lut, dst0, want = _convu_case(pristine, 60 + width, is555, width=width,
                                       rows=7, pitch=2 * width + 20)
    got = render_lib.convu(dst0, 2 * width + 20, src, lut, width, 7, int(is555))
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", U_FORMATS)
def test_convu_typical_width_matches_original(pristine, render_lib, is555):
    """W 2560 at a zero pitch gap, through the hook (three rows: 7680
    pixels, under the pool's threshold, so one thread)."""
    src, lut, dst0, want = _convu_case(pristine, 61, is555, width=2560, rows=3,
                                       pitch=2 * 2560)
    ret, got = render_lib.convu_hook(dst0, 2 * 2560, src, lut, 2560, 3, int(is555), 8)
    assert ret == 1
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", U_FORMATS)
def test_convu_bit15_reaches_the_red_index(pristine, render_lib, is555):
    """Review focus 2: 555 takes red as c >> 10 with bit 15 kept (index
    32..63, as the lit loop); 565's c >> 11 has it anyway. Every pixel here
    has bit 15 set, and the result differs from the same pixels with it
    clear, so a port masking the index would fail."""
    rng = random.Random(62)
    width, rows, pitch = 24, 5, 2 * 24 + 8
    words = [rng.getrandbits(32) | 0x8000 for _ in range(width * rows)]
    src = struct.pack(f"<{len(words)}I", *words)
    clear = struct.pack(f"<{len(words)}I", *(w & ~0x8000 for w in words))
    lut = struct.pack("<32768H", *(rng.getrandbits(16) for _ in range(32768)))
    dst0 = bytes([FILL]) * (pitch * rows + 16)
    want = _convu_want(pristine, pitch, src, lut, width, rows, is555, dst0)
    got = render_lib.convu(dst0, pitch, src, lut, width, rows, int(is555))
    assert got == want, _diff(want, got, 2)
    assert render_lib.convu(dst0, pitch, clear, lut, width, rows, int(is555)) != got


@pytest.mark.parametrize("is555", U_FORMATS)
@pytest.mark.parametrize("nthreads", [2, 3, 7])
def test_convu_bands_match_original(pristine, render_lib, is555, nthreads):
    src, lut, dst0, want = _convu_case(pristine, 63, is555, width=22, rows=13,
                                       pitch=2 * 22 + 6)
    got = render_lib.convu(dst0, 2 * 22 + 6, src, lut, 22, 13, int(is555), nthreads)
    assert got == want, f"{nthreads} threads: " + _diff(want, got, 2)


@pytest.mark.parametrize("is555", U_FORMATS)
def test_convu_bands_in_any_order_match_original(pristine, render_lib, is555):
    """Bands run in reverse order, one call each on the SAME destination."""
    width, rows, pitch = 18, 9, 2 * 18 + 10
    src, lut, dst0, want = _convu_case(pristine, 64, is555, width=width, rows=rows,
                                       pitch=pitch)
    got = dst0
    for row0, row1 in [(7, 9), (3, 4), (0, 1), (4, 7), (1, 3)]:
        got = render_lib.convu_band(got, pitch, src, lut, width, rows, int(is555),
                                    row0, row1)
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", U_FORMATS)
def test_convu_large_through_the_hook_matches_original(pristine, render_lib, is555):
    """Over BLR_MIN_PARALLEL_PIXELS, at 8 threads through the hook's thread
    rule: the pool runs it in bands."""
    width, rows = 512, 130                  # 66560 pixels
    assert width * rows > 65536
    src, lut, dst0, want = _convu_case(pristine, 65, is555, width=width, rows=rows,
                                       pitch=2 * width + 4)
    assert render_lib.conv_threads(width, rows, 2 * width + 4, 8) == 8
    ret, got = render_lib.convu_hook(dst0, 2 * width + 4, src, lut, width, rows,
                                     int(is555), 8)
    assert ret == 1
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", U_FORMATS)
@pytest.mark.parametrize("overlap", ["one-pixel", "half-row", "zero-pitch"])
def test_convu_overlapping_rows_match_original(pristine, render_lib, is555, overlap):
    """pitch < 2 * width: each output row overwrites the end of the one above
    (or, at pitch 0, all of it), top-down in the original. The hook runs it
    on one thread (blr_conv_threads), as blr_convert: the original's bytes at
    8 threads and over BLR_MIN_PARALLEL_PIXELS."""
    width, rows = 256, 260                  # 66560 pixels
    pitch = {"one-pixel": 2 * width - 2, "half-row": width, "zero-pitch": 0}[overlap]
    src, lut, dst0, want = _convu_case(pristine, 66, is555, width=width, rows=rows,
                                       pitch=pitch)
    ret, got = render_lib.convu_hook(dst0, pitch, src, lut, width, rows, int(is555), 8)
    assert ret == 1
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", U_FORMATS)
@pytest.mark.parametrize("width", [0, 1, 5])
def test_convu_original_runs_away_on_odd_or_zero_width(pristine, is555, width):
    """Review focus 3, as read and run: the loops step two pixels until ecx
    reaches 0 from -width (`add ecx,2 / jne`), so with an odd width (or 0) ecx
    never hits 0: the original writes on past the row and reads past the
    source until it faults. No defined result to match: the hook declines
    these widths (test_convu_hook_declines), so the game keeps its own
    code."""
    from unicorn import UcError, UC_ERR_READ_UNMAPPED, UC_ERR_WRITE_UNMAPPED
    rows, pitch = 3, 64
    emu = Emu(pristine, heap_size=HEAP)
    src_va = emu.alloc(4 * max(width, 1) * rows + 64)
    lut_va, dst_va = emu.alloc(0x10000), emu.alloc(0x1000)
    frame = emu.alloc(0x100)
    ebp = frame + 0x80
    for off, v in ((-0x18, src_va), (-0x14, rows), (-0x10, dst_va), (-0xC, width),
                   (-0x8, lut_va), (-0x4, pitch)):
        emu.w32(ebp + off, v)
    this = emu.alloc(0x100)
    emu.w32(this + 0x44, 1 if is555 else 0)
    # A real pass of 3 short rows takes a few hundred instructions: the
    # original either faults on unmapped memory or is still in its loops
    # after 5 million (never at the resume point).
    try:
        emu.run_range(CONVU_SITE, CONVU_END,
                      {"ebp": ebp, "esi": this, "esp": STACK_TOP - 0x100},
                      max_insns=5_000_000)
    except UcError as fault:
        assert fault.errno in (UC_ERR_READ_UNMAPPED, UC_ERR_WRITE_UNMAPPED), fault
    except RuntimeError:
        eip = _eip(emu)
        assert 0x00410542 <= eip < CONVU_END, f"stopped outside the loops: {eip:#010x}"
    else:
        pytest.fail("the original reached its resume point with this width")


def test_convu_gate(render_lib):
    """config.c's blr_convu_ok: width even and nonzero, rows 1 ..
    BLR_MAX_ROWS (no pitch condition: overlapping rows run on one thread)."""
    assert render_lib.convu_ok(2, 1) == 1
    assert render_lib.convu_ok(2560, 1352) == 1
    assert render_lib.convu_ok(2, MAX_ROWS) == 1
    for width, rows in ((0, 5), (1, 5), (2559, 5), (0xFFFFFFFF, 5), (4, 0),
                        (4, MAX_ROWS + 1), (4, (0 - 88) & 0xFFFFFFFF)):
        assert render_lib.convu_ok(width, rows) == 0, (width, rows)


@pytest.mark.parametrize("width,rows", [(0, 4), (1, 4), (23, 4), (24, 0),
                                        (24, MAX_ROWS + 1)])
def test_convu_hook_declines(render_lib, width, rows):
    """The hook returns 0 and writes nothing when its gate fails: the exe's
    thunk then replays the original."""
    dst0 = bytes([FILL]) * 512
    ret, got = render_lib.convu_hook(dst0, 64, bytes(4 * 24 * 4), bytes(65536), width,
                                     rows, 0, 8)
    assert ret == 0 and got == dst0


def _conv0u_want(pristine, pitch, src, prev, lut, halfw, rows, is555, dst0):
    """0x0040F820's zoom-0 loops in the emulator. Frame: [ebp-0x20] pitch,
    [ebp-0x14] src, [ebp-0x10] work rows, [ebp-0xc] dst, [ebp-8] halfW,
    [ebp-4] LUT. The work buffer is preceded by the dword `prev`."""
    emu = Emu(pristine, heap_size=HEAP)
    src_va = emu.alloc(len(src) + 16) + 8
    emu.w32(src_va - 4, prev)                               # row 0 reads this
    emu.write(src_va, src)
    lut_va, dst_va = (emu.alloc(len(b) + 16) for b in (lut, dst0))
    for va, b in ((lut_va, lut), (dst_va, dst0)):
        emu.write(va, b)
    frame = emu.alloc(0x100)
    ebp = frame + 0x80
    for off, v in ((-0x20, pitch), (-0x14, src_va), (-0x10, rows), (-0xC, dst_va),
                   (-0x8, halfw), (-0x4, lut_va)):
        emu.w32(ebp + off, v)
    this = emu.alloc(0x100)
    emu.w32(this + 0x44, 1 if is555 else 0)
    emu.run_range(CONV0U_SITE, CONV0U_END,
                  {"ebp": ebp, "esi": this, "esp": STACK_TOP - 0x100})
    want = emu.read(dst_va, len(dst0))
    assert want != dst0, "the original wrote nothing: a vacuous test"
    return want


def _conv0u_case(pristine, seed, halfw, rows, is555, pad=20):
    rng = random.Random(seed)
    pitch = 4 * halfw + pad                 # bytes; wider than a row: the gap shows
    src, lut = _convu_inputs(rng, 2 * halfw * rows)
    prev = rng.getrandbits(32)
    dst0 = bytes([FILL]) * (pitch * 2 * rows + 16)
    want = _conv0u_want(pristine, pitch, src, prev, lut, halfw, rows, is555, dst0)
    return pitch, src, prev, lut, dst0, want


@pytest.mark.parametrize("is555", U_FORMATS)
@pytest.mark.parametrize("halfw", [1, 2, 3, 5, 22, 23, 27])
def test_conv0u_matches_original(pristine, render_lib, is555, halfw):
    """Odd widths, widths not a multiple of 4, an odd row count; the whole
    buffer is compared (gaps, both output rows, each row's last dword)."""
    pitch, src, prev, lut, dst0, want = _conv0u_case(pristine, 70 + halfw, halfw, 5,
                                                     is555)
    got = render_lib.conv0u(dst0, pitch, src, prev, lut, halfw, 5, int(is555))
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", U_FORMATS)
@pytest.mark.parametrize("halfw", [22, 23])
def test_conv0u_end_of_row_store_is_the_high_word(pristine, render_lib, is555, halfw):
    """Review focus 1: after each work row both formats store bx after
    `shr ebx,16` at [edi-2], the HIGH word the row's last dword already
    holds (the lit zoom-0 565 loop stores the low word there instead). So
    in the original, the last dword of output row 2r equals that of row
    2r+1 (which no such store touches), and the port, which omits the
    store, writes the same bytes; the lit quirk would differ."""
    rows = 4
    pitch, src, prev, lut, dst0, want = _conv0u_case(pristine, 80 + halfw, halfw, rows,
                                                     is555)
    for r in range(rows):
        at = 2 * r * pitch + 4 * halfw - 4
        assert want[at:at + 4] == want[at + pitch:at + pitch + 4], r
    got = render_lib.conv0u(dst0, pitch, src, prev, lut, halfw, rows, int(is555))
    assert got == want, _diff(want, got, 2)
    # the lit 565 quirk (the low word at [edi-2]) would change these bytes
    lows = {want[2 * r * pitch + 4 * halfw - 4:2 * r * pitch + 4 * halfw - 2]
            != want[2 * r * pitch + 4 * halfw - 2:2 * r * pitch + 4 * halfw]
            for r in range(rows)}
    assert True in lows, "every last pixel's halves equal: a vacuous test"


@pytest.mark.parametrize("is555", U_FORMATS)
def test_conv0u_typical_width_matches_original(pristine, render_lib, is555):
    """halfW 1280, the zoom-0 work width at 2560 output (a zero pitch gap)."""
    pitch, src, prev, lut, dst0, want = _conv0u_case(pristine, 90, 1280, 6, is555,
                                                     pad=0)
    ret, got = render_lib.conv0u_hook(dst0, pitch, src, prev, lut, 1280, 6,
                                      int(is555), 8)
    assert ret == 1
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", U_FORMATS)
def test_conv0u_row0_reads_the_dword_before_the_buffer(pristine, render_lib, is555):
    """The dword before the work buffer changes the first output pixel of
    work row 0's two output rows (bytes 0-1 and pitch .. pitch + 1, the low
    word: the average), and nothing else -- in the original and the port."""
    pitch, src, prev, lut, dst0, want = _conv0u_case(pristine, 91, 9, 3, is555)
    a = render_lib.conv0u(dst0, pitch, src, prev, lut, 9, 3, int(is555))
    b = render_lib.conv0u(dst0, pitch, src, prev ^ 0xFFFF, lut, 9, 3, int(is555))
    assert a == want
    assert b == _conv0u_want(pristine, pitch, src, prev ^ 0xFFFF, lut, 9, 3, is555,
                             dst0)
    changed = {i for i in range(len(a)) if a[i] != b[i]}
    assert changed, "the dword before the buffer changed nothing"
    assert changed <= {0, 1, pitch, pitch + 1}, sorted(changed)


@pytest.mark.parametrize("nthreads", [1, 2, 4, 8])
@pytest.mark.parametrize("is555", U_FORMATS)
def test_conv0u_bands_match_original(pristine, render_lib, is555, nthreads):
    """13 work rows in bands starting on odd and even rows; each reads its
    predecessor's input pixel for column 0, never an output."""
    rows, halfw = 13, 23
    pitch, src, prev, lut, dst0, want = _conv0u_case(pristine, 92, halfw, rows, is555)
    got = render_lib.conv0u(dst0, pitch, src, prev, lut, halfw, rows, int(is555),
                            nthreads)
    assert got == want, f"{nthreads} threads: " + _diff(want, got, 2)


@pytest.mark.parametrize("is555", U_FORMATS)
def test_conv0u_bands_in_any_order_match_original(pristine, render_lib, is555):
    rows, halfw = 9, 17
    pitch, src, prev, lut, dst0, want = _conv0u_case(pristine, 93, halfw, rows, is555)
    got = dst0
    for row0, row1 in [(7, 9), (3, 4), (0, 1), (4, 7), (1, 3)]:
        got = render_lib.conv0u_band(got, pitch, src, prev, lut, halfw, rows,
                                     int(is555), row0, row1)
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", U_FORMATS)
def test_conv0u_large_through_the_hook_matches_original(pristine, render_lib, is555):
    """Over BLR_MIN_PARALLEL_PIXELS output pixels, at 8 threads through the
    hook (blr_convert0's thread rule): the pool runs it in bands."""
    halfw, rows = 1281, 26
    assert 4 * halfw * rows > 65536
    pitch, src, prev, lut, dst0, want = _conv0u_case(pristine, 94, halfw, rows, is555)
    ret, got = render_lib.conv0u_hook(dst0, pitch, src, prev, lut, halfw, rows,
                                      int(is555), 8)
    assert ret == 1
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("halfw,rows,pitch", [(0, 4, 64), (9, 0, 64), (9, 4, 35),
                                              (9, MAX_ROWS + 1, 64)])
def test_conv0u_hook_declines(render_lib, halfw, rows, pitch):
    """blr_convert0's gate (blr_zoom0_ok): halfW and rows nonzero, rows at
    most BLR_MAX_ROWS, pitch >= 4 * halfW. Otherwise 0, nothing written."""
    dst0 = bytes([FILL]) * 1024
    ret, got = render_lib.conv0u_hook(dst0, pitch, bytes(4 * 18 * 4), 0, bytes(65536),
                                      halfw, rows, 0, 8)
    assert ret == 0 and got == dst0


def test_lit_and_unlit_differ_only_where_the_light_enters(pristine, render_lib):
    """A cross-check of the shared bodies: the zoom 1/2 unlit port equals the
    lit port with a light map of zeros."""
    rng = random.Random(95)
    width, rows, pitch = 30, 6, 2 * 30 + 4
    src, lut = _convu_inputs(rng, width * rows)
    dst0 = bytes([FILL]) * (pitch * rows + 16)
    for is555 in (0, 1):
        assert (render_lib.convu(dst0, pitch, src, lut, width, rows, is555)
                == render_lib.conv(dst0, pitch, src, bytes(width * rows), lut, width,
                                   rows, is555))


# ------------------------------------------------- the heat haze (0x004106C0, 0x00410170)
# Both passes displace their source reads by a byte offset from a 32 x 24 wave
# table, row phase (r mod 24) * 32. The work buffer is given SLACK dwords past
# its last row: the offsets (0..255) reach up to 255 dwords past a row's end,
# into the game's 88 spare rows, and the port must read those same dwords.
HAZE_SLACK = 256
WAVE_BYTES = 0x300


def _haze_wave(rng, kind="mixed"):
    """A wave table: 'mixed' is half small offsets (the shipped tables hold
    only 0 and 1), half any byte; 'max' is every offset 255."""
    if kind == "max":
        return bytes([0xFF]) * WAVE_BYTES
    return bytes(rng.randrange(4) if rng.random() < 0.5 else rng.randrange(256)
                 for _ in range(WAVE_BYTES))


def _haze_src(rng, n):
    work = [rng.getrandbits(32) for _ in range(n)]
    work[:4] = [0, 0xFFFF, 0xFFFF0000, 0xFFFFFFFF][:n]      # channel extremes
    return struct.pack(f"<{n}I", *work)


def _haze_frame(emu, slots, this_555):
    frame = emu.alloc(0x100)
    ebp = frame + 0x80
    for off, v in slots:
        emu.w32(ebp + off, v)
    this = emu.alloc(0x100)
    emu.w32(this + 0x44, 1 if this_555 else 0)
    return ebp, this


def _haze_want(pristine, zoom0, pitch, src, prev, lut, wave, size, rows, is555, dst0):
    """The original loops, run in the emulator from the hook site to the
    resume point on a fake frame; the destination afterwards. The work buffer
    is preceded by the dword `prev`."""
    emu = Emu(pristine, heap_size=HEAP)
    src_va = emu.alloc(len(src) + 16) + 8
    emu.w32(src_va - 4, prev)
    emu.write(src_va, src)
    lut_va, wave_va, dst_va = (emu.alloc(len(b) + 16) for b in (lut, wave, dst0))
    for va, b in ((lut_va, lut), (wave_va, wave), (dst_va, dst0)):
        emu.write(va, b)
    if zoom0:
        # 0x00410170: [ebp-0x28] pitch, [ebp-0x1c] work buffer, [ebp-0x18]
        # work rows, [ebp-0x14] destination, [ebp-0x10] halfW, [ebp-0xc] wave,
        # [ebp-8] LUT, [ebp-4] phase (0 on entry)
        ebp, this = _haze_frame(emu, ((-0x28, pitch), (-0x1C, src_va), (-0x18, rows),
                                      (-0x14, dst_va), (-0x10, size), (-0xC, wave_va),
                                      (-0x8, lut_va), (-0x4, 0)), is555)
        emu.run_range(HAZE0_SITE, HAZE0_END,
                      {"ebp": ebp, "esi": this, "esp": STACK_TOP - 0x100})
    else:
        # 0x004106C0: [ebp-0x20] work buffer, [ebp-0x1c] rows, [ebp-0x18]
        # destination, [ebp-0x14] width, [ebp-0x10] wave, [ebp-0xc] LUT,
        # [ebp-4] phase (0 on entry); the pitch is in ecx at the site
        ebp, this = _haze_frame(emu, ((-0x20, src_va), (-0x1C, rows), (-0x18, dst_va),
                                      (-0x14, size), (-0x10, wave_va), (-0xC, lut_va),
                                      (-0x4, 0)), is555)
        emu.run_range(HAZE_SITE, HAZE_END, {"ebp": ebp, "esi": this, "ecx": pitch,
                                            "esp": STACK_TOP - 0x100})
    want = emu.read(dst_va, len(dst0))
    assert want != dst0, "the original wrote nothing: a vacuous test"
    return want


def _haze_case(pristine, seed, zoom0, size, rows, is555, pad=20, wave="mixed"):
    """Random inputs and the original's output. `size` is the width (zoom
    1/2) or halfW (zoom 0)."""
    rng = random.Random(seed)
    if zoom0:
        stride, pitch, out_rows = 2 * size, 4 * size + pad, 2 * rows
    else:
        stride, pitch, out_rows = size, 2 * size + pad, rows
    src = _haze_src(rng, stride * rows + HAZE_SLACK)
    lut = struct.pack("<32768H", *(rng.getrandbits(16) for _ in range(32768)))
    w = _haze_wave(rng, wave)
    prev = rng.getrandbits(32)
    dst0 = bytes([FILL]) * (pitch * out_rows + 16)
    want = _haze_want(pristine, zoom0, pitch, src, prev, lut, w, size, rows,
                      is555, dst0)
    return pitch, src, prev, lut, w, dst0, want


def _haze_run(render_lib, zoom0, case, size, rows, is555, nthreads=1):
    pitch, src, prev, lut, w, dst0, _ = case
    if zoom0:
        return render_lib.haze0(dst0, pitch, src, prev, lut, w, size, rows,
                                int(is555), nthreads)
    return render_lib.haze(dst0, pitch, src, lut, w, size, rows, int(is555),
                           nthreads)


HZ_FORMATS = C0_FORMATS


@pytest.mark.parametrize("is555", HZ_FORMATS)
@pytest.mark.parametrize("width", [2, 4, 22, 32, 46, 64, 94])
def test_haze_matches_original(pristine, render_lib, is555, width):
    """0x004106C0. Widths that are not a multiple of 32 (2, 4, 22, 46, 94) make
    the wave index (c - W) & 31 differ from c & 31; 29 rows wrap the 24-row
    phase. The wave offsets read past every row's end, the last rows into the
    slack after the buffer."""
    case = _haze_case(pristine, 61 + width, False, width, 29, is555)
    got = _haze_run(render_lib, False, case, width, 29, is555)
    assert got == case[-1], _diff(case[-1], got, 2)


@pytest.mark.parametrize("is555", HZ_FORMATS)
@pytest.mark.parametrize("width", [1366, 1920])
def test_haze_typical_width_matches_original(pristine, render_lib, is555, width):
    """1366 (not a multiple of 32) and 1920, with a zero pitch gap."""
    case = _haze_case(pristine, 62, False, width, 5, is555, pad=0)
    got = _haze_run(render_lib, False, case, width, 5, is555)
    assert got == case[-1], _diff(case[-1], got, 2)


@pytest.mark.parametrize("is555", HZ_FORMATS)
def test_haze_max_offsets_read_the_spare_rows(pristine, render_lib, is555):
    """Every offset 255: every read lands 255 or 256 dwords on, so the last
    rows read only the slack past the buffer, as the game's spare rows."""
    case = _haze_case(pristine, 63, False, 46, 7, is555, wave="max")
    got = _haze_run(render_lib, False, case, 46, 7, is555)
    assert got == case[-1], _diff(case[-1], got, 2)


@pytest.mark.parametrize("nthreads", [1, 2, 4, 8])
@pytest.mark.parametrize("is555", HZ_FORMATS)
def test_haze_bands_match_original(pristine, render_lib, is555, nthreads):
    """53 rows through the pool: bands start past the 24-row phase wrap, each
    computing its phase from its first row."""
    case = _haze_case(pristine, 64, False, 22, 53, is555)
    got = _haze_run(render_lib, False, case, 22, 53, is555, nthreads)
    assert got == case[-1], f"{nthreads} threads: " + _diff(case[-1], got, 2)


@pytest.mark.parametrize("is555", HZ_FORMATS)
def test_haze_bands_in_any_order_match_original(pristine, render_lib, is555):
    rows, width = 50, 46
    pitch, src, _, lut, w, dst0, want = _haze_case(pristine, 65, False, width,
                                                   rows, is555)
    got = dst0
    for row0, row1 in [(47, 50), (25, 26), (0, 1), (24, 25), (26, 47), (1, 24)]:
        got = render_lib.haze_band(got, pitch, src, lut, w, width, rows,
                                   int(is555), row0, row1)
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", HZ_FORMATS)
def test_haze_large_multithreaded_matches_original(pristine, render_lib, is555):
    """Over BLR_MIN_PARALLEL_PIXELS (65536): 1366 x 50 = 68300 pixels."""
    width, rows = 1366, 50
    assert width * rows > 65536
    case = _haze_case(pristine, 66, False, width, rows, is555)
    got = _haze_run(render_lib, False, case, width, rows, is555, 8)
    assert got == case[-1], _diff(case[-1], got, 2)


@pytest.mark.parametrize("width,rows", [(0, 5), (22, 0), (21, 5)],
                         ids=["no-width", "no-rows", "odd-width"])
def test_haze_degenerate_sizes_write_nothing(render_lib, width, rows):
    """The original never ends on these (2^31 / 2^32 iterations: it faults);
    the port writes nothing, and the hook must not send them."""
    rng = random.Random(67)
    src = _haze_src(rng, 64 * 8 + HAZE_SLACK)
    lut = bytes(65536)
    dst0 = bytes([FILL]) * 1024
    for nthreads in (1, 8):
        got = render_lib.haze(dst0, 64, src, lut, _haze_wave(rng), width, rows,
                              0, nthreads)
        assert got == dst0


@pytest.mark.parametrize("is555", HZ_FORMATS)
@pytest.mark.parametrize("halfw", [1, 2, 3, 5, 22, 23, 27, 33])
def test_haze0_matches_original(pristine, render_lib, is555, halfw):
    """0x00410170. Odd halfW and halfW not a multiple of 32 (the (i - halfW)
    & 31 index); 29 work rows wrap the 24-row phase. Both pixels of a pair
    use the same offset; reads run past the row into the slack."""
    case = _haze_case(pristine, 71 + halfw, True, halfw, 29, is555)
    got = _haze_run(render_lib, True, case, halfw, 29, is555)
    assert got == case[-1], _diff(case[-1], got, 2)


@pytest.mark.parametrize("is555", HZ_FORMATS)
@pytest.mark.parametrize("halfw", [683, 960])
def test_haze0_typical_width_matches_original(pristine, render_lib, is555, halfw):
    """halfW 683 (1366 output) and 960 (1920), with a zero pitch gap."""
    case = _haze_case(pristine, 72, True, halfw, 4, is555, pad=0)
    got = _haze_run(render_lib, True, case, halfw, 4, is555)
    assert got == case[-1], _diff(case[-1], got, 2)


@pytest.mark.parametrize("is555", HZ_FORMATS)
def test_haze0_max_offsets_read_the_spare_rows(pristine, render_lib, is555):
    case = _haze_case(pristine, 73, True, 23, 7, is555, wave="max")
    got = _haze_run(render_lib, True, case, 23, 7, is555)
    assert got == case[-1], _diff(case[-1], got, 2)


@pytest.mark.parametrize("is555", HZ_FORMATS)
def test_haze0_row0_reads_the_dword_before_the_buffer(pristine, render_lib, is555):
    """With offset 0 at row 0, pixel 0 (wave byte (0 - halfW) & 31), its left
    neighbour is the dword before the work buffer: that dword changes the
    output, as it does in the original."""
    halfw, rows = 9, 3
    pitch, src, prev, lut, w, dst0, _ = _haze_case(pristine, 74, True, halfw,
                                                    rows, is555)
    w = bytearray(w)
    w[(0 - halfw) & 31] = 0
    w = bytes(w)
    want = _haze_want(pristine, True, pitch, src, prev, lut, w, halfw, rows,
                      is555, dst0)
    a = render_lib.haze0(dst0, pitch, src, prev, lut, w, halfw, rows, int(is555))
    b = render_lib.haze0(dst0, pitch, src, prev ^ 0xFFFF, lut, w, halfw, rows,
                         int(is555))
    assert a == want, _diff(want, a, 2)
    assert a != b


@pytest.mark.parametrize("nthreads", [1, 2, 4, 8])
@pytest.mark.parametrize("is555", HZ_FORMATS)
def test_haze0_bands_match_original(pristine, render_lib, is555, nthreads):
    case = _haze_case(pristine, 75, True, 23, 53, is555)
    got = _haze_run(render_lib, True, case, 23, 53, is555, nthreads)
    assert got == case[-1], f"{nthreads} threads: " + _diff(case[-1], got, 2)


@pytest.mark.parametrize("is555", HZ_FORMATS)
def test_haze0_bands_in_any_order_match_original(pristine, render_lib, is555):
    rows, halfw = 50, 17
    pitch, src, prev, lut, w, dst0, want = _haze_case(pristine, 76, True, halfw,
                                                      rows, is555)
    got = dst0
    for row0, row1 in [(47, 50), (25, 26), (0, 1), (24, 25), (26, 47), (1, 24)]:
        got = render_lib.haze0_band(got, pitch, src, prev, lut, w, halfw, rows,
                                    int(is555), row0, row1)
    assert got == want, _diff(want, got, 2)


@pytest.mark.parametrize("is555", HZ_FORMATS)
def test_haze0_large_multithreaded_matches_original(pristine, render_lib, is555):
    """Over 65536 work-buffer pixels: 2 * 683 x 50 = 68300."""
    halfw, rows = 683, 50
    assert 2 * halfw * rows > 65536
    case = _haze_case(pristine, 77, True, halfw, rows, is555)
    got = _haze_run(render_lib, True, case, halfw, rows, is555, 8)
    assert got == case[-1], _diff(case[-1], got, 2)


@pytest.mark.parametrize("halfw,rows", [(0, 5), (11, 0)], ids=["no-width", "no-rows"])
def test_haze0_degenerate_sizes_write_nothing(render_lib, halfw, rows):
    rng = random.Random(78)
    src = _haze_src(rng, 64 * 8 + HAZE_SLACK)
    lut = bytes(65536)
    dst0 = bytes([FILL]) * 1024
    for nthreads in (1, 8):
        got = render_lib.haze0(dst0, 64, src, 0, lut, _haze_wave(rng), halfw,
                               rows, 0, nthreads)
        assert got == dst0


# ---------------------------------------------------------------- run_range
def test_run_range_stops_at_the_address(pristine):
    """run_range runs straight-line code and stops on reaching `stop`,
    without running it: 0x00401350's first two instructions."""
    emu = Emu(pristine)
    emu.w32(STACK_TOP - 0x100 + 0x2C, 0x1234)
    emu.run_range(0x00401350, 0x00401356, {"esp": STACK_TOP - 0x100, "eax": 0})
    assert emu.reg("eax") == 0x1234
    assert _eip(emu) == 0x00401356


def test_run_range_raises_when_stop_is_never_reached(pristine):
    emu = Emu(pristine)
    loop = emu.alloc(16)
    emu.write(loop, b"\xeb\xfe")                     # jmp $
    with pytest.raises(RuntimeError):
        emu.run_range(loop, loop + 2, {"esp": STACK_TOP - 0x100}, max_insns=1000)


# ------------------------------------------------- the queue (phase 2 batch)
BQ_TILE = 128
BQ_SW, BQ_SH = 384, 256         # source image, dwords
BQ_DSTRIDE = 320                # destination dwords per row
BQ_DROWS = 520


def _tile_calls(rng, emu, ndst=1, cols=5, rows=8):
    """~cols x rows tile calls as the tile loop makes them: 128-px tiles on a
    grid with an ODD camera offset, so each tile boundary is shifted by one
    source pixel. That makes neighbouring tiles overlap by ONE OUTPUT COLUMN
    (the later call wins); it does NOT overlap tiles by a row: the vertical
    tile joints do not share an output row. Row overlap is tested separately
    (test_row_overlap_orders_calls). Each tile reads its own window of the
    source, so the shared pixels get different values from the two calls. Tables on the even tiles,
    modes 0..7 (tints and the carried-pixel modes), 0x10000 flags in the
    source; the colour globals change between calls."""
    src = _src_pixels(rng, BQ_SW * BQ_SH)
    tbl = bytes(rng.randrange(8) for _ in range(BQ_SW * BQ_SH))
    xs = [0] + [BQ_TILE * i - 1 for i in range(1, cols)]    # tile 0 is 127 wide
    ys = [0] + [BQ_TILE * i - 1 for i in range(1, rows)]
    calls = []
    for j, y in enumerate(ys):
        h = (ys[j + 1] - y) if j + 1 < len(ys) else 101
        for i, x in enumerate(xs):
            w = (xs[i + 1] - x) if i + 1 < len(xs) else 101
            k = j * cols + i
            calls.append((k % ndst, src, BQ_SW, (k * 37) % 250, (k * 29) % 120,
                          x, y, w, h, tbl if k % 2 == 0 else None,
                          _colours(emu, rng)))
    return calls, src, tbl


def _emu_batch(emu, calls, ndst, dstride=BQ_DSTRIDE, drows=BQ_DROWS):
    """The original 0x00401350 on each call in order. Returns the
    destinations' final bytes and their initial bytes."""
    dst0 = bytes([FILL]) * (4 * max(dstride, 64) * drows)    # dstride 0 still needs room
    vas = [emu.alloc(len(dst0)) for _ in range(ndst)]
    for va in vas:
        emu.write(va, dst0)
    allocs = {}
    for call in calls:
        src, tbl = call[1], call[9]
        for b in (src, tbl):
            if b is not None and id(b) not in allocs:
                allocs[id(b)] = emu.alloc(len(b))
                emu.write(allocs[id(b)], b)
    return vas, dst0, allocs


def _emu_run(emu, calls, vas, allocs, set_colours, kinds=None,
             dstride=BQ_DSTRIDE):
    for n, (di, src, ss, sx, sy, dx, dy, w, h, tbl, col) in enumerate(calls):
        set_colours(n)
        emu.call(BG1_COPY if kinds and kinds[n] else BG_COPY,
                 args=(allocs[id(src)] if src is not None else 0, ss,
                       vas[di], dstride, sx, sy, dx, dy, w, h,
                       allocs[id(tbl)] if tbl is not None else 0))
        assert _eip(emu) == 0x30000000, "the original did not return"


def _batch_reference(pristine, seed, ndst=1, cols=5, rows=8):
    rng = random.Random(seed)
    emu = Emu(pristine, heap_size=HEAP)
    calls, _, _ = _tile_calls(rng, emu, ndst, cols, rows)
    vas, dst0, allocs = _emu_batch(emu, calls, ndst)

    def set_colours(n):
        half, quart, t1c, t1e, t1a = calls[n][10]
        emu.write(MASKS_VA, struct.pack("<HH", quart, half))
        emu.write(TINTS_VA, struct.pack("<HI", t1a, t1c))
    _emu_run(emu, calls, vas, allocs, set_colours)
    want = [emu.read(va, len(dst0)) for va in vas]
    return calls, want, dst0


@pytest.mark.parametrize("nthreads", [1, 2, 4, 8])
def test_batch_matches_sequential_original(pristine, render_lib, nthreads):
    calls, want, dst0 = _batch_reference(pristine, 20)
    assert len(calls) == 40
    assert want[0] != dst0, "the original wrote nothing: a vacuous test"
    assert any(c[7] % 2 and c[8] % 2 for c in calls), "no odd-sized tile"
    got = render_lib.bg_batch([dst0], BQ_DSTRIDE, calls, nthreads)
    assert got[0] == want[0], f"{nthreads} threads: " + _diff(want[0], got[0])
    # The test is sensitive to call order: the same calls reversed give a
    # different destination, because the odd edge tiles overlap with
    # different values. A flush that ignored order would be caught.
    rev = render_lib.bg_batch([dst0], BQ_DSTRIDE, calls[::-1], nthreads)
    assert rev[0] != want[0], "overlap does not change the result: a vacuous order test"


def test_batch_end_to_end_on_two_destinations(pristine, render_lib):
    """End to end: tile calls alternating between two destination buffers
    (the queue flushes at each change). The refusal rule itself is
    test_queue_refuses_new_destination_and_cap."""
    calls, want, dst0 = _batch_reference(pristine, 21, ndst=2)
    assert want[0] != dst0 and want[1] != dst0
    got = render_lib.bg_batch([dst0, dst0], BQ_DSTRIDE, calls, 4)
    assert got[0] == want[0], _diff(want[0], got[0])
    assert got[1] == want[1], _diff(want[1], got[1])


# ------------------------------------- both kinds in one queue (Task 13)
def _kinds_reference(pristine, calls, kinds, dstride, drows):
    """The original, call by call (each kind's own function), on one
    destination. Returns (want, dst0, table_low16): the low 16 bits of each
    table's emulator address, for the C side to match (the 1:1 copy's carry
    starts from the table's address)."""
    emu = Emu(pristine, heap_size=HEAP)
    vas, dst0, allocs = _emu_batch(emu, calls, 1, dstride, drows)

    def set_colours(n):
        half, quart, t1c, t1e, t1a = calls[n][10]
        emu.write(MASKS_VA, struct.pack("<HH", quart, half))
        emu.write(TINTS_VA, struct.pack("<HI", t1a, t1c))
    _emu_run(emu, calls, vas, allocs, set_colours, kinds, dstride)
    low16 = {}
    for c in calls:
        if c[9] is not None:
            low16[id(c[9])] = allocs[id(c[9])] & 0xFFFF
    return emu.read(vas[0], len(dst0)), dst0, low16


def _mixed_calls(rng, emu):
    """The phase-2 tile grid (kind 0) with 1:1 tiles (kind 1) interleaved.
    The 1:1 tiles overlap each other by a few columns and rows (97 x 73
    steps, 101 x 77 tiles) and land on the halving tiles' output, so both
    orders matter. Colour globals change from call to call."""
    calls0, src, tbl = _tile_calls(rng, emu)
    calls, kinds = [], []
    k1 = []
    for j in range(3):
        for i in range(3):
            n = j * 3 + i
            k1.append((0, src, BQ_SW, (n * 41) % 250, (n * 23) % 150,
                       10 + 97 * i, 9 + 73 * j, 101, 77,
                       tbl if n % 3 else None, _colours(emu, rng)))
    for n, c in enumerate(calls0):
        calls.append(c)
        kinds.append(0)
        if n % 4 == 1 and k1:
            calls.append(k1.pop(0))
            kinds.append(1)
    for c in k1:
        calls.append(c)
        kinds.append(1)
    return calls, kinds


@pytest.mark.parametrize("nthreads", [1, 2, 4, 8])
def test_batch_mixed_kinds_matches_sequential(pristine, render_lib, nthreads):
    rng = random.Random(60)
    emu = Emu(pristine, heap_size=HEAP)
    calls, kinds = _mixed_calls(rng, emu)
    assert set(kinds) == {0, 1} and len(calls) == 49
    want, dst0, low16 = _kinds_reference(pristine, calls, kinds, BQ_DSTRIDE, BQ_DROWS)
    assert want != dst0, "the original wrote nothing: a vacuous test"
    got = render_lib.bg_batch_kinds([dst0], BQ_DSTRIDE, calls, kinds, nthreads,
                                    low16)[0]
    assert got == want, f"{nthreads} threads: " + _diff(want, got)
    # sensitive to order: the same calls reversed give a different result
    rev = render_lib.bg_batch_kinds([dst0], BQ_DSTRIDE, calls[::-1],
                                    kinds[::-1], nthreads, low16)[0]
    assert rev != want, "overlap does not change the result: a vacuous order test"


BIG_SW, BIG_SH = 700, 400       # a source big enough for >= 65536 output pixels


def _big_source(rng):
    """Source and table for the tests below. They need a total of at least
    BLR_MIN_PARALLEL_PIXELS (65536) output pixels, or the flush runs on the
    calling thread whatever nthreads is, and the test proves nothing."""
    return (_src_pixels(rng, BIG_SW * BIG_SH),
            bytes(rng.randrange(8) for _ in range(BIG_SW * BIG_SH)))


def _row_overlap_calls(rng, emu, kind):
    """Two tiles whose output shares exactly one ROW: A writes rows 0..R-1,
    B rows R-1..2R-2, over the same columns, with different source windows."""
    src, tbl = _big_source(rng)
    if kind:    # 200 rows each: A rows 0..199, B rows 199..398
        a = (0, src, BIG_SW, 0, 0, 3, 0, 300, 200, tbl, _colours(emu, rng))
        b = (0, src, BIG_SW, 150, 100, 3, 199, 300, 200, tbl, _colours(emu, rng))
    else:       # 150 rows each: A rows 0..149, B rows 149..298
        a = (0, src, BIG_SW, 0, 0, 6, 0, 600, 301, tbl, _colours(emu, rng))
        b = (0, src, BIG_SW, 100, 90, 6, 298, 600, 301, tbl, _colours(emu, rng))
    return [a, b]


@pytest.mark.parametrize("kind", [0, 1], ids=["halving", "1to1"])
def test_row_overlap_orders_calls(pristine, render_lib, kind):
    """Two calls that overlap by one output row, at 8 threads: the shared row
    must end up with the later call's pixels, in whichever band it falls."""
    rng = random.Random(61 + kind)
    emu = Emu(pristine, heap_size=HEAP)
    calls = _row_overlap_calls(rng, emu, kind)
    kinds = [kind, kind]
    want, dst0, low16 = _kinds_reference(pristine, calls, kinds, BQ_DSTRIDE, BQ_DROWS)
    assert want != dst0
    for nthreads in (1, 3, 8):
        got = render_lib.bg_batch_kinds([dst0], BQ_DSTRIDE, calls, kinds,
                                        nthreads, low16)[0]
        assert got == want, f"{nthreads} threads: " + _diff(want, got)
    rev = render_lib.bg_batch_kinds([dst0], BQ_DSTRIDE, calls[::-1], kinds,
                                    8, low16)[0]
    assert rev != want, "the shared row is not decided by call order: vacuous"


@pytest.mark.parametrize("what", ["kind0-spills", "kind1-spills", "dstride0"])
def test_spilling_call_runs_single_threaded_exactly(pristine, render_lib, what):
    """A call whose rows run past dstride (so one output row writes into the
    next) cannot be banded by row; neither can dstride 0. The flush then
    runs the whole queue on one thread, which is exactly the sequential
    original, even at 8 threads. The spilling call sits among well-behaved
    ones of both kinds."""
    rng = random.Random(62)
    emu = Emu(pristine, heap_size=HEAP)
    src, tbl = _big_source(rng)
    dstride = 0 if what == "dstride0" else BQ_DSTRIDE
    col = lambda: _colours(emu, rng)
    # kind 0 writes (dx >> 1) .. + ((w + 1) >> 1) of a row; kind 1 dx .. dx + w
    ok0 = (0, src, BIG_SW, 3, 4, 2, 2, 400, 300, tbl, col())     # 200 cols, 150 rows
    ok1 = (0, src, BIG_SW, 9, 5, 4, 60, 300, 200, tbl, col())    # 300 cols, 200 rows
    bad0 = (0, src, BIG_SW, 20, 20, 400, 10, 600, 300, tbl, col())   # 200 + 300 > 320
    bad1 = (0, src, BIG_SW, 20, 20, 100, 10, 300, 200, tbl, col())   # 100 + 300 > 320
    if what == "kind0-spills":
        calls, kinds = [ok0, bad0, ok1, ok0], [0, 0, 1, 1]
    elif what == "kind1-spills":
        calls, kinds = [ok0, bad1, ok1, ok0], [0, 1, 1, 0]
    else:
        calls, kinds = [ok0, ok1, ok0], [0, 1, 1]
    want, dst0, low16 = _kinds_reference(pristine, calls, kinds, dstride, BQ_DROWS)
    assert want != dst0
    for nthreads in (1, 8):
        got = render_lib.bg_batch_kinds([dst0], dstride, calls, kinds, nthreads,
                                        low16)[0]
        assert got == want, f"{nthreads} threads: " + _diff(want, got)


def test_queue_refuses_new_destination_and_cap(render_lib):
    """The split rule itself, deterministically: blr_bgq_push refuses (so the
    caller flushes first) on a dst change, on a dstride change with the SAME
    dst (the case where banding by row would break), and at the cap."""
    A, B = 0x10000, 0x20000
    assert render_lib.bgq_probe([(A, 16), (A, 16), (B, 16), (A, 17), (A, 16)])         == ([1, 1, 0, 0, 1], 3)
    cap = render_lib.bgq_cap()
    assert cap > 0
    res, n = render_lib.bgq_probe([(A, 16)] * (cap + 2))
    assert res == [1] * cap + [0, 0] and n == cap


def test_queue_overflow_flushes(pristine, render_lib):
    """BLR_BGQ_CAP + 5 small calls: the full queue flushes, the rest follow."""
    cap = render_lib.bgq_cap()
    rng = random.Random(22)
    emu = Emu(pristine, heap_size=HEAP)
    src = _src_pixels(rng, 48 * 20)
    tbl = bytes(rng.randrange(8) for _ in range(48 * 20))
    col = _colours(emu, rng)
    calls = []
    for k in range(cap + 5):
        w, h = 9 + k % 8, 5 + k % 6                    # small, odd and even
        calls.append((0, src, 48, k % 30, k % 10, (k * 3) % 80, (k * 5) % 60,
                      w, h, tbl if k % 3 else None, col))
    vas, dst0, allocs = _emu_batch(emu, calls, 1)

    def set_colours(n):
        half, quart, t1c, t1e, t1a = col
        emu.write(MASKS_VA, struct.pack("<HH", quart, half))
        emu.write(TINTS_VA, struct.pack("<HI", t1a, t1c))
    _emu_run(emu, calls, vas, allocs, set_colours)
    want = emu.read(vas[0], len(dst0))
    assert want != dst0
    for n in (1, 4):
        got = render_lib.bg_batch([dst0], BQ_DSTRIDE, calls, n)[0]
        assert got == want, f"{n} threads: " + _diff(want, got)


def test_flush_empty_is_noop(render_lib):
    dst0 = bytes([FILL]) * 4096
    assert render_lib.bg_batch([dst0], 16, [], 4) == [dst0]
    # calls that write nothing (h = 1, w = 0 plain) also leave it untouched
    nop = [(0, None, 8, 0, 0, 0, 0, 8, 8, None, (0, 0, 0, 0, 0)),
           (0, bytes(64), 8, 0, 0, 0, 0, 0, 8, None, (0, 0, 0, 0, 0)),
           (0, bytes(256), 8, 0, 0, 0, 0, 8, 1, None, (0, 0, 0, 0, 0))]
    assert render_lib.bg_batch([dst0], 16, nop, 4) == [dst0]


# ------------------------------------------- the night-light stamps (Task 18)
# 0x004073A0 (zoom 2, half resolution) and 0x00407110 (zoom 0/1), 12 cdecl
# arguments: (lm, shape, work, stride, x, y, w, h, col0, row0, col1, row1).
# Every path writes LM = max(LM, v - 0x18); render.md has the exact reading.
STAMP2 = 0x004073A0
STAMP01 = 0x00407110
Z2, Z01 = 0, 1                  # render_lib.STAMP_Z2 / STAMP_Z01
STAMP_FN = {Z2: STAMP2, Z01: STAMP01}
SENTINEL_RET = 0x30000000

LM_STRIDE = 320                 # light-map bytes per row
LM_ROWS = 240
LM_MARGIN = 4 * LM_STRIDE       # writable slack before and after the map
TAIL = (bytes([0x10]) + bytes(range(0x30, 0x40))) * 600   # safe tokens after a shape


def _light_values(rng, n):
    """Shape light bytes: about a fifth below 0x18 (the original stores
    nothing for those), the rest spread over 0x18..0xFF."""
    return bytes(rng.randrange(0x18) if rng.random() < 0.2 else rng.randrange(0x18, 0x100)
                 for _ in range(n))


def _rle_shape(rng, w, h, *, neg128=False, zeros=False, overrun=False):
    """An RLE light shape: per row, tokens until the column reaches w exactly
    (c > 0: c light bytes follow; c < 0: skip -c). neg128 adds -128 skips
    (0x80), zeros adds 0 tokens, overrun lets a row's last literal run past w:
    the quirks render.md lists. TAIL follows, so a path that reads further
    than the generic model (the -128 quirks) reads the same safe bytes in
    both runs."""
    out = bytearray()
    for _ in range(h):
        col = 0
        while col < w:
            left = w - col
            if zeros and rng.random() < 0.06:
                out.append(0)
                continue
            if rng.random() < 0.55:
                n = rng.randint(1, 127 if overrun and rng.random() < 0.2 else min(127, left))
                out.append(n)
                out += _light_values(rng, n)
            else:
                if neg128 and left >= 128 and rng.random() < 0.35:
                    n = 128
                else:
                    n = rng.randint(1, min(127, left))
                out.append((-n) & 0xFF)
            col += n
    return bytes(out) + TAIL


def _lm_initial(rng, n):
    """A light map that already holds light: low values, some zeros."""
    return bytes(rng.choice((0, 0, rng.randrange(0x60))) for _ in range(n))


def _lm_size():
    return LM_MARGIN + LM_STRIDE * LM_ROWS + LM_MARGIN


def _emu_light(pristine, lm0, ops):
    """The original, op by op: ("stamp", kind, shape, args) calls the pristine
    routine on the emulator's light map, ("sync", stores) stores plain bytes
    (the flagged sprites' 2 / 4 and the buildings' zero masks). Returns the
    buffer."""
    emu = Emu(pristine, heap_size=HEAP)
    lm_va = emu.alloc(len(lm0))
    emu.write(lm_va, lm0)
    shapes = {}
    for op in ops:
        if op[0] == "stamp":
            _, kind, shape, args = op
            if id(shape) not in shapes:
                shapes[id(shape)] = emu.alloc(len(shape))
                emu.write(shapes[id(shape)], shape)
            emu.call(STAMP_FN[kind], args=(lm_va + LM_MARGIN, shapes[id(shape)], 0)
                     + tuple(args), max_insns=20_000_000)
            assert _eip(emu) == SENTINEL_RET, "the original did not return"
        else:
            for off, val in op[1]:
                emu.write(lm_va + LM_MARGIN + off, bytes([val]))
    return emu.read(lm_va, len(lm0))


def _band_splits(rng, first, end):
    """Band lists covering [first, end): one row each, and three random cuts.
    Each list is shuffled: bands apply in any order."""
    one = [(y, y + 1) for y in range(first, end)]
    cuts = sorted(rng.sample(range(first + 1, end), min(3, max(end - first - 1, 0))))
    edges = [first] + cuts + [end]
    three = [(edges[i], edges[i + 1]) for i in range(len(edges) - 1)]
    for b in (one, three):
        rng.shuffle(b)
    return [one, three]


def _stamp_check(pristine, render_lib, kind, shape, args, rng, *, bands=True):
    lm0 = _lm_initial(rng, _lm_size())
    want = _emu_light(pristine, lm0, [("stamp", kind, shape, args)])
    got = render_lib.stamp(kind, lm0, LM_MARGIN, shape, args)
    assert got == want, "whole stamp: " + _diff(want, got, 1)
    if not bands:
        return want, lm0
    span = render_lib.stamp_span(kind, args)
    assert span is not None
    for split in _band_splits(rng, *span):
        got, refused = render_lib.stamp_bands(kind, lm0, LM_MARGIN, shape, args, split)
        assert got == want, f"bands {sorted(split)[:4]}..: " + _diff(want, got, 1)
        assert refused == [0] * len(split), "a well-formed stamp wrote outside its band"
    return want, lm0


# (col0, row0, w - col1, h - row1): the clip on each edge, picking the path.
# P2 (0x004074D1 / 0x004071E4): col0 > 0. P3 (0x0040762A / 0x004072D9): col0
# <= 0 and (row0 > 0 or col1 < w or row1 < h). P1: neither.
STAMP_CLIPS = {
    "unclipped": (0, 0, 0, 0),
    "loose": (0, 0, -5, -3),            # col1 > w, row1 > h: still P1
    "left": (5, 0, 0, 0),
    "wide-left": (40, 0, 0, 0),         # col0 longer than most runs
    "top": (0, 4, 0, 0),
    "right": (0, 0, 7, 0),
    "bottom": (0, 0, 0, 6),
    "left-top": (5, 4, 0, 0),
    "left-right": (3, 0, 9, 0),
    "left-bottom": (11, 0, 0, 5),
    "top-right-bottom": (0, 3, 4, 5),
    "all-four": (6, 3, 8, 2),
}


def _clip_args(w, h, x, y, clip):
    c0, r0, dc1, dr1 = clip
    return (LM_STRIDE, x, y, w, h, c0, r0, w - dc1, h - dr1)


@pytest.mark.parametrize("clip", list(STAMP_CLIPS), ids=list(STAMP_CLIPS))
@pytest.mark.parametrize("w,h", [(64, 48), (91, 37)], ids=["even", "odd"])
def test_stamp01_matches_original(pristine, render_lib, clip, w, h):
    rng = random.Random(f"s01-{clip}-{w}")
    for x, y in ((0, 0), (37, 21), (LM_STRIDE - w - 3, LM_ROWS - h - 2)):
        shape = _rle_shape(rng, w, h)
        args = _clip_args(w, h, x, y, STAMP_CLIPS[clip])
        want, lm0 = _stamp_check(pristine, render_lib, Z01, shape, args, rng)
        assert want != lm0, "the original wrote nothing: a vacuous test"


@pytest.mark.parametrize("clip", list(STAMP_CLIPS), ids=list(STAMP_CLIPS))
@pytest.mark.parametrize("xy", [(40, 30), (41, 31), (40, 31), (41, 30)],
                         ids=["x-even-y-even", "x-odd-y-odd", "x-even-y-odd", "x-odd-y-even"])
def test_stamp2_matches_original(pristine, render_lib, clip, xy):
    """Zoom 2 halves: base = lm + (y/2)*stride + x/2, drawn row r on row
    y/2 + r/2, a pixel only where x + col and y + r are both even."""
    rng = random.Random(f"s2-{clip}-{xy}")
    for w, h in ((64, 48), (91, 37)):
        shape = _rle_shape(rng, w, h)
        x, y = xy
        if w == 91:                                 # far corner, same parities
            x, y = x + 2 * LM_STRIDE - 2 * w - 100, y + 2 * LM_ROWS - 2 * h - 120
        args = _clip_args(w, h, x, y, STAMP_CLIPS[clip])
        want, lm0 = _stamp_check(pristine, render_lib, Z2, shape, args, rng)
        assert want != lm0, "the original wrote nothing: a vacuous test"


@pytest.mark.parametrize("kind", [Z2, Z01], ids=["zoom2", "zoom01"])
@pytest.mark.parametrize("clip", ["unclipped", "left", "wide-left", "top", "right", "all-four"])
def test_stamp_quirky_shapes_match_original(pristine, render_lib, kind, clip):
    """-128 skips, 0 tokens and literal runs past w, whole stamps. -128 is a
    skip of 128 in the top-clip loops and at zoom 0/1 in P1 / P3; at zoom 2
    it does nothing in a drawn row; at zoom 0/1 in P2 with no left clip
    pending it moves the column AND the pointer back 128 (render.md). Such a
    stamp may write outside its own rows, so only the whole stamp is
    compared here; the queue's fallback for it is
    test_light_queue_spill_falls_back."""
    rng = random.Random(f"q-{kind}-{clip}")
    for seed in range(3):
        w, h = 200, 30 + seed
        shape = _rle_shape(rng, w, h, neg128=True, zeros=True, overrun=seed == 2)
        x, y = (60, 40) if kind == Z01 else (121, 81)
        args = _clip_args(w, h, x, y, STAMP_CLIPS[clip])
        want, lm0 = _stamp_check(pristine, render_lib, kind, shape, args, rng,
                                 bands=False)
        assert want != lm0


@pytest.mark.parametrize("kind", [Z2, Z01], ids=["zoom2", "zoom01"])
@pytest.mark.parametrize("args", [
    (LM_STRIDE, 10, 10, 20, 0, 0, 0, 20, 0),       # h == 0 (P1, no row)
    (LM_STRIDE, 10, 10, 0, 9, 0, 0, 0, 9),         # w == 0 (rows, no token)
    (LM_STRIDE, 10, 10, 20, 9, 0, 4, 20, 4),       # P3, row1 == row0
    (LM_STRIDE, 10, 10, 20, 9, 2, 5, 20, 3),       # P2, row1 < row0
], ids=["h0", "w0", "p3-no-rows", "p2-no-rows"])
def test_stamp_degenerate_args_match_original(pristine, render_lib, kind, args):
    rng = random.Random(7)
    shape = _rle_shape(rng, max(args[3], 1), max(args[4], 1))
    lm0 = _lm_initial(rng, _lm_size())
    want = _emu_light(pristine, lm0, [("stamp", kind, shape, args)])
    assert render_lib.stamp(kind, lm0, LM_MARGIN, shape, args) == want


# ------------------------------------------------------ the light queue
def _clipped(w, h, sx, sy, screen_w, screen_h):
    """The clipper's arguments for a w x h shape whose top-left is (sx, sy)
    on a screen_w x screen_h screen: (x, y) is the first drawn pixel,
    col0 / row0 the clipped leading columns / rows, col1 / row1 the ends.
    None when nothing is visible."""
    c0, r0 = max(0, -sx), max(0, -sy)
    c1, r1 = min(w, screen_w - sx), min(h, screen_h - sy)
    if c0 >= c1 or r0 >= r1:
        return None
    return (LM_STRIDE, sx + c0, sy + r0, w, h, c0, r0, c1, r1)


def _sync_stores(rng):
    """A flagged sprite (a plain 2 or 4 at most pixels of a rectangle) or a
    building's zero mask (0 under a random mask)."""
    w, h = rng.randint(10, 90), rng.randint(10, 70)
    x0, y0 = rng.randrange(-10, LM_STRIDE - 5), rng.randrange(-10, LM_ROWS - 5)
    if rng.random() < 0.5:
        val = lambda: rng.choice((2, 2, 4))
    else:
        val = lambda: 0
    out = []
    for y in range(max(y0, 0), min(y0 + h, LM_ROWS)):
        for x in range(max(x0, 0), min(x0 + w, LM_STRIDE)):
            if rng.random() < 0.7:
                out.append((y * LM_STRIDE + x, val()))
    return out


def _light_frame(seed, segments=8):
    """A randomised frame: `segments` runs of 4..7 stamps of both kinds, each
    run followed by a sync write, then a last run. Shapes are 100..180
    square, so a run holds well over BLR_MIN_PARALLEL_PIXELS (65536) shape
    pixels and its flush goes parallel. Positions clip at every edge."""
    rng = random.Random(seed)
    shapes = []
    for _ in range(6):
        w, h = rng.randint(100, 180), rng.randint(100, 180)
        shapes.append((w, h, _rle_shape(rng, w, h)))
    ops = []
    for seg in range(segments + 1):
        for _ in range(rng.randint(4, 7)):
            kind = rng.choice((Z2, Z01))
            w, h, shape = rng.choice(shapes)
            if kind == Z01:     # full resolution on the light map
                args = _clipped(w, h, rng.randrange(-w // 2, LM_STRIDE - w // 2),
                                rng.randrange(-h // 2, LM_ROWS - h // 2),
                                LM_STRIDE, LM_ROWS)
            else:               # screen coordinates, halved into the map
                args = _clipped(w, h, rng.randrange(-w // 2, 2 * LM_STRIDE - w // 2),
                                rng.randrange(-h // 2, 2 * LM_ROWS - h // 2),
                                2 * LM_STRIDE, 2 * LM_ROWS)
            if args is not None:
                ops.append(("stamp", kind, shape, args))
        if seg < segments:
            ops.append(("sync", _sync_stores(rng)))
    return ops, _lm_initial(rng, _lm_size())


def _stamp_pixels(args):
    """lightqueue.c's measure of a stamp: drawn rows times the shape width."""
    stride, x, y, w, h, c0, r0, c1, r1 = args
    rows = (r1 - r0) if (c0 > 0 or r0 > 0 or c1 < w or r1 < h) else h
    return max(rows, 0) * max(w, 0)


def _expected_counts(ops):
    """((queued, sync flush-alls that found stamps, stamps in the final
    flush, stamps a light reader's entry flush applied: 0 here), the number
    of flushes of at least BLR_MIN_PARALLEL_PIXELS)."""
    queued = syncs = big = 0
    pending, pixels = 0, 0
    for op in ops:
        if op[0] == "stamp":
            queued += 1
            pending += 1
            pixels += _stamp_pixels(op[3])
        else:
            syncs += pending > 0
            big += pixels >= 65536
            pending, pixels = 0, 0
    big += pixels >= 65536
    return (queued, syncs, pending, 0), big


_FRAME_CACHE = {}


def _frame_reference(pristine, seed):
    if seed not in _FRAME_CACHE:
        ops, lm0 = _light_frame(seed)
        _FRAME_CACHE[seed] = (ops, lm0, _emu_light(pristine, lm0, ops))
    return _FRAME_CACHE[seed]


@pytest.mark.parametrize("nthreads", [1, 2, 4, 8])
def test_light_queue_matches_sequential(pristine, render_lib, nthreads):
    """Stamps queued, flushed (all of them) at every sync write and at the
    end of the frame, give the bytes of the original applying everything in
    call order, at every thread count."""
    ops, lm0, want = _frame_reference(pristine, 80)
    assert want != lm0, "the original wrote nothing: a vacuous test"
    stats_want, big = _expected_counts(ops)
    assert big >= 8, "too few flushes above BLR_MIN_PARALLEL_PIXELS"
    got, stats, parallel = render_lib.light_run(lm0, LM_MARGIN, ops, nthreads)
    assert got == want, f"{nthreads} threads: " + _diff(want, got, 1)
    assert stats == stats_want
    assert parallel == (big if nthreads > 1 else 0)


def test_light_queue_needs_its_sync_flushes(pristine, render_lib):
    """The test sees order: without the flush-all at the sync points, the
    queued stamps land after the sync writes and the bytes differ."""
    ops, lm0, want = _frame_reference(pristine, 80)
    for nthreads in (1, 8):
        got, _, _ = render_lib.light_run(lm0, LM_MARGIN, ops, nthreads, skip_sync=True)
        assert got != want, "skipping the sync flushes changed nothing: a vacuous test"


def test_stats_counters(pristine, render_lib):
    """Per frame: stamps queued, flush-alls at sync points that found stamps
    to apply, and stamps the final flush applied. A sync point with an empty
    queue is not counted. The counters restart with each frame."""
    rng = random.Random(81)
    shape = _rle_shape(rng, 40, 30)
    st = lambda x, y: ("stamp", Z01, shape, (LM_STRIDE, x, y, 40, 30, 0, 0, 40, 30))
    sync = ("sync", [(5, 4)])
    ops = [st(0, 0), st(10, 5), st(20, 9), sync, st(30, 40), st(3, 60), sync, sync,
           st(50, 50), st(60, 60), st(70, 70), st(80, 80)]
    lm0 = _lm_initial(rng, _lm_size())
    want = _emu_light(pristine, lm0, ops)
    for nthreads in (1, 8):
        got, stats, _ = render_lib.light_run(lm0, LM_MARGIN, ops, nthreads)
        assert got == want
        assert stats == (9, 2, 4, 0)
        # a frame with no stamps at all, and one that ends on a sync point
        assert render_lib.light_run(lm0, LM_MARGIN, [sync], nthreads)[1] == (0, 0, 0, 0)
        assert render_lib.light_run(lm0, LM_MARGIN, ops[:4], nthreads)[1] == (3, 1, 0, 0)


@pytest.mark.parametrize("kind", [Z2, Z01], ids=["zoom2", "zoom01"])
def test_light_queue_spill_falls_back(pristine, render_lib, kind):
    """Stamps that write outside their own rows (-128 quirks, runs past w, an
    x off the left edge) among normal ones: the banded flush refuses those
    writes, and the queue then replays every stamp on the calling thread
    (max is idempotent and commutes, so the replay is exact)."""
    rng = random.Random(82 + kind)
    ops = []
    for i in range(10):
        w, h = 200, 120
        quirky = i % 3 == 1
        shape = _rle_shape(rng, w, h, neg128=quirky, zeros=quirky, overrun=quirky)
        if kind == Z01:
            args = (LM_STRIDE, 60 + i, 20 + 9 * i, w, h, 4 if i % 2 else 0, 0, w, h)
            if i == 5:      # x < 0: the rows start in the previous light-map row
                args = (LM_STRIDE, -7, 30, w, h, 0, 0, w, h)
        else:
            args = (LM_STRIDE, 121 + i, 41 + 17 * i, w, h, 4 if i % 2 else 0, 0, w, h)
            if i == 5:      # x < 0: base = lm + (y/2)*stride - 7
                args = (LM_STRIDE, -15, 60, w, h, 0, 0, w, h)
            if i == 7:      # at the right edge: a run past w crosses the row's end
                args = (LM_STRIDE, 2 * LM_STRIDE - 2 * 105, 70, w, h, 0, 0, w, h)
        ops.append(("stamp", kind, shape, args))
    lm0 = _lm_initial(rng, _lm_size())
    want = _emu_light(pristine, lm0, ops)
    for nthreads in (1, 8):
        got, stats, parallel = render_lib.light_run(lm0, LM_MARGIN, ops, nthreads)
        assert got == want, f"{nthreads} threads: " + _diff(want, got, 1)
        assert stats == (10, 0, 10, 0)
    # the quirky shapes really spill: their bands refuse writes
    refused = 0
    for op in ops:
        span = render_lib.stamp_span(kind, op[3])
        mid = (span[0] + span[1]) // 2
        _, r = render_lib.stamp_bands(kind, lm0, LM_MARGIN, op[2], op[3],
                                      [(span[0], mid), (mid, span[1])])
        refused += sum(r)
    assert refused > 0, "no stamp spilled: the fallback is untested"


# Zoom-2 stamps at negative and odd x / y, and with a negative leading clip:
# (stride, x, y, w, h, col0, row0, col1, row1). x / 2 and y / 2 truncate
# toward zero, so a negative odd coordinate lands half a pixel off the floor;
# the rows start before the light map's first row or column (inside the
# test's margin). A negative x writes the start of each row into the previous
# light-map row, outside the band that owns it: a parallel flush refuses those
# writes and replays the queue. A negative y or col0 alone does not spill.
Z2_ODD_ARGS = {
    "neg-odd-x": (LM_STRIDE, -15, 61, 200, 120, 0, 0, 200, 120),
    "neg-odd-y": (LM_STRIDE, 121, -7, 200, 120, 0, 0, 200, 120),
    "neg-odd-xy": (LM_STRIDE, -13, -5, 200, 120, 0, 0, 200, 120),
    "neg-clip": (LM_STRIDE, 41, 33, 200, 120, -6, 0, 200, 120),
    "neg-clip-top": (LM_STRIDE, 41, 33, 200, 120, -6, 5, 200, 120),
}
Z2_ODD_SPILLS = {"neg-odd-x", "neg-odd-xy"}


@pytest.mark.parametrize("case", list(Z2_ODD_ARGS), ids=list(Z2_ODD_ARGS))
def test_stamp2_negative_odd_positions_match_original(pristine, render_lib, case):
    rng = random.Random(f"z2odd-{case}")
    shape = _rle_shape(rng, 200, 120)
    want, lm0 = _stamp_check(pristine, render_lib, Z2, shape, Z2_ODD_ARGS[case],
                             rng, bands=False)
    assert want != lm0, "the original wrote nothing: a vacuous test"


@pytest.mark.parametrize("case", list(Z2_ODD_ARGS), ids=list(Z2_ODD_ARGS))
def test_light_queue_zoom2_negative_odd_positions(pristine, render_lib, case):
    """The case's stamp among ordinary zoom-2 stamps, enough of them for a
    parallel flush: the bytes are the original's on 1 and 8 threads (where
    the stamp spills, through the refuse-and-replay path)."""
    rng = random.Random(f"z2oddq-{case}")
    ops = []
    for i in range(6):
        w, h = 200, 120
        args = (LM_STRIDE, 121 + 3 * i, 41 + 17 * i, w, h, 0, 0, w, h)
        if i == 3:
            args = Z2_ODD_ARGS[case]
        ops.append(("stamp", Z2, _rle_shape(rng, w, h), args))
    lm0 = _lm_initial(rng, _lm_size())
    want = _emu_light(pristine, lm0, ops)
    assert want != lm0, "the original wrote nothing: a vacuous test"
    assert sum(_stamp_pixels(op[3]) for op in ops) >= 65536
    for nthreads in (1, 8):
        got, stats, _ = render_lib.light_run(lm0, LM_MARGIN, ops, nthreads)
        assert got == want, f"{nthreads} threads: " + _diff(want, got, 1)
        assert stats == (6, 0, 6, 0)
    # the stamps with a negative x really spill: their bands refuse writes
    span = render_lib.stamp_span(Z2, Z2_ODD_ARGS[case])
    mid = (span[0] + span[1]) // 2
    _, refused = render_lib.stamp_bands(Z2, lm0, LM_MARGIN, ops[3][2],
                                        Z2_ODD_ARGS[case],
                                        [(span[0], mid), (mid, span[1])])
    assert (sum(refused) > 0) == (case in Z2_ODD_SPILLS), refused


@pytest.mark.parametrize("kind", [Z2, Z01], ids=["zoom2", "zoom01"])
@pytest.mark.parametrize("stride", [0, -LM_STRIDE], ids=["zero", "negative"])
def test_light_queue_unsafe_stride_runs_single_threaded(pristine, render_lib,
                                                        stride, kind):
    """A stride that is 0 or negative cannot be banded by row; the flush then
    applies the stamps whole, in order, on the calling thread."""
    rng = random.Random(83)
    ops = []
    for i in range(6):
        w, h = 150, 150
        y = 0 if stride == 0 else -200     # rows 200, 199, .. upwards (100.. at zoom 2)
        ops.append(("stamp", kind, _rle_shape(rng, w, h),
                    (stride, 30 + 11 * i, y, w, h, 0, 0, w, h)))
    lm0 = _lm_initial(rng, _lm_size())
    want = _emu_light(pristine, lm0, ops)
    got, _, parallel = render_lib.light_run(lm0, LM_MARGIN, ops, 8)
    assert got == want, _diff(want, got, 1)
    assert parallel == 0


def test_light_queue_refuses_new_light_map_and_cap(render_lib):
    """blr_lq_push refuses (the caller flushes first) a stamp on another light
    map or with another stride, and a full queue."""
    A, B = 0x100000, 0x200000
    assert render_lib.lightq_probe([(A, 16), (A, 16), (B, 16), (A, 17), (A, 16)]) \
        == ([1, 1, 0, 0, 1], 3)
    cap = render_lib.lightq_cap()
    assert cap > 0
    res, n = render_lib.lightq_probe([(A, 16)] * (cap + 2))
    assert res == [1] * cap + [0, 0] and n == cap


def test_light_queue_overflow_flushes(pristine, render_lib):
    """BLR_LIGHTQ_CAP + 9 small stamps in one frame: the full queue flushes and
    takes the rest; the counters still count every stamp."""
    cap = render_lib.lightq_cap()
    rng = random.Random(84)
    shapes = [_rle_shape(rng, 9 + k, 5 + k) for k in range(4)]
    ops = []
    for k in range(cap + 9):
        w, h = 9 + k % 4, 5 + k % 4
        ops.append(("stamp", k % 2, shapes[k % 4],
                    (LM_STRIDE, (k * 7) % 280, (k * 5) % 200, w, h, k % 3, 0, w, h)))
    lm0 = _lm_initial(rng, _lm_size())
    want = _emu_light(pristine, lm0, ops)
    for nthreads in (1, 4):
        got, stats, _ = render_lib.light_run(lm0, LM_MARGIN, ops, nthreads)
        assert got == want, f"{nthreads} threads: " + _diff(want, got, 1)
        assert stats == (cap + 9, 0, 9, 0)


def test_light_queue_without_room_applies_inline(pristine, render_lib):
    """A stamp the queue cannot take even after its flush (a queue of
    capacity 0) is applied whole, at once: nothing is dropped, and it still
    counts as queued."""
    rng = random.Random(85)
    shape = _rle_shape(rng, 60, 40)
    lm0 = _lm_initial(rng, _lm_size())
    for kind in (Z2, Z01):
        args = (LM_STRIDE, 30, 20, 60, 40, 0, 0, 60, 40)
        want = _emu_light(pristine, lm0, [("stamp", kind, shape, args)])
        assert want != lm0, "the original wrote nothing: a vacuous test"
        got, queued, left = render_lib.light_submit_cap0(kind, lm0, LM_MARGIN, shape,
                                                         args, 8)
        assert got == want, _diff(want, got, 1)
        assert (queued, left) == (1, 0)


def test_light_flush_reports_the_threads_it_ran_on(render_lib):
    """blr_lq_flush returns the bands the pool really ran: the thread count
    asked for, clamped to the pool's workers + 1 and to the queue's rows; 1
    below BLR_MIN_PARALLEL_PIXELS, 0 for an empty queue. The bytes are the
    whole stamps' either way."""
    workers = render_lib.pool_workers()
    assert workers >= 3
    rng = random.Random(86)
    # 3 rows of 30000: 90000 pixels, over the threshold, but only 3 rows
    stride, w, h, margin = 30016, 30000, 3, 64
    shape = _rle_shape(rng, w, h)
    lm0 = _lm_initial(rng, margin + stride * h + margin)
    args = (stride, 0, 0, w, h, 0, 0, w, h)
    want = render_lib.stamp(Z01, lm0, margin, shape, args)
    assert want != lm0
    assert render_lib.light_flush(lm0, margin, [(Z01, shape, args)], 8) == (want, 3)
    # 8 stamps of 120 x 120 rows (115200 pixels) over 200+ rows
    lm0 = _lm_initial(rng, _lm_size())
    stamps, buf = [], lm0
    shape = _rle_shape(rng, 120, 120)
    for i in range(8):
        stamps.append((Z01, shape, (LM_STRIDE, 20 * i, 13 * i, 120, 120, 0, 0, 120, 120)))
    for kind, sh, a in stamps:
        buf = render_lib.stamp(kind, buf, LM_MARGIN, sh, a)
    for asked, ran in ((1, 1), (4, 4), (workers + 1, workers + 1), (64, workers + 1)):
        assert render_lib.light_flush(lm0, LM_MARGIN, stamps, asked) == (buf, ran), asked
    # under the threshold: one thread; nothing queued: none
    small = [(Z01, _rle_shape(rng, 20, 20), (LM_STRIDE, 5, 5, 20, 20, 0, 0, 20, 20))]
    assert render_lib.light_flush(lm0, LM_MARGIN, small, 8)[1] == 1
    assert render_lib.light_flush(lm0, LM_MARGIN, [], 8) == (lm0, 0)


def _long_run_shape(rng, w, h):
    """A light shape of mostly long literal runs (33..127 pixels, 16 or more
    written at zoom 2, so the SSE2 path's 16- and 8-wide steps and its tail
    all run), with short skips between them."""
    out = bytearray()
    for _ in range(h):
        col = 0
        while col < w:
            left = w - col
            if rng.random() < 0.8 or left < 6:
                n = rng.randint(min(33, left), min(127, left))
                out.append(n)
                out += _light_values(rng, n)
            else:
                n = rng.randint(1, 5)
                out.append((-n) & 0xFF)
            col += n
    return bytes(out) + TAIL


@pytest.mark.parametrize("clip", ["unclipped", "left", "wide-left", "top", "right",
                                  "all-four"])
@pytest.mark.parametrize("xy", [(40, 30), (41, 31), (40, 31), (41, 30)],
                         ids=["x-even-y-even", "x-odd-y-odd", "x-even-y-odd", "x-odd-y-even"])
def test_stamp2_long_runs_match_original(pristine, render_lib, clip, xy):
    """Zoom 2's runs written 16 / 8 at a time (kernels.c z2_run_even): long
    runs at both x parities, in all three paths (P2's left clip starts a run
    part-way), whole and in bands of one row and of random cuts."""
    rng = random.Random(f"s2long-{clip}-{xy}")
    for w, h in ((300, 40), (257, 33)):
        shape = _long_run_shape(rng, w, h)
        args = _clip_args(w, h, xy[0], xy[1], STAMP_CLIPS[clip])
        want, lm0 = _stamp_check(pristine, render_lib, Z2, shape, args, rng)
        assert want != lm0, "the original wrote nothing: a vacuous test"


@pytest.mark.parametrize("clip", ["unclipped", "loose", "left", "wide-left", "top", "right",
                                  "left-right", "all-four"])
@pytest.mark.parametrize("xy", [(40, 30), (41, 31)], ids=["x-even", "x-odd"])
def test_stamp01_long_runs_match_original(pristine, render_lib, clip, xy):
    """Zoom 0/1's runs written 16 / 8 at a time (kernels.c z01_run_put): long
    runs in all three paths (P2's left clip starts a run part-way, P3 / P2
    stop at col1), whole and in bands of one row and of random cuts, against
    the pristine routine."""
    rng = random.Random(f"s01long-{clip}-{xy}")
    for w, h in ((250, 40), (237, 33)):       # x + w inside the 320-byte rows
        shape = _long_run_shape(rng, w, h)
        args = _clip_args(w, h, xy[0], xy[1], STAMP_CLIPS[clip])
        want, lm0 = _stamp_check(pristine, render_lib, Z01, shape, args, rng)
        assert want != lm0, "the original wrote nothing: a vacuous test"


def test_light_queue_zoom01_long_runs_past_the_row_end(pristine, render_lib):
    """Long-run zoom 0/1 stamps hanging off the light map's right edge (their
    runs cross into the next row: refused in a band, so the run goes pixel by
    pixel and the queue replays) among ordinary ones: the original's bytes on
    1 and 8 threads."""
    rng = random.Random(89)
    ops = []
    for i in range(8):
        w, h = 200, 60
        x = LM_STRIDE - 120 + 5 * i if i % 3 == 0 else 13 + 11 * i
        ops.append(("stamp", Z01, _long_run_shape(rng, w, h),
                    (LM_STRIDE, x, 7 + 21 * i, w, h, 0, 0, w, h)))
    lm0 = _lm_initial(rng, _lm_size())
    want = _emu_light(pristine, lm0, ops)
    assert want != lm0
    assert sum(_stamp_pixels(op[3]) for op in ops) >= 65536
    for nthreads in (1, 8):
        got, _, _ = render_lib.light_run(lm0, LM_MARGIN, ops, nthreads)
        assert got == want, f"{nthreads} threads: " + _diff(want, got, 1)


def test_light_queue_long_runs_past_the_row_end(pristine, render_lib):
    """Long-run zoom-2 stamps hanging off the light map's right edge: their
    runs cross into the next row, which a band refuses (the run goes pixel
    by pixel there, not 16 at a time), so the queue replays; the bytes are
    the original's on 1 and 8 threads."""
    rng = random.Random(87)
    ops = []
    for i in range(8):
        w, h = 260, 120
        x = 2 * LM_STRIDE - 200 + 9 * i if i % 3 == 0 else 31 + 13 * i
        ops.append(("stamp", Z2, _long_run_shape(rng, w, h),
                    (LM_STRIDE, x, 23 + 41 * i, w, h, 0, 0, w, h)))
    lm0 = _lm_initial(rng, _lm_size())
    want = _emu_light(pristine, lm0, ops)
    assert want != lm0
    for nthreads in (1, 8):
        got, stats, _ = render_lib.light_run(lm0, LM_MARGIN, ops, nthreads)
        assert got == want, f"{nthreads} threads: " + _diff(want, got, 1)


def _split_weights(render_lib, stamps):
    """lightqueue.c blr_lq_split's model: {row: weight}, a stamp weighing
    min(w, col1) on each of its nominal rows."""
    rows = {}
    for kind, args in stamps:
        span = render_lib.stamp_span(kind, args)
        wd = min(args[3], args[7])
        if span is None or wd <= 0:
            continue
        for y in range(*span):
            rows[y] = rows.get(y, 0) + wd
    return rows


def _random_split_stamps(rng, n, *, cluster=None):
    out = []
    for _ in range(n):
        kind = rng.choice((Z2, Z01))
        w, h = rng.randint(1, 200), rng.randint(1, 160)
        y = rng.randrange(-40, 460) if cluster is None else rng.randrange(*cluster)
        c0, r0 = rng.choice((0, 0, 3)), rng.choice((0, 0, 2))
        c1, r1 = w - rng.choice((0, 0, 5)), h - rng.choice((0, 0, 4))
        out.append((kind, (LM_STRIDE, rng.randrange(0, 400), y, w, h, c0, r0, c1, r1)))
    return out


@pytest.mark.parametrize("nbands", [2, 3, 4, 8, 9])
def test_light_split_cuts_balanced_bands(render_lib, nbands):
    """blr_lq_split: the cuts start at the queue's first row and end at its
    end, never decrease, and no band weighs more than its share plus the
    heaviest single row (a cut falls between rows)."""
    rng = random.Random(f"split-{nbands}")
    for trial in range(30):
        cluster = None if trial % 3 else (300, 330)
        stamps = _random_split_stamps(rng, rng.randint(1, 40), cluster=cluster)
        b = render_lib.light_split(stamps, nbands)
        spans = [render_lib.stamp_span(k, a) for k, a in stamps]
        spans = [s for s in spans if s is not None]
        if not spans:
            assert b is None
            continue
        first, end = min(s[0] for s in spans), max(s[1] for s in spans)
        assert b[0] == first and b[-1] == end
        assert all(b[i] <= b[i + 1] for i in range(nbands)), b
        rows = _split_weights(render_lib, stamps)
        tot = sum(rows.values())
        if tot == 0:
            continue
        heaviest = max(rows.values())
        for i in range(nbands):
            band = sum(v for y, v in rows.items() if b[i] <= y < b[i + 1])
            assert band <= tot / nbands + heaviest, (i, b, band, tot)


def test_light_split_even_without_weight_or_beyond_its_histogram(render_lib):
    """Even cuts, first + rows * k / n, when no stamp weighs (w == 0 or col1
    <= 0) and when the rows exceed BLR_LQ_SPLIT_MAX_ROWS (8192)."""
    def even(first, end, n):
        return [first + (end - first) * k // n for k in range(n)] + [end]

    flat = [(Z01, (LM_STRIDE, 10, 10, 0, 90, 0, 0, 0, 90)),
            (Z01, (LM_STRIDE, 10, 50, 40, 90, 0, 0, -3, 90))]
    assert render_lib.light_split(flat, 4) == even(10, 140, 4)
    far = [(Z01, (LM_STRIDE, 0, 0, 30, 10, 0, 0, 30, 10)),
           (Z01, (LM_STRIDE, 0, 9000, 30, 10, 0, 0, 30, 10))]
    assert render_lib.light_split(far, 8) == even(0, 9010, 8)
    # just inside the histogram: weighted (both stamps' rows are cut evenly
    # between them, nothing in the empty gap)
    near = [(Z01, (LM_STRIDE, 0, 0, 30, 10, 0, 0, 30, 10)),
            (Z01, (LM_STRIDE, 0, 8182, 30, 10, 0, 0, 30, 10))]
    b = render_lib.light_split(near, 2)
    assert b[0] == 0 and b[2] == 8192 and b[1] in (10, 8182)


def test_light_queue_clustered_lights_match_original(pristine, render_lib):
    """A night frame whose lights crowd the bottom of the map with a few at
    the top: the weighted cuts make bands of very different heights (some
    empty at 8 threads); the bytes are the original's, at every count."""
    rng = random.Random(88)
    shapes = [(w, h, _rle_shape(rng, w, h)) for w, h in ((150, 120), (170, 100), (40, 30))]
    ops = []
    for i in range(14):
        w, h, shape = shapes[i % 2]
        ops.append(("stamp", Z2, shape,
                    _clipped(w, h, rng.randrange(0, 2 * LM_STRIDE - w),
                             rng.randrange(2 * LM_ROWS - h - 40, 2 * LM_ROWS - h),
                             2 * LM_STRIDE, 2 * LM_ROWS)))
    for i in range(2):
        w, h, shape = shapes[2]
        ops.append(("stamp", Z2, shape,
                    (LM_STRIDE, 100 + 50 * i, 4, w, h, 0, 0, w, h)))
    lm0 = _lm_initial(rng, _lm_size())
    want = _emu_light(pristine, lm0, ops)
    assert want != lm0
    assert sum(_stamp_pixels(op[3]) for op in ops) >= 65536
    for nthreads in (1, 2, 4, 8):
        got, stats, parallel = render_lib.light_run(lm0, LM_MARGIN, ops, nthreads)
        assert got == want, f"{nthreads} threads: " + _diff(want, got, 1)
        assert parallel == (1 if nthreads > 1 else 0)


def test_light_reader_flush_matches_end_frame(pristine, render_lib):
    """The safety net: a light-map reader's entry flush (blr_lq_late) finds
    stamps still queued (none in game: the end-of-frame flush ran) and
    applies them through the same banded path, giving the bytes of the
    original applying them in order. It counts them in late_applied, the
    fourth counter, and touches no other: the frame's end-of-frame flush
    then finds the queue empty. A second reader flush finds nothing."""
    ops, lm0, want = _frame_reference(pristine, 80)
    last_sync = max(i for i, op in enumerate(ops) if op[0] == "sync")
    tail = ops[last_sync + 1:]
    assert len(tail) >= 4
    stats_want, _ = _expected_counts(ops)
    queued, syncs, final, _ = stats_want
    assert final == len(tail)
    for nthreads in (1, 8):
        got, stats, parallel = render_lib.light_run(
            lm0, LM_MARGIN, ops + [("late",), ("late",)], nthreads)
        assert got == want, f"{nthreads} threads: " + _diff(want, got, 1)
        assert stats == (queued, syncs, 0, final)
        ref = render_lib.light_run(lm0, LM_MARGIN, ops, nthreads)
        assert ref[0] == want and ref[1] == stats_want
        assert parallel == ref[2]           # the late flush ran as banded as the final one


# ------------------------------------------- the zoom-2 sprite blitter
# 0x00405B20, 14 cdecl arguments: (wb, rle, pal, stride, x, y, w, h, col0,
# row0, col1, row1, depth, k0). It calls nothing and reads the words M1 at
# 0x005881CC and M2 at 0x005881CE. P1 (col0 <= 0, row0 <= 0, col1 >= w,
# row1 >= h) draws the even shape rows and returns h (k0 when h <= 0); P2
# (col0 > 0) and P3 (otherwise) the odd rows after the top clip, returning a
# value nobody reads (not compared). docs/superpowers/specs/
# 2026-12-06-sprite-bands-research.md, section 1, has the reading.
SPRITE2 = 0x00405B20
SP_M1_VA, SP_M2_VA = 0x005881CC, 0x005881CE
SP_MASKS = {"565": (0xE79C, 0xF7DE), "555": (0x739C, 0x7BDE)}
SP_STRIDE = 320                 # work-buffer dwords per row
SP_ROWS = 160
SP_MARGIN = 4 * SP_STRIDE * 4   # writable slack before and after the buffer, bytes
SP_MODES = (0x00, 0x40, 0x80, 0xC0)
# safe tokens after a shape: a path that reads further than the shape's own
# rows (-128 in P2 moves the column back) reads the same bytes in both runs
SP_TAIL = (bytes([0x10]) + bytes(range(0x30, 0x40))) * 600


def _sp_trunc2(v):
    """v / 2 truncated toward zero (`cdq / sub / sar`), not floored."""
    return -((-v) // 2) if v < 0 else v // 2


def _sp_path(args):
    _, _, _, w, h, c0, r0, c1, r1, _, _ = args
    if c0 > 0:
        return 2
    if r0 > 0 or c1 < w or r1 < h:
        return 3
    return 1


def _sp_shape(rng, w, h, *, modes=SP_MODES, neg128=False, zeros=False):
    """A sprite frame's RLE: per row, tokens until the column reaches w
    exactly (c > 0: c pixel bytes, mode | index, follow; c < 0: skip -c);
    neg128 adds -128 skips (0x80), zeros adds 0 tokens. SP_TAIL follows."""
    out = bytearray()
    for _ in range(h):
        col = 0
        while col < w:
            left = w - col
            if zeros and rng.random() < 0.06:
                out.append(0)
                continue
            if rng.random() < 0.6:
                n = rng.randint(1, min(127, left))
                out.append(n)
                out += bytes(rng.choice(modes) | rng.randrange(64) for _ in range(n))
            else:
                if neg128 and left >= 128 and rng.random() < 0.35:
                    n = 128
                else:
                    n = rng.randint(1, min(127, left))
                out.append((-n) & 0xFF)
            col += n
    return bytes(out) + SP_TAIL


def _sp_palette(rng):
    """64 palette words, the whole 16 bits."""
    return struct.pack("<64H", *(rng.getrandbits(16) for _ in range(64)))


def _sp_buffer(rng, hi_of=None, spread=40, base=0x1000):
    """The work buffer with its margins: random low words; high words (the
    depth) hi_of(dest_row) when it gives one, else base +- spread."""
    out = []
    first = -SP_MARGIN // (4 * SP_STRIDE)
    for row in range(first, SP_ROWS - first):
        want = hi_of(row) if hi_of else None
        for _ in range(SP_STRIDE):
            hi = want if want is not None else base + rng.randint(-spread, spread)
            if callable(hi):
                hi = hi()
            out.append(((hi & 0xFFFF) << 16) | rng.getrandbits(16))
    return struct.pack(f"<{len(out)}I", *out)


def _sp_row_depths(args):
    """{destination row: the high word of the depth its drawn shape row
    compares against}, as section 1.3 reads it."""
    _, _, y, w, h, c0, r0, c1, r1, a12, k0 = args
    d = (((a12 + (8 if y & 1 else 0)) & 0xFFFF) + k0 * 0xFFF8) << 16
    k, out, y2 = k0, {}, _sp_trunc2(y)

    def step():
        nonlocal d, k
        d = (d + (-0x80000 if k < 0 else 0x100000)) & 0xFFFFFFFF
        k += 1

    if _sp_path(args) == 1:
        for r in range(h):
            step()
            if not r & 1:
                out[y2 + r // 2] = d >> 16
        return out
    for _ in range(r0):
        step()
    for r in range(r1 - r0):
        step()
        if r & 1:
            out[y2 + r // 2] = d >> 16
    return out


def _sp_emu(pristine, wb0, calls, masks):
    """The original, call by call, on one work buffer: (buffer, eax per
    call). A call is (rle, pal, args), args arguments 3..13."""
    emu = Emu(pristine, heap_size=HEAP)
    emu.write(SP_M1_VA, struct.pack("<H", masks[0]))
    emu.write(SP_M2_VA, struct.pack("<H", masks[1]))
    wb_va = emu.alloc(len(wb0))
    emu.write(wb_va, wb0)
    placed, rets = {}, []
    for rle, pal, args in calls:
        for blob in (rle, pal):
            if id(blob) not in placed:
                placed[id(blob)] = emu.alloc(len(blob))
                emu.write(placed[id(blob)], blob)
        eax = emu.call(SPRITE2, args=(wb_va + SP_MARGIN, placed[id(rle)], placed[id(pal)])
                       + tuple(a & 0xFFFFFFFF for a in args), max_insns=50_000_000)
        assert _eip(emu) == SENTINEL_RET, "the original did not return"
        rets.append(eax)
    return emu.read(wb_va, len(wb0)), rets


def _sp_check(pristine, render_lib, wb0, calls, masks=SP_MASKS["565"], *,
              vacuous_ok=False):
    """Both, from the same buffer: every dword, and P1's return value."""
    want, rets_want = _sp_emu(pristine, wb0, calls, masks)
    got, rets_got = render_lib.sprite2(wb0, SP_MARGIN, calls, *masks)
    assert got == want, _diff(want, got)
    for (_, _, args), rw, rg in zip(calls, rets_want, rets_got):
        if _sp_path(args) == 1:
            assert rg == rw, f"P1 return {args}: original {rw:#x}, C {rg:#x}"
    if not vacuous_ok:
        assert want != wb0, "the original wrote nothing: a vacuous test"
    return want, rets_want


def _sp_args(w, h, x, y, clip, depth=0x1000, k0=0):
    c0, r0, dc1, dr1 = clip
    return (SP_STRIDE, x, y, w, h, c0, r0, w - dc1, h - dr1, depth, k0)


# (col0, row0, w - col1, h - row1): the clip on each edge, picking the path.
SPRITE_CLIPS = {
    "unclipped": (0, 0, 0, 0),
    "loose": (-3, -2, -5, -3),          # col0 / row0 < 0, col1 > w, row1 > h: P1
    "left-even": (6, 0, 0, 0),          # P2
    "left-odd": (5, 0, 0, 0),
    "wide-left": (40, 0, 0, 0),
    "left-right": (3, 0, 9, 0),         # P2 ignores col1
    "left-top-bottom": (4, 3, 0, 5),
    "top": (0, 4, 0, 0),                # P3
    "top-odd": (0, 3, 0, 0),
    "right": (0, 0, 7, 0),
    "bottom": (0, 0, 0, 6),
    "top-right-bottom": (0, 3, 4, 5),
    "all-four": (6, 3, 8, 2),
}
SP_XY = [(40, 30), (41, 31), (40, 31), (41, 30)]


@pytest.mark.parametrize("masks", list(SP_MASKS))
@pytest.mark.parametrize("clip", list(SPRITE_CLIPS), ids=list(SPRITE_CLIPS))
def test_sprite2_matches_original(pristine, render_lib, clip, masks):
    """Every path, at the four x / y parities, two shapes (even and odd
    sizes), one after another on the same buffer, sprite depths against
    buffer depths around them (some draw, some do not)."""
    rng = random.Random(f"sp-{clip}-{masks}")
    calls = []
    for i, (x, y) in enumerate(SP_XY):
        w, h = ((64, 48), (91, 37))[i & 1]
        x, y = x + 150 * (i & 1), y + 70 * (i >> 1)
        args = _sp_args(w, h, x, y, SPRITE_CLIPS[clip], 0x1000 + rng.randint(-30, 30),
                        rng.randint(-6, 6))
        calls.append((_sp_shape(rng, w, h), _sp_palette(rng), args))
    assert {_sp_path(c[2]) for c in calls} == {_sp_path(calls[0][2])}
    _sp_check(pristine, render_lib, _sp_buffer(rng), calls, SP_MASKS[masks])


@pytest.mark.parametrize("path", [1, 2, 3])
@pytest.mark.parametrize("k0", [-60, -12, -1, 0, 1, 9])
def test_sprite2_row_counter_matches_original(pristine, render_lib, path, k0):
    """k0 negative (every row k <= 0: opaque pixels write the depth), zero,
    positive, and crossing zero inside the sprite (-8 a row, then +16)."""
    rng = random.Random(f"spk-{path}-{k0}")
    clip = {1: (0, 0, 0, 0), 2: (3, 2, 0, 0), 3: (0, 3, 5, 2)}[path]
    calls = []
    for x, y in SP_XY:
        args = _sp_args(40, 26, x + 2 * len(calls) * 60, y, clip, 0x1000, k0)
        calls.append((_sp_shape(rng, 40, 26), _sp_palette(rng), args))
    # a second pass over the same places: it compares against the depths the
    # first one wrote
    calls += [(s, p, a[:9] + (a[9] + 4, a[10])) for s, p, a in calls]
    _sp_check(pristine, render_lib, _sp_buffer(rng, spread=600), calls)


# Negative and odd positions whose halves stay inside the buffer's margins:
# (x, y). trunc(x/2) and trunc(y/2) round toward zero, not down.
SP_NEG = {
    "neg-odd-x": (-15, 61),
    "neg-odd-y": (121, -7),
    "neg-odd-xy": (-13, -5),
    "neg-even-xy": (-14, -6),
}


@pytest.mark.parametrize("path", [1, 2, 3])
@pytest.mark.parametrize("case", list(SP_NEG), ids=list(SP_NEG))
def test_sprite2_negative_positions_match_original(pristine, render_lib, case, path):
    rng = random.Random(f"spn-{case}-{path}")
    clip = {1: (0, 0, 0, 0), 2: (5, 0, 0, 0), 3: (0, 1, 3, 0)}[path]
    x, y = SP_NEG[case]
    args = _sp_args(60, 30, x, y, clip, 0x1000, 2)
    _sp_check(pristine, render_lib, _sp_buffer(rng),
              [(_sp_shape(rng, 60, 30), _sp_palette(rng), args)])


@pytest.mark.parametrize("masks", list(SP_MASKS) + ["ones"])
@pytest.mark.parametrize("mode", SP_MODES, ids=[f"mode{m:02X}" for m in SP_MODES])
def test_sprite2_each_mode_matches_original(pristine, render_lib, mode, masks):
    """Shapes of one mode only, each path. "ones" (M1 = M2 = 0xFFFF) is no
    format the game sets: it checks the blend's word arithmetic where its
    sums may carry."""
    rng = random.Random(f"spm-{mode}-{masks}")
    m = SP_MASKS.get(masks, (0xFFFF, 0xFFFF))
    calls = []
    for i, clip in enumerate(((0, 0, 0, 0), (4, 0, 0, 0), (0, 2, 6, 0))):
        args = _sp_args(50, 30, 30 + 120 * i, 41, clip, 0x1000, rng.randint(-4, 4))
        calls.append((_sp_shape(rng, 50, 30, modes=(mode,)), _sp_palette(rng), args))
    _sp_check(pristine, render_lib, _sp_buffer(rng, spread=0, base=0x0F00), calls, m)


@pytest.mark.parametrize("path", [1, 2, 3])
@pytest.mark.parametrize("k0", [-20, -7, 3])
def test_sprite2_depth_ties_match_original(pristine, render_lib, path, k0):
    """Each destination row's depth is the drawn row's sprite depth - 1, the
    same (a tie: drawn) or + 1 (not drawn), dword by dword."""
    rng = random.Random(f"spt-{path}-{k0}")
    clip = {1: (0, 0, 0, 0), 2: (3, 4, 0, 0), 3: (0, 4, 2, 3)}[path]
    args = _sp_args(70, 34, 81, 47, clip, 0x2345, k0)
    rows = _sp_row_depths(args)

    def hi_of(row):
        if row not in rows:
            return None
        return lambda: rows[row] + rng.choice((-1, 0, 0, 1))

    _sp_check(pristine, render_lib, _sp_buffer(rng, hi_of),
              [(_sp_shape(rng, 70, 34), _sp_palette(rng), args)])


@pytest.mark.parametrize("path", [1, 2, 3])
@pytest.mark.parametrize("depth,k0", [(0xFFF4, 0), (0xFFFF, -3), (0x0004, 2), (0xFFF0, 5)])
def test_sprite2_depth_near_the_top_matches_original(pristine, render_lib, path, depth, k0):
    """Depths near 0xFFFF0000 and wrapping through 0: the compare is
    unsigned (`ja`), the depth wraps mod 2^32."""
    rng = random.Random(f"spd-{path}-{depth}-{k0}")
    clip = {1: (0, 0, 0, 0), 2: (5, 1, 0, 0), 3: (0, 2, 4, 1)}[path]
    args = _sp_args(64, 40, 60, 40, clip, depth, k0)
    rows = _sp_row_depths(args)
    choice = (0xFFFF, 0xFFFE, 0xFFF8, 0x0000, 0x0001, 0x0010)

    def hi_of(row):
        if row not in rows:
            return None
        return lambda: rng.choice(choice + (rows[row], rows[row] + 1, rows[row] - 1))

    _sp_check(pristine, render_lib, _sp_buffer(rng, hi_of),
              [(_sp_shape(rng, 64, 40), _sp_palette(rng), args)])


# (col0, row0, w - col1, h - row1) for the quirky shapes, w = 200
SP_QUIRK_CLIPS = {
    "unclipped": (0, 0, 0, 0),
    "left": (5, 0, 0, 0),
    "left-odd-wide": (131, 0, 0, 0),    # the clip outlasts a -128 skip
    "left-top": (6, 3, 0, 0),
    "right": (0, 0, 9, 0),
    "top-bottom": (0, 3, 0, 4),
}


@pytest.mark.parametrize("clip", list(SP_QUIRK_CLIPS), ids=list(SP_QUIRK_CLIPS))
def test_sprite2_quirky_shapes_match_original(pristine, render_lib, clip):
    """-128 skips and 0 tokens. -128 is 128 forward in P1 and P3 (their
    undrawn rows included) and in the top-clip skip; in P2, drawn and
    undrawn rows alike, its remainder after the left clip is a SIGNED byte,
    so with no clip left the column (and the pointer) go back."""
    rng = random.Random(f"spq-{clip}")
    calls = []
    for seed in range(3):
        w, h = 200, 24 + seed
        args = _sp_args(w, h, 201 + 2 * seed, 20 + 80 * (seed & 1) + seed, SP_QUIRK_CLIPS[clip],
                        0x1000, rng.randint(-5, 5))
        calls.append((_sp_shape(rng, w, h, neg128=True, zeros=True), _sp_palette(rng), args))
    _sp_check(pristine, render_lib, _sp_buffer(rng), calls)


@pytest.mark.parametrize("args", [
    (SP_STRIDE, 40, 40, 20, 0, 0, 0, 20, 0, 0x1000, 3),       # h == 0: P1, returns k0
    (SP_STRIDE, 40, 40, 20, -4, 0, 0, 20, -4, 0x1000, -9),    # h < 0: P1, returns k0
    (SP_STRIDE, 40, 40, 0, 9, 0, 0, 0, 9, 0x1000, 2),         # w == 0: P1, rows, no token
    (SP_STRIDE, 40, 40, -5, 9, 0, 0, -5, 9, 0x1000, 2),       # w < 0: P1
    (SP_STRIDE, 40, 40, 20, 9, 0, 4, 20, 4, 0x1000, 0),       # P3, row1 == row0
    (SP_STRIDE, 40, 40, 20, 9, 2, 5, 20, 3, 0x1000, 0),       # P2, row1 < row0
    (SP_STRIDE, 40, 40, 0, 9, 0, 2, 0, 9, 0x1000, -3),        # P3, w == 0
    (SP_STRIDE, 40, 40, -3, 9, 2, 2, 5, 9, 0x1000, -3),       # P2, w < 0
    (SP_STRIDE, 40, 40, 20, 0, 0, 0, 10, 0, 0x1000, 1),       # P3, h == 0
], ids=["h0", "h-neg", "w0", "w-neg", "p3-no-rows", "p2-no-rows", "p3-w0", "p2-w-neg",
        "p3-h0"])
def test_sprite2_degenerate_args_match_original(pristine, render_lib, args):
    rng = random.Random(7)
    shape = _sp_shape(rng, max(args[3], 1), max(args[4], 1))
    _sp_check(pristine, render_lib, _sp_buffer(rng), [(shape, _sp_palette(rng), args)],
              vacuous_ok=True)


def test_sprite2_p1_returns_h(pristine, render_lib):
    """P1's eax: h when h > 0, else k0 (the drawing tests compare it too)."""
    rng = random.Random(11)
    calls = [(_sp_shape(rng, 30, h), _sp_palette(rng),
              (SP_STRIDE, 50, 50, 30, h, 0, 0, 30, h, 0x1000, k0))
             for h, k0 in ((1, -5), (2, 7), (17, 0), (0, -2), (-1, 0x7FFFFFFF))]
    _, rets = _sp_check(pristine, render_lib, _sp_buffer(rng), calls)
    assert rets == [1, 2, 17, 0xFFFFFFFE, 0x7FFFFFFF]


@pytest.fixture(scope="module")
def sprite_frames():
    """Real type-3 frames from Data/Sprites: (rle + SP_TAIL, the palette's
    first 64 colours as 565 words, w, h, k0 = the stream's originY), a few
    frames from every fifth type-3 sprite."""
    import blsprite
    from paths import GAME_ROOT
    sprites = GAME_ROOT / "Data" / "Sprites"
    if not (sprites / "BLSprite.hdr").is_file():
        pytest.skip("no Data/Sprites")
    ar = blsprite.Archive(str(sprites / "BLSprite.hdr"), str(sprites / "BLSprite.dat"))
    frames = []
    try:
        for sp in [s for s in ar.sprites if s.type == 3][::5]:
            rgb = sp.palette
            pal = struct.pack("<64H", *(((rgb[3 * i] >> 3) << 11) | ((rgb[3 * i + 1] >> 2) << 5)
                                        | (rgb[3 * i + 2] >> 3) for i in range(64)))
            for st in sp.streams:
                if st.width < 2 or st.height < 2 or not st.noffsets or st.is_mask:
                    continue
                if st.width > 2 * (SP_STRIDE - 8) or st.height > 2 * (SP_ROWS - 8):
                    continue
                _, t2, body = ar.block(st)
                bounds = ar.frame_bounds(st, t2)
                for o0 in sorted(set(t2))[:2]:
                    o1 = bounds[bounds.index(o0) + 1]
                    frames.append((body[o0:o1] + SP_TAIL, pal, st.width, st.height, st.oy))
    finally:
        if ar._dat:
            ar._dat.close()
    assert len(frames) >= 50
    return frames


def test_sprite2_real_frames_match_original(pristine, render_lib, sprite_frames):
    """A batch of shipped frames at random places, about 70% unclipped (P1),
    the rest clipped left (P2) or top / right / bottom (P3), with random
    depths, one after another on one buffer."""
    rng = random.Random(2002)
    calls = []
    for _ in range(80):
        rle, pal, w, h, k0 = rng.choice(sprite_frames)
        c0, r0, c1, r1 = 0, 0, w, h
        r = rng.random()
        if r < 0.15 and w > 2:
            c0 = rng.randrange(1, w)
            if h > 2 and rng.random() < 0.5:
                r1 = rng.randrange(1, h)
        elif r < 0.3:
            if h > 2 and rng.random() < 0.5:
                r0 = rng.randrange(1, h)
            if w > 2 and rng.random() < 0.5:
                c1 = rng.randrange(1, w)
            if h > 2 and rng.random() < 0.5:
                r1 = rng.randrange(max(r0, 1), h)
            if (r0, c1, r1) == (0, w, h):
                r1 = h - 1
        x = rng.randrange(0, 2 * (SP_STRIDE - (w + 1) // 2 - 2))
        y = rng.randrange(0, 2 * (SP_ROWS - (h + 1) // 2 - 2))
        calls.append((rle, pal, (SP_STRIDE, x, y, w, h, c0, r0, c1, r1,
                                 0x1000 + rng.randint(-40, 40), k0)))
    _sp_check(pristine, render_lib, _sp_buffer(rng, spread=200), calls)


# ------------------------------------------- the zoom 0/1 sprite blitters
# 0x00403F60 (every type-3 sprite at zoom 0/1) and 0x00402880 (the same with
# keylines), the 14 cdecl arguments of 0x00405B20 but 1:1: every shape row r
# (after the top clip) at wb + 4 * ((y + r) * stride + x), every column. They
# call nothing and read M1 / M2 (0x005881CC / 0x005881CE); 0x00402880 also
# reads the dword at 0x005881D4 (the keyline colour: its low word, depth 0).
# The paths are chosen as at zoom 2; the return value is compared on every
# call (P1 with h <= 0 returns h, P2 / P3 with row1 - row0 <= 0 that value,
# otherwise 0). docs/superpowers/specs/2026-12-06-sprite-bands-research.md,
# section 9, has the reading.
SPRITE01 = 0x00403F60
SPRITE01K = 0x00402880
S1_KEY_VA = 0x005881D4
S1_ROUTINES = {"plain": SPRITE01, "keyed": SPRITE01K}
# the keyline dword: 0xFFFF / 0x7FFF (white) under a junk high word, which
# the routine must drop
S1_KEYS = {"565": 0xA5A5FFFF, "555": 0xA5A57FFF}


def _s1_shape(rng, w, h, *, modes=SP_MODES, max_run=127, run_lens=None, neg128=False,
              zeros=False, zero_pairs=False):
    """A frame's RLE, as _sp_shape: per row, tokens until the column reaches
    w exactly. run_lens picks every run's length from it (clamped to what is
    left); neg128 adds -128 skips; zeros adds lone 0 tokens (0x00402880's P1
    then takes the next byte as a pixel, so the stream leaves its rows: the
    tail keeps both runs reading the same bytes); zero_pairs adds 0x00 0xFF,
    which every path reads in step (a one-pixel run of 0xFF in 0x00402880's
    P1, else a no-op and a skip of 1). SP_TAIL follows."""
    out = bytearray()
    for _ in range(h):
        col = 0
        while col < w:
            left = w - col
            if zeros and rng.random() < 0.06:
                out.append(0)
                continue
            if zero_pairs and rng.random() < 0.12:
                out += b"\x00\xff"
                col += 1
                continue
            if rng.random() < 0.6:
                n = rng.choice(run_lens) if run_lens else rng.randint(1, max_run)
                n = min(n, left, 127)
                out.append(n)
                out += bytes(rng.choice(modes) | rng.randrange(64) for _ in range(n))
            else:
                if neg128 and left >= 128 and rng.random() < 0.35:
                    n = 128
                else:
                    n = rng.randint(1, min(3 if run_lens else 127, left))
                out.append((-n) & 0xFF)
            col += n
    return bytes(out) + SP_TAIL


def _s1_row_depths(args):
    """{destination row: the high word of the depth its shape row compares
    against}: section 9.2's setup, 1:1 (no +8 for an odd y)."""
    _, _, y, w, h, c0, r0, c1, r1, a12, k0 = args
    d = ((((a12 & 0xFFFF) + k0 * 0xFFF8) & 0xFFFFFFFF) << 16) & 0xFFFFFFFF
    k, out = k0, {}

    def step():
        nonlocal d, k
        d = (d + (-0x80000 if k < 0 else 0x100000)) & 0xFFFFFFFF
        k += 1

    if _sp_path(args) == 1:
        for r in range(h):
            step()
            out[y + r] = d >> 16
        return out
    for _ in range(r0):
        step()
    for r in range(r1 - r0):
        step()
        out[y + r] = d >> 16
    return out


def _s1_emu(pristine, va, wb0, calls, masks, key):
    """The original routine `va`, call by call, on one work buffer: (buffer,
    eax per call). A call is (rle, pal, args), args arguments 3..13."""
    emu = Emu(pristine, heap_size=HEAP)
    emu.write(SP_M1_VA, struct.pack("<H", masks[0]))
    emu.write(SP_M2_VA, struct.pack("<H", masks[1]))
    emu.write(S1_KEY_VA, struct.pack("<I", key))
    wb_va = emu.alloc(len(wb0))
    emu.write(wb_va, wb0)
    placed, rets = {}, []
    for rle, pal, args in calls:
        for blob in (rle, pal):
            if id(blob) not in placed:
                placed[id(blob)] = emu.alloc(len(blob))
                emu.write(placed[id(blob)], blob)
        eax = emu.call(va, args=(wb_va + SP_MARGIN, placed[id(rle)], placed[id(pal)])
                       + tuple(a & 0xFFFFFFFF for a in args), max_insns=50_000_000)
        assert _eip(emu) == SENTINEL_RET, "the original did not return"
        rets.append(eax)
    return emu.read(wb_va, len(wb0)), rets


def _s1_check(pristine, render_lib, routine, wb0, calls, masks=SP_MASKS["565"],
              key=S1_KEYS["565"], *, vacuous_ok=False):
    """The original and the kernel from the same buffer: every dword, and
    every call's return value."""
    want, rets_want = _s1_emu(pristine, S1_ROUTINES[routine], wb0, calls, masks, key)
    if routine == "plain":
        got, rets_got = render_lib.sprite01(wb0, SP_MARGIN, calls, *masks)
    else:
        got, rets_got = render_lib.sprite01k(wb0, SP_MARGIN, calls, *masks, key)
    assert got == want, _diff(want, got)
    assert rets_got == rets_want, f"return values: original {rets_want}, C {rets_got}"
    if not vacuous_ok:
        assert want != wb0, "the original wrote nothing: a vacuous test"
    return want, rets_want


def _s1_keylines(buf, key):
    """The dwords of `buf` equal to the keyline (key & 0xFFFF: depth 0)."""
    return sum(1 for (v,) in struct.iter_unpack("<I", buf) if v == key & 0xFFFF)


S1_FORMATS = {"565": (SP_MASKS["565"], S1_KEYS["565"]),
              "555": (SP_MASKS["555"], S1_KEYS["555"])}


@pytest.mark.parametrize("fmt", list(S1_FORMATS))
@pytest.mark.parametrize("clip", list(SPRITE_CLIPS), ids=list(SPRITE_CLIPS))
@pytest.mark.parametrize("routine", list(S1_ROUTINES))
def test_sprite01_matches_original(pristine, render_lib, routine, clip, fmt):
    """Every path (P2 with col1 < w: honoured by 0x00403F60, ignored by
    0x00402880), two shapes (even and odd sizes) at four places, one after
    another on the same buffer, sprite depths against buffer depths around
    them (some pixels draw, some fail: keylines)."""
    rng = random.Random(f"s1-{routine}-{clip}-{fmt}")
    calls = []
    for i, (x, y) in enumerate(SP_XY):
        w, h = ((64, 48), (91, 37))[i & 1]
        x, y = x + 150 * (i & 1), y + 70 * (i >> 1)
        args = _sp_args(w, h, x, y, SPRITE_CLIPS[clip], 0x1000 + rng.randint(-30, 30),
                        rng.randint(-6, 6))
        calls.append((_s1_shape(rng, w, h), _sp_palette(rng), args))
    assert {_sp_path(c[2]) for c in calls} == {_sp_path(calls[0][2])}
    masks, key = S1_FORMATS[fmt]
    want, _ = _s1_check(pristine, render_lib, routine, _sp_buffer(rng), calls, masks, key)
    if routine == "keyed" and _sp_path(calls[0][2]) == 1:
        assert _s1_keylines(want, key) > 0, "no keyline drawn: a vacuous test"


@pytest.mark.parametrize("path", [1, 2, 3])
@pytest.mark.parametrize("k0", [-60, -12, -1, 0, 1, 9])
@pytest.mark.parametrize("routine", list(S1_ROUTINES))
def test_sprite01_row_counter_matches_original(pristine, render_lib, routine, path, k0):
    """k0 negative, zero, positive, and crossing zero inside the sprite (-8 a
    row, then +16), the top-clipped rows stepping it too; then a second pass
    over the same places, against the depths the first one wrote."""
    rng = random.Random(f"s1k-{routine}-{path}-{k0}")
    clip = {1: (0, 0, 0, 0), 2: (3, 2, 0, 0), 3: (0, 3, 5, 2)}[path]
    calls = []
    for x, y in SP_XY:
        args = _sp_args(40, 26, x + 70 * len(calls), y, clip, 0x1000, k0)
        calls.append((_s1_shape(rng, 40, 26), _sp_palette(rng), args))
    calls += [(s, p, a[:9] + (a[9] + 4, a[10])) for s, p, a in calls]
    _s1_check(pristine, render_lib, routine, _sp_buffer(rng, spread=600), calls)


# Negative positions inside the buffer's 4-row margin, (x, y): the offset
# (y * stride + x) * 4 is negative, a 32-bit wrap of wb.
S1_NEG = {
    "neg-x": (-15, 61),
    "neg-y": (121, -3),
    "neg-xy": (-13, -3),
    "neg-x-y0": (-7, 0),
}


@pytest.mark.parametrize("path", [1, 2, 3])
@pytest.mark.parametrize("case", list(S1_NEG), ids=list(S1_NEG))
@pytest.mark.parametrize("routine", list(S1_ROUTINES))
def test_sprite01_negative_positions_match_original(pristine, render_lib, routine, case,
                                                   path):
    rng = random.Random(f"s1n-{routine}-{case}-{path}")
    clip = {1: (0, 0, 0, 0), 2: (5, 0, 0, 0), 3: (0, 1, 3, 0)}[path]
    x, y = S1_NEG[case]
    args = _sp_args(60, 30, x, y, clip, 0x1000, 2)
    _s1_check(pristine, render_lib, routine, _sp_buffer(rng),
              [(_s1_shape(rng, 60, 30), _sp_palette(rng), args)])


@pytest.mark.parametrize("masks", list(SP_MASKS) + ["ones"])
@pytest.mark.parametrize("mode", SP_MODES, ids=[f"mode{m:02X}" for m in SP_MODES])
@pytest.mark.parametrize("routine", list(S1_ROUTINES))
def test_sprite01_each_mode_matches_original(pristine, render_lib, routine, mode, masks):
    """Shapes of one mode only, each path. "ones" (M1 = M2 = 0xFFFF) is no
    format the game sets: it checks the word arithmetic where sums carry."""
    rng = random.Random(f"s1m-{routine}-{mode}-{masks}")
    m = SP_MASKS.get(masks, (0xFFFF, 0xFFFF))
    calls = []
    for i, clip in enumerate(((0, 0, 0, 0), (4, 0, 0, 0), (0, 2, 6, 0))):
        args = _sp_args(50, 30, 20 + 100 * i, 41, clip, 0x1000, rng.randint(-4, 4))
        calls.append((_s1_shape(rng, 50, 30, modes=(mode,)), _sp_palette(rng), args))
    _s1_check(pristine, render_lib, routine, _sp_buffer(rng, spread=0, base=0x0F00),
              calls, m)


@pytest.mark.parametrize("path", [1, 2, 3])
@pytest.mark.parametrize("k0", [-20, -7, 3])
@pytest.mark.parametrize("routine", list(S1_ROUTINES))
def test_sprite01_depth_ties_match_original(pristine, render_lib, routine, path, k0):
    """Each destination row's depth is its shape row's sprite depth - 1, the
    same (a tie: drawn) or + 1 (not drawn: a keyline at a run's ends in
    0x00402880's P1), dword by dword."""
    rng = random.Random(f"s1t-{routine}-{path}-{k0}")
    clip = {1: (0, 0, 0, 0), 2: (3, 4, 0, 0), 3: (0, 4, 2, 3)}[path]
    args = _sp_args(70, 34, 81, 47, clip, 0x2345, k0)
    rows = _s1_row_depths(args)

    def hi_of(row):
        if row not in rows:
            return None
        return lambda: rows[row] + rng.choice((-1, 0, 0, 1))

    want, _ = _s1_check(pristine, render_lib, routine, _sp_buffer(rng, hi_of),
                        [(_s1_shape(rng, 70, 34), _sp_palette(rng), args)])
    if routine == "keyed" and path == 1:
        assert _s1_keylines(want, S1_KEYS["565"]) > 0


@pytest.mark.parametrize("path", [1, 2, 3])
@pytest.mark.parametrize("depth,k0", [(0xFFF4, 0), (0xFFFF, -3), (0x0004, 2), (0xFFF0, 5)])
@pytest.mark.parametrize("routine", list(S1_ROUTINES))
def test_sprite01_depth_near_the_top_matches_original(pristine, render_lib, routine, path,
                                                     depth, k0):
    """Depths near 0xFFFF0000 and wrapping through 0: the compare is
    unsigned (`ja`), the depth wraps mod 2^32."""
    rng = random.Random(f"s1d-{routine}-{path}-{depth}-{k0}")
    clip = {1: (0, 0, 0, 0), 2: (5, 1, 0, 0), 3: (0, 2, 4, 1)}[path]
    args = _sp_args(64, 40, 60, 40, clip, depth, k0)
    rows = _s1_row_depths(args)
    choice = (0xFFFF, 0xFFFE, 0xFFF8, 0x0000, 0x0001, 0x0010)

    def hi_of(row):
        if row not in rows:
            return None
        return lambda: rng.choice(choice + (rows[row], rows[row] + 1, rows[row] - 1))

    _s1_check(pristine, render_lib, routine, _sp_buffer(rng, hi_of),
              [(_s1_shape(rng, 64, 40), _sp_palette(rng), args)])


def _s1_px_keyed(b, pal, old, depth, m1, m2):
    """0x00402880's drawn pixel (section 9.3): the sprite depth and the mode's
    colour, cut to 16 bits."""
    m1q, m2h = m1 >> 2, m2 >> 1
    c, o, mode = struct.unpack_from("<H", pal, 2 * (b & 0x3F))[0], old & 0xFFFF, b >> 6
    lo = (c if mode == 0 else
          ((c >> 1) & m2h) + ((c >> 2) & m1q) + ((o >> 2) & m1q) if mode == 1 else
          ((c >> 1) & m2h) + ((o >> 1) & m2h) if mode == 2 else
          ((o >> 1) & m2h) + ((c >> 2) & m1q) + ((o >> 2) & m1q))
    return (depth + (lo & 0xFFFF)) & 0xFFFFFFFF


@pytest.mark.parametrize("path", [1, 2, 3])
@pytest.mark.parametrize("routine", list(S1_ROUTINES))
def test_sprite01_keyline_edges_match_original(pristine, render_lib, routine, path):
    """Review focus 1: runs of 1, 2, 3 and 4 pixels, every mode, each pixel
    of a buffer whose depth is its row's sprite depth - 1, the same or + 1,
    so a run's first and last pixel pass or fail in every combination. In
    0x00402880's P1 a failing first or last pixel becomes the keyline, a
    failing middle pixel is left alone; elsewhere (and in 0x00403F60) no
    keyline is drawn."""
    rng = random.Random(f"s1e-{routine}-{path}")
    clip = {1: (0, 0, 0, 0), 2: (2, 1, 0, 0), 3: (0, 1, 3, 1)}[path]
    calls, rows = [], {}
    for i in range(3):
        args = _sp_args(90, 30, 20 + 100 * i, 50, clip, 0x2000, rng.randint(-6, 6))
        rows.update(_s1_row_depths(args))
        calls.append((_s1_shape(rng, 90, 30, run_lens=(1, 2, 3, 4)), _sp_palette(rng), args))

    def hi_of(row):
        if row not in rows:
            return None
        return lambda: rows[row] + rng.choice((-1, 0, 1, 1))

    want, _ = _s1_check(pristine, render_lib, routine, _sp_buffer(rng, hi_of), calls)
    n = _s1_keylines(want, S1_KEYS["565"])
    assert (n > 100) if (routine, path) == ("keyed", 1) else (n == 0)


@pytest.mark.parametrize("passes", [True, False], ids=["passes", "fails"])
def test_sprite01k_one_pixel_run_is_drawn_once(pristine, render_lib, passes):
    """Review focus 1: a one-pixel run in 0x00402880's P1 is one edge pixel,
    written once: drawn once (a blend applied once, not twice) when it
    passes, the keyline when it fails. Runs of 1, then 2, then 3 (mode 0x80,
    the half blend, whose second application would show) on one row."""
    pal = struct.pack("<64H", *range(0x1111, 0x1111 + 64 * 0x0101, 0x0101))
    rle = bytes([1, 0x85, 0xFE, 2, 0x86, 0x87, 0xFE, 3, 0x88, 0x89, 0x8A]) + SP_TAIL
    w, x, y = 10, 30, 20
    args = (SP_STRIDE, x, y, w, 1, 0, 0, w, 1, 0x2000, 0)
    depth = 0x2010 << 16                            # after the first row's step
    hi = 0x2010 if passes else 0x2011
    wb0 = struct.pack(f"<{SP_STRIDE * 160 + 2 * SP_MARGIN // 4}I",
                      *[(hi << 16) | 0x4321] * (SP_STRIDE * 160 + 2 * SP_MARGIN // 4))
    want, rets = _s1_check(pristine, render_lib, "keyed", wb0, [(rle, pal, args)])
    assert rets == [0]
    at = SP_MARGIN // 4 + y * SP_STRIDE + x
    got = struct.unpack_from(f"<{w}I", want, 4 * at)
    old = (hi << 16) | 0x4321
    key = S1_KEYS["565"] & 0xFFFF
    m1, m2 = SP_MASKS["565"]
    if passes:
        draw = [_s1_px_keyed(b, pal, old, depth, m1, m2)
                for b in (0x85, 0x86, 0x87, 0x88, 0x89, 0x8A)]
        assert got == (draw[0], old, old, draw[1], draw[2], old, old, draw[3], draw[4],
                       draw[5])
    else:
        assert got == (key, old, old, key, key, old, old, key, old, key)


@pytest.mark.parametrize("path", [1, 2, 3])
@pytest.mark.parametrize("routine", list(S1_ROUTINES))
def test_sprite01_zero_tokens_match_original(pristine, render_lib, routine, path):
    """Review focus 2: 0x00 0xFF pairs, which 0x00402880's P1 draws as a
    one-pixel run of the byte 0xFF (a keyline when it fails) and every other
    path reads as a no-op and a skip of 1; and lone 0 tokens (the stream
    then leaves its rows in 0x00402880's P1, the tail keeping both runs on
    the same bytes)."""
    rng = random.Random(f"s1z-{routine}-{path}")
    clip = {1: (0, 0, 0, 0), 2: (4, 2, 0, 0), 3: (0, 2, 5, 3)}[path]
    calls, rows = [], {}
    for i in range(2):
        args = _sp_args(60, 26, 30 + 120 * i, 30, clip, 0x1800, rng.randint(-4, 4))
        rows.update(_s1_row_depths(args))
        calls.append((_s1_shape(rng, 60, 26, zero_pairs=True), _sp_palette(rng), args))
    args = _sp_args(60, 26, 100, 90, clip, 0x1800, 1)
    rows.update(_s1_row_depths(args))
    calls.append((_s1_shape(rng, 60, 26, zeros=True), _sp_palette(rng), args))
    assert all(b"\x00\xff" in s for s, _, _ in calls[:2])

    def hi_of(row):
        if row not in rows:
            return None
        return lambda: rows[row] + rng.choice((-1, 0, 1))

    _s1_check(pristine, render_lib, routine, _sp_buffer(rng, hi_of), calls)


@pytest.mark.parametrize("clip", list(SP_QUIRK_CLIPS), ids=list(SP_QUIRK_CLIPS))
@pytest.mark.parametrize("routine", list(S1_ROUTINES))
def test_sprite01_minus_128_matches_original(pristine, render_lib, routine, clip):
    """Review focus 3: -128 skips (shapes 200 wide) in each path of both
    routines. 128 forward in P1, P3 and the top-clip skip; in P2 the part of
    it past the left clip is a SIGNED byte, so with no clip left the column
    and the pointer go back 128 ("left-odd-wide": the clip outlasts one)."""
    rng = random.Random(f"s1q-{routine}-{clip}")
    calls = []
    for seed in range(3):
        w, h = 200, 24 + seed
        args = _sp_args(w, h, 61 + 2 * seed, 20 + 50 * seed, SP_QUIRK_CLIPS[clip],
                        0x1000, rng.randint(-5, 5))
        calls.append((_s1_shape(rng, w, h, neg128=True), _sp_palette(rng), args))
    assert sum(s.count(b"\x80") for s, _, _ in calls) > 10
    _s1_check(pristine, render_lib, routine, _sp_buffer(rng), calls)


@pytest.mark.parametrize("key", [0xA5A5FFFF, 0x12347FFF, 0xFFFF0000, 0x0000FFFF],
                         ids=["junk-565", "junk-555", "junk-black", "clean"])
def test_sprite01k_keyline_keeps_the_low_word(pristine, render_lib, key):
    """Review focus 4: the keyline is the LOW word of the dword at
    0x005881D4, depth 0; its high word (junk in game) never reaches the
    buffer."""
    rng = random.Random(f"s1key-{key}")
    args = _sp_args(80, 40, 50, 40, (0, 0, 0, 0), 0x1000, -2)
    rows = _s1_row_depths(args)

    def hi_of(row):
        if row not in rows:
            return None
        return lambda: rows[row] + rng.choice((-1, 0, 1, 1))

    want, _ = _s1_check(pristine, render_lib, "keyed", _sp_buffer(rng, hi_of),
                        [(_s1_shape(rng, 80, 40, max_run=6), _sp_palette(rng), args)],
                        key=key)
    words = [v for (v,) in struct.iter_unpack("<I", want)]
    assert words.count(key & 0xFFFF) > 50
    if key >> 16:
        assert key not in words


@pytest.mark.parametrize("args,ret", [
    ((SP_STRIDE, 40, 40, 20, 0, 0, 0, 20, 0, 0x1000, 3), 0),          # h == 0: P1
    ((SP_STRIDE, 40, 40, 20, -4, 0, 0, 20, -4, 0x1000, -9), -4),      # h < 0: P1, h
    ((SP_STRIDE, 40, 40, 0, 9, 0, 0, 0, 9, 0x1000, 2), 0),            # w == 0: P1
    ((SP_STRIDE, 40, 40, -5, 9, 0, 0, -5, 9, 0x1000, 2), 0),          # w < 0: P1
    ((SP_STRIDE, 40, 40, 20, 9, 0, 4, 20, 4, 0x1000, 0), 0),          # P3, row1 == row0
    ((SP_STRIDE, 40, 40, 20, 9, 2, 5, 20, 3, 0x1000, 0), -2),         # P2, row1 < row0
    ((SP_STRIDE, 40, 40, 20, 9, 0, 6, 20, 1, 0x1000, 0), -5),         # P3, row1 < row0
    ((SP_STRIDE, 40, 40, 0, 9, 0, 2, 0, 9, 0x1000, -3), 0),           # P3, w == 0
    ((SP_STRIDE, 40, 40, -3, 9, 2, 2, 5, 9, 0x1000, -3), 0),          # P2, w < 0
    ((SP_STRIDE, 40, 40, 20, 0, 0, 0, 10, 0, 0x1000, 1), 0),          # P3, h == 0
], ids=["h0", "h-neg", "w0", "w-neg", "p3-no-rows", "p2-no-rows", "p3-neg-rows", "p3-w0",
        "p2-w-neg", "p3-h0"])
@pytest.mark.parametrize("routine", list(S1_ROUTINES))
def test_sprite01_degenerate_args_match_original(pristine, render_lib, routine, args, ret):
    """Nothing (or only skipped rows) to draw: the same buffer, and the
    original's eax (section 9.2's return values)."""
    rng = random.Random(7)
    shape = _s1_shape(rng, max(args[3], 1), max(args[4], 1))
    _, rets = _s1_check(pristine, render_lib, routine, _sp_buffer(rng),
                        [(shape, _sp_palette(rng), args)], vacuous_ok=True)
    assert rets == [ret & 0xFFFFFFFF]


@pytest.mark.parametrize("routine", list(S1_ROUTINES))
def test_sprite01_returns_zero_when_it_draws(pristine, render_lib, routine):
    """P1, P2 and P3 with rows to draw return 0 (the row counter's `dec`)."""
    rng = random.Random(f"s1r-{routine}")
    calls = [(_s1_shape(rng, 30, 12), _sp_palette(rng), _sp_args(30, 12, 50, 50, clip, 0x1000, k0))
             for clip, k0 in (((0, 0, 0, 0), -5), ((3, 2, 0, 1), 7), ((0, 2, 4, 3), 0))]
    _, rets = _s1_check(pristine, render_lib, routine, _sp_buffer(rng), calls)
    assert rets == [0, 0, 0]


@pytest.mark.parametrize("fmt", list(S1_FORMATS))
@pytest.mark.parametrize("routine", list(S1_ROUTINES))
def test_sprite01_real_frames_match_original(pristine, render_lib, sprite_frames, routine,
                                            fmt):
    """A batch of shipped frames at random places, about 70% unclipped (P1),
    the rest clipped left (P2) or top / right / bottom (P3), with random
    depths, one after another on one buffer."""
    frames = [f for f in sprite_frames if f[2] <= SP_STRIDE - 8 and f[3] <= SP_ROWS - 8]
    assert len(frames) >= 50
    rng = random.Random(f"s1real-{routine}-{fmt}")
    calls = []
    for _ in range(80):
        rle, pal, w, h, k0 = rng.choice(frames)
        c0, r0, c1, r1 = 0, 0, w, h
        r = rng.random()
        if r < 0.15 and w > 2:
            c0 = rng.randrange(1, w)
            if rng.random() < 0.5:
                c1 = rng.randrange(c0, w + 1)
            if h > 2 and rng.random() < 0.5:
                r1 = rng.randrange(1, h)
        elif r < 0.3:
            if h > 2 and rng.random() < 0.5:
                r0 = rng.randrange(1, h)
            if w > 2 and rng.random() < 0.5:
                c1 = rng.randrange(1, w)
            if h > 2 and rng.random() < 0.5:
                r1 = rng.randrange(max(r0, 1), h)
            if (r0, c1, r1) == (0, w, h):
                r1 = h - 1
        x = rng.randrange(0, SP_STRIDE - w - 1)
        y = rng.randrange(0, SP_ROWS - h - 1)
        calls.append((rle, pal, (SP_STRIDE, x, y, w, h, c0, r0, c1, r1,
                                 0x1000 + rng.randint(-40, 40), k0)))
    masks, key = S1_FORMATS[fmt]
    _s1_check(pristine, render_lib, routine, _sp_buffer(rng, spread=200), calls, masks, key)
