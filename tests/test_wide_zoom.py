"""--wide-zoom: zoom level 2 on screens wider than the map, with sea fill.

Spec: docs/superpowers/specs/2026-12-04-zoom2-wide-sea-fill-design.md
"""
import pytest

from paths import PRISTINE_EXE, have_game

import patch_beachlife as pb

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")

KINDS = {"cam_int", "block_range", "block_fetch", "pick", "radar"}
# Not patched, by ruling (docs/reference/zoom-and-camera.md, "Zoom 2 on wide screens — the sites"):
# tile_range and the terrain-grid reads index modulo the grid, so they wrap
# instead of faulting; scatter works in map coordinates with no camera term;
# paint and place both reach the map through the pick site (0x0041B360).


@pytest.fixture(scope="module")
def pristine():
    if not have_game():
        pytest.skip("no development Beach Life install")
    return PRISTINE_EXE.read_bytes()


@needs_game
def test_wide_zoom_sites_hold_their_pristine_bytes(pristine):
    seen = set()
    for off, orig, kind, desc in pb.WIDE_ZOOM_SITES:
        assert kind in KINDS, (hex(off), kind)
        assert pristine[off:off + len(orig)] == orig, (hex(off), desc)
        seen.add(kind)
    assert seen == KINDS, KINDS - seen
    assert sum(1 for s in pb.WIDE_ZOOM_SITES if s[2] == "cam_int") == 6
    assert sum(1 for s in pb.WIDE_ZOOM_SITES if s[2] == "radar") == 12
    for va in (pb.CLEAN_BLOCK_FN_VA, pb.CLEAN_DEPTH_FN_VA):
        assert isinstance(va, int) and 0x00401000 <= va < 0x004F2AA2
    # the .biz reader's in-memory size table, read through [world+0x154]
    assert (pb.BIZ_OBJ_OFF, pb.BIZ_SIZES_OFF) == (0x154, 0x41028)


# ---------------------------------------------------------------------------
# Task 5: centre the camera when the view is wider than the map

import hashlib
import sys

from paths import GAME_ROOT

SHIPPING_ARGV = ["--slot0", "1280x720", "--slot1", "1366x768",
                 "--slot2", "1920x1080", "--slot3", "2560x1440",
                 "--zoom-fix", "--camera-fix", "--frontend", "1920x1080",
                 "--loading-bar", "1920x1080", "--loading-screens", "6",
                 "--photo-mode", "--credits-font", "5,6,21", "--cursors", "48",
                 "--controls"]
CLAMP_VA = 0x0041AD60


def build(tmp_path, extra=()):
    dst = tmp_path / f"BeachLife{len(extra)}.exe"
    argv = sys.argv
    sys.argv = ["patch_beachlife.py", "--src", str(PRISTINE_EXE), "--dst", str(dst),
                *SHIPPING_ARGV, *extra]
    try:
        assert pb.main() == 0
    finally:
        sys.argv = argv
    return dst.read_bytes()


@pytest.fixture(scope="module")
def shipping(tmp_path_factory):
    if not have_game():
        pytest.skip("no development Beach Life install")
    return build(tmp_path_factory.mktemp("ship"))


@pytest.fixture(scope="module")
def wide_camera(shipping):
    """The shipping build plus only the camera half of --wide-zoom."""
    data = bytearray(shipping)
    name, _, _, raw = pb.WIDE_SECTION
    sec_off, sec_va = pb.add_section(data, name, raw)
    used = pb.apply_wide_camera(data, sec_off, sec_va, pb.WIDE_CODE_OFF)
    assert used > 0
    return bytes(data), sec_va + pb.WIDE_CODE_OFF


def world(emu, zoom, view, pos, mapsz=(4096, 4096)):
    w = emu.alloc(0x200)
    settings = emu.alloc(0x100)
    emu.w32(settings + 0x54, zoom)
    emu.w32(w + 0xFC, settings)
    emu.w32(w + 0xB4, view[0])
    emu.w32(w + 0xB8, view[1])
    emu.w32(w + 0xCC, mapsz[0])
    emu.w32(w + 0xD0, mapsz[1])
    emu.w32(w + 0xC4, int(pos[0]))
    emu.w32(w + 0xC8, int(pos[1]))
    emu.wf(w + 0xE4, pos[0])
    emu.wf(w + 0xE8, pos[1])
    return w


def state(emu, w):
    return emu.r32(w + 0xC4), emu.r32(w + 0xC8), emu.rf(w + 0xE4), emu.rf(w + 0xE8)


FITTING = [(z, v) for z in (0, 1, 2)
           for v in ((1280, 600), (1366, 648), (1920, 980), (2560, 1340))
           if (v[0] >> 1 if z == 0 else v[0] * 2 if z == 2 else v[0]) + 128 <= 4096
           and (v[1] >> 1 if z == 0 else v[1] * 2 if z == 2 else v[1]) + 64 <= 4096]
