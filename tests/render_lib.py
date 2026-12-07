"""ctypes access to the fast-render kernels, through the 64-bit test library.

`render_test.dll` is `native/render/kernels.c` + `test_api.c`, built by
`tools/build_render_dll.py` with MSVC for x64 -- the same C the game's 32-bit
`BeachLifeRender.dll` is built from, so the emulator equivalence tests
(`test_render_kernels.py`) prove the code that ships.

The `render_lib` fixture (in `conftest.py`, so every test module shares it)
builds the library ONCE per test session, into pytest's temporary directory
(never into the repo), starts its worker pool with `POOL_WORKERS` workers,
and skips -- not fails -- when there is no compiler: a clone without Visual
Studio still runs the rest of the suite.
"""
import ctypes
import importlib.util
import struct
import sys
from pathlib import Path

import pytest

from paths import ROOT

BUILD_TOOL = ROOT / "tools" / "build_render_dll.py"

# The session pool: 8 threads with the caller, the DLL's thread cap.
POOL_WORKERS = 7

# config.h BLR_ABI: blr_init's interface version (8: sprite01_out, the zoom
# 0/1 sprite blitters).
BLR_ABI = 8

u16, u32, vp = ctypes.c_uint16, ctypes.c_uint32, ctypes.c_void_p


class BlrColours(ctypes.Structure):
    _fields_ = [("mask_half", u16), ("mask_quart", u16), ("tint_1c", u32),
                ("tint_1e", u16), ("tint_1a", u16)]


class BlrBgArgs(ctypes.Structure):
    _fields_ = [("src", vp), ("sstride", u32), ("dst", vp), ("dstride", u32),
                ("sx", u32), ("sy", u32), ("dx", u32), ("dy", u32),
                ("w", u32), ("h", u32), ("table", vp)]


class BlrConvArgs(ctypes.Structure):
    _fields_ = [("dst", vp), ("pitch", u32), ("src", vp), ("light", vp),
                ("lut", vp), ("width", u32), ("rows", u32), ("is555", u32)]


class BlrConv0Args(ctypes.Structure):
    _fields_ = [("dst", vp), ("pitch", u32), ("src", vp), ("light", vp),
                ("lut", vp), ("halfw", u32), ("rows", u32), ("is555", u32)]


class BlrHazeArgs(ctypes.Structure):
    _fields_ = [("dst", vp), ("pitch", u32), ("src", vp), ("lut", vp),
                ("wave", vp), ("width", u32), ("rows", u32), ("is555", u32)]


class BlrHaze0Args(ctypes.Structure):
    _fields_ = [("dst", vp), ("pitch", u32), ("src", vp), ("lut", vp),
                ("wave", vp), ("halfw", u32), ("rows", u32), ("is555", u32)]


i32, i64 = ctypes.c_int32, ctypes.c_int64


class BlrStampArgs(ctypes.Structure):
    """The 12 cdecl arguments of 0x004073A0 / 0x00407110, in order."""
    _fields_ = [("lm", vp), ("shape", vp), ("work", vp), ("stride", i32),
                ("x", i32), ("y", i32), ("w", i32), ("h", i32),
                ("col0", i32), ("row0", i32), ("col1", i32), ("row1", i32)]


class BlrSpriteArgs(ctypes.Structure):
    """kernels.h's BlrSpriteArgs: 0x00405B20's 14 cdecl arguments, in order."""
    _fields_ = [("wb", vp), ("rle", vp), ("pal", vp), ("stride", i32),
                ("x", i32), ("y", i32), ("w", i32), ("h", i32),
                ("col0", i32), ("row0", i32), ("col1", i32), ("row1", i32),
                ("depth", u32), ("k0", i32)]


class BlrLightStats(ctypes.Structure):
    _fields_ = [("queued", u32), ("sync_flushes", u32), ("final_applied", u32),
                ("late_applied", u32)]


class BlrTestLightOp(ctypes.Structure):
    """test_api.c's light-queue op: 0 / 1 a stamp of that kind (a), 2 a sync
    point followed by the stores [first, first + count), 3 a light-map
    reader's entry flush (blr_lq_late)."""
    _fields_ = [("op", u32), ("first", u32), ("count", u32), ("a", BlrStampArgs)]


STAMP_Z2, STAMP_Z01, LIGHT_SYNC, LIGHT_LATE = 0, 1, 2, 3

BGC_TILE = 128                  # kernels.h BLR_BGC_TILE: a ground tile's side
BGC_BLOCK_BYTES = 64 * 64 * 4   # a block: BLR_BGC_SIDE x BLR_BGC_SIDE dwords
# bgcache.h: the modes, the blocks the cache holds, the cool-down's frames,
# the blocks built in one frame at most, the dirty hook's sites
BGC_OFF, BGC_ON, BGC_VERIFY = 0, 1, 2
BGC_CAP, BGC_COOLDOWN, BGC_BUILD_CAP, BGC_SITES = 1024, 4, 128, 13


class BlrBgcStats(ctypes.Structure):
    """bgcache.h's BlrBgcStats."""
    _fields_ = [(name, u32) for name in (
        "mode", "frames", "frames_off", "longest_off", "calls", "served", "built",
        "blocks", "writes", "unmaps", "handed_back", "mismatches")] + [
        ("site_writes", u32 * BGC_SITES)]


