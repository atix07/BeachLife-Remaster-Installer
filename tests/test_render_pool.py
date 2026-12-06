"""The fast-render worker pool splits each pass into row bands without
changing one output byte.

`native/render/pool.c` runs band i of n (rows `rows*i/n .. rows*(i+1)/n`) on
worker i, band 0 on the calling thread. The test library's `blr_test_bg` /
`blr_test_conv` run through it; the session fixture (`conftest.py`) starts
it with `render_lib.POOL_WORKERS` (7) workers, so 8 threads is the most a
call gets.

Most tests compare multi-threaded output with single-threaded output of the
same C (whose equivalence with the 2002 x86 is `test_render_kernels.py`'s
job); the stale-pixel tests also run the original in the emulator, because
the band seams are exactly where a wrong carried pixel would show.

docs/superpowers/specs/2026-12-06-fast-render-design.md, "Threads".
"""
import ctypes
import os
import random
import struct

import pytest

from emu import Emu
from paths import PRISTINE_EXE, have_game
from render_lib import POOL_WORKERS
from test_render_kernels import FILL, HEAP, _bg_both, _colours, _diff, _src_pixels

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")


@pytest.fixture(scope="module")
def pristine():
    return PRISTINE_EXE.read_bytes()


def _rand_colours(rng):
    return (rng.getrandbits(16), rng.getrandbits(16), rng.getrandbits(32),
            rng.getrandbits(16), rng.getrandbits(16))


# ---------------------------------------------------------------- background
def _bg_inputs(seed, sw, sh, modes=range(5), special=0.1):
    rng = random.Random(seed)
    src = _src_pixels(rng, sw * sh, special)
    tbl = bytes(rng.choice(modes) for _ in range(sw * sh))
    return src, tbl, _rand_colours(rng)