POSITIONS = [(-300.0, -300.0), (10.0, 10.0), (700.25, 455.5), (3000.0, 3000.0),
             (9000.0, 9000.0)]


@needs_game
def test_wrapper_matches_original_when_view_fits(shipping, wide_camera):
    emu = pytest.importorskip("emu")
    wide, wrapper = wide_camera
    assert (2, (2560, 1340)) not in FITTING and (1, (2560, 1340)) in FITTING
    a, b = emu.Emu(shipping), emu.Emu(wide)       # one per image; fresh objects per case
    for zoom, view in FITTING:
        for pos in POSITIONS:
            wa = world(a, zoom, view, pos)
            a.call(CLAMP_VA, ecx=wa)
            wb = world(b, zoom, view, pos)
            b.call(wrapper, ecx=wb)
            assert state(b, wb) == state(a, wa), (zoom, view, pos)


@needs_game
def test_wrapper_centres_when_too_wide(wide_camera):
    emu = pytest.importorskip("emu")
    wide, wrapper = wide_camera
    e = emu.Emu(wide)
    w = world(e, 2, (2560, 1300), (1000.0, 500.0))
    e.call(wrapper, ecx=w)
    x, y, fx, fy = state(e, w)
    assert (x, fx) == (-512, -512.0)          # (4096 - 5120) / 2
    assert (y, fy) == (500, 500.0)            # 2*1300 + 64 fits 4096: unchanged


@needs_game
def test_centre_is_a_fixed_point(wide_camera):
    """Review Focus 5: holding scroll sideways must not drift or jitter."""
    emu = pytest.importorskip("emu")
    wide, wrapper = wide_camera
    e = emu.Emu(wide)
    for start in ((-512.0, 500.0), (64.0, 500.0), (3000.0, 500.0), (-4000.0, 500.0)):
        w = world(e, 2, (2560, 1300), start)
        for _ in range(3):
            e.call(wrapper, ecx=w)
            assert state(e, w)[0::2] == (-512, -512.0), start


@needs_game
def test_clamp_callers_retargeted(wide_camera, shipping):
    wide, wrapper = wide_camera
    assert len(pb.WIDE_CLAMP_CALLERS) == 5
    for off in pb.WIDE_CLAMP_CALLERS:
        assert shipping[off] == 0xE8 and wide[off] == 0xE8
        tgt = 0x400000 + off + 5 + int.from_bytes(wide[off + 1:off + 5], "little", signed=True)
        assert tgt == wrapper, hex(off)


# The remaster v1.1 shipping build, before --wide-zoom existed.
V11_SHIPPING_MD5 = "2fe3cc94009e1a3ab51c3252b8029bfd"


@needs_game
def test_without_wide_flag_build_is_unchanged(shipping):
    """Adding --wide-zoom changed nothing for a build that does not ask for it."""
    assert hashlib.md5(shipping).hexdigest() == V11_SHIPPING_MD5


@needs_game
def test_cli_wide_zoom_builds_and_needs_camera_fix(tmp_path, shipping):
    wide = build(tmp_path, ["--wide-zoom"])
    assert wide[:len(shipping)] != shipping            # patched
    assert len(wide) == len(shipping) + 0x1000         # one new 4 KB section
    argv = sys.argv
    sys.argv = ["patch_beachlife.py", "--src", str(PRISTINE_EXE),
                "--dst", str(tmp_path / "x.exe"), "--slot2", "1920x1080", "--wide-zoom"]
    try:
        assert pb.main() == 1                           # no --camera-fix: refused
    finally:
        sys.argv = argv


# ---------------------------------------------------------------------------
# Task 6: sea blocks past the map edge, and the relaxed gate

import struct

DRAW_VA = 0x0041B1B0          # DrawMapBlocks
BLIT_VA = 0x0040C420          # per-block blit, thiscall, ret 0x20
FLIP_VA = 0x0040CCB0          # called after the loop; returns al
DISPLAY = 0x005A88B0          # display object: +0x54 zoom, +0x58 scale
CUR_BUF = 0x005A8948          # the block buffer the blit reads
MALLOC_IAT = 0x004F31C8
KEYS = [(0x1000 + n, 0x2000 + n) for n in range(12)]      # stub fingerprints


def stub_table():
    """Map n, row r: left = (col n, row r), right = (col 31 - n, row r)."""
    rows = []
    for n in range(12):
        rows += [struct.pack("<HH", r * 32 + n, r * 32 + 31 - n) for r in range(32)]
    return b"".join(rows)


def stub_keys():
    return b"".join(struct.pack("<II", *k) for k in KEYS)


@pytest.fixture(scope="module")
def wide_stub(shipping):
    """The shipping build plus --wide-zoom with a stub fill table."""
    data = bytearray(shipping)
    name, _, _, raw = pb.WIDE_SECTION
    sec_off, sec_va = pb.add_section(data, name, raw)
    used = pb.apply_wide_camera(data, sec_off, sec_va, pb.WIDE_CODE_OFF)
    pb.apply_wide_zoom(data, sec_off, sec_va, pb.WIDE_CODE_OFF + used,
                       stub_table(), stub_keys())
    return bytes(data)


