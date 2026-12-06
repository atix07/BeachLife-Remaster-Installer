"""--fast-render: the exe loads BeachLifeRender.dll at startup and routes its
hot software-render passes through it, falling back to its own code.

- a new section, .fastr: a copy of the import directory plus a second
  KERNEL32.dll descriptor (LoadLibraryA, GetProcAddress, GetCurrentThread,
  SetThreadAffinityMask), whose IAT lives in .rdata's tail padding inside a
  grown data directory 12 (patch_beachlife.py says why: measured with the
  real loader, test_windows_resolves_the_new_imports); the loader stub; the
  thunks. Hooks and status live in .data's zero-filled tail;
- 0x004A09F1 (WinMain: call App::App) -> the loader stub, which loads the DLL,
  calls blr_init(BLR_ABI = 4, &FAST_HOOK_BG, &FAST_HOOK_FLUSH, FAST_MORE,
  FAST_NIGHT) and records FAST_STATUS;
- 0x0040C503 (call 0x00401350, the zoom-2 background copy) and 0x0040C533
  (call 0x00401550, the zoom 0/1 copy) -> thunks that jump to their hook
  (which queues the call), or to the original when there is none;
- 0x0040FBD1 (the conversion pass's loops) -> a thunk that calls the hook and
  resumes at 0x0040FDA0, or replays the replaced instructions;
- 0x0040FE83 (the zoom-0 lit conversion), 0x00410753 (the zoom 1/2 heat
  haze) and 0x00410206 (the zoom-0 haze) -> thunks that call their hook,
  which returns 1 (handled: resume at the loops' closing rdtsc) or 0 (a
  precondition failed: the replaced instructions are replayed with every
  register as it was, exactly as with no hook);
- 0x0041B319 (the background tile loop's only exit) -> a thunk that calls the
  flush hook (which runs the queue), if any, with every register and the
  flags kept, then replays the replaced lea/push and resumes at 0x0041B31E;
- interface version 4, the night lights: the four calls of the light-map
  stamps (0x0041E47C and 0x0045FD7A call 0x004073A0, 0x0041E4B0 and
  0x0045FDA9 call 0x00407110) -> thunks that jump to their hook (which queues
  the stamp), or to the original; the calls before the light map's two
  order-dependent writers (0x0040895E -> 0x004087B0, 0x0045F69A -> 0x00408CE0)
  and the world draw's last call (0x0043C9D2 -> 0x0043A160) -> thunks that
  call the light sync / end-of-frame flush, if any, with every register and
  the flags kept, then jump to the original target.

docs/superpowers/specs/2026-12-06-fast-render-design.md, "Hooks", "Phase 2:
batching the background tiles" and "Phase 3".
"""
import random
import shutil
import struct
import subprocess
import sys

import pytest

from emu import SENTINEL, STACK_TOP, Emu
from paths import GAME_ROOT, PRISTINE_EXE, ROOT, have_game

import patch_beachlife as pb
from test_pe_section import _image_loads
from test_render_kernels import (CONV_END, CONV_LOOPS, DSTRIDE, FILL, SH, SW,
                                 _colours, _src_pixels)
from test_wide_zoom import SHIPPING_ARGV

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")
pytestmark = needs_game

# every other flag the installer ships (installer/installer/steps.py)
FULL_ARGV = [*SHIPPING_ARGV, "--wide-zoom", "--hud-scale"]

LOADER_SITE, APP_CTOR, LOADER_RET = 0x004A09F1, 0x004E2530, 0x004A09F6
BG_SITE, BG_COPY, BG_RET = 0x0040C503, 0x00401350, 0x0040C508
FLUSH_SITE, FLUSH_RESUME = 0x0041B319, 0x0041B31E
TILE_LOOP_FN, TILE_LOOP_END = 0x0041B1B0, 0x0041B351   # 0x0041B1B0 .. its ret + 1
DLL_PATH = ROOT / "assets" / "render" / "BeachLifeRender.dll"
FAKE_INIT = SENTINEL + 0x800            # a hooked address in the sentinel page
PSEUDO_THREAD = 0xFFFFFFFE              # GetCurrentThread()'s pseudo-handle
SENT_BG, SENT_CONV, SENT_FLUSH = 0xB1A00001, 0xB1A00002, 0xB1A00003
SENT_MORE = (0xB1A00004, 0xB1A00005, 0xB1A00006, 0xB1A00007)
FAKE_FLUSH = SENTINEL + 0x900           # the flush hook, in the sentinel page

# interface version 3
BG1_SITE, BG1_COPY, BG1_RET = 0x0040C533, 0x00401550, 0x0040C538
# the three conversions: (site, its replaced bytes, the 555 loop it falls
# through to, the 565 loop its jne takes, the loops' closing rdtsc)
V3 = {
    "conv0": (0x0040FE83, "837e44010f853a010000", 0x0040FE8D, 0x0040FFC7, 0x004100FF),
    "haze": (0x00410753, "837e4401894df80f85e2000000", 0x00410760, 0x00410842,
             0x0041091F),
    "haze0": (0x00410206, "837e44010f852e010000", 0x00410210, 0x0041033E, 0x0041046D),
}
V3_KINDS = list(V3)
# interface version 4, the night lights: (site, its pristine call, the
# call's target), read from the pristine exe (task 18's verified call scan:
# no other reference to any of the five targets, no jump, no pointer)
STAMP2, STAMP01 = 0x004073A0, 0x00407110
NIGHT = {
    "stamp2_light": (0x0041E47C, "e81f8ffeff", STAMP2),     # light callback 0x0041E2E0
    "stamp2_bld": (0x0045FD7A, "e82176faff", STAMP2),       # building Draw 0x0045F6E0
    "stamp01_light": (0x0041E4B0, "e85b8cfeff", STAMP01),
    "stamp01_bld": (0x0045FDA9, "e86273faff", STAMP01),
    "sync_sprite": (0x0040895E, "e84dfeffff", 0x004087B0),  # flagged sprites: 2 / 4
    "sync_bld": (0x0045F69A, "e84196faff", 0x00408CE0),     # buildings: 0 under a mask
    "light_end": (0x0043C9D2, "e889d7ffff", 0x0043A160),    # the world draw's last call
}
NIGHT_KINDS = list(NIGHT)
STAMP_KINDS = [k for k in NIGHT_KINDS if k.startswith("stamp")]
LIGHT_KINDS = ["sync_sprite", "sync_bld", "light_end"]
KINDS = ["loader", "bg", "conv", "flush", "bg1", *V3_KINDS, *NIGHT_KINDS]
# each night site's slot, and its thunk's offset in .fastr (the two calls of
# one stamp share a thunk)
NIGHT_SLOT = {"stamp2_light": "FAST_HOOK_STAMP2", "stamp2_bld": "FAST_HOOK_STAMP2",
              "stamp01_light": "FAST_HOOK_STAMP01", "stamp01_bld": "FAST_HOOK_STAMP01",
              "sync_sprite": "FAST_HOOK_LIGHT_SYNC", "sync_bld": "FAST_HOOK_LIGHT_SYNC",
              "light_end": "FAST_HOOK_LIGHT_END"}
NIGHT_OFF = {"stamp2_light": "FAST_STAMP2_OFF", "stamp2_bld": "FAST_STAMP2_OFF",
             "stamp01_light": "FAST_STAMP01_OFF", "stamp01_bld": "FAST_STAMP01_OFF",
             "sync_sprite": "FAST_SYNC_SPRITE_OFF", "sync_bld": "FAST_SYNC_BLD_OFF",
             "light_end": "FAST_LIGHT_END_OFF"}
SENT_NIGHT = (0xB1A00008, 0xB1A00009, 0xB1A0000A, 0xB1A0000B)
V3_SLOT = {"conv0": "FAST_HOOK_CONV0", "haze": "FAST_HOOK_HAZE",
           "haze0": "FAST_HOOK_HAZE0"}
V3_OFF = {"conv0": "FAST_CONV0_OFF", "haze": "FAST_HAZE_OFF",
          "haze0": "FAST_HAZE0_OFF"}


def build(tmp_path, argv):
    dst = tmp_path / "BeachLife.exe"
    old = sys.argv
    sys.argv = ["patch_beachlife.py", "--src", str(PRISTINE_EXE), "--dst", str(dst),
                *argv]
    try:
        assert pb.main() == 0
    finally:
        sys.argv = old
    return dst.read_bytes()


@pytest.fixture(scope="module")
def pristine():
    return PRISTINE_EXE.read_bytes()


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    """Every other shipped flag, without --fast-render."""
    return build(tmp_path_factory.mktemp("full"), FULL_ARGV)


@pytest.fixture(scope="module")
def fast(pristine):
    data = bytearray(pristine)
    pb.apply_fast_render(data)
    return bytes(data)


@pytest.fixture(scope="module")
def full_fast(tmp_path_factory):
    """What the installer will ship: every flag, --fast-render included."""
    return build(tmp_path_factory.mktemp("full_fast"), [*FULL_ARGV, "--fast-render"])


def _u32(emu, va):
    return emu.r32(va) & 0xFFFFFFFF


def _cstr(emu, va):
    return emu.read(va, 64).split(b"\0")[0]


def _section(data, name):
    return pb._find_section(bytearray(data), name)


# ---------------------------------------------------------------- the sites
def test_sites_hold_pristine_bytes_and_are_unclaimed(pristine, full):
    assert [k for _, _, k in pb.FAST_SITES] == KINDS
    want = {0x0A09F1: "e83a1b0400", 0x00C503: "e8484effff",
            0x00FBD1: "837e44010f85e5000000", 0x01B319: "8d4c243851",
            0x00C533: "e81850ffff"}
    want.update({site - 0x400000: orig for site, orig, *_ in V3.values()})
    want.update({site - 0x400000: orig for site, orig, _ in NIGHT.values()})
    assert {o: b.hex() for o, b, _ in pb.FAST_SITES} == want
    # each night site is a call of its target (rel32 from the next instruction)
    for site, orig, target in NIGHT.values():
        b = bytes.fromhex(orig)
        assert b[0] == 0xE8 and site + 5 + struct.unpack("<i", b[1:])[0] == target
    # every conversion's loops end at an rdtsc, the thunk's resume point
    assert pb.FAST_RESUMES == [(CONV_END, "conv"),
                               *((V3[k][4], k) for k in V3_KINDS)]
    for img in (pristine, full):
        for off, orig, _ in pb.FAST_SITES:
            assert img[off:off + len(orig)] == orig, hex(off)
        for va, _ in pb.FAST_RESUMES:
            assert img[va - 0x400000:][:2] == b"\x0f\x31", hex(va)    # rdtsc


@pytest.mark.parametrize("site", range(len(KINDS)), ids=KINDS)
def test_refuses_a_wrong_site(pristine, site):
    data = bytearray(pristine)
    off, orig, _ = pb.FAST_SITES[site]
    data[off + len(orig) - 1] ^= 0xFF
    before = bytes(data)
    with pytest.raises(ValueError):
        pb.apply_fast_render(data)
    assert bytes(data) == before


@pytest.mark.parametrize("kind", ["conv", *V3_KINDS])
def test_refuses_a_wrong_resume_point(pristine, kind):
    """The thunks jump to the loops' closing rdtsc: a build where it is not
    there is refused, writing nothing."""
    data = bytearray(pristine)
    va = dict((k, v) for v, k in pb.FAST_RESUMES)[kind]
    data[va - 0x400000 + 1] ^= 0xFF
    before = bytes(data)
    with pytest.raises(ValueError):
        pb.apply_fast_render(data)
    assert bytes(data) == before


def test_refuses_a_second_application(fast):
    data = bytearray(fast)
    with pytest.raises(ValueError):
        pb.apply_fast_render(data)
    assert bytes(data) == fast


def _rdata_header(data):
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    for i in range(struct.unpack_from("<H", data, pe + 6)[0]):
        o = pe + 24 + optsz + i * 40
        if data[o:o + 8].rstrip(b"\0") == b".rdata":
            return o
    raise AssertionError("no .rdata")