def _bg_run(lib, sw, sh, src, tbl, colours, nthreads, *, sx=0, sy=0, dx=0,
            dy=0, w=None, h=None):
    """The C background copy of the whole sw x sh source at `nthreads`; the
    destination is half-size plus a margin, pre-filled with FILL."""
    w = sw - sx if w is None else w
    h = sh - sy if h is None else h
    dstride = sw // 2 + 3
    dst0 = bytes([FILL]) * (4 * dstride * (sh // 2 + 2))
    out = lib.bg(src, sw, dst0, dstride, sx, sy, dx, dy, w, h, tbl, colours,
                 nthreads)
    return out, dst0


def test_pool_started(render_lib):
    assert render_lib.pool_workers() == POOL_WORKERS


@pytest.mark.parametrize("nthreads", [1, 2, 3, 8])
def test_bg_threads_match_single(render_lib, nthreads):
    sw, sh = 96, 70
    src, tbl, colours = _bg_inputs(11, sw, sh)
    one, dst0 = _bg_run(render_lib, sw, sh, src, tbl, colours, 1, sx=1, sy=1, dx=3, dy=1)
    assert one != dst0, "nothing written: a vacuous test"
    got, _ = _bg_run(render_lib, sw, sh, src, tbl, colours, nthreads, sx=1, sy=1, dx=3, dy=1)
    assert got == one, _diff(one, got)


@pytest.mark.parametrize("nthreads", [1, 2, 3, 8])
def test_bg_plain_threads_match_single(render_lib, nthreads):
    sw, sh = 96, 70
    src, _, colours = _bg_inputs(12, sw, sh)
    one, dst0 = _bg_run(render_lib, sw, sh, src, None, colours, 1)
    assert one != dst0, "nothing written: a vacuous test"
    got, _ = _bg_run(render_lib, sw, sh, src, None, colours, nthreads)
    assert got == one, _diff(one, got)


@needs_game
def test_bg_stale_value_crosses_bands(pristine, render_lib):
    """Every mode above 4 except ONE mode-1 pixel in the first row: that
    pixel's value is the carried pixel of every later band's start, however
    far back it lies."""
    sw, sh, dstride = 48, 20, 30
    rng = random.Random(13)
    emu = Emu(pristine, heap_size=HEAP)
    colours = _colours(emu, rng)
    src = bytearray(_src_pixels(rng, sw * sh))
    tbl = bytearray(rng.randrange(5, 256) for _ in range(sw * sh))
    tbl[6] = 1                                          # row 0, x = 6
    src[24:28] = struct.pack("<I", struct.unpack("<I", src[24:28])[0] & ~0x10000)
    src, tbl = bytes(src), bytes(tbl)
    results = {}
    for n in (1, 8):
        want, got, dst0 = _bg_both(emu, render_lib, colours, src, sw, dstride * 12,
                                   dstride, 0, 0, 0, 0, sw, sh, tbl, n)
        assert want != dst0, "the original wrote nothing: a vacuous test"
        assert got == want, f"{n} threads: " + _diff(want, got)
        results[n] = got
    assert results[1] == results[8]


# The stale-pixel walk-back, pinned (blr_bg_stale_before): dense low modes, a
# 40% 0x10000 rate, and whole output rows with no qualifying pixel (not
# 0x10000, mode <= 4) right before band starts. With 19 output rows the band
# starts are: 2 threads 9; 3: 6, 12; 4: 4, 9, 14; 7: 2, 5, 8, 10, 13, 16;
# 8: 2, 4, 7, 9, 11, 14, 16. Rows 0-1 empty: the band at row 2 walks past row
# 0 to the dstride fallback. Rows 5-7 empty: the bands at 7 and 8 walk back
# across them into row 4. Every row's first pixel writes the carried value
# (unflagged, mode > 4); every row's LAST pixel is 0x10000 with a low mode, so
# a walk that ignored the flag would stop there, and a forward scan would find
# a different pixel than the descending one.
STALE_EMPTY_ROWS = {0, 1, 5, 6, 7}


def _stale_pin_inputs(rng, sw, sh, sx, sy, w, rows):
    src = [(rng.getrandbits(32) & ~0x10000) | (0x10000 if rng.random() < 0.4 else 0)
           for _ in range(sw * sh)]
    tbl = [rng.randrange(8) for _ in range(sw * sh)]
    last = (w - 1) & ~1
    for r in range(rows):
        base = (sy + 2 * r) * sw + sx
        src[base] &= ~0x10000
        tbl[base] = rng.randrange(5, 8)
        src[base + last] |= 0x10000
        tbl[base + last] = rng.randrange(5)
        if r in STALE_EMPTY_ROWS:
            for x in range(0, w, 2):
                i = base + x
                if not src[i] & 0x10000 and tbl[i] <= 4:
                    if rng.random() < 0.5:
                        src[i] |= 0x10000
                    else:
                        tbl[i] = rng.randrange(5, 8)
        else:
            qualifying = [x for x in range(0, w, 2)
                          if not src[base + x] & 0x10000 and tbl[base + x] <= 4]
            assert len(qualifying) >= 2, "a row with too few qualifying pixels"
    return struct.pack(f"<{len(src)}I", *src), bytes(tbl)


@needs_game
@pytest.mark.parametrize("nthreads", [2, 3, 4, 7, 8])
def test_bg_stale_before_pinned(pristine, render_lib, nthreads):
    sw, sh, sx, sy, w, h, dstride = 48, 40, 1, 1, 45, 39, 30
    rows = h >> 1
    rng = random.Random(14)
    emu = Emu(pristine, heap_size=HEAP)
    colours = _colours(emu, rng)
    src, tbl = _stale_pin_inputs(rng, sw, sh, sx, sy, w, rows)
    want, got, dst0 = _bg_both(emu, render_lib, colours, src, sw, dstride * (rows + 2),
                               dstride, sx, sy, 2, 2, w, h, tbl, nthreads)
    assert want != dst0, "the original wrote nothing: a vacuous test"
    assert got == want, _diff(want, got)


# ---------------------------------------------------------------- conversion
def _conv_inputs(seed, width, rows):
    rng = random.Random(seed)
    n = width * rows
    src = struct.pack(f"<{n}I", *(rng.getrandbits(32) for _ in range(n)))
    light = bytes(rng.randrange(256) for _ in range(n))
    lut = struct.pack("<32768H", *(rng.getrandbits(16) for _ in range(32768)))
    return src, light, lut


def _conv_run(lib, width, rows, inputs, is555, nthreads):
    pitch = 2 * width + 6
    dst0 = bytes([FILL]) * (pitch * rows + 8)
    src, light, lut = inputs
    return lib.conv(dst0, pitch, src, light, lut, width, rows, is555, nthreads), dst0


@pytest.mark.parametrize("nthreads", [1, 2, 3, 8])
@pytest.mark.parametrize("is555", [0, 1], ids=["565", "555"])
def test_conv_threads_match_single(render_lib, is555, nthreads):
    width, rows = 64, 37
    inputs = _conv_inputs(15 + is555, width, rows)
    one, dst0 = _conv_run(render_lib, width, rows, inputs, is555, 1)
    assert one != dst0, "nothing written: a vacuous test"
    got, _ = _conv_run(render_lib, width, rows, inputs, is555, nthreads)
    assert got == one, _diff(one, got, 2)


# ------------------------------------------------------------ odd shapes
def test_rows_fewer_than_threads(render_lib):
    # background: h = 6 source rows -> 3 output rows
    sw, sh = 40, 6
    src, tbl, colours = _bg_inputs(17, sw, sh, modes=range(8))
    one, dst0 = _bg_run(render_lib, sw, sh, src, tbl, colours, 1)
    assert one != dst0
    got, _ = _bg_run(render_lib, sw, sh, src, tbl, colours, 8)
    assert got == one, _diff(one, got)
    # conversion: 3 rows
    inputs = _conv_inputs(18, 32, 3)
    one, dst0 = _conv_run(render_lib, 32, 3, inputs, 0, 1)
    assert one != dst0
    got, _ = _conv_run(render_lib, 32, 3, inputs, 0, 8)
    assert got == one, _diff(one, got, 2)


def test_zero_rows(render_lib):
    """h = 1 (no output rows) and a zero-row conversion: nothing written,
    no band runs."""
    sw, sh = 40, 6
    src, tbl, colours = _bg_inputs(19, sw, sh)
    got, dst0 = _bg_run(render_lib, sw, sh, src, tbl, colours, 8, h=1)
    assert got == dst0
    inputs = _conv_inputs(20, 32, 3)
    pitch = 70
    dst0 = bytes([FILL]) * (pitch * 3)
    got = render_lib.conv(dst0, pitch, *inputs, 32, 0, 0, 8)
    assert got == dst0
    hits, tids, _ = render_lib.pool_trace(0, 8, buffer_rows=16)
    assert hits == [0] * 16 and tids == [0] * 16
    # the same buffers do record a one-row job: the check above can fail
    hits, _, _ = render_lib.pool_trace(1, 8, buffer_rows=16)
    assert hits == [1] + [0] * 15


def test_pool_handles_changing_sizes(render_lib):
    """Alternating sizes on the same pool, as a resolution switch does:
    nothing may be cached between calls."""
    shapes = [(64, 40), (96, 60)]
    bg = {s: _bg_inputs(21 + i, 2 * s[0], 2 * s[1]) for i, s in enumerate(shapes)}
    conv = {s: _conv_inputs(23 + i, *s) for i, s in enumerate(shapes)}
    want_bg = {s: _bg_run(render_lib, 2 * s[0], 2 * s[1], *bg[s], 1)[0] for s in shapes}
    want_conv = {s: _conv_run(render_lib, *s, conv[s], 0, 1)[0] for s in shapes}
    for _ in range(3):
        for s in shapes:
            got = _bg_run(render_lib, 2 * s[0], 2 * s[1], *bg[s], 8)[0]
            assert got == want_bg[s], f"{s}: " + _diff(want_bg[s], got)
            got = _conv_run(render_lib, *s, conv[s], 0, 8)[0]
            assert got == want_conv[s], f"{s}: " + _diff(want_conv[s], got, 2)


# ------------------------------------------------------------- the pool
_k32 = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None


def _expected_threads(rows, nthreads, workers):
    return min(max(nthreads, 1), workers + 1, rows)


@pytest.mark.parametrize("rows", [1, 3, 8, 100])
@pytest.mark.parametrize("nthreads", [0, 1, 2, 8, 9, 64])
def test_pool_runs_each_row_once(render_lib, rows, nthreads):
    """Each row runs exactly once; band 0 runs on the calling thread, and each
    other band on its own worker; the thread count is capped by the pool's
    size and the row count."""
    hits, tids, _ = render_lib.pool_trace(rows, nthreads)
    assert hits == [1] * rows
    assert tids[0] == _k32.GetCurrentThreadId()
    assert len(set(tids)) == _expected_threads(rows, nthreads, POOL_WORKERS)


def test_pool_stress(render_lib):
    """Thousands of back-to-back runs with the row and thread counts changing
    every time (some threads idle in one run and busy in the next): every
    row of every run ran exactly once."""
    assert render_lib.pool_stress(20000) == 0


@pytest.mark.parametrize("workers", [0, 1, 3])
def test_pool_worker_counts(render_lib, workers):
    """The pool restarted at 0, 1 and 3 workers: still identical to single-
    threaded at a requested 8 threads (the spec's 0 / 1 / 3 / 7)."""
    sw, sh = 96, 70
    src, tbl, colours = _bg_inputs(25, sw, sh, modes=range(8))
    inputs = _conv_inputs(26, 64, 37)
    want_bg = _bg_run(render_lib, sw, sh, src, tbl, colours, 1)[0]
    want_conv = _conv_run(render_lib, 64, 37, inputs, 0, 1)[0]
    try:
        assert render_lib.start_pool(workers)
        assert render_lib.pool_workers() == workers
        _, tids, _ = render_lib.pool_trace(16, 8)
        assert len(set(tids)) == workers + 1
        assert _bg_run(render_lib, sw, sh, src, tbl, colours, 8)[0] == want_bg
        assert _conv_run(render_lib, 64, 37, inputs, 0, 8)[0] == want_conv
    finally:
        assert render_lib.start_pool(POOL_WORKERS)
    assert render_lib.pool_workers() == POOL_WORKERS


# ------------------------------------------------------------- affinity
def _thread_affinity_api():
    _k32.GetCurrentThread.restype = ctypes.c_void_p
    _k32.SetThreadAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    _k32.SetThreadAffinityMask.restype = ctypes.c_size_t
    _k32.GetCurrentProcess.restype = ctypes.c_void_p
    _k32.GetProcessAffinityMask.argtypes = [ctypes.c_void_p,
                                            ctypes.POINTER(ctypes.c_size_t),
                                            ctypes.POINTER(ctypes.c_size_t)]
    _k32.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]


def _process_mask():
    proc, sysm = ctypes.c_size_t(), ctypes.c_size_t()
    assert _k32.GetProcessAffinityMask(_k32.GetCurrentProcess(),
                                       ctypes.byref(proc), ctypes.byref(sysm))
    return proc.value


def _bits(mask):
    return [i for i in range(mask.bit_length()) if mask >> i & 1]


def _pinned_trace(render_lib, main_cpu=None):
    """set_affinity(main_cpu) -- or, with None, pin_main(), blr_init's call
    -- then trace a full-width job; restores the calling (Python) thread's
    affinity afterwards. The workers stay pinned until the caller restarts
    the pool."""
    thread = _k32.GetCurrentThread()
    old = _k32.SetThreadAffinityMask(thread, _process_mask())
    assert old, ctypes.get_last_error()
    try:
        if main_cpu is None:
            render_lib.pin_main()
        else:
            render_lib.set_affinity(main_cpu)
        return render_lib.pool_trace(POOL_WORKERS + 1, POOL_WORKERS + 1)
    finally:
        _k32.SetThreadAffinityMask(thread, old)


def _sibling_mask(cpu):
    """The other logical CPUs sharing cpu's physical core (0 without SMT)."""
    class Info(ctypes.Structure):
        _fields_ = [("mask", ctypes.c_size_t), ("rel", ctypes.c_int),
                    ("pad", ctypes.c_ubyte * 16)]
    n = ctypes.c_uint32(0)
    _k32.GetLogicalProcessorInformation(None, ctypes.byref(n))
    count = n.value // ctypes.sizeof(Info)
    buf = (Info * count)()
    assert _k32.GetLogicalProcessorInformation(buf, ctypes.byref(n))
    for e in buf:
        if e.rel == 0 and e.mask >> cpu & 1:        # RelationProcessorCore
            return e.mask & ~(1 << cpu)
    return 0


def _want_worker_mask(main_cpu):
    """pool.c's rule for the workers' mask, from the process's mask now: its
    CPUs minus main_cpu, and minus main_cpu's SMT sibling(s) only when at
    least 2 CPUs remain after that."""
    proc = _process_mask()
    others = proc & ~(1 << main_cpu)
    without_sib = others & ~(_sibling_mask(main_cpu) & proc)
    if bin(without_sib).count("1") >= 2:
        others = without_sib
    return others or 1 << main_cpu


def _worker_masks(tids):
    """Each worker thread's affinity mask, read back by setting it to the
    process mask (SetThreadAffinityMask returns the previous one)."""
    _k32.OpenThread.restype = ctypes.c_void_p
    _k32.OpenThread.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    _k32.CloseHandle.argtypes = [ctypes.c_void_p]
    out = []
    for tid in tids:
        h = _k32.OpenThread(0x60, 0, tid)           # SET/QUERY_INFORMATION
        assert h, ctypes.get_last_error()
        try:
            old = _k32.SetThreadAffinityMask(h, _process_mask())
            assert old, ctypes.get_last_error()
            out.append(old)
        finally:
            _k32.CloseHandle(h)
    return out


def test_affinity_workers_share_one_mask(render_lib):
    """The caller on main_cpu; every worker gets the SAME multi-CPU mask (a
    worker pinned to one CPU stalls every pass whenever another thread holds
    it): the process's CPUs minus main_cpu and its SMT sibling(s)."""
    _thread_affinity_api()
    proc = _process_mask()
    cpus = _bits(proc)
    if len(cpus) < 3:
        pytest.skip("needs 3 CPUs")
    main_cpu = cpus[-1]
    try:
        hits, tids, ran_on = _pinned_trace(render_lib, main_cpu)
        assert hits == [1] * (POOL_WORKERS + 1)
        assert ran_on[0] == main_cpu
        masks = _worker_masks(tids[1:])
        assert len(set(masks)) == 1, [hex(m) for m in masks]
        assert masks[0] == _want_worker_mask(main_cpu), hex(masks[0])
        assert not masks[0] >> main_cpu & 1
        assert bin(masks[0]).count("1") > 1
    finally:
        assert render_lib.start_pool(POOL_WORKERS)


def _allowed_sets():
    """Process masks to restrict the test to, by name: the first 2 and the
    first 3 CPUs, and (with SMT) CPU 0 with its sibling plus one or two
    other CPUs -- the case where dropping the sibling would leave a single
    CPU for every worker."""
    cpus = _bits(_process_mask())
    sets = {"first2": cpus[:2], "first3": cpus[:3]}
    sib = _bits(_sibling_mask(cpus[0]) & _process_mask()) if cpus else []
    rest = [c for c in cpus[1:] if c not in sib]
    if sib and len(rest) >= 2:
        sets["main-sib-1"] = sorted([cpus[0], sib[0], rest[0]])
        sets["main-sib-2"] = sorted([cpus[0], sib[0], rest[0], rest[1]])
    return sets


@pytest.mark.parametrize("which", ["first2", "first3", "main-sib-1", "main-sib-2"])
def test_affinity_too_few_cpus(render_lib, which):
    """Few CPUs (the process limited to 2, 3 or 4): the caller on main_cpu,
    every worker gets the same mask of the other CPUs (minus main_cpu's SMT
    sibling only when at least 2 CPUs are left) and never main_cpu. With 3
    CPUs that include main_cpu's sibling, the workers keep the sibling: two
    CPUs, not one."""
    _thread_affinity_api()
    proc = _k32.GetCurrentProcess()
    old = _process_mask()
    allowed = _allowed_sets().get(which)
    if not allowed or len(allowed) < 2:
        pytest.skip(f"{which}: not on this machine's CPUs")
    try:
        assert _k32.SetProcessAffinityMask(proc, sum(1 << c for c in allowed))
        hits, tids, ran_on = _pinned_trace(render_lib, allowed[0])
        assert hits == [1] * (POOL_WORKERS + 1)
        assert ran_on[0] == allowed[0]
        assert set(ran_on[1:]) <= set(allowed[1:]), ran_on
        masks = _worker_masks(tids[1:])
        want = _want_worker_mask(allowed[0])
        assert set(masks) == {want}, [hex(m) for m in masks]
        if which == "main-sib-1":
            assert bin(want).count("1") == 2
    finally:
        _k32.SetProcessAffinityMask(proc, old)
        assert render_lib.start_pool(POOL_WORKERS)


def test_affinity_without_cpu_0(render_lib):
    """A process whose mask leaves out CPU 0 (Process Lasso, `start
    /affinity`): blr_init's pin_main puts the caller on the mask's lowest CPU
    and the workers on the rest, and Threads=auto counts the mask's CPUs."""
    _thread_affinity_api()
    proc = _k32.GetCurrentProcess()
    old = _process_mask()
    cpus = _bits(old)
    if len(cpus) < 4 or cpus[0] != 0:
        pytest.skip("needs CPU 0 and 3 more")
    allowed = cpus[1:4]
    try:
        assert _k32.SetProcessAffinityMask(proc, sum(1 << c for c in allowed))
        assert render_lib.pool_cpus() == 3
        hits, tids, ran_on = _pinned_trace(render_lib)
        assert hits == [1] * (POOL_WORKERS + 1)
        assert ran_on[0] == allowed[0]
        masks = _worker_masks(tids[1:])
        assert set(masks) == {_want_worker_mask(allowed[0])}, [hex(m) for m in masks]
        assert not masks[0] >> allowed[0] & 1
    finally:
        _k32.SetProcessAffinityMask(proc, old)
        assert render_lib.start_pool(POOL_WORKERS)
    assert render_lib.pool_cpus() == len(cpus)