def src_colour(col, row, rgb555=False):
    """A colour per source block whose channels are all multiples of 4, so
    shading by 3/4 or 1/2 is exact and stays distinct. Unique among any 16
    consecutive rows and all 32 columns -- more than one test draws."""
    r, g = (col & 7) << 2, (row & 7) << 2
    b = (((col >> 3) & 3) | ((row >> 3) & 1) << 2) << 2
    return (r << 10 | g << 5 | b) if rgb555 else (r << 11 | g << 5 | b)


def shade(c, quarters, rgb555):
    """c at 3/4 (the fill) or 2/4 (the border band), per channel."""
    if quarters == 3:
        return c - ((c >> 2) & (0x1CE7 if rgb555 else 0x39E7))
    return (c >> 1) & (0x3DEF if rgb555 else 0x7BEF)


class DrawRig:
    """DrawMapBlocks under emulation, with the blit and the .biz getters hooked.

    Every block blit is recorded as (col, row, buffer, shimmer flag). In-map
    entries carry fake buffers 0x70000000 + index; the clean getters return a
    depth plane whose pixel i holds i, and a colour plane holding one colour
    per source block, src_colour(col, row) -- so a fill buffer says whether
    it was mirrored (depth) and, through its shading, where it came from."""

    def __init__(self, emu_mod, image, cam, view=(2560, 600), key=KEYS[3], shim=(),
                 scale=0.5, rgb555=False):
        e = self.e = emu_mod.Emu(image, heap_size=0x01000000)
        e.install_ftol()
        e.import_hook(MALLOC_IAT, self._malloc)
        e.hook(BLIT_VA, self._blit)
        e.hook(FLIP_VA, lambda em: (em.set("eax", 0), 1)[1])
        e.hook(pb.CLEAN_DEPTH_FN_VA, lambda em: self._getter(em, depth=True))
        e.hook(pb.CLEAN_BLOCK_FN_VA, lambda em: self._getter(em, depth=False))
        disp = e.alloc(0x100)
        e.w32(disp + 0x54, 2)
        e.wf(disp + 0x58, scale)
        e.w32(disp + 0x44, 1 if rgb555 else 0)          # the pixel format flag
        self.rgb555 = rgb555
        e.w32(DISPLAY, disp)
        self.depth = e.alloc(0x8000)
        e.write(self.depth, b"".join(struct.pack("<H", i) for i in range(0x4000)))
        self.colour = {}
        self.tiles = e.alloc(32 * 32 * 8)
        for i in range(1024):
            e.write(self.tiles + i * 8, struct.pack("<BBxxI", 1, 1 if i in shim else 0,
                                                    0x70000000 + i))
        self.reader = e.alloc(0x42100)
        self.set_key(key)
        w = self.w = e.alloc(0x200)
        e.w32(w + 0xB4, view[0])
        e.w32(w + 0xB8, view[1])
        e.w32(w + 0xC4, cam[0])
        e.w32(w + 0xC8, cam[1])
        e.w32(w + 0xD4, 32)
        e.w32(w + 0xD8, 32)
        e.w32(w + 0xDC, 128)
        e.w32(w + 0xE0, self.tiles)
        e.w32(w + 0xFC, disp)
        e.w32(w + 0x154, self.reader)
        self.blits, self.getter_calls, self.mallocs = [], [], 0

    def set_key(self, key):
        self.e.w32(self.reader + pb.BIZ_SIZES_OFF, key[0])
        self.e.w32(self.reader + pb.BIZ_SIZES_OFF + 1023 * 4, key[1])

    def _malloc(self, em):
        self.mallocs += 1
        em.set("eax", em.alloc(em.r32(em.reg("esp") + 4)))
        return 0                                       # cdecl

    def _getter(self, em, depth):
        esp = em.reg("esp")
        col, row = em.r32(esp + 4), em.r32(esp + 8)
        assert em.reg("ecx") == self.reader
        self.getter_calls.append((col, row, depth))
        if depth:
            em.set("eax", self.depth)
        else:
            if (col, row) not in self.colour:
                p = em.alloc(0x8000)
                em.write(p, struct.pack("<H", src_colour(col, row, self.rgb555)) * 0x4000)
                self.colour[(col, row)] = p
            em.set("eax", self.colour[(col, row)])
        return 2                                       # thiscall, ret 8

    def _blit(self, em):
        esp = em.reg("esp")
        self.blits.append((em.r32(esp + 4), em.r32(esp + 8),
                           em.r32(CUR_BUF) & 0xFFFFFFFF, em.r32(esp + 0x20)))
        return 8                                       # ret 0x20

    def draw(self):
        self.blits = []
        assert self.e.call(DRAW_VA, ecx=self.w, max_insns=200_000_000) & 0xFF == 1
        return {(c, r): (buf, flag) for c, r, buf, flag in self.blits}

    def pixels(self, buf):
        return struct.unpack("<16384I", self.e.read(buf, 0x10000))

    def source(self, buf):
        """((col, row), mirrored, {x: colour}) of a fill buffer. Asserts the
        depth plane was copied whole (and mirrored, or not) and that every
        row shades alike."""
        px = self.pixels(buf)
        depth = [p >> 16 for p in px]
        mirrored = depth[0] == 127
        assert depth == [i ^ (127 if mirrored else 0) for i in range(0x4000)]
        cols = {x: px[x] & 0xFFFF for x in range(128)}
        assert all((px[i] & 0xFFFF) == cols[i & 127] for i in range(0x4000))
        main = max(set(cols.values()), key=list(cols.values()).count)
        src = [cr for cr in self.colour
               if shade(src_colour(*cr, self.rgb555), 3, self.rgb555) == main]
        assert len(src) == 1, hex(main)
        return src[0], mirrored, cols