def _load_build_tool():
    spec = importlib.util.spec_from_file_location("build_render_dll", BUILD_TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _buf(data):
    """A ctypes buffer holding `data` (or a NULL pointer for None), kept alive
    by the caller through the returned object."""
    if data is None:
        return None
    return (ctypes.c_uint8 * max(len(data), 1)).from_buffer_copy(bytes(data) or b"\0")


def _aligned(data, low16):
    """(keepalive, address): a copy of `data` whose address has low 16 bits
    `low16`. 0x00401550's tinted loop starts its carried pixel as the low 16
    bits of (table pointer + offset), so a test comparing it with the
    emulator, where the table sits elsewhere, must put the table at an
    address with the same low bits."""
    raw = (ctypes.c_uint8 * (len(data) + 0x10001))()
    base = ctypes.addressof(raw)
    at = base + ((low16 - base) & 0xFFFF)
    ctypes.memmove(at, bytes(data), len(data))
    return raw, at


def _addr(buf):
    return None if buf is None else ctypes.addressof(buf)


class RenderLib:
    def __init__(self, path: Path):
        self.path = path
        self.dll = ctypes.CDLL(str(path))
        self.dll.blr_test_bg.argtypes = [ctypes.POINTER(BlrBgArgs),
                                         ctypes.POINTER(BlrColours), u32]
        self.dll.blr_test_bg.restype = None
        self.dll.blr_test_bg_batch.argtypes = [ctypes.POINTER(BlrBgArgs),
                                               ctypes.POINTER(BlrColours), u32, u32]
        self.dll.blr_test_bg_batch.restype = None
        self.dll.blr_test_bg1.argtypes = [ctypes.POINTER(BlrBgArgs),
                                          ctypes.POINTER(BlrColours), u32]
        self.dll.blr_test_bg1.restype = None
        self.dll.blr_test_bg_batch_kinds.argtypes = [
            ctypes.POINTER(BlrBgArgs), ctypes.POINTER(u32),
            ctypes.POINTER(BlrColours), u32, u32]
        self.dll.blr_test_bg_batch_kinds.restype = None
        self.dll.blr_test_bgq_cap.restype = u32
        self.dll.blr_test_bgq_push.argtypes = [ctypes.POINTER(BlrBgArgs),
                                               ctypes.POINTER(BlrColours)]
        self.dll.blr_test_bgq_push.restype = ctypes.c_int
        self.dll.blr_test_bgq_count.restype = u32
        self.dll.blr_test_conv.argtypes = [ctypes.POINTER(BlrConvArgs), u32]
        self.dll.blr_test_conv.restype = None
        self.dll.blr_test_threads_for.argtypes = [u32, u32]
        self.dll.blr_test_threads_for.restype = u32
        self.dll.blr_test_start_pool.argtypes = [u32]
        self.dll.blr_test_start_pool.restype = ctypes.c_int
        self.dll.blr_test_pool_workers.argtypes = []
        self.dll.blr_test_pool_workers.restype = u32
        p32 = ctypes.POINTER(u32)
        self.dll.blr_test_pool_trace.argtypes = [u32, u32, p32, p32, p32]
        self.dll.blr_test_pool_trace.restype = None
        self.dll.blr_test_pool_stress.argtypes = [u32]
        self.dll.blr_test_pool_stress.restype = u32
        self.dll.blr_test_set_affinity.argtypes = [u32]
        self.dll.blr_test_set_affinity.restype = None

    # ------------------------------------------------------------- config
    def parse_threads(self, value, logical: int) -> int:
        """config.c's blr_parse_threads; `value` is a str or None (NULL)."""
        raw = None if value is None else value.encode("ascii")
        return self.dll.blr_test_parse_threads(raw, logical)

    def threads_for(self, pixels: int, nthreads: int) -> int:
        """config.c's blr_threads_for: the thread count for a job of `pixels`."""
        return self.dll.blr_test_threads_for(pixels, nthreads)

    def abi_ok(self, abi: int) -> int:
        return self.dll.blr_test_abi_ok(abi)

    def parse_bgcache(self, value) -> int:
        """config.c's blr_parse_bgcache: `[Render] BackgroundCache` as the
        cache's mode; `value` is a str or None (NULL)."""
        fn = self.dll.blr_test_parse_bgcache
        fn.argtypes, fn.restype = [ctypes.c_char_p], ctypes.c_int
        return fn(None if value is None else value.encode("ascii"))

    def parse_bgcache_sea(self, value) -> int:
        """config.c's blr_parse_bgcache_sea: `[Render] BackgroundCacheSea` as
        0 / 1; only `on` is 1. `value` is a str or None (NULL)."""
        fn = self.dll.blr_test_parse_bgcache_sea
        fn.argtypes, fn.restype = [ctypes.c_char_p], ctypes.c_int
        return fn(None if value is None else value.encode("ascii"))

    def haze_ok(self, width: int, rows: int, pitch: int) -> int:
        """config.c's blr_haze_ok: the zoom 1/2 haze hook's preconditions."""
        fn = self.dll.blr_test_haze_ok
        fn.argtypes, fn.restype = [u32, u32, u32], ctypes.c_int
        return fn(width, rows, pitch)

    def zoom0_ok(self, halfw: int, rows: int, pitch: int) -> int:
        """config.c's blr_zoom0_ok: the zoom-0 conversion's and haze's."""
        fn = self.dll.blr_test_zoom0_ok
        fn.argtypes, fn.restype = [u32, u32, u32], ctypes.c_int
        return fn(halfw, rows, pitch)

    def out_pixels(self, per_row: int, rows: int) -> int:
        """config.c's blr_out_pixels: per_row * rows, saturated."""
        fn = self.dll.blr_test_out_pixels
        fn.argtypes, fn.restype = [u32, u32], u32
        return fn(per_row, rows)

    def cpu_count(self, mask: int) -> int:
        """config.c's blr_cpu_count: the CPUs (set bits) in an affinity mask."""
        fn = self.dll.blr_test_cpu_count
        fn.argtypes, fn.restype = [ctypes.c_uint64], u32
        return fn(mask)

    def lowest_cpu(self, mask: int) -> int:
        """config.c's blr_lowest_cpu: the mask's lowest set bit (0 if none)."""
        fn = self.dll.blr_test_lowest_cpu
        fn.argtypes, fn.restype = [ctypes.c_uint64], u32
        return fn(mask)

    def worker_mask(self, proc: int, main_cpu: int, sib: int) -> int:
        """config.c's blr_worker_mask: every worker's affinity mask."""
        fn = self.dll.blr_test_worker_mask
        fn.argtypes = [ctypes.c_uint64, u32, ctypes.c_uint64]
        fn.restype = ctypes.c_uint64
        return fn(proc, main_cpu, sib)

    def conv_threads(self, width: int, rows: int, pitch: int,
                     nthreads: int) -> int:
        """config.c's blr_conv_threads: the threads blr_convert runs on."""
        fn = self.dll.blr_test_conv_threads
        fn.argtypes, fn.restype = [u32, u32, u32, u32], u32
        return fn(width, rows, pitch, nthreads)

    def ini_path(self, exe: str, cap: int):
        """config.c's blr_ini_path into a `cap`-byte buffer: the settings
        file's path, or None when it does not fit. Asserts nothing was
        written past `cap` (a canary follows the buffer)."""
        raw = exe.encode("ascii")
        buf = (ctypes.c_uint8 * (cap + 16))(*([0xCC] * (cap + 16)))
        ok = self.dll.blr_test_ini_path(buf, cap, raw, len(raw))
        assert bytes(buf)[cap:] == b"\xcc" * 16, "blr_ini_path wrote past its cap"
        if not ok:
            return None
        out = bytes(buf)[:cap]
        return out[:out.index(0)].decode("ascii")

    # ------------------------------------------------------------- the pool
    def start_pool(self, workers: int) -> bool:
        """(Re)start the pool with `workers` threads; False on failure."""
        return bool(self.dll.blr_test_start_pool(workers))

    def pool_workers(self) -> int:
        return self.dll.blr_test_pool_workers()

    def pool_trace(self, rows: int, nthreads: int, buffer_rows=None):
        """Run a pool job over `rows` rows that records, per row, how often it
        ran and the thread id and CPU number that ran it. Returns the three
        lists (hits, tids, cpus), `rows` long; with `buffer_rows`, the trace
        buffers hold that many rows and are returned whole (rows the job
        never reached stay 0)."""
        n = max(rows, 1) if buffer_rows is None else buffer_rows
        keep = rows if buffer_rows is None else buffer_rows
        hits, tids, cpus = ((u32 * n)() for _ in range(3))
        self.dll.blr_test_pool_trace(rows, nthreads, hits, tids, cpus)
        return list(hits)[:keep], list(tids)[:keep], list(cpus)[:keep]

    def pool_stress(self, iterations: int) -> int:
        """Many pool runs with varying rows and thread counts; the number of
        runs in which some row did not run exactly once."""
        return self.dll.blr_test_pool_stress(iterations)

    def set_affinity(self, main_cpu: int) -> None:
        """blr_pool_set_affinity: pins the CALLING thread too."""
        self.dll.blr_test_set_affinity(main_cpu)

    def pin_main(self) -> None:
        """blr_pool_pin_main, blr_init's call: blr_pool_set_affinity on the
        lowest CPU of the process's mask. Pins the CALLING thread too."""
        fn = self.dll.blr_test_pin_main
        fn.argtypes, fn.restype = [], None
        fn()

    def pool_cpus(self) -> int:
        """blr_pool_cpus, what Threads=auto is sized from: the CPUs in the
        process's affinity mask."""
        fn = self.dll.blr_test_pool_cpus
        fn.argtypes, fn.restype = [], u32
        return fn()

    def bg(self, src, sstride, dst, dstride, sx, sy, dx, dy, w, h, table,
           colours, nthreads=1) -> bytes:
        """Run the background copy. `src` / `table` are bytes or None (NULL);
        `dst` is the destination's initial bytes. Returns the destination."""
        s, d, t = _buf(src), _buf(dst), _buf(table)
        args = BlrBgArgs(_addr(s), sstride, _addr(d), dstride, sx, sy, dx, dy,
                         w, h, _addr(t))
        c = BlrColours(*colours)
        self.dll.blr_test_bg(ctypes.byref(args), ctypes.byref(c), nthreads)
        return bytes(d)[:len(dst)]

    def bgq_cap(self) -> int:
        """BLR_BGQ_CAP, as the library was built."""
        return self.dll.blr_test_bgq_cap()

    def bgq_probe(self, pushes):
        """Empty the queue, then blr_bgq_push each (dst, dstride) in order
        (tiny valid calls, the dst an address only). Returns (results, n):
        1 = queued, 0 = refused; n = calls queued at the end."""
        self.dll.blr_test_bgq_reset()
        c = BlrColours(0, 0, 0, 0, 0)
        out = []
        for dst, dstride in pushes:
            a = BlrBgArgs(None, 8, dst, dstride, 0, 0, 0, 0, 8, 8, None)
            out.append(self.dll.blr_test_bgq_push(ctypes.byref(a), ctypes.byref(c)))
        n = self.dll.blr_test_bgq_count()
        self.dll.blr_test_bgq_reset()
        return out, n

    def bg1(self, src, sstride, dst, dstride, sx, sy, dx, dy, w, h, table,
            colours, nthreads=1, table_low16=None) -> bytes:
        """Run the 1:1 background copy (0x00401550's port), as `bg`. The
        table is placed at an address whose low 16 bits are `table_low16`
        when that is given (the emulator table's, for the initial carry)."""
        s, d = _buf(src), _buf(dst)
        if table is None:
            t, taddr = None, None
        elif table_low16 is None:
            t = _buf(table)
            taddr = _addr(t)
        else:
            t, taddr = _aligned(table, table_low16)
        args = BlrBgArgs(_addr(s), sstride, _addr(d), dstride, sx, sy, dx, dy,
                         w, h, taddr)
        c = BlrColours(*colours)
        self.dll.blr_test_bg1(ctypes.byref(args), ctypes.byref(c), nthreads)
        return bytes(d)[:len(dst)]

    # ------------------------------------------ the background cache's kernels
    def bgc(self, src, dst, dstride, sx, sy, dx, dy, w, h, table, colours,
            nbands=1):
        """blr_bgc_rows: the background copy (0x00401350) of `src`, one
        128 x 128 tile (sstride 128), from the tile's block, in `nbands`
        consecutive row bands. Returns (destination, rows handed back to
        blr_bg_rows)."""
        s, d, t = _buf(src), _buf(dst), _buf(table)
        args = BlrBgArgs(_addr(s), BGC_TILE, _addr(d), dstride, sx, sy, dx, dy,
                         w, h, _addr(t))
        c = BlrColours(*colours)
        fn = self.dll.blr_test_bgc_rows
        fn.argtypes = [ctypes.POINTER(BlrBgArgs), ctypes.POINTER(BlrColours), u32]
        fn.restype = u32
        handed = fn(ctypes.byref(args), ctypes.byref(c), nbands)
        return bytes(d)[:len(dst)], handed

    def bg1_sea(self, src, sstride, dst, dstride, sx, sy, dx, dy, w, h, table,
                colours, nbands=1, table_low16=None):
        """blr_bg1_sea_rows: the 1:1 copy (0x00401550) as `bg1`, in `nbands`
        consecutive row bands. Returns (destination, rows handed back to
        blr_bg1_rows)."""
        s, d = _buf(src), _buf(dst)
        if table is None:
            t, taddr = None, None
        elif table_low16 is None:
            t = _buf(table)
            taddr = _addr(t)
        else:
            t, taddr = _aligned(table, table_low16)
        args = BlrBgArgs(_addr(s), sstride, _addr(d), dstride, sx, sy, dx, dy,
                         w, h, taddr)
        c = BlrColours(*colours)
        fn = self.dll.blr_test_bg1_sea
        fn.argtypes = [ctypes.POINTER(BlrBgArgs), ctypes.POINTER(BlrColours), u32]
        fn.restype = u32
        handed = fn(ctypes.byref(args), ctypes.byref(c), nbands)
        return bytes(d)[:len(dst)], handed

    def bgc_check(self, blk, tile, tinted):
        """blr_bgc_check of the block `blk` (bytes) against `tile` (bytes).
        Returns (1 if it differed, else 0; the block afterwards)."""
        b, t = _buf(blk), _buf(tile)
        fn = self.dll.blr_test_bgc_check
        fn.argtypes, fn.restype = [vp, vp, u32], u32
        changed = fn(_addr(b), _addr(t), tinted)
        return changed, bytes(b)[:len(blk)]

    def bgc_usable(self, sstride, sx, sy, w, h) -> bool:
        """blr_bgc_usable of a call with these source arguments."""
        args = BlrBgArgs(None, sstride, None, 0, sx, sy, 0, 0, w, h, None)
        fn = self.dll.blr_test_bgc_usable
        fn.argtypes, fn.restype = [ctypes.POINTER(BlrBgArgs)], ctypes.c_int
        return bool(fn(ctypes.byref(args)))

    # --------------------------------------- the background cache (bgcache.c)
    # Its state is module-static: one cache per library, as per DLL.
    def _bgc_fn(self, name, argtypes, restype):
        fn = getattr(self.dll, name)
        fn.argtypes, fn.restype = argtypes, restype
        return fn

    def bgc_reset(self, mode) -> None:
        """Drop every block, zero every counter and the cool-down, set `mode`
        (the test library's reset between tests)."""
        self._bgc_fn("blr_test_bgc_reset", [u32], None)(mode)

    def bgc_fail_alloc(self, fail) -> None:
        """The test-only seam (bgcache.c, BLR_TEST_LIB): drop every block,
        free the blocks' memory, and make the next allocation fail while
        `fail` (the failed-allocation path). Clear it, then bgc_reset, to
        get a working cache back."""
        self._bgc_fn("blr_test_bgc_fail_alloc", [ctypes.c_int], None)(int(bool(fail)))

    def bgc_set_mode(self, mode) -> None:
        """blr_bgc_set_mode: a change drops every block."""
        self._bgc_fn("blr_test_bgc_set_mode", [u32], None)(mode)

    def bgc_mode(self) -> int:
        return self._bgc_fn("blr_test_bgc_mode", [], u32)()

    def bgc_set_sea(self, on) -> None:
        """blr_bgc_set_sea: the zoom 0/1 sea path's flag (bgcache.h)."""
        self._bgc_fn("blr_test_bgc_set_sea", [u32], None)(int(bool(on)))

    def bgc_sea(self) -> int:
        return self._bgc_fn("blr_test_bgc_sea", [], u32)()

    def bgc_assign(self, args: BlrBgArgs) -> int:
        """blr_bgc_assign of one call: the block's address, or 0."""
        fn = self._bgc_fn("blr_test_bgc_assign", [ctypes.POINTER(BlrBgArgs)], vp)
        return fn(ctypes.byref(args)) or 0

    def bgc_prepare(self, nthreads) -> None:
        self._bgc_fn("blr_test_bgc_prepare", [u32], None)(nthreads)

    def bgc_end_frame(self) -> None:
        self._bgc_fn("blr_test_bgc_end_frame", [], None)()

    def bgc_dirty(self, site) -> None:
        self._bgc_fn("blr_test_bgc_dirty", [u32], None)(site)

    def bgc_unmap(self, addr) -> None:
        self._bgc_fn("blr_test_bgc_unmap", [vp], None)(addr)

    def bgc_add_handed_back(self, rows) -> None:
        self._bgc_fn("blr_test_bgc_add_handed_back", [u32], None)(rows)

    def bgc_stats(self) -> dict:
        """blr_bgc_stats as a dict; site_writes a list."""
        s = BlrBgcStats()
        self._bgc_fn("blr_test_bgc_stats", [ctypes.POINTER(BlrBgcStats)], None)(
            ctypes.byref(s))
        out = {name: getattr(s, name) for name, _ in BlrBgcStats._fields_}
        out["site_writes"] = list(s.site_writes)
        return out

    def bgc_block(self, addr):
        """The 16 KB of the block the cache holds for the tile at `addr`, or
        None when it holds none."""
        blk = self._bgc_fn("blr_test_bgc_block", [vp], vp)(addr)
        return None if not blk else ctypes.string_at(blk, BGC_BLOCK_BYTES)

    def bgc_build(self, tile: bytes, tinted) -> bytes:
        """blr_bgc_build of `tile` (128 x 128 dwords): the block's bytes."""
        t = _buf(tile)
        blk = (ctypes.c_uint8 * BGC_BLOCK_BYTES)()
        self._bgc_fn("blr_test_bgc_build", [vp, vp, u32], None)(
            _addr(blk), _addr(t), tinted)
        return bytes(blk)

    def _batch_args(self, dsts, dstride, calls, table_low16):
        d = [_buf(x) for x in dsts]
        keep = {}                       # one ctypes buffer per distinct input
        def share(b, aligned=False):
            if b is None:
                return None
            if isinstance(b, int):
                return b                # an address the caller owns (a tile)
            if id(b) not in keep:
                if aligned and table_low16 and id(b) in table_low16:
                    raw, at = _aligned(b, table_low16[id(b)])
                    keep[id(b)] = (raw, at)
                else:
                    buf = _buf(b)
                    keep[id(b)] = (buf, _addr(buf))
            return keep[id(b)][1]
        args = (BlrBgArgs * len(calls))()
        cols = (BlrColours * len(calls))()
        for i, (di, src, ss, sx, sy, dx, dy, w, h, tbl, col) in enumerate(calls):
            args[i] = BlrBgArgs(share(src), ss, _addr(d[di]), dstride,
                                sx, sy, dx, dy, w, h, share(tbl, True))
            cols[i] = BlrColours(*col)
        return d, args, cols, keep

    def bg_batch(self, dsts, dstride, calls, nthreads=1):
        """Queue `calls` in order, then flush once (flushes also happen when
        the queue fills or dst changes). `dsts` are the destinations' initial
        bytes; a call is (dst_index, src, sstride, sx, sy, dx, dy, w, h,
        table, colours) with src / table bytes or None. Returns the
        destinations' final bytes."""
        d, args, cols, _keep = self._batch_args(dsts, dstride, calls, None)
        self.dll.blr_test_bg_batch(args, cols, len(calls), nthreads)
        return [bytes(b)[:len(x)] for b, x in zip(d, dsts)]

    def bg_frames(self, dsts, dstride, ops, nthreads=1, table_low16=None):
        """The DLL's background path with the cache (dll.c), on the test
        library's queue, op by op:
          ("call", call)   a zoom-2 copy as blr_bg_copy queues it
                           (blr_bgq_submit_cached: queued, then given its
                           tile's block);
          ("call1", call)  a zoom 0/1 copy as blr_bg1_copy queues it (kind 1);
          ("dirty", site)  blr_bgq_dirty, the dirty hook's work;
          ("unmap", addr)  blr_bgq_unmap, the unmap hook's work;
          ("end",)         the frame's end: blr_bgq_flush, blr_bgc_end_frame;
          ("do", fn)       fn() in Python at that point (change a tile).
        A call is as in bg_batch; its src may be an int address (a tile).
        Anything still queued at the end is discarded, not run.
        `table_low16` as in bg_batch_kinds. Returns the destinations' final
        bytes."""
        calls = [op[1] for op in ops if op[0] in ("call", "call1")]
        d, args, cols, _keep = self._batch_args(dsts, dstride, calls, table_low16)
        pa, pc = ctypes.POINTER(BlrBgArgs), ctypes.POINTER(BlrColours)
        cached = self._bgc_fn("blr_test_bgq_submit_cached", [pa, pc, u32], None)
        submit = self._bgc_fn("blr_test_bgq_submit", [pa, pc, u32, u32], None)
        flush = self._bgc_fn("blr_test_bgq_flush", [u32], None)
        dirty = self._bgc_fn("blr_test_bgq_dirty", [u32, u32], None)
        unmap = self._bgc_fn("blr_test_bgq_unmap", [vp, u32], None)
        reset = self._bgc_fn("blr_test_bgq_reset", [], None)
        k = 0
        reset()
        try:
            for op in ops:
                if op[0] in ("call", "call1"):
                    if op[0] == "call":
                        cached(ctypes.byref(args[k]), ctypes.byref(cols[k]), nthreads)
                    else:
                        submit(ctypes.byref(args[k]), ctypes.byref(cols[k]), 1,
                               nthreads)
                    k += 1
                elif op[0] == "dirty":
                    dirty(op[1], nthreads)
                elif op[0] == "unmap":
                    unmap(op[1], nthreads)
                elif op[0] == "end":
                    flush(nthreads)
                    self.bgc_end_frame()
                elif op[0] == "do":
                    op[1]()
                else:
                    raise ValueError(op)
        finally:
            reset()                     # nothing queued over freed buffers
        return [bytes(b)[:len(x)] for b, x in zip(d, dsts)]

    def bg_batch_kinds(self, dsts, dstride, calls, kinds, nthreads=1,
                       table_low16=None):
        """As bg_batch, with a kind per call (0: 0x00401350, the halving
        copy; 1: 0x00401550, the 1:1 copy). `table_low16` maps id(table
        bytes) to the low 16 bits its address must have (see bg1)."""
        d, args, cols, _keep = self._batch_args(dsts, dstride, calls, table_low16)
        k = (u32 * max(len(kinds), 1))(*kinds)
        self.dll.blr_test_bg_batch_kinds(args, k, cols, len(calls), nthreads)
        return [bytes(b)[:len(x)] for b, x in zip(d, dsts)]

    def conv(self, dst, pitch, src, light, lut, width, rows, is555,
             nthreads=1) -> bytes:
        """Run the conversion pass. Returns the destination's bytes."""
        d, s, l, t = _buf(dst), _buf(src), _buf(light), _buf(lut)
        args = BlrConvArgs(_addr(d), pitch, _addr(s), _addr(l), _addr(t),
                           width, rows, is555)
        self.dll.blr_test_conv(ctypes.byref(args), nthreads)
        return bytes(d)[:len(dst)]

    def conv_hook(self, dst, pitch, src, light, lut, width, rows, is555,
                  nthreads) -> bytes:
        """The conversion as blr_convert runs it: on blr_conv_threads(width,
        rows, pitch, nthreads) threads. Returns the destination's bytes."""
        d, s, l, t = _buf(dst), _buf(src), _buf(light), _buf(lut)
        args = BlrConvArgs(_addr(d), pitch, _addr(s), _addr(l), _addr(t),
                           width, rows, is555)
        fn = self.dll.blr_test_conv_hook
        fn.argtypes, fn.restype = [ctypes.POINTER(BlrConvArgs), u32], None
        fn(ctypes.byref(args), nthreads)
        return bytes(d)[:len(dst)]

    def conv0(self, dst, pitch, src, prev, light, lut, halfw, rows, is555,
              nthreads=1) -> bytes:
        """The zoom-0 lit conversion (0x0040FE10's port) through the pool:
        `rows` work rows of `halfw` pixels, row stride 2 * halfw. `prev` is
        the dword just before `src` (read by row 0). Returns the destination."""
        return _conv0_call(self.dll, "blr_test_conv0", dst, pitch, src, prev,
                           light, lut, halfw, rows, is555, nthreads)

    def conv0_band(self, dst, pitch, src, prev, light, lut, halfw, rows, is555,
                   row0, row1) -> bytes:
        """One band [row0, row1) of the same pass, called directly."""
        return _conv0_call(self.dll, "blr_test_conv0_rows", dst, pitch, src,
                           prev, light, lut, halfw, rows, is555, row0, row1)

    # ------------------------------- the unlit conversions (LightEffects off)
    def convu_ok(self, width: int, rows: int) -> int:
        """config.c's blr_convu_ok: the zoom 1/2 unlit hook's gate."""
        fn = self.dll.blr_test_convu_ok
        fn.argtypes, fn.restype = [u32, u32], ctypes.c_int
        return fn(width, rows)

    def _convu(self, name, dst, pitch, src, lut, width, rows, is555, *tail,
               restype=None):
        d, s, t = _buf(dst), _buf(src), _buf(lut)
        args = BlrConvArgs(_addr(d), pitch, _addr(s), None, _addr(t), width, rows,
                           is555)
        fn = getattr(self.dll, name)
        fn.argtypes = [ctypes.POINTER(BlrConvArgs)] + [u32] * len(tail)
        fn.restype = restype
        ret = fn(ctypes.byref(args), *tail)
        return ret, bytes(d)[:len(dst)]

    def convu(self, dst, pitch, src, lut, width, rows, is555, nthreads=1) -> bytes:
        """The zoom 1/2 unlit conversion (0x004104D0's port) through the pool
        at `nthreads`: `rows` rows of `width` pixels, row stride `width`.
        Returns the destination."""
        return self._convu("blr_test_convu", dst, pitch, src, lut, width, rows, is555,
                           nthreads)[1]

    def convu_band(self, dst, pitch, src, lut, width, rows, is555, row0,
                   row1) -> bytes:
        """One band [row0, row1) of the same pass, called directly."""
        return self._convu("blr_test_convu_rows", dst, pitch, src, lut, width, rows,
                           is555, row0, row1)[1]

    def convu_hook(self, dst, pitch, src, lut, width, rows, is555, nthreads):
        """The pass as dll.c's blr_convertu runs it: its gate, then
        blr_conv_threads(width, rows, pitch, nthreads) threads. Returns
        (the hook's return value, the destination)."""
        return self._convu("blr_test_convu_hook", dst, pitch, src, lut, width, rows,
                           is555, nthreads, restype=ctypes.c_int)

    def conv0u(self, dst, pitch, src, prev, lut, halfw, rows, is555,
               nthreads=1) -> bytes:
        """The zoom-0 unlit conversion (0x0040F820's loops' port) through the
        pool: `rows` work rows of `halfw` pixels, row stride 2 * halfw. `prev`
        is the dword just before `src` (read by row 0). Returns the
        destination."""
        return _conv0_call(self.dll, "blr_test_conv0u", dst, pitch, src, prev, None,
                           lut, halfw, rows, is555, nthreads)

    def conv0u_band(self, dst, pitch, src, prev, lut, halfw, rows, is555, row0,
                    row1) -> bytes:
        """One band [row0, row1) of the same pass, called directly."""
        return _conv0_call(self.dll, "blr_test_conv0u_rows", dst, pitch, src, prev,
                           None, lut, halfw, rows, is555, row0, row1)

    def conv0u_hook(self, dst, pitch, src, prev, lut, halfw, rows, is555, nthreads):
        """The pass as dll.c's blr_convert0u runs it: blr_zoom0_ok, then
        blr_threads_for(4 * halfw * rows, nthreads) threads. Returns (the
        hook's return value, the destination)."""
        return _conv0_call(self.dll, "blr_test_conv0u_hook", dst, pitch, src, prev,
                           None, lut, halfw, rows, is555, nthreads,
                           restype=ctypes.c_int, with_ret=True)


    def haze(self, dst, pitch, src, lut, wave, width, rows, is555,
             nthreads=1) -> bytes:
        """The zoom 1/2 heat haze (0x004106C0's port) through the pool:
        `rows` rows of `width` pixels, row stride `width`. `src` holds the
        rows AND the slack after them that the wave offsets reach (up to 255
        dwords past the last row). Returns the destination."""
        return _haze_call(self.dll, "blr_test_haze", BlrHazeArgs, dst, pitch,
                          src, 0, lut, wave, width, rows, is555, nthreads)

    def haze_band(self, dst, pitch, src, lut, wave, width, rows, is555,
                  row0, row1) -> bytes:
        """One band [row0, row1) of the same pass, called directly."""
        return _haze_call(self.dll, "blr_test_haze_rows", BlrHazeArgs, dst,
                          pitch, src, 0, lut, wave, width, rows, is555, row0,
                          row1)

    def haze0(self, dst, pitch, src, prev, lut, wave, halfw, rows, is555,
              nthreads=1) -> bytes:
        """The zoom-0 heat haze (0x00410170's port) through the pool: `rows`
        work rows of `halfw` pixels, row stride 2 * halfw, plus the slack the
        wave offsets reach. `prev` is the dword just before `src` (row 0,
        pixel 0 reads it when its offset is 0). Returns the destination."""
        return _haze_call(self.dll, "blr_test_haze0", BlrHaze0Args, dst, pitch,
                          src, prev, lut, wave, halfw, rows, is555, nthreads)

    def haze0_band(self, dst, pitch, src, prev, lut, wave, halfw, rows, is555,
                   row0, row1) -> bytes:
        """One band [row0, row1) of the same pass, called directly."""
        return _haze_call(self.dll, "blr_test_haze0_rows", BlrHaze0Args, dst,
                          pitch, src, prev, lut, wave, halfw, rows, is555,
                          row0, row1)

    # ------------------------------------------------- the night-light stamps
    # `lm` is the light map's buffer, its bytes; the stamps' light-map pointer
    # (argument 0) is `margin` bytes into it, so a stamp may write a little
    # before or after its rows. `args` = (stride, x, y, w, h, col0, row0,
    # col1, row1), arguments 3..11; argument 2 (the work buffer) is 0.
    @staticmethod
    def _stamp_args(lm_addr, shape_addr, args):
        return BlrStampArgs(lm_addr, shape_addr, None, *args)

    def stamp(self, kind, lm, margin, shape, args) -> bytes:
        """One whole stamp (kind STAMP_Z2: 0x004073A0, STAMP_Z01: 0x00407110).
        Returns the light map's buffer."""
        l, s = _buf(lm), _buf(shape)
        a = self._stamp_args(_addr(l) + margin, _addr(s), args)
        fn = self.dll.blr_test_stamp
        fn.argtypes, fn.restype = [ctypes.POINTER(BlrStampArgs), u32], None
        fn(ctypes.byref(a), kind)
        return bytes(l)[:len(lm)]

    def stamp_bands(self, kind, lm, margin, shape, args, bands):
        """The stamp as row bands: blr_stamp*_rows for each (y0, y1) of
        `bands`, in that order. Returns (buffer, refused writes per band)."""
        l, s = _buf(lm), _buf(shape)
        a = self._stamp_args(_addr(l) + margin, _addr(s), args)
        fn = self.dll.blr_test_stamp_rows
        fn.argtypes, fn.restype = [ctypes.POINTER(BlrStampArgs), u32, i32, i32], u32
        refused = [fn(ctypes.byref(a), kind, y0, y1) for y0, y1 in bands]
        return bytes(l)[:len(lm)], refused

    def stamp_span(self, kind, args):
        """The light-map rows [first, end) the stamp's drawn rows map to, or
        None when it draws no row."""
        a = self._stamp_args(None, None, args)
        first, end = i64(), i64()
        fn = self.dll.blr_test_stamp_span
        fn.argtypes = [ctypes.POINTER(BlrStampArgs), u32, ctypes.POINTER(i64),
                       ctypes.POINTER(i64)]
        fn.restype = ctypes.c_int
        if not fn(ctypes.byref(a), kind, ctypes.byref(first), ctypes.byref(end)):
            return None
        return first.value, end.value

    def light_run(self, lm, margin, ops, nthreads, skip_sync=False):
        """One frame through the light queue (lightqueue.c): each op in order,
        ("stamp", kind, shape bytes, args) queued, ("sync", [(offset, value),
        ...]) a flush-all then those plain stores into the light map, ("late",)
        a light-map reader's entry flush, then the final flush. skip_sync
        leaves out the flush-all (a test of the test). Returns (buffer,
        (queued, sync_flushes, final_applied, late_applied), the number of
        flushes that ran on more than one thread)."""
        l = _buf(lm)
        lm_addr = _addr(l) + margin
        keep = {}
        offs, vals = [], []
        cops = (BlrTestLightOp * max(len(ops), 1))()
        for i, op in enumerate(ops):
            if op[0] == "stamp":
                _, kind, shape, args = op
                if id(shape) not in keep:
                    keep[id(shape)] = _buf(shape)
                a = self._stamp_args(lm_addr, _addr(keep[id(shape)]), args)
                cops[i] = BlrTestLightOp(kind, 0, 0, a)
            elif op[0] == "late":
                cops[i] = BlrTestLightOp(LIGHT_LATE, 0, 0, BlrStampArgs())
            else:
                stores = op[1]
                cops[i] = BlrTestLightOp(LIGHT_SYNC, len(offs), len(stores),
                                         BlrStampArgs())
                for off, val in stores:
                    offs.append(off)
                    vals.append(val)
        o = (i32 * max(len(offs), 1))(*offs)
        v = (ctypes.c_uint8 * max(len(vals), 1))(*vals)
        stats = BlrLightStats()
        fn = self.dll.blr_test_light_run
        fn.argtypes = [ctypes.POINTER(BlrTestLightOp), u32, ctypes.POINTER(i32),
                       ctypes.POINTER(ctypes.c_uint8), vp, u32, u32,
                       ctypes.POINTER(BlrLightStats)]
        fn.restype = u32
        parallel = fn(cops, len(ops), o, v, lm_addr, nthreads, int(skip_sync),
                      ctypes.byref(stats))
        return (bytes(l)[:len(lm)],
                (stats.queued, stats.sync_flushes, stats.final_applied,
                 stats.late_applied), parallel)

    def light_submit_cap0(self, kind, lm, margin, shape, args, nthreads):
        """blr_lq_submit of one stamp on a queue of capacity 0. Returns
        (buffer, the queued counter, the entries left queued)."""
        l, s = _buf(lm), _buf(shape)
        a = self._stamp_args(_addr(l) + margin, _addr(s), args)
        queued = u32()
        fn = self.dll.blr_test_lightq_submit_cap0
        fn.argtypes = [ctypes.POINTER(BlrStampArgs), u32, u32, ctypes.POINTER(u32)]
        fn.restype = u32
        left = fn(ctypes.byref(a), kind, nthreads, ctypes.byref(queued))
        return bytes(l)[:len(lm)], queued.value, left

    def light_flush(self, lm, margin, stamps, nthreads):
        """Queue `stamps` [(kind, shape bytes, args)] and flush them once
        (blr_lq_flush). Returns (buffer, the threads the flush reports)."""
        l = _buf(lm)
        keep = [_buf(shape) for _, shape, _ in stamps]
        n = max(len(stamps), 1)
        arr, kinds = (BlrStampArgs * n)(), (u32 * n)()
        for i, ((kind, _, args), s) in enumerate(zip(stamps, keep)):
            arr[i] = self._stamp_args(_addr(l) + margin, _addr(s), args)
            kinds[i] = kind
        fn = self.dll.blr_test_lightq_flush
        fn.argtypes = [ctypes.POINTER(BlrStampArgs), ctypes.POINTER(u32), u32, u32]
        fn.restype = u32
        threads = fn(arr, kinds, len(stamps), nthreads)
        assert threads != 0xFFFFFFFF, "a stamp did not fit in the queue"
        return bytes(l)[:len(lm)], threads

    def light_split(self, stamps, nbands):
        """blr_lq_split of `stamps` [(kind, args)] over their rows: the cuts
        [b0 .. b_nbands], or None when they draw no row. Reads no shape and
        no light map (both pointers are dummies)."""
        n = max(len(stamps), 1)
        arr, kinds = (BlrStampArgs * n)(), (u32 * n)()
        for i, (kind, args) in enumerate(stamps):
            arr[i] = self._stamp_args(0x10000, 0x1000, args)
            kinds[i] = kind
        b = (i32 * (nbands + 1))()
        fn = self.dll.blr_test_lightq_split
        fn.argtypes = [ctypes.POINTER(BlrStampArgs), ctypes.POINTER(u32), u32, u32,
                       ctypes.POINTER(i32)]
        fn.restype = ctypes.c_int
        if not fn(arr, kinds, len(stamps), nbands, b):
            return None
        return list(b)

    # ------------------------------------------- the zoom-2 sprite blitter
    def sprite2(self, wb, margin, calls, m1, m2):
        """blr_sprite2_draw, 0x00405B20's port, for each call in order on
        one work buffer. `wb` is the buffer's initial bytes, argument 0 is
        `margin` bytes into it; a call is (rle bytes, palette bytes, (stride,
        x, y, w, h, col0, row0, col1, row1, depth, k0)); m1 / m2 are the
        words at 0x005881CC / 0x005881CE. Returns (buffer, the value of each
        call)."""
        b = _buf(wb)
        keep = {}
        n = max(len(calls), 1)
        arr = (BlrSpriteArgs * n)()
        for i, (rle, pal, args) in enumerate(calls):
            for blob in (rle, pal):
                if id(blob) not in keep:
                    keep[id(blob)] = _buf(blob)
            stride, x, y, w, h, c0, r0, c1, r1, depth, k0 = args
            arr[i] = BlrSpriteArgs(_addr(b) + margin, _addr(keep[id(rle)]),
                                   _addr(keep[id(pal)]), stride, x, y, w, h,
                                   c0, r0, c1, r1, depth & 0xFFFFFFFF, k0)
        rets = (u32 * n)()
        fn = self.dll.blr_test_sprite2
        fn.argtypes = [ctypes.POINTER(BlrSpriteArgs), u32, u16, u16,
                       ctypes.POINTER(u32)]
        fn.restype = None
        fn(arr, len(calls), m1, m2, rets)
        return bytes(b)[:len(wb)], list(rets)[:len(calls)]

    # ------------------------------------------ the zoom 0/1 sprite blitters
    def _sprite01_run(self, name, wb, margin, calls, m1, m2, *key):
        """Shared by sprite01 / sprite01k: the calls as BlrSpriteArgs on one
        buffer, through the test export `name` (its arguments: the calls, their
        count, m1, m2, then `key` when given, then the return values)."""
        b = _buf(wb)
        keep = {}
        n = max(len(calls), 1)
        arr = (BlrSpriteArgs * n)()
        for i, (rle, pal, args) in enumerate(calls):
            for blob in (rle, pal):
                if id(blob) not in keep:
                    keep[id(blob)] = _buf(blob)
            stride, x, y, w, h, c0, r0, c1, r1, depth, k0 = args
            arr[i] = BlrSpriteArgs(_addr(b) + margin, _addr(keep[id(rle)]),
                                   _addr(keep[id(pal)]), stride, x, y, w, h,
                                   c0, r0, c1, r1, depth & 0xFFFFFFFF, k0)
        rets = (u32 * n)()
        fn = getattr(self.dll, name)
        fn.argtypes = ([ctypes.POINTER(BlrSpriteArgs), u32, u16, u16] + [u32] * len(key)
                       + [ctypes.POINTER(u32)])
        fn.restype = None
        fn(arr, len(calls), m1, m2, *(k & 0xFFFFFFFF for k in key), rets)
        return bytes(b)[:len(wb)], list(rets)[:len(calls)]

    def sprite01(self, wb, margin, calls, m1, m2):
        """blr_sprite01_draw, 0x00403F60's port, for each call in order on one
        work buffer, as `sprite2`. Returns (buffer, the value of each call)."""
        return self._sprite01_run("blr_test_sprite01", wb, margin, calls, m1, m2)

    def sprite01k(self, wb, margin, calls, m1, m2, key):
        """blr_sprite01k_draw, 0x00402880's port (keylines), as `sprite01`;
        `key` is the dword at 0x005881D4 (its low word is the keyline)."""
        return self._sprite01_run("blr_test_sprite01k", wb, margin, calls, m1, m2, key)

    def lightq_cap(self) -> int:
        """BLR_LIGHTQ_CAP, as the library was built."""
        fn = self.dll.blr_test_lightq_cap
        fn.argtypes, fn.restype = [], u32
        return fn()

    def lightq_probe(self, pushes):
        """Empty the light queue, then blr_lq_push each (lm, stride) in order
        (a tiny stamp, the lm an address only). Returns (results, n): 1 =
        queued, 0 = refused; n = stamps queued at the end."""
        reset, push, count = (self.dll.blr_test_lightq_reset,
                              self.dll.blr_test_lightq_push,
                              self.dll.blr_test_lightq_count)
        reset.argtypes, reset.restype = [], None
        push.argtypes, push.restype = [ctypes.POINTER(BlrStampArgs), u32], ctypes.c_int
        count.argtypes, count.restype = [], u32
        reset()
        out = []
        for lm, stride in pushes:
            a = BlrStampArgs(lm, 0x1000, None, stride, 0, 0, 4, 4, 0, 0, 4, 4)
            out.append(push(ctypes.byref(a), STAMP_Z01))
        n = count()
        reset()
        return out, n


def _haze_call(dll, name, argcls, dst, pitch, src, prev, lut, wave, size, rows,
               is555, *tail):
    """Shared by the haze wrappers: buffers in, destination out. `src` sits 4
    bytes into its buffer, after the dword `prev`, as in _conv0_call."""
    d, t, w = _buf(dst), _buf(lut), _buf(wave)
    s = _buf(struct.pack("<I", prev) + bytes(src))
    args = argcls(_addr(d), pitch, _addr(s) + 4, _addr(t), _addr(w), size,
                  rows, is555)
    fn = getattr(dll, name)
    fn.argtypes = [ctypes.POINTER(argcls)] + [u32] * len(tail)
    fn.restype = None
    fn(ctypes.byref(args), *tail)
    return bytes(d)[:len(dst)]


def _conv0_call(dll, name, dst, pitch, src, prev, light, lut, halfw, rows,
                is555, *tail, restype=None, with_ret=False):
    """Shared by RenderLib.conv0 / conv0_bands and the unlit conv0u wrappers
    (light None: a NULL light map): buffers in, destination out, or
    (return value, destination) with `with_ret`. `src` sits 4 bytes into its
    buffer, after the dword `prev`, because row 0 of the original reads the
    dword BEFORE the work buffer."""
    d, l, t = _buf(dst), _buf(light), _buf(lut)
    s = _buf(struct.pack("<I", prev) + bytes(src))
    args = BlrConv0Args(_addr(d), pitch, _addr(s) + 4, _addr(l), _addr(t),
                        halfw, rows, is555)
    fn = getattr(dll, name)
    fn.argtypes = [ctypes.POINTER(BlrConv0Args)] + [u32] * len(tail)
    fn.restype = restype
    ret = fn(ctypes.byref(args), *tail)
    out = bytes(d)[:len(dst)]
    return (ret, out) if with_ret else out


def build_render_lib(out_dir: Path) -> RenderLib:
    """Build the test library into `out_dir`, load it and start its pool with
    POOL_WORKERS workers. Skips (pytest) where it cannot be built."""
    if sys.platform != "win32" or ctypes.sizeof(ctypes.c_void_p) != 8:
        pytest.skip("the render test library is x64 Windows only")
    tool = _load_build_tool()
    try:
        tool.find_vcvars("x64")
    except FileNotFoundError as exc:
        pytest.skip(f"no MSVC to build the render test library: {exc}")
    lib = RenderLib(tool.build_test_lib(out_dir))
    assert lib.start_pool(POOL_WORKERS), "the render pool did not start"
    return lib
