"""The zoom-2 background cache's state (native/render/bgcache.c).

The cache keeps, per ground tile (a 64 KB-aligned 128 x 128 view), the
64 x 64 block 0x00401350 makes of it. These tests drive its module-static
state through the x64 test library: a "frame" is some `assign` calls, one
`prepare` (the blocks are built there) and `end_frame`. Tiles are real
mapped views (CreateFileMapping / MapViewOfFileEx, each tile the base of its
own 64 KB view), as the game's map tiles are: the cache serves nothing else
(an aligned private buffer, as a --wide-zoom fill tile could be, is refused).

docs/superpowers/specs/2026-12-06-background-cache-design.md, "The cache",
"When blocks are dropped", "The cool-down", "The switch, the verify mode and
the counters".
"""
import ctypes
import sys
from ctypes import wintypes

import numpy as np
import pytest

from render_lib import (BGC_BLOCK_BYTES, BGC_BUILD_CAP, BGC_CAP, BGC_COOLDOWN,
                        BGC_OFF, BGC_ON, BGC_SITES, BGC_TILE, BGC_VERIFY,
                        BlrBgArgs)

VIEW = 0x10000                  # a tile's view: 64 KB, 64 KB-aligned
POOL_THREADS = 8                # the session pool: 7 workers + the caller

MEM_COMMIT, MEM_RESERVE, MEM_RELEASE, PAGE_READWRITE = 0x1000, 0x2000, 0x8000, 0x04
FILE_MAP_ALL_ACCESS = 0xF001F
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1)

# kernel32's file mappings: the cache serves only mapped views, as the
# game's tiles are. The library under test is x64 Windows only too.
pytestmark = pytest.mark.windows_only

if sys.platform == "win32":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD,
                                  wintypes.DWORD]
    _k32.VirtualAlloc.restype = ctypes.c_void_p
    _k32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
    _k32.VirtualFree.restype = wintypes.BOOL
    _k32.CreateFileMappingW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                        wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR]
    _k32.CreateFileMappingW.restype = ctypes.c_void_p
    _k32.MapViewOfFileEx.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p]
    _k32.MapViewOfFileEx.restype = ctypes.c_void_p
    _k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    _k32.UnmapViewOfFile.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [ctypes.c_void_p]
    _k32.CloseHandle.restype = wintypes.BOOL

# Any non-NULL table makes a call tinted; assign never reads it.
_TABLE = (ctypes.c_uint8 * 16)()


def _free_run(n):
    """An address with n * VIEW bytes free after it (reserved, then
    released): where n consecutive views can be mapped."""
    at = _k32.VirtualAlloc(None, n * VIEW, MEM_RESERVE, PAGE_READWRITE)
    if not at:
        raise MemoryError(f"no room for {n} views")
    _k32.VirtualFree(at, 0, MEM_RELEASE)
    return at


class Tiles:
    """`n` consecutive 64 KB mapped views, side by side (so no two share bits
    16..31 of their address), each the base of its own view of one
    pagefile-backed section, as the game maps its tiles; or one view at a
    requested address."""

    def __init__(self, n, at=None):
        self.n = n
        self.views = []
        self.section = _k32.CreateFileMappingW(INVALID_HANDLE_VALUE, None,
                                               PAGE_READWRITE, 0, n * VIEW, None)
        if not self.section:
            raise MemoryError(f"CreateFileMapping of {n} views failed")
        for _ in range(1 if at is not None else 16):
            base = at if at is not None else _free_run(n)
            if self._map_all(base):
                self.base = base
                return
        self.free()
        raise MemoryError(f"could not map {n} views side by side")

    def _map_all(self, base):
        for i in range(self.n):
            got = _k32.MapViewOfFileEx(self.section, FILE_MAP_ALL_ACCESS, 0, i * VIEW,
                                       VIEW, base + i * VIEW)
            if got != base + i * VIEW:      # NULL: taken meanwhile; retry elsewhere
                if got:
                    _k32.UnmapViewOfFile(got)
                self._unmap_all()
                return False
            self.views.append(got)
        return True

    def _unmap_all(self):
        for v in self.views:
            _k32.UnmapViewOfFile(v)
        self.views = []

    def addr(self, i):
        return self.base + i * VIEW

    def write(self, i, pixels):
        data = np.ascontiguousarray(pixels, dtype="<u4").tobytes()
        assert len(data) == BGC_TILE * BGC_TILE * 4
        ctypes.memmove(self.addr(i), data, len(data))

    def read(self, i):
        return ctypes.string_at(self.addr(i), BGC_TILE * BGC_TILE * 4)

    def unmap(self, i):
        """Unmap view i (as the OS would, no hook called)."""
        assert _k32.UnmapViewOfFile(self.addr(i))
        self.views.remove(self.addr(i))

    def free(self):
        self._unmap_all()
        if self.section:
            _k32.CloseHandle(self.section)
            self.section = None


class Private:
    """`n` 64 KB-aligned private buffers in one VirtualAlloc (MEM_PRIVATE):
    aligned like a view, but not one, as a --wide-zoom fill tile (a malloc'd
    64 KB buffer) could be. Optionally at a requested address."""

    def __init__(self, n, at=None):
        self.n = n
        self.base = _k32.VirtualAlloc(at, n * VIEW, MEM_COMMIT | MEM_RESERVE,
                                      PAGE_READWRITE)
        if not self.base:
            raise MemoryError(f"VirtualAlloc of {n} buffers failed")
        assert self.base % VIEW == 0

    addr, write, read = Tiles.addr, Tiles.write, Tiles.read

    def free(self):
        if self.base:
            _k32.VirtualFree(self.base, 0, MEM_RELEASE)
            self.base = None