@needs_game
def test_block_range_uses_floor_division(wide_stub):
    emu = pytest.importorskip("emu")
    rig = DrawRig(emu, wide_stub, cam=(-500, 500))
    drawn = rig.draw()
    cols = sorted({c for c, _ in drawn})
    rows = sorted({r for _, r in drawn})
    assert cols[0] == -4                       # floor(-500 / 128); truncation gives -3
    assert cols[-1] == (5120 - 500) // 128     # 36
    assert rows == list(range(500 // 128, (1200 + 500) // 128 + 1))


@needs_game
def test_out_of_map_column_maps_to_table(wide_stub):
    emu = pytest.importorskip("emu")
    rig = DrawRig(emu, wide_stub, cam=(-512, 500), key=KEYS[3], shim={5 * 32 + 3})
    drawn = rig.draw()
    assert drawn[(7, 5)] == (0x70000000 + 5 * 32 + 7, 0)      # in-map: untouched

    def source(c, r):
        return rig.source(drawn[(c, r)][0])[:2]

    # map 3: left = column 3, right = column 28, same row
    assert source(-1, 5) == ((3, 5), True)          # distance 1: mirrored
    assert source(-2, 5) == ((3, 5), False)
    assert source(-3, 5) == ((3, 5), True)
    assert source(32, 5) == ((28, 5), True)
    assert source(33, 5) == ((28, 5), False)
    # the fill copies its SOURCE block's shimmer flag
    assert drawn[(-1, 5)][1] == 1 and drawn[(32, 5)][1] == 0
    # the getters are called (col, row), depth first, like the restore routine
    assert (3, 5, True) in rig.getter_calls and (3, 5, False) in rig.getter_calls


@needs_game
def test_fill_is_decoded_once_and_redone_for_a_new_map(wide_stub):
    emu = pytest.importorskip("emu")
    rig = DrawRig(emu, wide_stub, cam=(-512, 500), key=KEYS[3])
    rig.draw()
    calls, mallocs = len(rig.getter_calls), rig.mallocs
    assert calls and mallocs
    first = rig.draw()
    assert len(rig.getter_calls) == calls and rig.mallocs == mallocs   # cached
    rig.set_key(KEYS[7])                         # another map loaded
    again = rig.draw()
    assert len(rig.getter_calls) > calls
    assert rig.mallocs == mallocs                # buffers are reused, not leaked
    assert rig.source(again[(-1, 5)][0])[0] == (7, 5)   # map 7: left = column 7
    assert first[(-1, 5)][0] == again[(-1, 5)][0]


@needs_game
def test_unknown_map_falls_back_to_the_edge_column(wide_stub):
    emu = pytest.importorskip("emu")
    rig = DrawRig(emu, wide_stub, cam=(-512, 500), key=(0xDEAD, 0xBEEF))
    drawn = rig.draw()
    assert rig.source(drawn[(-1, 6)][0])[0] == (0, 6)
    assert rig.source(drawn[(32, 6)][0])[0] == (31, 6)


@needs_game
@pytest.mark.parametrize("rgb555", [False, True])
def test_outside_the_map_is_shaded_with_a_border_at_the_edge(wide_stub, rgb555):
    """Players must see where the map ends: everything past the edge is drawn
    at 3/4 brightness, and the BORDER_PX columns touching the map at 1/2. The
    border belongs to the first column only -- the third, mirrored the same
    way, has none."""
    emu = pytest.importorskip("emu")
    rig = DrawRig(emu, wide_stub, cam=(-512, 500), rgb555=rgb555)
    drawn = rig.draw()
    b = pb.FILL_BORDER_PX
    for col, border in ((-1, range(128 - b, 128)), (32, range(0, b)),
                        (-2, ()), (-3, ()), (33, ()), (34, ())):
        src, _, cols = rig.source(drawn[(col, 5)][0])
        c = src_colour(*src, rgb555)
        want = {x: shade(c, 2 if x in border else 3, rgb555) for x in range(128)}
        assert cols == want, col


@needs_game
def test_rows_outside_the_map_are_skipped(wide_stub):
    emu = pytest.importorskip("emu")
    rig = DrawRig(emu, wide_stub, cam=(-512, -300))
    drawn = rig.draw()
    rows = {r for _, r in drawn}
    assert min(rows) == 0 and -1 not in rows


@needs_game
def test_view_that_fits_draws_exactly_as_shipped(shipping, wide_stub):
    """Every camera the shipped clamp allows: zoom 2 (x in [64, 4096-3840-64])
    and zoom 1, at 1920x980."""
    emu = pytest.importorskip("emu")
    cases = [(0.5, cam) for cam in ((64, 32), (130, 700), (192, 2104))]
    cases += [(1.0, cam) for cam in ((64, 32), (777, 1234), (2112, 3084))]
    for scale, cam in cases:
        a = DrawRig(emu, shipping, cam=cam, view=(1920, 980), scale=scale).draw()
        b = DrawRig(emu, wide_stub, cam=cam, view=(1920, 980), scale=scale).draw()
        assert a == b, (scale, cam)


ZOOMOUT_VA = 0x004A1F30


def zoom_out(emu_mod, image, view):
    e = emu_mod.Emu(image)
    disp = e.alloc(0x100)
    e.w32(disp + 0x54, 1)                       # at level 1
    e.w32(DISPLAY, disp)
    w = e.alloc(0x200)
    e.w32(w + 0xB4, view[0])
    e.w32(w + 0xB8, view[1])
    e.w32(w + 0xCC, 4096)
    e.w32(w + 0xD0, 4096)
    e.w32(pb.WORLD_OBJ, w)
    z = e.alloc(0x800)
    e.w32(pb.ZOOM_OBJ, z)
    e.call(ZOOMOUT_VA)
    return e.r32(z + 0x6F8)


@needs_game
def test_gate_wide_allows_2560_and_keeps_height(shipping, wide_cli):
    emu = pytest.importorskip("emu")
    assert zoom_out(emu, shipping, (2560, 1300)) == 1      # stock gate: capped
    assert zoom_out(emu, wide_cli, (2560, 1300)) == 2     # wide: allowed
    assert zoom_out(emu, wide_cli, (1280, 2100)) == 1     # too TALL: still capped
    assert zoom_out(emu, wide_cli, (1920, 980)) == 2


@needs_game
def test_build_zoom_out_body_wide_drops_only_the_width_test():
    stock = pb.build_zoom_out_body(0x004F2B42)
    wide = pb.build_zoom_out_body(0x004F2B42, wide=True)
    width_test = bytes.fromhex("03c08b91cc00000081ea800000003bc2")
    assert width_test in stock and width_test not in wide
    assert len(stock) - len(wide) == len(width_test) + 2    # and its jg


@pytest.fixture(scope="module")
def wide_cli(tmp_path_factory, shipping):
    """The real thing: the CLI with --wide-zoom, sea table from the game's maps."""
    return build(tmp_path_factory.mktemp("wide"), ["--wide-zoom"])


def _ranges(data, a, b):
    """Contiguous runs of differing bytes in [0, len(a))."""
    out, start = [], None
    for i in range(len(a)):
        if a[i] != b[i]:
            start = i if start is None else start
        elif start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(a)))
    return out


