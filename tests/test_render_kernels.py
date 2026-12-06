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


def _bg_both(emu, lib, colours, src, sstride, dst_dwords, dstride,
             sx, sy, dx, dy, w, h, table, nthreads=1, kind=0):
    """Run 0x00401350 (kind 0) or 0x00401550 (kind 1) in the emulator and the
    C kernel; return both outputs."""
    dst0 = bytes([FILL]) * (4 * dst_dwords)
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
    want = emu.read(dst_va, len(dst0))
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
        src = b"".join(struct.pack("<I", (struct.unpack_from("<I", src, i)[0]
                                          & 0x1FFFF) | (fixed_hi << 16))
                       for i in range(0, len(src), 4))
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