@pytest.fixture
def tiles():
    made = []

    def make(n, at=None):
        t = Tiles(n, at)
        made.append(t)
        return t
    yield make
    for t in made:
        t.free()


@pytest.fixture
def private():
    made = []

    def make(n, at=None):
        t = Private(n, at)
        made.append(t)
        return t
    yield make
    for t in made:
        t.free()


@pytest.fixture(autouse=True)
def fresh(render_lib):
    """Every test starts from an empty cache in mode on, counters zeroed."""
    render_lib.bgc_reset(BGC_ON)
    yield
    render_lib.bgc_reset(BGC_ON)


def random_tile(rng):
    """A tile whose pixels mix bit 0x10000 set and clear, with high bits."""
    return rng.integers(0, 1 << 32, size=(BGC_TILE, BGC_TILE), dtype=np.uint64) \
              .astype(np.uint32)


def ref_block(tile_bytes, tinted):
    """The block, from its definition: even dwords of even rows; tinted keeps
    a dword whole when it has 0x10000, else its low 16 bits."""
    v = np.frombuffer(tile_bytes, dtype="<u4").reshape(BGC_TILE, BGC_TILE)[::2, ::2]
    if tinted:
        v = np.where(v & 0x10000, v, v & 0xFFFF)
    return np.ascontiguousarray(v, dtype="<u4").tobytes()


def call(src, tinted=False, sstride=BGC_TILE, sx=0, sy=0, w=BGC_TILE, h=BGC_TILE):
    """A zoom-2 copy call of tile `src` (the destination is never touched)."""
    table = ctypes.addressof(_TABLE) if tinted else None
    return BlrBgArgs(src, sstride, None, 0, sx, sy, 0, 0, w, h, table)


def frame(lib, calls, nthreads=POOL_THREADS):
    """One frame: assign each call in order, prepare, end. The blocks."""
    got = [lib.bgc_assign(c) for c in calls]
    lib.bgc_prepare(nthreads)
    lib.bgc_end_frame()
    return got