@needs_game
def test_patch_with_wide_zoom_re_disassembles(shipping, wide_cli):
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    wide = wide_cli
    sec_off = pb.WIDE_SECTION[1]
    assert len(wide) == sec_off + pb.WIDE_SECTION[3]

    # 1. Every changed byte below the new section is accounted for.
    pe = struct.unpack_from("<I", wide, 0x3C)[0]
    allowed = [(pe + 6, pe + 8), (pe + 24 + 56, pe + 24 + 60), (0x2C0, 0x2E8)]
    allowed += [(o + 1, o + 5) for o in pb.WIDE_CLAMP_CALLERS]
    allowed += [(o, o + len(orig)) for o, orig, _, _ in pb.WIDE_ZOOM_SITES]
    cave_off, _, cave_len = pb.text_tail_padding(bytearray(shipping))
    allowed += [(cave_off + pb.ZOOM_CAVE_SLOT, cave_off + pb.ZOOM_CAVE_SLOT + 91)]
    for lo, hi in _ranges(None, shipping, wide[:len(shipping)]):
        assert any(a <= lo and hi <= b for a, b in allowed), (hex(lo), hex(hi))

    # 2. The four DrawMapBlocks sites are calls into the section, then nops.
    sec_lo, sec_hi = pb.WIDE_SECTION[2], pb.WIDE_SECTION[2] + pb.WIDE_SECTION[3]
    patched = {o for o, orig, _, _ in pb.WIDE_ZOOM_SITES if wide[o:o + len(orig)] != orig}
    assert {0x01B1C4, 0x01B1DA, 0x01B25C, 0x01B2B2} <= patched
    for off, orig, kind, desc in pb.WIDE_ZOOM_SITES:
        if kind not in ("block_range", "block_fetch") or wide[off:off + len(orig)] == orig:
            continue
        ins = list(md.disasm(wide[off:off + len(orig)], 0x400000 + off))
        assert sum(i.size for i in ins) == len(orig), desc
        calls = [i for i in ins if i.mnemonic == "call"]
        assert all(sec_lo <= int(c.op_str, 16) < sec_hi for c in calls), desc
        assert all(i.mnemonic in ("call", "nop", "test", "je", "cmp") for i in ins), \
            (desc, [(i.mnemonic, i.op_str) for i in ins])

    # 2b. ScreenToWorldPoint's entry is a jmp into the section, then nops, and
    #     the stub resumes exactly after the replaced 8 bytes.
    assert 0x01B360 in patched
    ins = list(md.disasm(wide[0x01B360:0x01B368], 0x0041B360))
    assert [i.mnemonic for i in ins] == ["jmp", "nop", "nop", "nop"]
    stub = int(ins[0].op_str, 16)
    assert sec_lo <= stub < sec_hi
    body = list(md.disasm(wide[stub - sec_lo + sec_off:sec_off + pb.WIDE_SECTION[3]], stub))
    jmps = [i for i in body if i.mnemonic == "jmp"]
    assert int(jmps[0].op_str, 16) == 0x0041B368

    # 2c. All twelve radar DrawLine calls go to one stub that ends in a jmp to
    #     DrawLine itself.
    radar = {int(list(md.disasm(wide[o:o + 5], 0x400000 + o))[0].op_str, 16)
             for o, _, kind, _ in pb.WIDE_ZOOM_SITES if kind == "radar"}
    assert len(radar) == 1 and sec_lo <= min(radar) < sec_hi
    body = list(md.disasm(wide[min(radar) - sec_lo + sec_off:sec_off + pb.WIDE_SECTION[3]],
                          min(radar)))
    jmps = [i for i in body if i.mnemonic == "jmp"]
    assert int(jmps[0].op_str, 16) == 0x004118A0

    # 3. DrawMapBlocks still decodes from its start to its ret at 0x0041B350.
    start, end = 0x0041B1B0, 0x0041B351
    addrs = [i.address for i in md.disasm(wide[start - 0x400000:end - 0x400000], start)]
    assert addrs[-1] == 0x0041B350 and wide[0x01B350] == 0xC3

    # 4. No branch from outside a replaced range lands strictly inside one.
    replaced = [(0x400000 + o, 0x400000 + o + len(orig)) for o, orig, _, _ in
                pb.WIDE_ZOOM_SITES if wide[o:o + len(orig)] != orig]
    fn = list(md.disasm(wide[start - 0x400000:end - 0x400000], start))
    for i in fn:
        if i.mnemonic.startswith("j") and i.op_str.startswith("0x"):
            t = int(i.op_str, 16)
            src_inside = any(lo <= i.address < hi for lo, hi in replaced)
            if not src_inside:
                assert not any(lo < t < hi for lo, hi in replaced), (hex(i.address), hex(t))

    # 5. The section's code decodes cleanly: every call target is known.
    code = wide[sec_off + pb.WIDE_CODE_OFF:]
    known = {pb.CLAMP_VA, pb.CLEAN_BLOCK_FN_VA, pb.CLEAN_DEPTH_FN_VA}
    for i in md.disasm(code.rstrip(b"\0"), sec_lo + pb.WIDE_CODE_OFF):
        if i.mnemonic == "call" and i.op_str.startswith("0x"):
            t = int(i.op_str, 16)
            assert t in known or sec_lo <= t < sec_hi, hex(t)
        if i.mnemonic == "call" and "ptr [" in i.op_str:
            assert i.op_str == f"dword ptr [{MALLOC_IAT:#x}]", i.op_str