def test_iat_sits_on_a_mapped_rdata_page(pristine):
    """The IAT is in .rdata's file-backed tail, and on the page that its
    VirtualSize's end maps: the loader maps only up to align_up(VirtualSize,
    0x1000), whatever SizeOfRawData says."""
    o = _rdata_header(pristine)
    vs, rva = struct.unpack_from("<2I", pristine, o + 8)
    end = (0x400000 + rva + vs + 0xFFF) & ~0xFFF
    assert pb.FAST_IAT_VA + pb.FAST_IAT_SIZE <= end


def test_refuses_an_iat_past_the_mapped_rdata(pristine):
    """A .rdata whose VirtualSize ends a page before the IAT: its raw tail
    still covers the slot, but the loader would not map it. Refused, writing
    nothing."""
    data = bytearray(pristine)
    o = _rdata_header(data)
    rva = struct.unpack_from("<I", data, o + 12)[0]
    vs = (pb.FAST_IAT_VA & ~0xFFF) - 0x400000 - rva       # ends at the IAT's page
    struct.pack_into("<I", data, o + 8, vs)
    tail = pb.rdata_tail_padding(data)
    assert tail[1] <= pb.FAST_IAT_VA and \
        pb.FAST_IAT_VA + pb.FAST_IAT_SIZE <= tail[1] + tail[2], \
        "the tail check alone would accept it: a vacuous test"
    before = bytes(data)
    with pytest.raises(ValueError, match="mapped"):
        pb.apply_fast_render(data)
    assert bytes(data) == before


def test_state_block_is_free(pristine, full):
    data = bytearray(pristine)
    tail_va, tail_len = pb.data_tail_padding(data)
    lo, hi = pb.FAST_STATE_VA, pb.FAST_STATE_VA + 0x40
    assert tail_va <= lo and hi <= tail_va + tail_len
    assert pb.wide_state_va(data) + pb.ST_SIZE <= lo
    assert hi <= pb.RADAR_TIER_STATE
    assert (pb.FAST_HOOK_BG, pb.FAST_HOOK_CONV, pb.FAST_STATUS,
            pb.FAST_HOOK_FLUSH) == (lo + 0x18, lo + 0x1C, lo + 0x20, lo + 0x24)
    # interface version 3: more_out is the block's head, four slots
    assert (pb.FAST_MORE, pb.FAST_HOOK_BG1, pb.FAST_HOOK_CONV0, pb.FAST_HOOK_HAZE,
            pb.FAST_HOOK_HAZE0) == (lo, lo, lo + 4, lo + 8, lo + 0xC)
    # interface version 4: night_out, four slots after the flush's; +0x10..+0x17
    # and +0x38..+0x3F stay unused
    assert (pb.FAST_NIGHT, pb.FAST_HOOK_STAMP2, pb.FAST_HOOK_STAMP01,
            pb.FAST_HOOK_LIGHT_END, pb.FAST_HOOK_LIGHT_SYNC) == \
        (lo + 0x28, lo + 0x28, lo + 0x2C, lo + 0x30, lo + 0x34)
    assert len(pb.FAST_SLOTS) == len(set(pb.FAST_SLOTS)) == 11
    used = {va for s in pb.FAST_SLOTS + (pb.FAST_STATUS,) for va in range(s, s + 4)}
    assert not used & (set(range(lo + 0x10, lo + 0x18)) | set(range(lo + 0x38, hi)))
    for img in (pristine, full):
        for va in range(lo, hi):
            assert struct.pack("<I", va) not in img, hex(va)


def test_iat_slot_is_free_rdata_tail(pristine, full):
    """The new IAT: the 16-aligned start of .rdata's file-backed tail
    padding, zero and unreferenced in the pristine and the full build."""
    for img in (pristine, full):
        off, va, n = pb.rdata_tail_padding(bytearray(img))
        assert (off, va) == (0x0FB6A4, 0x004FB6A4) and n == 0x95C
        assert pb.FAST_IAT_VA == (va + 15) & ~15
        assert pb.FAST_IAT_VA + pb.FAST_IAT_SIZE <= va + n
        at = pb.FAST_IAT_VA - 0x400000
        assert not any(img[at:at + pb.FAST_IAT_SIZE])
        for v in range(pb.FAST_IAT_VA, pb.FAST_IAT_VA + pb.FAST_IAT_SIZE):
            assert struct.pack("<I", v) not in img, hex(v)
    pe = struct.unpack_from("<I", pristine, 0x3C)[0]
    assert struct.unpack_from("<2I", pristine, pe + 24 + 96 + 12 * 8) == pb.FAST_IAT_DIR


def _ranges(a, b):
    out, i, n = [], 0, min(len(a), len(b))
    while i < n:
        if a[i] != b[i]:
            j = i
            while j < n and a[j] != b[j]:
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


@pytest.mark.parametrize("which", ["pristine", "full"])
def test_byte_diff_is_only_the_intended_ranges(request, which):
    before = request.getfixturevalue(which)
    data = bytearray(before)
    pb.apply_fast_render(data)
    assert len(data) == len(before) + pb.FAST_SECTION_SIZE
    pe = struct.unpack_from("<I", before, 0x3C)[0]
    nsec = struct.unpack_from("<H", before, pe + 6)[0]
    optsz = struct.unpack_from("<H", before, pe + 20)[0]
    opt = pe + 24
    slot = opt + optsz + nsec * 40
    iat = pb.FAST_IAT_VA - 0x400000
    ok = set(range(pe + 6, pe + 8)) | set(range(opt + 56, opt + 60)) \
        | set(range(opt + 96 + 8, opt + 96 + 16)) | set(range(slot, slot + 40)) \
        | set(range(opt + 96 + 12 * 8 + 4, opt + 96 + 12 * 8 + 8)) \
        | set(range(iat, iat + pb.FAST_IAT_SIZE))
    for off, orig, _ in pb.FAST_SITES:
        ok |= set(range(off, off + len(orig)))
    diff = _ranges(before, data)
    assert diff
    for lo, hi in diff:
        assert set(range(lo, hi)) <= ok, (hex(lo), hex(hi))
    sec = _section(data, pb.FAST_SECTION_NAME)
    assert sec[0] == len(before) and sec[2] == pb.FAST_SECTION_SIZE
    hdr = data[slot:slot + 40]
    assert hdr[:8] == b".fastr\0\0"
    assert struct.unpack_from("<I", hdr, 36)[0] == 0x60000020     # RX, not writable


def test_cli_flag_is_apply_fast_render_on_the_full_build(full, full_fast):
    data = bytearray(full)
    pb.apply_fast_render(data)
    assert bytes(data) == full_fast
    # .fastr is the last section: after .wzoom and .hudsc
    pe = struct.unpack_from("<I", full_fast, 0x3C)[0]
    nsec = struct.unpack_from("<H", full_fast, pe + 6)[0]
    optsz = struct.unpack_from("<H", full_fast, pe + 20)[0]
    last = pe + 24 + optsz + (nsec - 1) * 40
    assert full_fast[last:last + 8] == b".fastr\0\0"


# ---------------------------------------------------------------- imports
def test_import_directory_round_trips(pristine, full_fast):
    import pefile
    old = pefile.PE(data=pristine).DIRECTORY_ENTRY_IMPORT
    new = pefile.PE(data=full_fast).DIRECTORY_ENTRY_IMPORT
    assert len(old) == 9 and len(new) == 10
    for a, b in zip(old, new[:9]):
        assert (a.dll, a.struct.OriginalFirstThunk, a.struct.FirstThunk,
                a.struct.Name) == (b.dll, b.struct.OriginalFirstThunk,
                                   b.struct.FirstThunk, b.struct.Name)
    k = new[9]
    assert k.dll == b"KERNEL32.dll"
    assert [i.name for i in k.imports] == [b"LoadLibraryA", b"GetProcAddress",
                                           b"GetCurrentThread",
                                           b"SetThreadAffinityMask"]
    assert k.struct.FirstThunk == pb.FAST_IAT_VA - 0x400000
    sec_off, sec_va, _ = _section(full_fast, pb.FAST_SECTION_NAME)
    assert sec_va <= 0x400000 + k.struct.OriginalFirstThunk < sec_va + 0x200
    # on disk the IAT is a copy of the INT: the loader stops at a zero entry
    int_off = sec_off + (0x400000 + k.struct.OriginalFirstThunk - sec_va)
    iat_off = pb.FAST_IAT_VA - 0x400000
    assert full_fast[iat_off:iat_off + 20] == full_fast[int_off:int_off + 20]
    assert all(struct.unpack_from("<4I", full_fast, iat_off))
    # data directory 1 -> .fastr, 11 descriptors; 12 (the IAT directory)
    # still starts at the original IAT and now ends just past the new one
    pe = struct.unpack_from("<I", full_fast, 0x3C)[0]
    dd = pe + 24 + 96
    assert struct.unpack_from("<2I", full_fast, dd + 8) == (sec_va - 0x400000, 11 * 20)
    rva, size = struct.unpack_from("<2I", full_fast, dd + 12 * 8)
    assert (rva, size) == (0xF3000, pb.FAST_IAT_VA + 20 - 0x4F3000)
    assert rva + size > 0xF3000 + 0x314                     # the old IATs still inside


@pytest.mark.skipif(sys.platform != "win32", reason="Windows loader")
def test_windows_maps_the_image(full_fast, tmp_path):
    path = tmp_path / "BeachLife.exe"
    path.write_bytes(full_fast)
    assert _image_loads(path)


# ---------------------------------------------------------------- loadcheck
def _build_tool():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "build_render_dll", ROOT / "tools" / "build_render_dll.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def loadcheck(tmp_path_factory):
    if sys.platform != "win32":
        pytest.skip("the Windows loader")
    tool = _build_tool()
    try:
        tool.find_vcvars("x86")
    except FileNotFoundError as exc:
        pytest.skip(f"no MSVC to build loadcheck.exe: {exc}")
    return tool.build_loadcheck(tmp_path_factory.mktemp("loadcheck"))


@pytest.fixture(scope="module")
def patched_exe(tmp_path_factory, full_fast):
    path = tmp_path_factory.mktemp("patched") / "BeachLife.exe"
    path.write_bytes(full_fast)
    return path


def _run(exe, *args, cwd):
    r = subprocess.run([str(exe), *map(str, args)], capture_output=True,
                       text=True, timeout=120, cwd=cwd)
    return r.returncode, r.stdout.splitlines(), r.stderr


def test_windows_resolves_the_new_imports(loadcheck, patched_exe):
    """The real Windows loader starts the patched exe as a process (in the
    game folder, for its DLLs), at 0x00400000, and fills the four new IAT
    slots in .rdata's tail padding (0x004FB6B0) with kernel32's own addresses. loadcheck stops it
    at the loader's initial breakpoint, before any game code: the stub has
    not run (FAST_STATUS 0)."""
    rc, lines, err = _run(loadcheck, "imports", patched_exe, GAME_ROOT,
                          f"{pb.FAST_IAT_VA:08x}", f"{pb.FAST_STATUS:08x}",
                          cwd=loadcheck.parent)
    assert rc == 0, (lines, err)
    out = {}
    rows = []
    for line in lines:
        f = line.split()
        if f[0] == "iat":
            rows.append(f[1:])
        else:
            out[f[0]] = f[1:]
    assert out["base"] == ["00400000"]
    k32_there, k32_here = out["kernel32"]
    assert k32_there == k32_here and int(k32_here, 16)
    assert out["status"] == ["00000000"]
    assert out["end"] == ["00000000"]
    assert [r[0] for r in rows] == ["LoadLibraryA", "GetProcAddress",
                                    "GetCurrentThread", "SetThreadAffinityMask"]
    for name, slot, real in rows:
        assert int(slot, 16) == int(real, 16) != 0, name


