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


class BlrLightStats(ctypes.Structure):
    _fields_ = [("queued", u32), ("sync_flushes", u32), ("final_applied", u32),
                ("late_applied", u32)]


class BlrTestLightOp(ctypes.Structure):
    """test_api.c's light-queue op: 0 / 1 a stamp of that kind (a), 2 a sync
    point followed by the stores [first, first + count), 3 a light-map
    reader's entry flush (blr_lq_late)."""
    _fields_ = [("op", u32), ("first", u32), ("count", u32), ("a", BlrStampArgs)]


STAMP_Z2, STAMP_Z01, LIGHT_SYNC, LIGHT_LATE = 0, 1, 2, 3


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

    def _batch_args(self, dsts, dstride, calls, table_low16):
        d = [_buf(x) for x in dsts]
        keep = {}                       # one ctypes buffer per distinct input
        def share(b, aligned=False):
            if b is None:
                return None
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
                is555, *tail):
    """Shared by RenderLib.conv0 / conv0_bands: buffers in, destination out.
    `src` sits 4 bytes into its buffer, after the dword `prev`, because row 0
    of the original reads the dword BEFORE the work buffer."""
    d, l, t = _buf(dst), _buf(light), _buf(lut)
    s = _buf(struct.pack("<I", prev) + bytes(src))
    args = BlrConv0Args(_addr(d), pitch, _addr(s) + 4, _addr(l), _addr(t),
                        halfw, rows, is555)
    fn = getattr(dll, name)
    fn.argtypes = [ctypes.POINTER(BlrConv0Args)] + [u32] * len(tail)
    fn.restype = None
    fn(ctypes.byref(args), *tail)
    return bytes(d)[:len(dst)]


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