# ---------------------------------------------------------------------------
# Task 7: picking off the map

PICK_VA = 0x0041B360          # ScreenToWorldPoint(float* out, int* point), thiscall
SAMPLE_VA = 0x00418D80        # terrain height at a map pixel; bounds-checked itself
HEIGHTS = 0x005BAC34


@pytest.fixture(scope="module")
def wide_pick(wide_stub):
    data = bytearray(wide_stub)
    sec_off, sec_va = pb.WIDE_SECTION[1], pb.WIDE_SECTION[2]
    code = data[sec_off + pb.WIDE_CODE_OFF:sec_off + pb.WIDE_SECTION[3]]
    used = len(bytes(code).rstrip(b"\0"))
    pb.apply_wide_pick(data, sec_off, sec_va, pb.WIDE_CODE_OFF + used + 16)
    return bytes(data)


def pick(emu_mod, image, point, ret=None):
    """Run ScreenToWorldPoint on `point`; return (out x, the sampler's first
    (x, y), the caller's point afterwards)."""
    e = emu_mod.Emu(image)
    e.install_ftol()
    h = e.alloc(0x40)                       # heights object: no height map
    e.wf(h + 0x14, 0.0)
    e.w32(HEIGHTS, h)
    w = e.alloc(0x200)
    e.w32(w + 0xCC, 4096)
    e.w32(w + 0xD0, 4096)
    pt = e.alloc(8)
    e.w32(pt, point[0])
    e.w32(pt + 4, point[1])
    out = e.alloc(16)
    samples = []
    e.watch(SAMPLE_VA, lambda em: samples.append(
        (em.r32(em.reg("esp") + 4), em.r32(em.reg("esp") + 8))))
    kw = {"ret": ret} if ret else {}
    assert e.call(PICK_VA, ecx=w, args=(out, pt), **kw) == out
    return round(e.rf(out)), samples[0], (e.r32(pt), e.r32(pt + 4))