def _dll_run(loadcheck, folder, threads):
    """loadcheck's dll mode, run from `folder` beside a BeachLifeRender.ini
    with Threads=`threads` (the DLL reads it beside the process's exe)."""
    folder.mkdir()
    exe = folder / "loadcheck.exe"
    shutil.copy2(loadcheck, exe)
    (folder / "BeachLifeRender.ini").write_text(
        f"[Render]\r\nThreads={threads}\r\n", encoding="ascii")
    rc, lines, err = _run(exe, "dll", DLL_PATH, cwd=folder)
    assert rc == 0, (lines, err)
    return {line.split()[0]: line.split()[1:] for line in lines}


# hooks[0], hooks[1], flush, more[0..3], night[0..3]
SLOTS_UNTOUCHED = ["a5a5a5a5"] * 11
DECLINED = ("abi3", "nullflush", "nullmore", "nullnight")


def test_dll_declines_other_abi_and_threads_off(loadcheck, tmp_path):
    """blr_init declines ABI 3 (a phase-3a exe, which passes four pointers:
    the ABI is checked first, so the fifth is never read), a NULL flush_out,
    more_out or night_out, and (here) Threads=off, each time leaving the
    eleven slots as they were: the exe's stub then clears them itself
    (test_loader_failure_clears_all_slots)."""
    out = _dll_run(loadcheck, tmp_path / "off", "off")
    for tag in DECLINED:
        assert out[tag] == ["0", *SLOTS_UNTOUCHED], tag
    assert out["abi4"][:12] == ["0", *SLOTS_UNTOUCHED]
    assert "bg" not in out and "night" not in out


class _XorShift:
    """loadcheck.c's rnd()."""

    def __init__(self, seed=0x12345678):
        self.s = seed

    def __call__(self):
        s = self.s
        s ^= (s << 13) & 0xFFFFFFFF
        s ^= s >> 17
        s ^= (s << 5) & 0xFFFFFFFF
        self.s = s
        return s

    def dwords(self, n):
        return struct.pack(f"<{n}I", *(self() for _ in range(n)))

    def bytes(self, n):
        return bytes(self() & 0xFF for _ in range(n))