def fill(lib, calls, nthreads=POOL_THREADS):
    """Frames of `calls` until one builds nothing (at most BGC_BUILD_CAP
    blocks are built a frame). That frame's blocks, and the frames run."""
    for n in range(1, len(calls) // BGC_BUILD_CAP + 3):
        got = frame(lib, calls, nthreads)
        if lib.bgc_stats()["built"] == 0:
            return got, n
    raise AssertionError("still building")


def test_first_frame_builds_then_reuses(render_lib, tiles):
    rng = np.random.default_rng(1)
    t = tiles(2)
    t.write(0, random_tile(rng))
    t.write(1, random_tile(rng))
    calls = [call(t.addr(0)), call(t.addr(1), tinted=True)]
    first = frame(render_lib, calls)
    assert all(first) and first[0] != first[1]
    s = render_lib.bgc_stats()
    assert (s["calls"], s["served"], s["built"], s["blocks"]) == (2, 2, 2, 2)
    assert s["mode"] == BGC_ON and s["frames"] == 1
    for i, tinted in ((0, 0), (1, 1)):
        blk = render_lib.bgc_block(t.addr(i))
        assert blk == render_lib.bgc_build(t.read(i), tinted)
        assert blk == ref_block(t.read(i), tinted)
    assert ctypes.string_at(first[0], BGC_BLOCK_BYTES) == render_lib.bgc_block(t.addr(0))

    second = frame(render_lib, calls)
    assert second == first
    s = render_lib.bgc_stats()
    assert (s["calls"], s["served"], s["built"], s["blocks"]) == (2, 2, 0, 2)
    assert s["frames"] == 2 and s["frames_off"] == 0


def test_off_mode_serves_nothing(render_lib, tiles):
    t = tiles(2)
    render_lib.bgc_set_mode(BGC_OFF)
    assert render_lib.bgc_mode() == BGC_OFF
    for _ in range(3):
        assert frame(render_lib, [call(t.addr(0)), call(t.addr(1))]) == [0, 0]
    s = render_lib.bgc_stats()
    assert (s["calls"], s["served"], s["built"], s["blocks"]) == (2, 0, 0, 0)
    assert s["mode"] == BGC_OFF and s["frames"] == 3
    assert s["frames_off"] == 0 and s["longest_off"] == 0
    assert render_lib.bgc_block(t.addr(0)) is None


def test_mode_change_drops_blocks(render_lib, tiles):
    t = tiles(2)
    calls = [call(t.addr(0)), call(t.addr(1))]
    frame(render_lib, calls)
    assert render_lib.bgc_stats()["blocks"] == 2
    render_lib.bgc_set_mode(BGC_ON)                 # no change: kept
    assert render_lib.bgc_stats()["blocks"] == 2
    render_lib.bgc_set_mode(BGC_VERIFY)             # a change: dropped
    assert render_lib.bgc_mode() == BGC_VERIFY
    assert render_lib.bgc_stats()["blocks"] == 0
    assert render_lib.bgc_block(t.addr(0)) is None
    assert all(frame(render_lib, calls))
    s = render_lib.bgc_stats()
    assert (s["built"], s["served"], s["blocks"]) == (2, 2, 2)
    render_lib.bgc_set_mode(BGC_OFF)
    assert render_lib.bgc_stats()["blocks"] == 0


def test_dirty_drops_all_and_cools_down(render_lib, tiles):
    t = tiles(2)
    calls = [call(t.addr(0)), call(t.addr(1))]
    frame(render_lib, calls)
    render_lib.bgc_dirty(3)
    s = render_lib.bgc_stats()
    assert s["blocks"] == 0 and s["writes"] == 1
    assert s["site_writes"] == [1 if i == 3 else 0 for i in range(BGC_SITES)]
    for k in range(BGC_COOLDOWN):
        assert frame(render_lib, calls) == [0, 0], f"cool-down frame {k + 1}"
        s = render_lib.bgc_stats()
        assert (s["calls"], s["served"], s["built"], s["blocks"]) == (2, 0, 0, 0)
    s = render_lib.bgc_stats()
    assert s["frames_off"] == BGC_COOLDOWN and s["longest_off"] == BGC_COOLDOWN
    assert all(frame(render_lib, calls))            # the next frame rebuilds
    s = render_lib.bgc_stats()
    assert (s["served"], s["built"], s["blocks"]) == (2, 2, 2)
    assert s["frames_off"] == BGC_COOLDOWN and s["longest_off"] == BGC_COOLDOWN
    assert s["writes"] == 1 and s["site_writes"][3] == 1


def test_dirty_during_cool_down_restarts_it(render_lib, tiles):
    t = tiles(1)
    calls = [call(t.addr(0))]
    frame(render_lib, calls)
    render_lib.bgc_dirty(3)
    mid = BGC_COOLDOWN - 1                          # still inside the cool-down
    for _ in range(mid):
        assert frame(render_lib, calls) == [0]
    render_lib.bgc_dirty(7)                         # restarts it
    for k in range(BGC_COOLDOWN):
        assert frame(render_lib, calls) == [0], f"restarted cool-down frame {k + 1}"
    assert all(frame(render_lib, calls))
    s = render_lib.bgc_stats()
    assert s["frames_off"] == mid + BGC_COOLDOWN
    assert s["longest_off"] == mid + BGC_COOLDOWN   # one run across both
    assert s["writes"] == 2
    assert s["site_writes"][3] == 1 and s["site_writes"][7] == 1
    # a later, separate cool-down adds to frames_off but not to the longest run
    render_lib.bgc_dirty(BGC_SITES)                 # past the sites: writes only
    for _ in range(BGC_COOLDOWN):
        frame(render_lib, calls)
    assert all(frame(render_lib, calls))
    s = render_lib.bgc_stats()
    assert s["frames_off"] == mid + 2 * BGC_COOLDOWN
    assert s["longest_off"] == mid + BGC_COOLDOWN
    assert s["writes"] == 3 and sum(s["site_writes"]) == 2


def test_builds_capped_per_frame(render_lib, tiles):
    """A refill builds at most BGC_BUILD_CAP blocks a frame, in call order;
    the calls past it take today's path that frame and get theirs later."""
    rng = np.random.default_rng(11)
    n = 2 * BGC_BUILD_CAP + 44
    t = tiles(n)
    for i in range(n):
        t.write(i, random_tile(rng))
    calls = [call(t.addr(i), tinted=bool(i % 2)) for i in range(n)]
    for k, built in enumerate((BGC_BUILD_CAP, BGC_BUILD_CAP, 44, 0)):
        got = frame(render_lib, calls)
        upto = min(n, (k + 1) * BGC_BUILD_CAP)
        assert all(got[:upto]) and not any(got[upto:]), f"frame {k + 1}"
        s = render_lib.bgc_stats()
        assert (s["calls"], s["served"], s["built"], s["blocks"]) == (n, upto, built, upto)
    for i in range(n):
        assert render_lib.bgc_block(t.addr(i)) == ref_block(t.read(i), i % 2), f"tile {i}"


def test_kind_change_counts_toward_build_cap(render_lib, tiles):
    """Rebuilding a held block as the other kind is a build: past the cap the
    call takes today's path and the block keeps its kind until a later
    frame; a new tile past the cap gets no block that frame."""
    rng = np.random.default_rng(12)
    n = BGC_BUILD_CAP + 1
    t = tiles(n + 1)
    for i in range(n + 1):
        t.write(i, random_tile(rng))
    plain = [call(t.addr(i)) for i in range(n)]
    fill(render_lib, plain)
    assert render_lib.bgc_stats()["blocks"] == n
    tinted = [call(t.addr(i), tinted=True) for i in range(n)] + [call(t.addr(n))]
    got = frame(render_lib, tinted)
    assert all(got[:BGC_BUILD_CAP]) and got[BGC_BUILD_CAP] == 0 and got[n] == 0
    s = render_lib.bgc_stats()
    assert (s["served"], s["built"], s["blocks"]) == (BGC_BUILD_CAP, BGC_BUILD_CAP, n)
    # the refused one still holds its plain block
    assert render_lib.bgc_block(t.addr(BGC_BUILD_CAP)) == ref_block(t.read(BGC_BUILD_CAP), 0)
    got = frame(render_lib, tinted)
    assert all(got)
    s = render_lib.bgc_stats()
    assert (s["served"], s["built"], s["blocks"]) == (n + 1, 2, n + 1)
    for i in range(n):
        assert render_lib.bgc_block(t.addr(i)) == ref_block(t.read(i), 1), f"tile {i}"


def test_unmap_then_same_address_rebuilds(render_lib, tiles):
    rng = np.random.default_rng(2)
    t = tiles(2)
    t.write(0, random_tile(rng))
    old = render_lib.bgc_build(t.read(0), 0)
    render_lib.bgc_assign(call(t.addr(0)))
    render_lib.bgc_prepare(POOL_THREADS)
    assert render_lib.bgc_block(t.addr(0)) == old
    render_lib.bgc_unmap(t.addr(0))
    s = render_lib.bgc_stats()
    assert s["blocks"] == 0 and s["unmaps"] == 1
    assert render_lib.bgc_block(t.addr(0)) is None
    render_lib.bgc_unmap(t.addr(1))                 # holds no block: no-op
    assert render_lib.bgc_stats()["unmaps"] == 2
    render_lib.bgc_end_frame()
    t.write(0, random_tile(rng))                    # another tile at that address
    assert all(frame(render_lib, [call(t.addr(0))]))
    s = render_lib.bgc_stats()
    assert (s["built"], s["served"], s["blocks"]) == (1, 1, 1)
    new = render_lib.bgc_block(t.addr(0))
    assert new == render_lib.bgc_build(t.read(0), 0) and new != old


def test_unmap_and_reuse_in_one_frame_builds_once(render_lib, tiles):
    rng = np.random.default_rng(3)
    t = tiles(1)
    t.write(0, random_tile(rng))
    render_lib.bgc_assign(call(t.addr(0)))
    render_lib.bgc_unmap(t.addr(0))                 # before its build
    t.write(0, random_tile(rng))
    assert render_lib.bgc_assign(call(t.addr(0), tinted=True))
    render_lib.bgc_prepare(POOL_THREADS)
    render_lib.bgc_end_frame()
    s = render_lib.bgc_stats()
    assert (s["calls"], s["served"], s["built"], s["blocks"]) == (2, 2, 1, 1)
    assert render_lib.bgc_block(t.addr(0)) == render_lib.bgc_build(t.read(0), 1)


def test_kind_switch_in_one_frame(render_lib, tiles):
    rng = np.random.default_rng(4)
    t = tiles(1)
    t.write(0, random_tile(rng))
    plain, tinted = call(t.addr(0)), call(t.addr(0), tinted=True)
    assert render_lib.bgc_build(t.read(0), 0) != render_lib.bgc_build(t.read(0), 1)
    got = frame(render_lib, [plain, tinted])
    assert got[0] and got[1] == 0
    s = render_lib.bgc_stats()
    assert (s["calls"], s["served"], s["built"]) == (2, 1, 1)
    assert render_lib.bgc_block(t.addr(0)) == render_lib.bgc_build(t.read(0), 0)
    got2 = frame(render_lib, [tinted, plain])
    assert got2[0] == got[0] and got2[1] == 0
    s = render_lib.bgc_stats()
    assert (s["calls"], s["served"], s["built"], s["blocks"]) == (2, 1, 1, 1)
    assert render_lib.bgc_block(t.addr(0)) == render_lib.bgc_build(t.read(0), 1)
    assert frame(render_lib, [tinted, tinted]) == [got[0], got[0]]
    assert render_lib.bgc_stats()["built"] == 0


def test_unaligned_tile_is_not_cached(render_lib, tiles):
    t = tiles(2)
    assert frame(render_lib, [call(t.addr(0) + 4)]) == [0]
    s = render_lib.bgc_stats()
    assert (s["calls"], s["served"], s["built"], s["blocks"]) == (1, 0, 0, 0)


def test_aligned_private_buffer_is_never_served(render_lib, tiles, private):
    """A 64 KB-aligned buffer that is not a mapped view (VirtualAlloc,
    MEM_PRIVATE: what a --wide-zoom fill tile, a malloc'd 64 KB buffer, would
    look like should malloc ever align one) gets no block in any frame, plain
    or tinted; a view beside it is served. Nothing invalidates a fill tile
    when --wide-zoom rewrites it, so the cache must never hold one."""
    p = private(2)
    t = tiles(1)
    calls = [call(p.addr(0)), call(p.addr(1), tinted=True), call(t.addr(0))]
    for k in range(3):
        got = frame(render_lib, calls)
        assert got[0] == 0 and got[1] == 0 and got[2], f"frame {k + 1}"
    s = render_lib.bgc_stats()
    assert (s["calls"], s["served"], s["built"], s["blocks"]) == (3, 1, 0, 1)
    assert render_lib.bgc_block(p.addr(0)) is None
    assert render_lib.bgc_block(p.addr(1)) is None


def test_inside_a_view_is_not_served(render_lib):
    """An aligned address inside a larger view is MEM_MAPPED but not the
    view's base (AllocationBase differs): not served. The base is."""
    sec = _k32.CreateFileMappingW(INVALID_HANDLE_VALUE, None, PAGE_READWRITE, 0,
                                  2 * VIEW, None)
    assert sec
    base = _k32.MapViewOfFileEx(sec, FILE_MAP_ALL_ACCESS, 0, 0, 2 * VIEW, None)
    try:
        assert base and base % VIEW == 0
        got = frame(render_lib, [call(base + VIEW), call(base)])
        assert got[0] == 0 and got[1]
    finally:
        _k32.UnmapViewOfFile(base)
        _k32.CloseHandle(sec)


def test_not_a_view_is_remembered_until_its_unmap(render_lib, tiles, private):
    """The answer "not a view" is kept for the address (no second
    VirtualQuery): a view mapped there later is still refused, the safe
    direction (today's path), until the unmap hook names the address; then
    it is asked again and served."""
    p = private(1)
    at = p.addr(0)
    assert frame(render_lib, [call(at)]) == [0]
    p.free()
    try:
        tiles(1, at=at)
    except MemoryError:
        pytest.skip("the freed address was taken before the view could be mapped")
    for _ in range(2):
        assert frame(render_lib, [call(at)]) == [0]
    render_lib.bgc_unmap(at)
    assert frame(render_lib, [call(at)])[0]


def test_a_view_is_remembered_across_a_dirty(render_lib, tiles, private):
    """The answer "a view" survives a whole-cache drop (the dirty hook), so
    the refill after the cool-down asks VirtualQuery nothing; only the unmap
    hook forgets it. Shown by replacing the view behind the cache's back (no
    hook, which the game never does: every unmap goes through the hooked
    0x0049EF40) with a private buffer: still served after the cool-down,
    refused once the unmap hook has named the address."""
    t = tiles(1)
    at = t.addr(0)
    assert frame(render_lib, [call(at)])[0]
    render_lib.bgc_dirty(0)
    t.unmap(0)
    try:
        private(1, at=at)
    except MemoryError:
        pytest.skip("the unmapped address was taken before the buffer could be made")
    for _ in range(BGC_COOLDOWN):
        assert frame(render_lib, [call(at)]) == [0]
    assert frame(render_lib, [call(at)])[0]         # remembered: not asked again
    render_lib.bgc_unmap(at)
    assert frame(render_lib, [call(at)]) == [0]     # asked again: not a view


def test_failed_allocation_turns_the_cache_off_for_the_run(render_lib, tiles):
    """The blocks' allocation (made on first use) fails (a test-only seam):
    the cache goes off, stays off when asked to turn on or verify, serves no
    block, and the frames match today's path byte for byte. A reset forgets
    the failure, as a new run would."""
    rng = np.random.default_rng(700)
    t, tables = tile_case(rng, tiles, 6)
    calls = tile_calls(rng, t, range(6), 40, colours(rng), tables)
    want = render_lib.bg_batch([dst0()], QDST, calls, POOL_THREADS)[0]
    render_lib.bgc_fail_alloc(True)
    try:
        assert render_lib.bgc_mode() == BGC_ON     # nothing allocated yet
        for k in range(3):
            got = render_lib.bg_frames([dst0()], QDST, frame_ops(calls), POOL_THREADS)[0]
            assert got == want, f"frame {k + 1}"
            s = render_lib.bgc_stats()
            assert s["mode"] == BGC_OFF
            assert (s["calls"], s["served"], s["built"], s["blocks"]) == (40, 0, 0, 0)
            for mode in (BGC_ON, BGC_VERIFY):
                render_lib.bgc_set_mode(mode)
                assert render_lib.bgc_mode() == BGC_OFF, mode
        assert render_lib.bgc_block(t.addr(0)) is None
    finally:
        render_lib.bgc_fail_alloc(False)
        render_lib.bgc_reset(BGC_ON)
    assert all(frame(render_lib, [call(t.addr(0))]))


def test_slot_collision_is_not_cached(render_lib, tiles):
    a = tiles(1)
    b = None
    for k in list(range(1, 64)) + list(range(-1, -64, -1)):
        at = a.base + (k << 32)
        if not 0 < at < 0x7FFF_0000_0000:
            continue
        try:
            b = tiles(1, at=at)
        except MemoryError:
            continue
        if b.base == at:
            break
        b = None
    if b is None:
        pytest.skip("no free view 4 GB away from the first")
    assert (a.base >> 16) & 0xFFFF == (b.base >> 16) & 0xFFFF
    for _ in range(2):
        got = frame(render_lib, [call(a.base), call(b.base)])
        assert got[0] and got[1] == 0
        s = render_lib.bgc_stats()
        assert (s["served"], s["blocks"]) == (1, 1)
    assert render_lib.bgc_block(b.base) is None
    render_lib.bgc_unmap(a.base)                    # frees the slot
    got = frame(render_lib, [call(b.base), call(a.base)])
    assert got[0] and got[1] == 0


def test_cache_full_serves_the_first_1024(render_lib, tiles):
    t = tiles(BGC_CAP + 1)
    calls = [call(t.addr(i)) for i in range(BGC_CAP + 1)]
    got, frames = fill(render_lib, calls)
    assert frames == BGC_CAP // BGC_BUILD_CAP + 1   # the last one builds nothing
    assert all(got[:BGC_CAP]) and got[BGC_CAP] == 0
    assert len(set(got[:BGC_CAP])) == BGC_CAP
    s = render_lib.bgc_stats()
    assert (s["served"], s["built"], s["blocks"]) == (BGC_CAP, 0, BGC_CAP)
    render_lib.bgc_unmap(t.addr(5))                 # one block free again
    got = frame(render_lib, calls[:5] + calls[6:])
    assert all(got)                                 # the 1025th takes it
    s = render_lib.bgc_stats()
    assert (s["served"], s["built"], s["blocks"]) == (BGC_CAP, 1, BGC_CAP)


def test_verify_repairs_a_planted_change(render_lib, tiles):
    rng = np.random.default_rng(5)
    render_lib.bgc_reset(BGC_VERIFY)
    t = tiles(2)
    t.write(0, random_tile(rng))
    t.write(1, random_tile(rng))
    calls = [call(t.addr(0)), call(t.addr(1), tinted=True)]
    frame(render_lib, calls)
    assert render_lib.bgc_stats()["mismatches"] == 0
    pixels = np.frombuffer(t.read(1), dtype="<u4").reshape(BGC_TILE, BGC_TILE).copy()
    pixels[6, 10] ^= 0x10000 | 0x0101               # a dword the block holds
    t.write(1, pixels)
    assert render_lib.bgc_block(t.addr(1)) != render_lib.bgc_build(t.read(1), 1)
    frame(render_lib, calls)
    s = render_lib.bgc_stats()
    assert s["mismatches"] == 1 and s["built"] == 0 and s["served"] == 2
    assert render_lib.bgc_block(t.addr(1)) == render_lib.bgc_build(t.read(1), 1)
    assert render_lib.bgc_block(t.addr(0)) == render_lib.bgc_build(t.read(0), 0)
    frame(render_lib, calls)
    assert render_lib.bgc_stats()["mismatches"] == 1


def test_on_mode_does_not_check(render_lib, tiles):
    """The control for the verify test: mode on keeps serving the block it
    built (only a dirty or an unmap drops it)."""
    rng = np.random.default_rng(6)
    t = tiles(1)
    t.write(0, random_tile(rng))
    frame(render_lib, [call(t.addr(0))])
    built = render_lib.bgc_block(t.addr(0))
    pixels = np.frombuffer(t.read(0), dtype="<u4").reshape(BGC_TILE, BGC_TILE).copy()
    pixels[0, 0] ^= 0xFFFF
    t.write(0, pixels)
    frame(render_lib, [call(t.addr(0))])
    assert render_lib.bgc_block(t.addr(0)) == built
    assert render_lib.bgc_stats()["mismatches"] == 0


def test_unusable_call_gets_no_block(render_lib, tiles):
    t = tiles(1)
    bad = [call(t.addr(0), sx=1, w=126), call(t.addr(0), sy=3, h=100),
           call(t.addr(0), sstride=256), call(t.addr(0), w=0),
           call(t.addr(0), sx=2, w=127)]
    assert frame(render_lib, bad) == [0] * len(bad)
    s = render_lib.bgc_stats()
    assert (s["calls"], s["served"], s["built"], s["blocks"]) == (len(bad), 0, 0, 0)
    assert frame(render_lib, [call(t.addr(0), sx=2, sy=4, w=126, h=124)])[0]


def test_null_source_gets_no_block(render_lib):
    assert frame(render_lib, [call(None), call(None, tinted=True)]) == [0, 0]
    s = render_lib.bgc_stats()
    assert (s["calls"], s["served"], s["built"], s["blocks"]) == (2, 0, 0, 0)


def test_handed_back_counts_since_start(render_lib):
    render_lib.bgc_add_handed_back(3)
    render_lib.bgc_end_frame()
    render_lib.bgc_add_handed_back(4)
    assert render_lib.bgc_stats()["handed_back"] == 7


def test_prepare_builds_in_parallel_identically(render_lib, tiles):
    rng = np.random.default_rng(7)
    n = 300
    t = tiles(n)
    kinds = rng.integers(0, 2, size=n)
    for i in range(n):
        t.write(i, random_tile(rng))
    calls = [call(t.addr(i), tinted=bool(kinds[i])) for i in range(n)]
    results = []
    for nthreads in (1, POOL_THREADS):
        render_lib.bgc_reset(BGC_ON)
        got, _ = fill(render_lib, calls, nthreads=nthreads)
        assert all(got)
        assert render_lib.bgc_stats()["blocks"] == n
        results.append([render_lib.bgc_block(t.addr(i)) for i in range(n)])
    assert results[0] == results[1]
    for i in range(n):
        assert results[1][i] == ref_block(t.read(i), int(kinds[i])), f"tile {i}"


# ------------------------------------------------- the queue with the cache
# The DLL's path (dll.c through bgqueue.c): a zoom-2 copy is queued, then
# given its tile's block; every run of the queue builds the marked blocks
# first; a dirty or an unmap runs the queued calls before it drops anything.
# Compared with the queue without blocks (render_lib.bg_batch), itself
# checked against the original 0x00401350 in test_render_kernels.py.
QDST = 4 * 64 + 8               # destination dwords per row
QROWS = 3 * 64 + 4
FILL = 0xAB
# (sx, sy, w, h): whole tiles, clipped ones, and unusable ones (odd sx / sy,
# sx + w past the tile), which take today's path
CLIPS = [(0, 0, 128, 128)] * 4 + [(2, 0, 126, 128), (0, 4, 128, 60),
                                  (34, 18, 41, 33), (126, 126, 2, 2),
                                  (1, 0, 127, 128), (0, 3, 128, 125),
                                  (2, 2, 127, 64)]


def sea_table(rng, high=0.0):
    """A tile's mode bytes as the sea's: 0 and 1, and about `high` of them
    2..255 (rows holding one are handed back to the original's port)."""
    modes = rng.integers(0, 2, size=BGC_TILE * BGC_TILE)
    hi = rng.random(BGC_TILE * BGC_TILE) < high
    modes[hi] = rng.integers(2, 256, size=int(hi.sum()))
    return modes.astype(np.uint8).tobytes()


def colours(rng):
    """BlrColours: mask_half, mask_quart, tint_1c, tint_1e, tint_1a."""
    c = [int(x) for x in rng.integers(0, 1 << 16, size=5)]
    c[2] |= int(rng.integers(0, 1 << 16)) << 16
    return tuple(c)


def tile_calls(rng, t, tiles_used, n, col, tables, dst_of=lambda k: 0):
    """`n` zoom-2 copy calls of the tiles `tiles_used` (indices into `t`),
    each plain or tinted (with its tile's table), clipped per CLIPS, at a
    random place in a QDST x QROWS destination (dst_of(k): which one)."""
    calls = []
    for k in range(n):
        i = int(tiles_used[int(rng.integers(0, len(tiles_used)))])
        sx, sy, w, h = CLIPS[int(rng.integers(0, len(CLIPS)))]
        dx = 2 * int(rng.integers(0, QDST - 64))
        dy = 2 * int(rng.integers(0, QROWS - 64))
        table = tables[i] if rng.random() < 0.7 else None
        calls.append((dst_of(k), t.addr(i), BGC_TILE, sx, sy, dx, dy, w, h, table,
                      col))
    return calls


def tile_case(rng, tiles, ntiles, high=0.003):
    t = tiles(ntiles)
    for i in range(ntiles):
        t.write(i, random_tile(rng))
    tables = [sea_table(rng, high if i % 3 == 0 else 0.0) for i in range(ntiles)]
    return t, tables


def dst0():
    return bytes([FILL]) * (4 * QDST * QROWS)


def frame_ops(calls):
    return [("call", c) for c in calls] + [("end",)]


@pytest.mark.parametrize("nthreads", [1, POOL_THREADS])
def test_queue_with_blocks_matches_original_batch(render_lib, tiles, nthreads):
    """40 zoom-2 tile calls through the DLL's queue path with blocks
    assigned: byte-equal to the same batch without blocks, in the frame that
    builds the blocks and in the next, which reads them; and with the cache
    off. At 8 threads the batch (over BLR_MIN_PARALLEL_PIXELS) is banded."""
    rng = np.random.default_rng(100 + nthreads)
    t, tables = tile_case(rng, tiles, 12)
    calls = tile_calls(rng, t, range(12), 40, colours(rng), tables)
    want = render_lib.bg_batch([dst0()], QDST, calls, nthreads)[0]
    assert want != dst0()
    got = render_lib.bg_frames([dst0()], QDST, frame_ops(calls), nthreads)[0]
    assert got == want
    s = render_lib.bgc_stats()
    assert s["calls"] == 40 and 0 < s["built"] <= 12 and s["served"] > s["built"]
    assert s["handed_back"] > 0                     # the high-mode rows
    got = render_lib.bg_frames([dst0()], QDST, frame_ops(calls), nthreads)[0]
    assert got == want
    s2 = render_lib.bgc_stats()
    assert s2["built"] == 0 and s2["served"] == s["served"]
    render_lib.bgc_set_mode(BGC_OFF)
    got = render_lib.bg_frames([dst0()], QDST, frame_ops(calls), nthreads)[0]
    assert got == want
    assert render_lib.bgc_stats()["served"] == 0


@pytest.mark.parametrize("nthreads", [1, POOL_THREADS])
def test_private_buffers_take_todays_path(render_lib, private, nthreads):
    """Zoom-2 calls of 64 KB-aligned private buffers (not views, as the
    --wide-zoom fill tiles) through the DLL's queue path: no block assigned
    or built in any frame, and byte-equal to the batch without blocks."""
    rng = np.random.default_rng(600 + nthreads)
    p = private(6)
    for i in range(6):
        p.write(i, random_tile(rng))
    tables = [sea_table(rng, 0.003 if i % 3 == 0 else 0.0) for i in range(6)]
    calls = tile_calls(rng, p, range(6), 40, colours(rng), tables)
    want = render_lib.bg_batch([dst0()], QDST, calls, nthreads)[0]
    assert want != dst0()
    for k in range(2):
        got = render_lib.bg_frames([dst0()], QDST, frame_ops(calls), nthreads)[0]
        assert got == want, f"frame {k + 1}"
        s = render_lib.bgc_stats()
        assert (s["calls"], s["served"], s["built"], s["blocks"]) == (40, 0, 0, 0)


def test_mid_frame_flushes_build_blocks_first(render_lib, tiles):
    """The queue also runs in the middle of a frame: when a call's
    destination changes, and when it is full (BLR_BGQ_CAP calls). Each such
    run builds the blocks marked so far before any queued call reads one; a
    tile first drawn after a mid-frame run is built at the next. Byte-equal
    to the same calls with the cache off, in the first frame and the next."""
    rng = np.random.default_rng(200)
    cap = render_lib.bgq_cap()
    t, tables = tile_case(rng, tiles, 40)
    col = colours(rng)
    # 1000 calls of tiles 0..19 into destination 0, then cap + 200 calls of
    # all 40 tiles into destination 1: a run at the switch (tiles 0..19
    # marked), a run when the queue fills (tiles 20..39 marked), then the end
    first = tile_calls(rng, t, range(20), 1000, col, tables)
    rest = tile_calls(rng, t, range(40), cap + 200, col, tables, dst_of=lambda k: 1)
    calls = first + rest
    dsts = [dst0(), dst0()]
    render_lib.bgc_set_mode(BGC_OFF)
    want = render_lib.bg_frames(dsts, QDST, frame_ops(calls), POOL_THREADS)
    assert render_lib.bgc_stats()["served"] == 0
    assert want == render_lib.bg_batch(dsts, QDST, calls, POOL_THREADS)
    assert all(w != d for w, d in zip(want, dsts))
    render_lib.bgc_set_mode(BGC_ON)
    for k in range(2):
        got = render_lib.bg_frames(dsts, QDST, frame_ops(calls), POOL_THREADS)
        assert got[0] == want[0], f"frame {k + 1}, destination 0"
        assert got[1] == want[1], f"frame {k + 1}, destination 1"
        s = render_lib.bgc_stats()
        # a tile drawn both plain and tinted in one frame serves one kind only
        assert s["calls"] == len(calls) and s["served"] > len(calls) // 4
        assert (s["built"] > 20) if k == 0 else (s["built"] == 0)


def _old_and_new(rng, t, n):
    """Pixels now in tiles 0..n-1, and different ones to write later."""
    old = [t.read(i) for i in range(n)]
    new = [random_tile(rng) for _ in range(n)]
    return old, new


def test_dirty_flushes_queued_calls_first(render_lib, tiles):
    """A ground write with calls queued (blocks marked, not built yet): the
    queued calls run first, so they show the tiles as they were before the
    write; the write then drops every block. The calls include ones that
    read the tile itself (unusable for a block)."""
    rng = np.random.default_rng(300)
    t, tables = tile_case(rng, tiles, 6)
    calls = tile_calls(rng, t, range(6), 30, colours(rng), tables)
    want_old = render_lib.bg_batch([dst0()], QDST, calls, POOL_THREADS)[0]
    _, new = _old_and_new(rng, t, 6)

    def write():
        for i in range(6):
            t.write(i, new[i])
    ops = [("call", c) for c in calls] + [("dirty", 4), ("do", write), ("end",)]
    got = render_lib.bg_frames([dst0()], QDST, ops, POOL_THREADS)[0]
    assert got == want_old
    want_new = render_lib.bg_batch([dst0()], QDST, calls, POOL_THREADS)[0]
    assert want_new != want_old
    s = render_lib.bgc_stats()
    assert s["served"] > 0 and s["blocks"] == 0
    assert s["writes"] == 1 and s["site_writes"][4] == 1
    # the cool-down: the next frame serves nothing, and shows the new pixels
    got = render_lib.bg_frames([dst0()], QDST, frame_ops(calls), POOL_THREADS)[0]
    assert got == want_new and render_lib.bgc_stats()["served"] == 0


def test_unmap_flushes_queued_calls_first(render_lib, tiles):
    """The same for an unmap: the queued calls run before the tile's block
    is dropped, so they show the tile as it was; the other tiles keep
    theirs."""
    rng = np.random.default_rng(400)
    t, tables = tile_case(rng, tiles, 4)
    calls = tile_calls(rng, t, range(4), 24, colours(rng), tables)
    frame_calls = calls + [(0, t.addr(0), BGC_TILE, 0, 0, 0, 0, BGC_TILE, BGC_TILE,
                            None, calls[0][10])]  # tile 0 served at least once
    want_old = render_lib.bg_batch([dst0()], QDST, frame_calls, POOL_THREADS)[0]
    _, new = _old_and_new(rng, t, 1)
    ops = [("call", c) for c in frame_calls] + [
        ("unmap", t.addr(0)), ("do", lambda: t.write(0, new[0])), ("end",)]
    got = render_lib.bg_frames([dst0()], QDST, ops, POOL_THREADS)[0]
    assert got == want_old
    assert render_lib.bg_batch([dst0()], QDST, frame_calls, POOL_THREADS)[0] != want_old
    s = render_lib.bgc_stats()
    assert s["unmaps"] == 1 and s["writes"] == 0
    assert render_lib.bgc_block(t.addr(0)) is None
    assert s["blocks"] > 0                          # the other tiles' blocks


def bg1_calls(rng, n, col):
    """`n` zoom 0/1 copy calls (kind 1) of a 128 x 128 source, most tinted
    with a sea table (a few rows holding higher modes), into QDST x QROWS.
    Returns (calls, table_low16): the 1:1 copy's initial carry is the low 16
    bits of the table's address, so every run puts the tables at the same
    low bits."""
    src = random_tile(rng).astype("<u4").tobytes()
    tables = [sea_table(rng, 0.002), sea_table(rng, 0.0)]
    low16 = {id(tables[0]): 0x1234, id(tables[1]): 0x5678}
    calls = []
    for _ in range(n):
        sx, sy = (int(v) for v in rng.integers(0, 64, size=2))
        w, h = (int(v) for v in rng.integers(1, 64, size=2))
        dx = int(rng.integers(0, QDST - w))
        dy = int(rng.integers(0, QROWS - h))
        r = rng.random()
        table = tables[0] if r < 0.5 else tables[1] if r < 0.8 else None
        calls.append((0, src, BGC_TILE, sx, sy, dx, dy, w, h, table, col))
    return calls, low16


@pytest.fixture
def sea_reset(render_lib):
    """The sea flag back to its default, off, however the test ends: the
    library is shared by the whole session."""
    try:
        yield render_lib
    finally:
        render_lib.bgc_set_sea(False)


@pytest.mark.parametrize("nthreads", [1, POOL_THREADS])
def test_zoom01_sea_path_matches_today(render_lib, sea_reset, nthreads):
    """The zoom 0/1 copy's tinted calls take blr_bg1_sea_rows while the
    cache's mode is not off, today's blr_bg1_rows when it is: byte-equal.
    The sea path's hand-backs (rows holding a mode above 1) are counted,
    which shows it ran. The batch is over BLR_MIN_PARALLEL_PIXELS (65536)
    output pixels, so at 8 threads the queue runs it in row bands."""
    rng = np.random.default_rng(500 + nthreads)
    calls, low16 = bg1_calls(rng, 160, colours(rng))
    kinds = [1] * len(calls)
    pixels = sum(c[7] * c[8] for c in calls)        # w * h: the 1:1 copy's output
    assert pixels > 65536
    assert render_lib.threads_for(pixels, nthreads) == nthreads

    def run():
        return render_lib.bg_batch_kinds([dst0()], QDST, calls, kinds, nthreads,
                                         table_low16=low16)[0]
    render_lib.bgc_set_mode(BGC_OFF)
    render_lib.bgc_set_sea(True)
    want = run()
    assert want != dst0()
    assert render_lib.bgc_stats()["handed_back"] == 0   # off: no sea path
    for mode in (BGC_ON, BGC_VERIFY):
        render_lib.bgc_reset(mode)
        assert run() == want, mode
        assert render_lib.bgc_stats()["handed_back"] > 0, mode
    # the sea flag off (the default): today's path in every mode, no hand-backs
    render_lib.bgc_set_sea(False)
    for mode in (BGC_ON, BGC_VERIFY):
        render_lib.bgc_reset(mode)
        assert run() == want, mode
        assert render_lib.bgc_stats()["handed_back"] == 0, mode
    render_lib.bgc_set_sea(True)
    render_lib.bgc_reset(BGC_ON)
    # the DLL's own path (blr_bg1_copy): the same (`sea_reset` puts the
    # flag back to its default, off)
    got = render_lib.bg_frames([dst0()], QDST,
                               [("call1", c) for c in calls] + [("end",)], nthreads,
                               table_low16=low16)[0]
    assert got == want


def test_sea_flag_defaults_off_and_survives_mode_changes(render_lib, sea_reset):
    """The zoom 0/1 sea path's flag (bgcache.h) is off in a fresh library, is
    kept across blr_bgc_set_mode and blr_bgc_reset, and sets only on 1."""
    assert render_lib.bgc_sea() == 0
    render_lib.bgc_set_sea(True)
    render_lib.bgc_set_mode(BGC_VERIFY)
    render_lib.bgc_reset(BGC_ON)
    assert render_lib.bgc_sea() == 1
    render_lib.bgc_set_sea(False)
    assert render_lib.bgc_sea() == 0