@needs_game
def test_pick_clamps_to_edge(wide_pick):
    emu = pytest.importorskip("emu")
    for point, want in (((-300, 1000), (0, 1000)), ((4200, 1000), (4095, 1000)),
                        ((1000, 1000), (1000, 1000)), ((1000, -50), (1000, 0)),
                        ((1000, 5000), (1000, 4095)), ((-1, -1), (0, 0))):
        x, first, caller = pick(emu, wide_pick, point)
        assert (x, first) == (want[0], want), point
        assert caller == point                  # the caller's point is untouched


@needs_game
def test_pick_unchanged_on_the_map(shipping, wide_pick):
    emu = pytest.importorskip("emu")
    for point in ((0, 0), (1000, 1000), (4095, 4095), (2048, 17)):
        assert pick(emu, shipping, point) == pick(emu, wide_pick, point)


# ---------------------------------------------------------------------------
# Task 8: the minimap camera rectangle

RADAR_VA = 0x004B0640         # DrawRadar, thiscall on the gui object
RADAR_PRE_VA = 0x004B08D0     # draws the minimap itself; hooked out
DRAWLINE_VA = 0x004118A0      # DrawLine(x0, y0, x1, y1, colour), thiscall, ret 0x14
WIDGET = (1700, 800, 1900, 1000)          # the minimap's rect on screen


@pytest.fixture(scope="module")
def wide_radar(wide_pick):
    data = bytearray(wide_pick)
    sec_off, sec_va = pb.WIDE_SECTION[1], pb.WIDE_SECTION[2]
    code = data[sec_off + pb.WIDE_CODE_OFF:sec_off + pb.WIDE_SECTION[3]]
    used = len(bytes(code).rstrip(b"\0"))
    pb.apply_wide_radar(data, sec_off, sec_va, pb.WIDE_CODE_OFF + used + 16)
    return bytes(data)


def radar_lines(emu_mod, image, zoom, rect):
    e = emu_mod.Emu(image)
    lines = []
    e.hook(RADAR_PRE_VA, lambda em: 0)
    e.hook(DRAWLINE_VA, lambda em: (lines.append(
        tuple(em.r32(em.reg("esp") + 4 + 4 * i) for i in range(5))), 5)[1])
    disp = e.alloc(0x100)
    e.w32(disp + 0x54, zoom)
    widget = e.alloc(0x40)
    for i, v in enumerate(WIDGET):
        e.w32(widget + 4 + 4 * i, v)
    gui = e.alloc(0x200)
    e.w32(gui, disp)
    e.write(gui + 0xF8, b"\1\1")
    e.w32(gui + 0xFC, widget)
    for i, v in enumerate(rect):
        e.w32(gui + 0x108 + 4 * i, v)
    e.write(gui + 0x118, struct.pack("<H", 0xFFFF))
    e.call(RADAR_VA, ecx=gui)
    assert len(lines) == 4
    return lines


@needs_game
def test_radar_rect_clamped(shipping, wide_radar):
    emu = pytest.importorskip("emu")
    # inside the widget: identical to the shipped radar, at every zoom
    for zoom, rect in ((1, (1750, 850, 1800, 900)), (2, (1720, 850, 1780, 900)),
                       (0, (1760, 860, 1800, 900)), (1, (1700, 800, 1900, 1000))):
        assert radar_lines(emu, wide_radar, zoom, rect) == \
            radar_lines(emu, shipping, zoom, rect), (zoom, rect)
    # wider than the widget at zoom 2 (camera centred at -512): every
    # endpoint ends exactly on the widget's bounds
    lines = radar_lines(emu, wide_radar, 2, (1660, 850, 1800, 900))
    xs = [v for ln in lines for v in (ln[0], ln[2])]
    ys = [v for ln in lines for v in (ln[1], ln[3])]
    assert min(xs) == WIDGET[0] and max(xs) == WIDGET[2]
    assert WIDGET[1] <= min(ys) and max(ys) <= WIDGET[3]
    assert {ln[4] for ln in lines} == {0xFFFF}        # colour untouched
    raw = radar_lines(emu, shipping, 2, (1660, 850, 1800, 900))
    assert min(v for ln in raw for v in (ln[0], ln[2])) < WIDGET[0]   # the bug