def _fnv(data):
    """loadcheck.c's print_fnv: FNV-1a, 64 bits."""
    h = 0xCBF29CE484222325
    for x in data:
        h = ((h ^ x) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


# loadcheck.c's sizes for the version-3 hooks
B1_STRIDE, B1_ROWS = 64, 24
Z0W, Z0ROWS, Z0PITCH = 9, 4, 4 * 9 + 8
HZW, HZROWS, HZPITCH = 22, 5, 2 * 22 + 8
H0W, H0ROWS, H0PITCH = 11, 5, 4 * 11 + 8
SLACK = 256                     # dwords the wave offsets read past the rows
BIGW, BIGROWS = 200, 170        # halfW at zoom 0; the haze's width is 2 * BIGW
BIGPITCH = 8 * BIGW + 8


def test_dll_hooks_match_the_test_library(loadcheck, tmp_path, render_lib):
    """The real 32-bit DLL, its colour globals written at the game's
    absolute addresses (loadcheck's own image spans them), against the x64
    test library on the same inputs. Threads=8: the "big" passes are over
    BLR_MIN_PARALLEL_PIXELS by every measure (2 * BIGW * BIGROWS = 68000
    work-buffer pixels, 136000 output pixels at zoom 0), so the DLL runs them
    through its pool, 8 bands."""
    assert 2 * BIGW * BIGROWS > 65536
    out = _dll_run(loadcheck, tmp_path / "eight", "8")
    for tag in DECLINED:
        assert out[tag] == ["0", *SLOTS_UNTOUCHED], tag
    ret, *slots = out["abi4"][:12]
    exports = out["abi4"][12:]
    assert ret == "1" and slots == exports and len(exports) == 11
    assert all(int(v, 16) for v in exports)
    assert len(set(exports)) == 11
    # the background hooks only queue: the destination is untouched until
    # the flush, and a second flush (of the empty queue) changes nothing
    assert out["bgqueued"] == ["1"]
    assert out["bgreflush"] == ["1"]
    assert out["bg1queued"] == ["1"]

    rnd = _XorShift()
    quart, half, t1a, t1c = rnd() & 0xFFFF, rnd() & 0xFFFF, rnd() & 0xFFFF, rnd()
    colours = (half, quart, t1c, t1c >> 16, t1a)
    src = rnd.dwords(SW * SH)
    table = rnd.bytes(SW * SH)
    dst0 = bytes([FILL]) * (4 * DSTRIDE * 16)
    want = render_lib.bg(src, SW, dst0, DSTRIDE, 0, 0, 0, 0, SW, SH, table, colours)
    assert want != dst0
    assert out["bg"] == [want.hex()]

    cw, rows = 16, 6
    pitch = 2 * cw + 8
    csrc = rnd.dwords(cw * rows)
    light = rnd.bytes(cw * rows)
    lut = struct.pack("<32768H", *(rnd() & 0xFFFF for _ in range(32768)))
    cdst0 = bytes([FILL]) * (pitch * rows + 16)
    for is555, tag in ((0, "conv565"), (1, "conv555")):
        want = render_lib.conv(cdst0, pitch, csrc, light, lut, cw, rows, is555)
        assert want != cdst0
        assert out[tag] == [want.hex()], tag

    # the zoom 0/1 copy (kind 1), queued and flushed; its tinted carry starts
    # at the table's address, so the library's table gets the same low bits
    b1dst0 = bytes([FILL]) * (4 * B1_STRIDE * B1_ROWS)
    low16 = int(out["bg1table"][0], 16)
    want = render_lib.bg1(src, SW, b1dst0, B1_STRIDE, 1, 2, 3, 1, SW - 2, SH - 3,
                          table, colours, table_low16=low16)
    assert want != b1dst0
    assert out["bg1"] == [want.hex()]

    prev = rnd()
    z0src = rnd.dwords(2 * Z0W * Z0ROWS)
    z0light = rnd.bytes(2 * Z0W * Z0ROWS)
    z0dst0 = bytes([FILL]) * (Z0PITCH * 2 * Z0ROWS + 16)
    for is555, fmt in ((0, "565"), (1, "555")):
        want = render_lib.conv0(z0dst0, Z0PITCH, z0src, prev, z0light, lut, Z0W,
                                Z0ROWS, is555)
        assert want != z0dst0
        assert out["conv0_" + fmt] == ["1", want.hex()], fmt

    hzsrc = rnd.dwords(HZW * HZROWS + SLACK)
    wave = rnd.bytes(0x300)
    hzdst0 = bytes([FILL]) * (HZPITCH * HZROWS + 16)
    for is555, fmt in ((0, "565"), (1, "555")):
        want = render_lib.haze(hzdst0, HZPITCH, hzsrc, lut, wave, HZW, HZROWS, is555)
        assert want != hzdst0
        assert out["haze_" + fmt] == ["1", want.hex()], fmt

    h0prev = rnd()
    h0src = rnd.dwords(2 * H0W * H0ROWS + SLACK)
    h0dst0 = bytes([FILL]) * (H0PITCH * 2 * H0ROWS + 16)
    for is555, fmt in ((0, "565"), (1, "555")):
        want = render_lib.haze0(h0dst0, H0PITCH, h0src, h0prev, lut, wave, H0W,
                                H0ROWS, is555)
        assert want != h0dst0
        assert out["haze0_" + fmt] == ["1", want.hex()], fmt

    # the three conversions over the pool's threshold
    bprev = rnd()
    bsrc = rnd.dwords(2 * BIGW * BIGROWS + SLACK)
    blight = rnd.bytes(2 * BIGW * BIGROWS)
    bdst0 = bytes([FILL]) * (BIGPITCH * 2 * BIGROWS)
    for is555, fmt in ((0, "565"), (1, "555")):
        want = render_lib.conv0(bdst0, BIGPITCH, bsrc, bprev, blight, lut,
                                BIGW, BIGROWS, is555)
        assert want != bdst0
        assert out["bigconv0_" + fmt] == ["1", _fnv(want)], fmt
        want = render_lib.haze(bdst0, BIGPITCH, bsrc, lut, wave, 2 * BIGW,
                               BIGROWS, is555)
        assert out["bighaze_" + fmt] == ["1", _fnv(want)], fmt
        want = render_lib.haze0(bdst0, BIGPITCH, bsrc, bprev, lut, wave, BIGW,
                                BIGROWS, is555)
        assert out["bighaze0_" + fmt] == ["1", _fnv(want)], fmt

    # every precondition the DLL checks: each call returns 0 and writes
    # nothing, so the exe's thunk runs the original code (loadcheck.c lists
    # the cases)
    assert out["gates"] == ["0"] * 13
    assert out["gatesclean"] == ["1"]


# loadcheck.c's night frame (run_night): a light map, four RLE shapes, two
# segments of stamps with a sync point and plain stores between them
LQ_SEED = 0x9E3779B9
LQ_STRIDE, LQ_ROWS = 320, 240
LQ_MARGIN = 4 * LQ_STRIDE
LQ_SW = LQ_SH = 64
LQ_NSHAPES, LQ_SEG, LQ_STORES = 4, 24, 300


def _night_inputs(rnd):
    """loadcheck.c's night_inputs: the light map and the four RLE shapes."""
    lm0 = bytes(rnd() & 0x3F for _ in range(LQ_MARGIN + LQ_STRIDE * LQ_ROWS + LQ_MARGIN))
    shapes = []
    for _ in range(LQ_NSHAPES):
        out = bytearray()
        for _ in range(LQ_SH):
            col = 0
            while col < LQ_SW:
                r = rnd()
                n = 1 + (r >> 8) % min(LQ_SW - col, 20)
                if r & 1:
                    out.append(n)
                    out += bytes(rnd() & 0xFF for _ in range(n))
                else:
                    out.append(-n & 0xFF)
                col += n
        shapes.append(bytes(out))
    return lm0, shapes


def _night_segment(rnd, shapes):
    """loadcheck.c's night_segment: LQ_SEG stamps as light_run ops, and the
    shape pixels they queue."""
    ops, pixels = [], 0
    for _ in range(LQ_SEG):
        kind = rnd() & 1                           # 0: zoom 2, 1: zoom 0/1
        shape = shapes[rnd() % LQ_NSHAPES]
        sw, sh = (2 * LQ_STRIDE, 2 * LQ_ROWS) if kind == 0 else (LQ_STRIDE, LQ_ROWS)
        sx = rnd() % (sw - 32) - 32
        sy = rnd() % (sh - 32) - 32
        c0, r0 = max(0, -sx), max(0, -sy)
        c1, r1 = min(LQ_SW, sw - sx), min(LQ_SH, sh - sy)
        args = (LQ_STRIDE, sx + c0, sy + r0, LQ_SW, LQ_SH, c0, r0, c1, r1)
        ops.append(("stamp", kind, shape, args))
        clipped = c0 > 0 or r0 > 0 or c1 < LQ_SW or r1 < LQ_SH
        pixels += ((r1 - r0) if clipped else LQ_SH) * LQ_SW
    return ops, pixels


def _night_frame():
    """loadcheck.c's run_night inputs, regenerated: (lm0, ops for
    render_lib.light_run, the shape pixels each segment queues)."""
    rnd = _XorShift(LQ_SEED)
    lm0, shapes = _night_inputs(rnd)
    a, pa = _night_segment(rnd, shapes)
    stores = []
    for _ in range(LQ_STORES):
        off = rnd() % (LQ_STRIDE * LQ_ROWS)
        stores.append((off, (0, 2, 4)[rnd() % 3]))
    b, pb_ = _night_segment(rnd, shapes)
    return lm0, [*a, ("sync", stores), *b], (pa, pb_)


def test_dll_night_hooks_match_the_test_library(loadcheck, tmp_path, render_lib):
    """The real 32-bit DLL's night hooks, called as the exe's thunks call
    them (the stamps with their 12 cdecl arguments, the flushes with none),
    at Threads=8 on a frame whose two flushes each hold more than
    BLR_MIN_PARALLEL_PIXELS of stamps, so both go through the pool. The
    stamps only queue (the light map is untouched until a flush); the
    result equals the x64 test library's light queue on the same frame
    (itself checked against the pristine routines in test_render_kernels);
    and blr_light_stats, the exported counters read through GetProcAddress,
    holds the frame's (queued, sync flushes that found stamps, stamps the
    final flush applied, stamps a light reader's entry flush applied: 0). A
    frame with no stamps then publishes zeros."""
    lm0, ops, pixels = _night_frame()
    assert min(pixels) > 65536
    out = _dll_run(loadcheck, tmp_path / "night", "8")
    assert out["abi4"][0] == "1"
    assert out["nightqueued"] == ["1"]
    want, stats, parallel = render_lib.light_run(lm0, LQ_MARGIN, ops, 8)
    assert want != lm0
    assert stats == (2 * LQ_SEG, 1, LQ_SEG, 0) and parallel == 2
    assert out["night"] == ["0", _fnv(want)]           # print_fnv: tag, 0, hash
    assert out["nightstats"] == [str(v) for v in stats]
    assert out["nightidle"] == ["0", "0", "0", "0"]
    assert out["nightidleclean"] == ["1"]


# loadcheck.c's run_late: the light-map consumers' sizes (zoom 1/2: the
# light map's 320 x 240; zoom 0: 2 * 160 x 120 of it)
LATE_W, LATE_H = LQ_STRIDE, LQ_ROWS
LATE_HALFW, LATE_ROWS = LQ_STRIDE // 2, LQ_ROWS // 2


def test_dll_light_readers_apply_late_stamps(loadcheck, tmp_path, render_lib):
    """The safety net, on the real DLL at Threads=8: stamps queued with NO
    end-of-frame call (a stamp drawn outside the world draw) are applied at
    the entry of every hook whose pass reads the light map -- blr_convert
    (zoom 1/2 lit) and blr_convert0 (zoom-0 lit) -- or whose pass clears it
    after the hook returns -- blr_haze0 (zoom-0 haze), even when its gate
    declines (halfw 0: returns 0, so the exe runs its own loops and then the
    clear). Each conversion's output equals the x64 library's conversion of
    the light map with the stamps applied (as if the end-of-frame flush had
    run first), over BLR_MIN_PARALLEL_PIXELS so the pool runs both the
    flush and the pass; the light map is that map; and the end-of-frame
    flush that follows publishes (queued, 0, 0, late_applied = queued)."""
    out = _dll_run(loadcheck, tmp_path / "late", "8")
    assert out["abi4"][0] == "1"
    rnd = _XorShift(LQ_SEED)
    lm0, shapes = _night_inputs(rnd)
    seg, pixels = _night_segment(rnd, shapes)
    assert pixels > 65536 and LATE_W * LATE_H > 65536
    lm, stats, parallel = render_lib.light_run(lm0, LQ_MARGIN, seg, 8)
    assert lm != lm0 and stats == (LQ_SEG, 0, LQ_SEG, 0) and parallel == 1
    src = rnd.dwords(1 + LATE_W * LATE_H)
    lut = struct.pack("<32768H", *(rnd() & 0xFFFF for _ in range(32768)))
    light = lm[LQ_MARGIN:LQ_MARGIN + LATE_W * LATE_H]
    late = [str(LQ_SEG), "0", "0", str(LQ_SEG)]

    pitch = 2 * LATE_W + 8
    want = render_lib.conv(bytes([FILL]) * (pitch * LATE_H), pitch, src[4:], light,
                           lut, LATE_W, LATE_H, 0)
    assert out["late_conv"] == [_fnv(want), _fnv(lm)]
    assert out["late_conv_stats"] == late

    pitch0 = 4 * LATE_HALFW + 8
    prev = struct.unpack_from("<I", src)[0]
    want = render_lib.conv0(bytes([FILL]) * (pitch0 * 2 * LATE_ROWS), pitch0, src[4:],
                            prev, light, lut, LATE_HALFW, LATE_ROWS, 0)
    assert out["late_conv0"] == ["1", _fnv(want), _fnv(lm)]
    assert out["late_conv0_stats"] == late

    assert out["late_haze0"] == ["0", _fnv(lm)]
    assert out["late_haze0_stats"] == late


# ---------------------------------------------------------------- the loader
def _run_loader(image, init=None, getproc=True):
    """Run WinMain's call at 0x004A09F1 into the stub, up to App::App, with
    the four new imports faked. Returns (emu, calls)."""
    emu = Emu(image)
    calls = {"load": [], "getproc": [], "thread": 0, "pin": []}

    def load(e):
        calls["load"].append(_cstr(e, _u32(e, e.reg("esp") + 4)))
        e.set("eax", 0x10000000 if init else 0)
        return 1

    def get_proc(e):
        esp = e.reg("esp")
        calls["getproc"].append((_u32(e, esp + 4), _cstr(e, _u32(e, esp + 8))))
        e.set("eax", FAKE_INIT if getproc else 0)
        return 2

    def thread(e):
        calls["thread"] += 1
        e.set("eax", PSEUDO_THREAD)
        return 0

    def pin(e):
        esp = e.reg("esp")
        calls["pin"].append((_u32(e, esp + 4), _u32(e, esp + 8)))
        e.set("eax", 0xFF)
        return 2

    for i, fn in enumerate((load, get_proc, thread, pin)):
        emu.import_hook(pb.FAST_IAT_VA + 4 * i, fn)
    if init:
        emu.hook(FAKE_INIT, init)

    esp0 = STACK_TOP - 0x200
    emu.w32(esp0, 0x5EB0)                 # App::App's two stack arguments
    emu.w32(esp0 + 4, 0x5ED1)
    regs = {"esp": esp0, "ecx": 0x20001000, "eax": 0x20001000, "ebx": 0x5EB0,
            "esi": 0x0E51, "edi": 0x5ED1, "ebp": 0x0EB9}
    emu.run_range(LOADER_SITE, APP_CTOR, dict(regs))
    assert emu.reg("esp") == esp0 - 4
    assert _u32(emu, esp0 - 4) == LOADER_RET
    assert (_u32(emu, esp0), _u32(emu, esp0 + 4)) == (0x5EB0, 0x5ED1)
    for r in ("ecx", "ebx", "esi", "edi", "ebp"):
        assert emu.reg(r) == regs[r], r
    assert calls["load"] == [b"BeachLifeRender.dll"]
    return emu, calls


def _slots():
    """The eleven hook slots, in the order blr_init fills them: hooks_out[0],
    hooks_out[1], the flush, more_out[0..3], night_out[0..3]."""
    return (pb.FAST_HOOK_BG, pb.FAST_HOOK_CONV, pb.FAST_HOOK_FLUSH,
            pb.FAST_HOOK_BG1, pb.FAST_HOOK_CONV0, pb.FAST_HOOK_HAZE,
            pb.FAST_HOOK_HAZE0, pb.FAST_HOOK_STAMP2, pb.FAST_HOOK_STAMP01,
            pb.FAST_HOOK_LIGHT_END, pb.FAST_HOOK_LIGHT_SYNC)


def _state(emu):
    return (_u32(emu, pb.FAST_STATUS), *(_u32(emu, va) for va in _slots()))


NO_HOOKS = (0,) * 11


def test_slot_order_is_the_stubs():
    """The stub clears exactly these slots, in blr_init's order."""
    assert pb.FAST_SLOTS == _slots()


def test_loader_without_dll(full_fast):
    emu, calls = _run_loader(full_fast)
    assert _state(emu) == (1, *NO_HOOKS)
    assert calls["getproc"] == []
    assert calls["thread"] == 1 and calls["pin"] == [(PSEUDO_THREAD, 1)]


@pytest.mark.parametrize("missing", [False, True], ids=["declines", "no-export"])
def test_loader_init_declines(full_fast, missing):
    seen = []

    def init(e):
        seen.append(1)
        e.set("eax", 0)
        return 0

    emu, calls = _run_loader(full_fast, init=init, getproc=not missing)
    assert _state(emu) == (2, *NO_HOOKS)
    assert calls["getproc"] == [(0x10000000, b"blr_init")]
    assert seen == ([] if missing else [1])
    assert calls["thread"] == 1 and calls["pin"] == [(PSEUDO_THREAD, 1)]


ALL_SENT = (SENT_BG, SENT_CONV, SENT_FLUSH, *SENT_MORE, *SENT_NIGHT)


def _init_args():
    return (4, pb.FAST_HOOK_BG, pb.FAST_HOOK_FLUSH, pb.FAST_MORE, pb.FAST_NIGHT)


def _init_writing_all_slots(seen, ret):
    """A fake blr_init(abi, hooks_out, flush_out, more_out, night_out) that
    fills all eleven slots and returns `ret`."""
    def init(e):
        esp = e.reg("esp")
        abi, hooks, flush, more, night = (_u32(e, esp + 4 + 4 * i) for i in range(5))
        seen.append((abi, hooks, flush, more, night))
        e.w32(hooks, SENT_BG)
        e.w32(hooks + 4, SENT_CONV)
        e.w32(flush, SENT_FLUSH)
        for i, v in enumerate(SENT_MORE):
            e.w32(more + 4 * i, v)
        for i, v in enumerate(SENT_NIGHT):
            e.w32(night + 4 * i, v)
        e.set("eax", ret)
        return 0                          # cdecl: the stub cleans the stack
    return init


def test_loader_pushes_abi_4_and_five_pointers(full_fast):
    """blr_init(4, &FAST_HOOK_BG, &FAST_HOOK_FLUSH, FAST_MORE, FAST_NIGHT),
    cdecl: the stub pops the five arguments (_run_loader checks the stack at
    App::App)."""
    assert pb.BLR_ABI == 4
    config_h = (ROOT / "native" / "render" / "config.h").read_text(encoding="ascii")
    assert "#define BLR_ABI 4\n" in config_h          # the DLL's side agrees
    seen = []
    emu, calls = _run_loader(full_fast, init=_init_writing_all_slots(seen, 1))
    assert seen == [_init_args()]
    assert _state(emu) == (3, *ALL_SENT)
    assert calls["thread"] == 0 and calls["pin"] == []


def test_loader_failure_clears_all_slots(full_fast):
    """blr_init wrote all eleven slots, then declined: the stub zeroes every
    one, so no hook runs: neither background hook without its flush, nor a
    stamp hook without the light flushes (the night group is all or
    nothing)."""
    seen = []
    emu, calls = _run_loader(full_fast, init=_init_writing_all_slots(seen, 0))
    assert seen == [_init_args()]
    assert _state(emu) == (2, *NO_HOOKS)
    assert calls["thread"] == 1 and calls["pin"] == [(PSEUDO_THREAD, 1)]


# ---------------------------------------------------------------- the thunks
BG_ARGS_AT = STACK_TOP - 0x200


def _bg_inputs(emu, seed, tinted):
    rng = random.Random(seed)
    _colours(emu, rng)
    src = _src_pixels(rng, SW * SH)
    table = bytes(rng.randrange(256) for _ in range(SW * SH)) if tinted else None
    src_va = emu.alloc(len(src))
    emu.write(src_va, src)
    table_va = 0
    if table:
        table_va = emu.alloc(len(table))
        emu.write(table_va, table)
    dst0 = bytes([FILL]) * (4 * DSTRIDE * 16)
    dst_va = emu.alloc(len(dst0))
    emu.write(dst_va, dst0)
    args = (src_va, SW, dst_va, DSTRIDE, 0, 0, 0, 0, SW, SH, table_va)
    return args, dst_va, len(dst0)


def _bg_through_site(emu, args):
    for i, a in enumerate(args):
        emu.w32(BG_ARGS_AT + 4 * i, a)
    emu.run_range(BG_SITE, BG_RET, {"esp": BG_ARGS_AT})
    assert emu.reg("esp") == BG_ARGS_AT


@pytest.mark.parametrize("tinted", [False, True], ids=["plain", "tinted"])
def test_bg_thunk_falls_through_and_dispatches(pristine, full_fast, tinted):
    ref = Emu(pristine)
    args, dst_va, n = _bg_inputs(ref, 11, tinted)
    ref.call(BG_COPY, args=args)
    want = ref.read(dst_va, n)
    assert want != bytes([FILL]) * n

    emu = Emu(full_fast)
    args2, dst_va2, _ = _bg_inputs(emu, 11, tinted)
    assert args2 == args
    assert _u32(emu, pb.FAST_HOOK_BG) == 0
    _bg_through_site(emu, args)
    assert emu.read(dst_va2, n) == want

    emu = Emu(full_fast)
    args, dst_va, _ = _bg_inputs(emu, 11, tinted)
    seen = []

    def hook(e):
        esp = e.reg("esp")
        seen.append((_u32(e, esp), tuple(_u32(e, esp + 4 + 4 * i) for i in range(11))))
        return 0

    emu.import_hook(pb.FAST_HOOK_BG, hook)
    _bg_through_site(emu, args)
    assert seen == [(BG_RET, args)]
    assert emu.read(dst_va, n) == bytes([FILL]) * n


def _conv_frame(emu, seed, field44, width=24, rows=7):
    """The conversion pass's frame at 0x0040FBD1 (test_render_kernels'
    _conv_case, smaller). Returns (regs, args in hook order, dst_va, n)."""
    rng = random.Random(seed)
    n = width * rows
    src = struct.pack(f"<{n}I", *(rng.getrandbits(32) for _ in range(n)))
    light = bytes(rng.randrange(256) for _ in range(n))
    lut = struct.pack("<32768H", *(rng.getrandbits(16) for _ in range(32768)))
    pitch = 2 * width + 12
    dst0 = bytes([FILL]) * (pitch * rows + 16)
    src_va, light_va, lut_va, dst_va = (emu.alloc(len(b)) for b in (src, light, lut, dst0))
    for va, b in ((src_va, src), (light_va, light), (lut_va, lut), (dst_va, dst0)):
        emu.write(va, b)
    frame = emu.alloc(0x100)
    ebp = frame + 0x80
    for off, v in ((-0x1C, src_va), (-0x18, rows), (-0x14, dst_va), (-0x10, width),
                   (-0xC, lut_va), (-0x8, pitch), (-0x4, light_va)):
        emu.w32(ebp + off, v)
    this = emu.alloc(0x100)
    emu.w32(this + 0x44, field44)
    regs = {"ebp": ebp, "esi": this, "esp": STACK_TOP - 0x100}
    args = (dst_va, pitch, src_va, light_va, lut_va, width, rows,
            1 if field44 == 1 else 0)
    return regs, args, dst_va, len(dst0)


@pytest.mark.parametrize("field44", [0, 1, 2], ids=["565", "555", "other"])
def test_conv_thunk_falls_through_and_dispatches(pristine, full_fast, field44):
    ref = Emu(pristine, heap_size=0x400000)
    regs, _, dst_va, n = _conv_frame(ref, 12, field44)
    ref.run_range(CONV_LOOPS, CONV_END, regs)
    want = ref.read(dst_va, n)
    assert want != bytes([FILL]) * n

    emu = Emu(full_fast, heap_size=0x400000)
    regs, _, dst_va, _ = _conv_frame(emu, 12, field44)
    assert _u32(emu, pb.FAST_HOOK_CONV) == 0
    emu.run_range(CONV_LOOPS, CONV_END, regs)
    assert emu.read(dst_va, n) == want

    emu = Emu(full_fast, heap_size=0x400000)
    regs, args, dst_va, _ = _conv_frame(emu, 12, field44)
    seen = []

    def hook(e):
        esp = e.reg("esp")
        seen.append(tuple(_u32(e, esp + 4 + 4 * i) for i in range(8)))
        return 0                          # cdecl: the thunk cleans the stack

    emu.import_hook(pb.FAST_HOOK_CONV, hook)
    emu.run_range(CONV_LOOPS, CONV_END, regs)      # raises unless it lands there
    assert seen == [args]
    assert emu.reg("esp") == regs["esp"]
    assert emu.reg("esi") == regs["esi"] and emu.reg("ebp") == regs["ebp"]
    assert emu.read(dst_va, n) == bytes([FILL]) * n


# ---------------------------------------------------------------- the flush
def _flush_thunk_va(image):
    """The patched site's jmp target, checked to be .fastr's flush thunk."""
    off = FLUSH_SITE - 0x400000
    assert image[off] == 0xE9
    target = FLUSH_SITE + 5 + struct.unpack_from("<i", image, off + 1)[0]
    _, sec_va, _ = _section(image, pb.FAST_SECTION_NAME)
    assert target == sec_va + pb.FAST_FLUSH_OFF
    return target


def test_flush_site_bytes(pristine, full_fast):
    off = FLUSH_SITE - 0x400000
    assert pristine[off:off + 5].hex() == "8d4c243851"   # lea ecx,[esp+0x38]; push ecx
    thunk = _flush_thunk_va(full_fast)
    assert full_fast[off:off + 5] == b"\xe9" + struct.pack("<i", thunk - (FLUSH_SITE + 5))
    # the instruction after the site is the resume point, untouched
    assert full_fast[off + 5:off + 11] == pristine[off + 5:off + 11] \
        == bytes.fromhex("8b0db0885a00")                  # mov ecx, [0x005A88B0]


def test_flush_thunk_disassembly(full_fast):
    """pushfd/popfd around pushad/popad: the hook is C code, free to change
    any flag, and the thunk's own `test` changes them too, so the flags are
    restored as well as every general register (the flags happen to be dead
    at the site: the next flag reader, 0x0041B329's `test al,al`, sets its
    own after the call at 0x0041B324)."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    va = _flush_thunk_va(full_fast)
    sec_off, sec_va, _ = _section(full_fast, pb.FAST_SECTION_NAME)
    code = full_fast[sec_off + (va - sec_va):][:0x40]
    ins = list(Cs(CS_ARCH_X86, CS_MODE_32).disasm(code, va))[:11]
    got = [(i.mnemonic, i.op_str) for i in ins]
    skip = ins[6].address
    assert got == [
        ("pushfd", ""),
        ("pushal", ""),
        ("mov", f"eax, dword ptr [{pb.FAST_HOOK_FLUSH:#x}]"),
        ("test", "eax, eax"),
        ("je", f"{skip:#x}"),
        ("call", "eax"),
        ("popal", ""),
        ("popfd", ""),
        ("lea", "ecx, [esp + 0x38]"),
        ("push", "ecx"),
        ("jmp", f"{FLUSH_RESUME:#x}"),
    ]
    # zeros from its end up to the next thunk, the zoom 0/1 background's
    end = ins[-1].address + ins[-1].size - sec_va
    assert end <= pb.FAST_BG1_OFF
    assert not any(full_fast[sec_off + end:sec_off + pb.FAST_BG1_OFF])


def test_only_the_empty_loop_branches_to_the_flush_site(pristine):
    """The only branch to 0x0041B319 in the tile loop's function
    (0x0041B1B0..0x0041B350, decoded from its start) is the empty loop's jge
    at 0x0041B244; the other way in is the fall-through. (Nothing anywhere
    branches INTO the replaced bytes: test_nothing_jumps_into_the_replaced_bytes.)"""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    off = TILE_LOOP_FN - 0x400000
    seen_end, to_site = 0, []
    for ins in md.disasm(pristine[off:off + (TILE_LOOP_END - TILE_LOOP_FN)], TILE_LOOP_FN):
        seen_end = ins.address + ins.size
        if ins.mnemonic.startswith("j") or ins.mnemonic == "call":
            try:
                t = int(ins.op_str, 16)
            except ValueError:
                continue
            if t == FLUSH_SITE:
                to_site.append(ins.address)
    assert seen_end == TILE_LOOP_END
    assert to_site == [0x0041B244]


def _flush_run(image, regs, eflags, hook=None):
    """Run 0x0041B319 up to 0x0041B31E. Returns (regs, eflags, the dword at
    the new top of the stack)."""
    from unicorn.x86_const import UC_X86_REG_EFLAGS
    emu = Emu(image)
    if hook:
        emu.hook(FAKE_FLUSH, hook)
        emu.w32(pb.FAST_HOOK_FLUSH, FAKE_FLUSH)
    emu.uc.reg_write(UC_X86_REG_EFLAGS, eflags)
    emu.run_range(FLUSH_SITE, FLUSH_RESUME, dict(regs))
    out = {r: emu.reg(r) for r in ("eax", "ecx", "edx", "ebx", "esp", "ebp", "esi", "edi")}
    return out, emu.uc.reg_read(UC_X86_REG_EFLAGS), _u32(emu, out["esp"])


# CF PF AF ZF SF OF all set, then all clear (bit 1 is always 1)
FLAG_PATTERNS = [0x8D7, 0x002]


@pytest.mark.parametrize("eflags", FLAG_PATTERNS, ids=["flags-set", "flags-clear"])
def test_flush_thunk_emulated(pristine, full_fast, eflags):
    """With the slot at 0, the thunk does exactly what the 5 replaced bytes
    did (the pristine run of 0x0041B319..0x0041B31E): every register and the
    flags as they were, but ecx = esp + 0x38, pushed. With a hook that
    clobbers every register but esp, and the flags, the same: pushad/popad
    and pushfd/popfd put them back before the replayed lea reads esp."""
    from unicorn.x86_const import UC_X86_REG_EFLAGS
    esp0 = STACK_TOP - 0x200
    regs = {"eax": 0x0A0A0A0A, "ecx": 0x0C0C0C0C, "edx": 0x0D0D0D0D,
            "ebx": 0x0B0B0B0B, "esp": esp0, "ebp": 0x0E0E0E0E,
            "esi": 0x05050505, "edi": 0x0D10D10D}
    want = _flush_run(pristine, regs, eflags)
    assert want[0]["esp"] == esp0 - 4 and want[0]["ecx"] == esp0 + 0x38
    assert want[2] == esp0 + 0x38 and want[1] == eflags

    assert _u32(Emu(full_fast), pb.FAST_HOOK_FLUSH) == 0
    assert _flush_run(full_fast, regs, eflags) == want

    seen = []

    def hook(e):
        esp = e.reg("esp")
        seen.append((esp, _u32(e, esp)))
        for i, r in enumerate(("eax", "ecx", "edx", "ebx", "ebp", "esi", "edi")):
            e.set(r, 0xDEAD0000 + i)
        e.uc.reg_write(UC_X86_REG_EFLAGS, eflags ^ 0x8D5)
        return 0
    assert _flush_run(full_fast, regs, eflags, hook) == want
    thunk = _flush_thunk_va(full_fast)
    # called once, below the 4-byte flags and the 32-byte pushad frame,
    # returning into the thunk
    assert len(seen) == 1
    assert seen[0][0] == esp0 - 4 - 32 - 4
    assert thunk < seen[0][1] < thunk + 0x20


# ------------------------------------------- the zoom 0/1 background copy (v3)
B1_DST_STRIDE, B1_DST_ROWS = 64, 24


def _bg1_inputs(emu, seed, tinted):
    rng = random.Random(seed)
    _colours(emu, rng)
    src = _src_pixels(rng, SW * SH)
    table = bytes(rng.randrange(256) for _ in range(SW * SH)) if tinted else None
    src_va = emu.alloc(len(src))
    emu.write(src_va, src)
    table_va = 0
    if table:
        table_va = emu.alloc(len(table))
        emu.write(table_va, table)
    dst0 = bytes([FILL]) * (4 * B1_DST_STRIDE * B1_DST_ROWS)
    dst_va = emu.alloc(len(dst0))
    emu.write(dst_va, dst0)
    args = (src_va, SW, dst_va, B1_DST_STRIDE, 1, 2, 3, 1, SW - 2, SH - 3, table_va)
    return args, dst_va, len(dst0)


def _bg1_thunk_va(image):
    """The patched call's target, checked to be .fastr's zoom 0/1 thunk."""
    off = BG1_SITE - 0x400000
    assert image[off] == 0xE8
    target = BG1_SITE + 5 + struct.unpack_from("<i", image, off + 1)[0]
    _, sec_va, _ = _section(image, pb.FAST_SECTION_NAME)
    assert target == sec_va + pb.FAST_BG1_OFF
    return target


def test_bg1_site_and_thunk_disassembly(pristine, full_fast):
    """0x0040C533's call 0x00401550 now calls the thunk, which jumps to the
    hook in FAST_HOOK_BG1 (the stack exactly as the original sees it), or to
    0x00401550 when the slot is 0. eax is free: 0x00401550 loads it before
    reading it, and its caller's caller ignores it."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    off = BG1_SITE - 0x400000
    assert pristine[off:off + 5].hex() == "e81850ffff"        # call 0x00401550
    va = _bg1_thunk_va(full_fast)
    # the next instruction, the caller's add esp,0x2c, is untouched
    assert full_fast[off + 5:off + 8] == pristine[off + 5:off + 8] == b"\x83\xc4\x2c"
    sec_off, sec_va, _ = _section(full_fast, pb.FAST_SECTION_NAME)
    code = full_fast[sec_off + (va - sec_va):][:0x20]
    ins = list(Cs(CS_ARCH_X86, CS_MODE_32).disasm(code, va))[:5]
    assert [(i.mnemonic, i.op_str) for i in ins] == [
        ("mov", f"eax, dword ptr [{pb.FAST_HOOK_BG1:#x}]"),
        ("test", "eax, eax"),
        ("je", f"{ins[4].address:#x}"),
        ("jmp", "eax"),
        ("jmp", f"{BG1_COPY:#x}"),
    ]
    end = ins[-1].address + ins[-1].size - sec_va
    assert not any(full_fast[sec_off + end:sec_off + pb.FAST_CONV0_OFF])


@pytest.mark.parametrize("tinted", [False, True], ids=["plain", "tinted"])
def test_bg1_thunk_falls_through_and_dispatches(pristine, full_fast, tinted):
    ref = Emu(pristine)
    args, dst_va, n = _bg1_inputs(ref, 21, tinted)
    ref.call(BG1_COPY, args=args)
    want = ref.read(dst_va, n)
    assert want != bytes([FILL]) * n

    emu = Emu(full_fast)
    args2, dst_va2, _ = _bg1_inputs(emu, 21, tinted)
    assert args2 == args
    assert _u32(emu, pb.FAST_HOOK_BG1) == 0
    for i, a in enumerate(args):
        emu.w32(BG_ARGS_AT + 4 * i, a)
    emu.run_range(BG1_SITE, BG1_RET, {"esp": BG_ARGS_AT})
    assert emu.reg("esp") == BG_ARGS_AT
    assert emu.read(dst_va2, n) == want

    emu = Emu(full_fast)
    args, dst_va, _ = _bg1_inputs(emu, 21, tinted)
    seen = []

    def hook(e):
        esp = e.reg("esp")
        seen.append((_u32(e, esp), tuple(_u32(e, esp + 4 + 4 * i) for i in range(11))))
        return 0

    emu.import_hook(pb.FAST_HOOK_BG1, hook)
    for i, a in enumerate(args):
        emu.w32(BG_ARGS_AT + 4 * i, a)
    emu.run_range(BG1_SITE, BG1_RET, {"esp": BG_ARGS_AT})
    assert emu.reg("esp") == BG_ARGS_AT
    assert seen == [(BG1_RET, args)]
    assert emu.read(dst_va, n) == bytes([FILL]) * n


# ------------------------------- the zoom-0 conversion and the heat haze (v3)
GPRS = ("eax", "ecx", "edx", "ebx", "esp", "ebp", "esi", "edi")


def _put(emu, data):
    va = emu.alloc(len(data) + 16)
    emu.write(va, data)
    return va


def _v3_frame(emu, kind, seed, field44):
    """The frame each loop region reads, as research / docs/reference/render.md
    list it, with small random buffers. Returns (regs at the site, the hook's
    arguments in C order, dst_va, n, ebp)."""
    rng = random.Random(seed)
    lut_va = _put(emu, struct.pack("<32768H", *(rng.getrandbits(16) for _ in range(32768))))
    this = emu.alloc(0x100)
    emu.w32(this + 0x44, field44)
    ebp = emu.alloc(0x100) + 0x80
    is555 = 1 if field44 == 1 else 0

    def dwords(n):
        return struct.pack(f"<{n}I", *(rng.getrandbits(32) for _ in range(n)))

    def wave():
        return bytes(rng.randrange(4) if rng.random() < 0.5 else rng.randrange(256)
                     for _ in range(0x300))

    if kind == "conv0":                     # 0x0040FE10, site 0x0040FE83
        halfw, rows = 13, 5
        src_va = _put(emu, dwords(1 + 2 * halfw * rows)) + 4      # src[-1] readable
        light_va = _put(emu, bytes(rng.randrange(256) for _ in range(2 * halfw * rows)))
        pitch = 4 * halfw + 12
        dst0 = bytes([FILL]) * (pitch * 2 * rows + 16)
        dst_va = _put(emu, dst0)
        slots = {-0x24: pitch, -0x1C: this, -0x18: src_va, -0x14: rows,
                 -0x10: dst_va, -0xC: halfw, -0x8: lut_va, -0x4: light_va}
        regs = {"ecx": pitch, "eax": 0x11112222, "edx": 0x00003333,
                "ebx": 0x0B0B0B0B, "edi": 0x0D10D10D}
        args = (dst_va, pitch, src_va, light_va, lut_va, halfw, rows, is555)
    elif kind == "haze":                    # 0x004106C0, site 0x00410753
        width, rows = 22, 5
        src_va = _put(emu, dwords(width * rows + 256))
        wave_va = _put(emu, wave())
        pitch = 2 * width + 12
        dst0 = bytes([FILL]) * (pitch * rows + 16)
        dst_va = _put(emu, dst0)
        slots = {-0x24: this, -0x20: src_va, -0x1C: rows, -0x18: dst_va,
                 -0x14: width, -0x10: wave_va, -0xC: lut_va, -0x8: 0x5EEDF00D,
                 -0x4: 0}
        # ecx: the pitch, not yet stored; edi: the destination; ebx: 0
        regs = {"ecx": pitch, "edi": dst_va, "ebx": 0, "eax": 0x20002000,
                "edx": 0x20003000}
        args = (dst_va, pitch, src_va, lut_va, wave_va, width, rows, is555)
    else:                                   # 0x00410170, site 0x00410206
        halfw, rows = 11, 5
        src_va = _put(emu, dwords(1 + 2 * halfw * rows + 256)) + 4
        wave_va = _put(emu, wave())
        pitch = 4 * halfw + 12
        dst0 = bytes([FILL]) * (pitch * 2 * rows + 16)
        dst_va = _put(emu, dst0)
        slots = {-0x28: pitch, -0x20: this, -0x1C: src_va, -0x18: rows,
                 -0x14: dst_va, -0x10: halfw, -0xC: wave_va, -0x8: lut_va,
                 -0x4: 0}
        regs = {"ecx": pitch, "edi": 0, "eax": 0x11112222, "edx": 0x00003333,
                "ebx": 0x0B0B0B0B}
        args = (dst_va, pitch, src_va, lut_va, wave_va, halfw, rows, is555)
    for off, v in slots.items():
        emu.w32(ebp + off, v)
    regs.update(ebp=ebp, esi=this, esp=STACK_TOP - 0x100)
    return regs, args, dst_va, len(dst0), ebp


def _v3_run(image, kind, field44, hook=None, slot_value=None):
    """Run the site to the resume point. Returns (dst bytes, GPRs, the frame's
    0x30 bytes below ebp, the hook calls seen, the regs at the site)."""
    site, _, _, _, end = V3[kind]
    emu = Emu(image, heap_size=0x400000)
    regs, args, dst_va, n, ebp = _v3_frame(emu, kind, 30 + field44, field44)
    seen = []
    if hook:
        def fake(e):
            esp = e.reg("esp")
            seen.append(tuple(_u32(e, esp + 4 + 4 * i) for i in range(8)))
            return hook(e)
        emu.import_hook(getattr(pb, V3_SLOT[kind]), fake)
    emu.run_range(site, end, dict(regs))          # raises unless it lands there
    out = {r: emu.reg(r) for r in GPRS}
    return emu.read(dst_va, n), out, emu.read(ebp - 0x30, 0x30), seen, regs, args


V3_FORMATS = [0, 1, 2]
V3_FORMAT_IDS = ["565", "555", "other"]


@pytest.mark.parametrize("field44", V3_FORMATS, ids=V3_FORMAT_IDS)
@pytest.mark.parametrize("kind", V3_KINDS)
def test_v3_thunk_without_hook_replays_the_original(pristine, full_fast, kind, field44):
    """Slot 0: the thunk replays the replaced instructions and the original
    loops run: the same destination, every register and the frame (the haze
    stores the pitch at [ebp-8]) as the pristine run of the same region."""
    want = _v3_run(pristine, kind, field44)
    assert want[0] != bytes([FILL]) * len(want[0]), "a vacuous test"
    assert _u32(Emu(full_fast), getattr(pb, V3_SLOT[kind])) == 0
    got = _v3_run(full_fast, kind, field44)
    assert got[0] == want[0]
    assert got[1] == want[1]
    assert got[2] == want[2]


@pytest.mark.parametrize("field44", V3_FORMATS, ids=V3_FORMAT_IDS)
@pytest.mark.parametrize("kind", V3_KINDS)
def test_v3_thunk_calls_the_hook_and_resumes(full_fast, kind, field44):
    """A hook that returns 1: called once with the frame's values in its C
    order (dst, pitch, src, [light,] lut, [wave,] size, rows, is555), then the
    thunk resumes at the loops' closing rdtsc with esp, ebp, esi, edi and ebx
    as at the site; the original loops do not run (the destination stays as
    it was: the fake hook writes nothing)."""
    def hook(e):
        for r in ("ecx", "edx"):
            e.set(r, 0xDEAD0000)              # caller-saved: a C hook may change them
        e.set("eax", 1)
        return 0                              # cdecl: the thunk cleans the stack
    dst, regs, _, seen, at_site, args = _v3_run(full_fast, kind, field44, hook)
    assert seen == [args]
    assert dst == bytes([FILL]) * len(dst)
    for r in ("esp", "ebp", "esi", "edi", "ebx"):
        assert regs[r] == at_site[r] & 0xFFFFFFFF, r


@pytest.mark.parametrize("field44", V3_FORMATS, ids=V3_FORMAT_IDS)
@pytest.mark.parametrize("kind", V3_KINDS)
def test_v3_thunk_declined_hook_replays_the_original(pristine, full_fast, kind, field44):
    """A hook that returns 0 (a precondition failed), having clobbered every
    caller-saved register: the thunk restores eax, ecx and edx and replays the
    original exactly as with no hook -- the same destination, registers and
    frame as the pristine run."""
    want = _v3_run(pristine, kind, field44)

    def hook(e):
        for r in ("ecx", "edx"):
            e.set(r, 0xDEAD0000)
        e.set("eax", 0)
        return 0
    dst, regs, frame, seen, _, args = _v3_run(full_fast, kind, field44, hook)
    assert seen == [args]
    assert dst == want[0]
    assert regs == want[1]
    assert frame == want[2]


def _v3_thunk_va(image, kind):
    """The site's jmp target, checked to be the kind's .fastr thunk, and the
    replaced bytes after the jmp checked to be NOPs."""
    site, orig, *_ = V3[kind]
    off = site - 0x400000
    n = len(bytes.fromhex(orig))
    assert image[off] == 0xE9
    assert image[off + 5:off + n] == b"\x90" * (n - 5)
    target = site + 5 + struct.unpack_from("<i", image, off + 1)[0]
    _, sec_va, _ = _section(image, pb.FAST_SECTION_NAME)
    assert target == sec_va + getattr(pb, V3_OFF[kind])
    return target


# Each hook's arguments in C order: a frame offset ([ebp + off]), "ecx" (the
# pitch, live at the haze's site) or "is555" ([esi+0x44] == 1, as 0 or 1).
V3_ARGS = {
    "conv0": (-0x10, -0x24, -0x18, -0x4, -0x8, -0xC, -0x14, "is555"),
    "haze": (-0x18, "ecx", -0x20, -0xC, -0x10, -0x14, -0x1C, "is555"),
    "haze0": (-0x14, -0x28, -0x1C, -0x8, -0xC, -0x10, -0x18, "is555"),
}


@pytest.mark.parametrize("kind", V3_KINDS)
def test_v3_site_and_thunk_disassembly(pristine, full_fast, kind):
    """The site is a jmp to the thunk plus NOPs; the original bytes and the
    instruction after them are as read in the pristine exe. The thunk:
    save eax/ecx/edx; with a hook, push the frame's values and is555, call it,
    and on 1 drop the saved registers and resume at the rdtsc; with no hook,
    or on 0, restore them and replay the replaced instructions."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    site, orig, j555, j565, end = V3[kind]
    off = site - 0x400000
    n = len(bytes.fromhex(orig))
    assert pristine[off:off + n].hex() == orig
    # the replaced instructions, as decoded in the pristine exe
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    replaced = [(i.mnemonic, i.op_str) for i in md.disasm(pristine[off:off + n], site)]
    want_replay = [("cmp", "dword ptr [esi + 0x44], 1")]
    if kind == "haze":
        want_replay.append(("mov", "dword ptr [ebp - 8], ecx"))
    assert replaced == [*want_replay, ("jne", f"{j565:#x}")]
    assert full_fast[off + n:off + n + 8] == pristine[off + n:off + n + 8]

    va = _v3_thunk_va(full_fast, kind)
    sec_off, sec_va, _ = _section(full_fast, pb.FAST_SECTION_NAME)
    code = full_fast[sec_off + (va - sec_va):][:0x80]
    ins = list(md.disasm(code, va))
    got = [(i.mnemonic, i.op_str) for i in ins]
    pushes = []
    for arg in reversed(V3_ARGS[kind]):
        if arg == "is555":
            pushes += [("xor", "edx, edx"), ("cmp", "dword ptr [esi + 0x44], 1"),
                       ("sete", "dl"), ("push", "edx")]
        elif arg == "ecx":
            pushes.append(("push", "ecx"))
        else:
            disp = f"{-arg:#x}" if -arg > 9 else str(-arg)     # capstone's style
            pushes.append(("push", f"dword ptr [ebp - {disp}]"))
    orig_at = ins[3 + 3 + len(pushes) + 4].address      # the first pop edx
    done_at = ins[3 + 3 + len(pushes) + 4 + 3 + len(want_replay) + 2].address
    want = [("push", "eax"), ("push", "ecx"), ("push", "edx"),
            ("mov", f"eax, dword ptr [{getattr(pb, V3_SLOT[kind]):#x}]"),
            ("test", "eax, eax"), ("je", f"{orig_at:#x}"),
            *pushes,
            ("call", "eax"), ("add", "esp, 0x20"), ("test", "eax, eax"),
            ("jne", f"{done_at:#x}"),
            ("pop", "edx"), ("pop", "ecx"), ("pop", "eax"),
            *want_replay, ("jne", f"{j565:#x}"), ("jmp", f"{j555:#x}"),
            ("add", "esp, 0xc"), ("jmp", f"{end:#x}")]
    assert got[:len(want)] == want
    # zeros from its end up to the next thunk (or the section's end)
    last = ins[len(want) - 1]
    stop = {"conv0": pb.FAST_HAZE_OFF, "haze": pb.FAST_HAZE0_OFF,
            "haze0": pb.FAST_STAMP2_OFF}[kind]
    tail = last.address + last.size - sec_va
    assert tail <= stop
    assert not any(full_fast[sec_off + tail:sec_off + stop])


# ------------------------------------------------- the night lights (v4)
# .fastr's night thunks, in section order: each one's room ends where the
# next begins
NIGHT_OFFS = ["FAST_STAMP2_OFF", "FAST_STAMP01_OFF", "FAST_SYNC_SPRITE_OFF",
              "FAST_SYNC_BLD_OFF", "FAST_LIGHT_END_OFF"]
# the instruction after each night site, as read in the pristine exe: the
# caller pops the stamp's 12 arguments itself (0x0045FD7F jumps to the
# shared add esp,0x30 at 0x0045FDAE)
NIGHT_NEXT = {"stamp2_light": ("add", "esp, 0x30"), "stamp2_bld": ("jmp", "0x45fdae"),
              "stamp01_light": ("add", "esp, 0x30"), "stamp01_bld": ("add", "esp, 0x30"),
              "sync_sprite": ("add", "esp, 0x38"),
              "sync_bld": ("mov", "edi, dword ptr [esp + 0x68]"),
              "light_end": ("pop", "esi")}
FAKE_LIGHT = SENTINEL + 0xA00           # a light flush hook, in the sentinel page
FAKE_OTHER = SENTINEL + 0xB00           # one in the OTHER light slot: never called


def _night_thunk_va(image, kind):
    """The patched call's target, checked to be the kind's .fastr thunk."""
    site = NIGHT[kind][0]
    off = site - 0x400000
    assert image[off] == 0xE8
    target = site + 5 + struct.unpack_from("<i", image, off + 1)[0]
    _, sec_va, _ = _section(image, pb.FAST_SECTION_NAME)
    assert target == sec_va + getattr(pb, NIGHT_OFF[kind])
    return target


def _room_end(off_name):
    """Where the thunk at `off_name` must end: the next night thunk's
    offset, or the section's end."""
    i = NIGHT_OFFS.index(off_name)
    return (getattr(pb, NIGHT_OFFS[i + 1]) if i + 1 < len(NIGHT_OFFS)
            else pb.FAST_SECTION_SIZE)


@pytest.mark.parametrize("kind", NIGHT_KINDS)
def test_night_site_bytes(pristine, full_fast, kind):
    """Each night site is a 5-byte call of its target in the pristine exe,
    now a call of its thunk; the instruction after it is untouched."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    site, orig, target = NIGHT[kind]
    off = site - 0x400000
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    ins = list(md.disasm(pristine[off:off + 16], site))
    assert pristine[off:off + 5].hex() == orig
    assert (ins[0].mnemonic, ins[0].op_str) == ("call", f"{target:#x}")
    assert (ins[1].mnemonic, ins[1].op_str) == NIGHT_NEXT[kind]
    thunk = _night_thunk_va(full_fast, kind)
    assert full_fast[off:off + 5] == b"\xe8" + struct.pack("<i", thunk - (site + 5))
    assert full_fast[off + 5:off + 16] == pristine[off + 5:off + 16]


@pytest.mark.parametrize("kind", ["stamp2_light", "stamp01_light"])
def test_stamp_thunk_disassembly(full_fast, kind):
    """A stamp thunk (the bg copy's shape): jmp to the hook, the stack
    exactly as the stamp sees it (return address, 12 cdecl arguments), or to
    the stamp when the slot is 0. eax is free: both stamps load it before
    reading it, and no caller reads what they return (render.md). Both calls
    of one stamp share its thunk."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    va = _night_thunk_va(full_fast, kind)
    other = kind.replace("light", "bld")
    assert _night_thunk_va(full_fast, other) == va
    slot, target = getattr(pb, NIGHT_SLOT[kind]), NIGHT[kind][2]
    sec_off, sec_va, _ = _section(full_fast, pb.FAST_SECTION_NAME)
    code = full_fast[sec_off + (va - sec_va):][:0x20]
    ins = list(Cs(CS_ARCH_X86, CS_MODE_32).disasm(code, va))[:5]
    assert [(i.mnemonic, i.op_str) for i in ins] == [
        ("mov", f"eax, dword ptr [{slot:#x}]"),
        ("test", "eax, eax"),
        ("je", f"{ins[4].address:#x}"),
        ("jmp", "eax"),
        ("jmp", f"{target:#x}"),
    ]
    end = ins[-1].address + ins[-1].size - sec_va
    stop = _room_end(NIGHT_OFF[kind])
    assert end <= stop
    assert not any(full_fast[sec_off + end:sec_off + stop])


@pytest.mark.parametrize("kind", LIGHT_KINDS)
def test_light_thunk_disassembly(full_fast, kind):
    """A light flush thunk (the bg flush's shape): pushfd / pushad, call the
    hook in its slot if set, popad / popfd, then jmp to the call's original
    target, whose stack (the return address after the site, its arguments)
    and registers are the site's."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    va = _night_thunk_va(full_fast, kind)
    slot, target = getattr(pb, NIGHT_SLOT[kind]), NIGHT[kind][2]
    sec_off, sec_va, _ = _section(full_fast, pb.FAST_SECTION_NAME)
    code = full_fast[sec_off + (va - sec_va):][:0x20]
    ins = list(Cs(CS_ARCH_X86, CS_MODE_32).disasm(code, va))[:9]
    assert [(i.mnemonic, i.op_str) for i in ins] == [
        ("pushfd", ""),
        ("pushal", ""),
        ("mov", f"eax, dword ptr [{slot:#x}]"),
        ("test", "eax, eax"),
        ("je", f"{ins[6].address:#x}"),
        ("call", "eax"),
        ("popal", ""),
        ("popfd", ""),
        ("jmp", f"{target:#x}"),
    ]
    end = ins[-1].address + ins[-1].size - sec_va
    stop = _room_end(NIGHT_OFF[kind])
    assert end <= stop
    assert not any(full_fast[sec_off + end:sec_off + stop])


STAMP_ARGS_AT = STACK_TOP - 0x200
SITE_REGS = {"eax": 0x0A0A0A0A, "ecx": 0x0C0C0C0C, "edx": 0x0D0D0D0D,
             "ebx": 0x0B0B0B0B, "ebp": 0x0E0E0E0E, "esi": 0x05050505,
             "edi": 0x0D10D10D}


def _stamp_case(emu, kind, seed):
    """A clipped stamp (path P2 or P3) on a light map at the site: the 12
    arguments written where the caller pushed them. Returns (args, lm_va, n)."""
    from test_render_kernels import (LM_MARGIN, LM_ROWS, LM_STRIDE, _clipped,
                                     _lm_initial, _lm_size, _rle_shape)
    rng = random.Random(seed)
    w, h = 70, 50
    shape = _rle_shape(rng, w, h)
    lm0 = _lm_initial(rng, _lm_size())
    lm_va, shape_va = emu.alloc(len(lm0)), emu.alloc(len(shape))
    emu.write(lm_va, lm0)
    emu.write(shape_va, shape)
    if NIGHT[kind][2] == STAMP2:          # screen coordinates, halved
        clip = _clipped(w, h, -9, 31, 2 * LM_STRIDE, 2 * LM_ROWS)        # P2
    else:
        clip = _clipped(w, h, 40, LM_ROWS - 30, LM_STRIDE, LM_ROWS)      # P3
    args = (lm_va + LM_MARGIN, shape_va, 0x5EB0, *clip)
    for i, a in enumerate(args):
        emu.w32(STAMP_ARGS_AT + 4 * i, a)
    return args, lm_va, len(lm0)


def _stamp_run(image, kind, eflags, hook=None):
    """Run the site's call up to its return (site + 5). Returns (light map,
    GPRs, eflags, the stack from 0x40 below the arguments to 0x40 past them,
    the hook calls seen as (return address, 12 arguments))."""
    from unicorn.x86_const import UC_X86_REG_EFLAGS
    site = NIGHT[kind][0]
    emu = Emu(image, heap_size=0x400000)
    args, lm_va, n = _stamp_case(emu, kind, 40 + STAMP_KINDS.index(kind))
    seen = []
    if hook:
        def fake(e):
            esp = e.reg("esp")
            seen.append((_u32(e, esp), tuple(_u32(e, esp + 4 + 4 * i) for i in range(12))))
            return hook(e)
        emu.import_hook(getattr(pb, NIGHT_SLOT[kind]), fake)
    emu.uc.reg_write(UC_X86_REG_EFLAGS, eflags)
    emu.run_range(site, site + 5, {**SITE_REGS, "esp": STAMP_ARGS_AT},
                  max_insns=20_000_000)
    regs = {r: emu.reg(r) for r in GPRS}
    stack = emu.read(STAMP_ARGS_AT - 0x40, 0x40 + 0x30 + 0x40)
    return (emu.read(lm_va, n), regs, emu.uc.reg_read(UC_X86_REG_EFLAGS), stack,
            seen, args)


@pytest.mark.parametrize("eflags", FLAG_PATTERNS, ids=["flags-set", "flags-clear"])
@pytest.mark.parametrize("kind", STAMP_KINDS)
def test_stamp_thunk_without_hook_is_the_original(pristine, full_fast, kind, eflags):
    """Slot 0: the call through the thunk is the pristine call -- the same
    light map, every register and the flags at the return, and the same
    stack (the stamp writes into its own argument slots; the thunk pushes
    nothing)."""
    want = _stamp_run(pristine, kind, eflags)
    assert _u32(Emu(full_fast), getattr(pb, NIGHT_SLOT[kind])) == 0
    got = _stamp_run(full_fast, kind, eflags)
    assert got[:4] == want[:4]


def test_stamp_cases_are_not_vacuous(pristine):
    """Every stamp case writes light (the original, in the pristine exe)."""
    for kind in STAMP_KINDS:
        emu = Emu(pristine, heap_size=0x400000)
        _, lm_va, n = _stamp_case(emu, kind, 40 + STAMP_KINDS.index(kind))
        before = emu.read(lm_va, n)
        after = _stamp_run(pristine, kind, 0x002)[0]
        assert after != before, kind


@pytest.mark.parametrize("kind", STAMP_KINDS)
def test_stamp_thunk_jumps_to_the_hook(full_fast, kind):
    """With a hook: it is reached by jmp, so it sees the caller's return
    address (site + 5) and the 12 arguments in place; it returns straight to
    the caller, which pops them (cdecl). The callee-saved registers and esp
    are the site's, and the light map is untouched (the hook only queues)."""
    site = NIGHT[kind][0]

    def hook(e):
        for r in ("eax", "ecx", "edx"):
            e.set(r, 0xDEAD0000)              # caller-saved: a C hook may change them
        return 0                              # cdecl: the caller cleans the stack
    lm, regs, _, _, seen, args = _stamp_run(full_fast, kind, 0x002, hook)
    assert seen == [(site + 5, args)]
    assert regs["esp"] == STAMP_ARGS_AT
    for r in ("ebx", "ebp", "esi", "edi"):
        assert regs[r] == SITE_REGS[r], r
    emu = Emu(full_fast, heap_size=0x400000)
    _, lm_va, n = _stamp_case(emu, kind, 40 + STAMP_KINDS.index(kind))
    assert lm == emu.read(lm_va, n)


def _light_run(image, kind, eflags, hook=None, other=None):
    """Run a light site's call up to its original target. Returns (GPRs,
    eflags, the stack from esp up, 0x40 bytes)."""
    from unicorn.x86_const import UC_X86_REG_EFLAGS
    site, _, target = NIGHT[kind]
    emu = Emu(image)
    slot = getattr(pb, NIGHT_SLOT[kind])
    if hook:
        emu.hook(FAKE_LIGHT, hook)
        emu.w32(slot, FAKE_LIGHT)
    if other:
        wrong = (pb.FAST_HOOK_LIGHT_END if slot == pb.FAST_HOOK_LIGHT_SYNC
                 else pb.FAST_HOOK_LIGHT_SYNC)
        emu.hook(FAKE_OTHER, other)
        emu.w32(wrong, FAKE_OTHER)
    esp0 = STACK_TOP - 0x200
    for i in range(16):                   # the call's arguments, as pushed
        emu.w32(esp0 + 4 * i, 0xA0000000 + i)
    emu.uc.reg_write(UC_X86_REG_EFLAGS, eflags)
    emu.run_range(site, target, {**SITE_REGS, "esp": esp0})
    out = {r: emu.reg(r) for r in GPRS}
    return out, emu.uc.reg_read(UC_X86_REG_EFLAGS), emu.read(out["esp"], 0x40)


@pytest.mark.parametrize("eflags", FLAG_PATTERNS, ids=["flags-set", "flags-clear"])
@pytest.mark.parametrize("kind", LIGHT_KINDS)
def test_light_thunk_emulated(pristine, full_fast, kind, eflags):
    """At the call's original target every register, the flags and the
    stack (the return address after the site, then the arguments) are the
    pristine run's: with the slot at 0, and with a hook that clobbers every
    register but esp and the flags (pushad/popad and pushfd/popfd put them
    back). The hook is called once, below the flags and the pushad frame,
    returning into the thunk. The other light slot is never called."""
    from unicorn.x86_const import UC_X86_REG_EFLAGS
    site = NIGHT[kind][0]
    esp0 = STACK_TOP - 0x200
    want = _light_run(pristine, kind, eflags)
    assert want[0]["esp"] == esp0 - 4 and want[1] == eflags
    assert struct.unpack_from("<I", want[2])[0] == site + 5

    wrong = []
    never = lambda e: wrong.append(1) or 0
    assert _u32(Emu(full_fast), getattr(pb, NIGHT_SLOT[kind])) == 0
    assert _light_run(full_fast, kind, eflags, other=never) == want

    seen = []

    def hook(e):
        esp = e.reg("esp")
        seen.append((esp, _u32(e, esp)))
        for i, r in enumerate(("eax", "ecx", "edx", "ebx", "ebp", "esi", "edi")):
            e.set(r, 0xDEAD0000 + i)
        e.uc.reg_write(UC_X86_REG_EFLAGS, eflags ^ 0x8D5)
        return 0
    assert _light_run(full_fast, kind, eflags, hook, other=never) == want
    thunk = _night_thunk_va(full_fast, kind)
    assert len(seen) == 1
    assert seen[0][0] == esp0 - 4 - 4 - 32 - 4
    assert thunk < seen[0][1] < thunk + 0x20
    assert wrong == []


# ------------------------------------------- nothing jumps into a replaced byte
# Every hook site, old and new: (va, length). A branch to site + 1 .. site +
# length - 1 would now land inside the jmp/call or on a dead NOP.
SITE_RANGES = {"loader": (LOADER_SITE, 5), "bg": (BG_SITE, 5),
               "conv": (0x0040FBD1, 10), "flush": (FLUSH_SITE, 5),
               "bg1": (BG1_SITE, 5),
               **{k: (v[0], len(bytes.fromhex(v[1]))) for k, v in V3.items()},
               **{k: (v[0], 5) for k, v in NIGHT.items()}}
# Functions decoded from their start (each decode must end exactly at its
# ret + 1, or it has desynced): a byte-level candidate inside one is real only
# if an instruction starts there.
KNOWN_FUNCS = [(0x0040C420, 0x0040C545), (0x0040FB60, 0x0040FE02),
               (0x0040FE10, 0x00410161), (0x00410170, 0x004104CD),
               (0x004106C0, 0x00410956), (0x0041B1B0, 0x0041B351),
               # the stamps' callers: the light callback and the building
               # Draw (its switch table at 0x0046017C, after the ret, holds
               # 0x0045FF10 / 0x0045FF1B only)
               (0x0041E2E0, 0x0041E4C0), (0x0045F6E0, 0x00460179)]


def _exec_sections(image):
    pe = struct.unpack_from("<I", image, 0x3C)[0]
    nsec = struct.unpack_from("<H", image, pe + 6)[0]
    optsz = struct.unpack_from("<H", image, pe + 20)[0]
    base = struct.unpack_from("<I", image, pe + 24 + 28)[0]
    for i in range(nsec):
        o = pe + 24 + optsz + 40 * i
        _, rva, rs, rp = struct.unpack_from("<4I", image, o + 8)
        if struct.unpack_from("<I", image, o + 36)[0] & 0x20000000:   # executable
            yield image[o:o + 8].rstrip(b"\0").decode(), base + rva, image[rp:rp + rs]


def _branch_candidates(image):
    """Every byte offset in every executable section that, decoded as a
    relative branch or call (jcc / jmp short, loop / jcxz, call / jmp rel32,
    jcc rel32), targets a replaced byte: a superset of the real ones (a
    byte-level scan also finds ModRM and immediate bytes). [(site kind, va,
    target)]."""
    import numpy as np
    out = []
    lo_hi = [(k, va + 1, va + n) for k, (va, n) in SITE_RANGES.items()]
    names = []
    for name, va0, raw in _exec_sections(image):
        names.append(name)
        a = np.frombuffer(raw, np.uint8).astype(np.int64)
        n = len(a)
        i = np.arange(n)
        cands = []
        m = ((a >= 0x70) & (a <= 0x7F)) | (a == 0xEB) | ((a >= 0xE0) & (a <= 0xE3))
        idx = i[:-1][m[:-1]]
        rel = a[idx + 1]
        cands.append((idx, idx + 2 + np.where(rel >= 128, rel - 256, rel)))

        def rel32(at):
            v = a[at] | (a[at + 1] << 8) | (a[at + 2] << 16) | (a[at + 3] << 24)
            return np.where(v >= 1 << 31, v - (1 << 32), v)
        idx = i[:-4][(a[:-4] == 0xE8) | (a[:-4] == 0xE9)]
        cands.append((idx, idx + 5 + rel32(idx + 1)))
        idx = i[:-5][(a[:-5] == 0x0F) & (a[1:-4] >= 0x80) & (a[1:-4] <= 0x8F)]
        cands.append((idx, idx + 6 + rel32(idx + 2)))
        for idx, tgt in cands:
            tgt = tgt + va0
            for kind, lo, hi in lo_hi:
                for j in np.nonzero((tgt >= lo) & (tgt < hi))[0]:
                    out.append((kind, va0 + int(idx[j]), int(tgt[j])))
    return names, out


@pytest.fixture(scope="module")
def scan(full_fast):
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    starts = {}
    for lo, hi in KNOWN_FUNCS:
        off, seen_end, s = lo - 0x400000, 0, set()
        for ins in md.disasm(full_fast[off:off + (hi - lo)], lo):
            s.add(ins.address)
            seen_end = ins.address + ins.size
        assert seen_end == hi, f"{lo:#x}: the decode desynced"
        starts[(lo, hi)] = s
    names, cands = _branch_candidates(full_fast)
    return names, cands, starts


@pytest.mark.parametrize("kind", KINDS)
def test_nothing_jumps_into_the_replaced_bytes(full_fast, scan, kind):
    """No relative jump or call anywhere in the shipping build's executable
    sections (.text with its tail stubs, .wzoom, .hudsc and .fastr) targets
    site + 1 .. site + n - 1 of any hook site. Each byte-level candidate must
    be inside a function decoded from its start, where no instruction starts
    at it (a ModRM or immediate byte). And no dword anywhere in the image
    holds such an address (a jump table or a pushed return address)."""
    names, cands, starts = scan
    assert names[0] == ".text" and {".wzoom", ".hudsc", ".fastr"} <= set(names)
    assert kind in SITE_RANGES
    for k, at, target in cands:
        if k != kind:
            continue
        funcs = [s for (lo, hi), s in starts.items() if lo <= at < hi]
        assert funcs, f"{at:#x} -> {target:#x}: outside every decoded function"
        assert at not in funcs[0], f"{at:#x} is a real branch to {target:#x}"
    va, n = SITE_RANGES[kind]
    for t in range(va + 1, va + n):
        assert struct.pack("<I", t) not in full_fast, hex(t)