@pytest.fixture(scope="module")
def shipping_full(tmp_path_factory, shipping):
    """The whole documented rebuild command: --wide-zoom, --hud-scale and
    --fast-render."""
    return build(tmp_path_factory.mktemp("full"),
                 ["--wide-zoom", "--hud-scale", "--fast-render"])


@needs_game
def test_live_game_is_the_wide_build(shipping_full, pristine):
    """The game folder runs the documented shipping build, --wide-zoom and
    --hud-scale and --fast-render included (the TODO.md rebuild command),
    through the runtime loader: its BeachLife.exe is the original, and its
    patch file, applied by the model (installer/blp.py) to the pristine exe,
    gives the rebuild's image -- the sea table from the folder's own maps
    included. Two stretches are the loader's by design: the four import
    slots (resolved in memory) and .fastr's copy of the pristine import
    directory (zero in the patch file)."""
    from paths import ROOT
    sys.path.insert(0, str(ROOT / "tools"))
    import build_patch_file as bpf
    from installer import blp

    assert (GAME_ROOT / "BeachLife.exe").read_bytes() == pristine
    pf = blp.load((GAME_ROOT / "BeachLifeRemaster.blp").read_bytes())
    raw, block_va, block = bpf.layout(shipping_full)
    mem = blp.Memory.from_exe(pristine)
    got_block = blp.apply(pf, mem, block_va)

    lo, hi = bpf.COPIED_DIR
    assert got_block == block[:lo] + bytes(hi - lo) + block[hi:]
    got = bytearray(b"".join(mem.read(lo, hi - lo) for lo, hi in (
        (bpf.RAW_LO, 0x004F3000), (0x004F3000, 0x004FC000), (0x004FC000, bpf.RAW_HI))))
    want = bytearray(raw)
    a = bpf.SLOTS_VA - bpf.RAW_LO
    b = a + 4 * bpf.N_SLOTS
    assert got[a:b] == bytes(b - a)
    got[a:b] = want[a:b]
    assert got == want


@needs_game
def test_unreadable_maps_fall_back_instead_of_failing(tmp_path, capsys):
    """No maps beside --src: the patch still succeeds. Every map then takes
    the exe's own edge-block fallback (an all-zero key matches no map)."""
    import shutil
    src = tmp_path / "BeachLife-backup.exe"
    shutil.copy2(PRISTINE_EXE, src)
    dst = tmp_path / "out.exe"
    argv = sys.argv
    sys.argv = ["patch_beachlife.py", "--src", str(src), "--dst", str(dst),
                *SHIPPING_ARGV, "--wide-zoom"]
    try:
        assert pb.main() == 0
    finally:
        sys.argv = argv
    out = capsys.readouterr().out
    assert "edge fallback" in out
    data = dst.read_bytes()
    sec = pb.WIDE_SECTION[1]
    assert not any(data[sec + pb.WIDE_TABLE_OFF:sec + pb.WIDE_TABLE_OFF + 0x600])
    assert not any(data[sec + pb.WIDE_KEYS_OFF:sec + pb.WIDE_KEYS_OFF + 96])
    assert any(data[sec + pb.WIDE_CODE_OFF:sec + pb.WIDE_SECTION[3]])


MODE_CALL_RETURN = 0x004A80A4     # after the placement mode's call at 0x004A809F


@needs_game
def test_pick_from_a_game_mode_stays_where_stock_could_reach(shipping, wide_pick):
    """Cursor picks come from the game-mode methods. Stock never let them
    below the camera minimum (x >= 64, y >= 32) or past mapW-65 / mapH-33,
    so the fill must not open up the map's outer band -- on maps 2, 3, 4,
    11 and 12 that band is land."""
    emu = pytest.importorskip("emu")
    for point, want in (((-300, 1000), (64, 1000)), ((4200, 1000), (4031, 1000)),
                        ((10, 10), (64, 32)), ((4095, 4095), (4031, 4063)),
                        ((1000, 1000), (1000, 1000))):
        x, first, caller = pick(emu, wide_pick, point, ret=MODE_CALL_RETURN)
        assert (x, first) == (want[0], want), point
        assert caller == point
    # every point stock could produce from a mode is untouched
    for point in ((64, 32), (4031, 4063), (777, 1234)):
        assert pick(emu, wide_pick, point, ret=MODE_CALL_RETURN) ==             pick(emu, shipping, point, ret=MODE_CALL_RETURN)
