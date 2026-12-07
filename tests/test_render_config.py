"""BeachLifeRender's settings logic (native/render/config.c), through the x64
test library: the thread-count rules and the ABI gate."""
import configparser

import pytest

from paths import ROOT

INI = ROOT / "assets" / "render" / "BeachLifeRender.ini"


@pytest.mark.parametrize("value,logical,expected", [
    ("auto", 16, 7), (None, 16, 7), ("", 16, 7), ("junk", 16, 7),
    ("-3", 16, 7), ("OFF", 16, -1), (" off\r", 16, -1), ("\toff \t", 16, -1),
    ("0", 16, 0), ("1", 16, 0), ("4", 16, 3), ("99", 16, 7), ("8", 16, 7),
    ("auto", 1, 0), ("auto", 2, 1), ("auto", 64, 7),
    # GetPrivateProfileString keeps an inline comment: cut at ';', then trim
    ("off ; x", 16, -1), ("2;x", 16, 1), ("auto ; y", 16, 7), ("off;", 16, -1),
    ("; only a comment", 16, 7), (" 4\t; four threads", 16, 3),
])
def test_parse_threads_values(render_lib, value, logical, expected):
    assert render_lib.parse_threads(value, logical) == expected


@pytest.mark.parametrize("logical,workers",
                         [(1, 0), (2, 1), (4, 3), (8, 7), (32, 7), (64, 7)])
def test_thread_count_rules(render_lib, logical, workers):
    assert render_lib.parse_threads("auto", logical) == workers


def test_init_declines_other_abi(render_lib):
    assert render_lib.abi_ok(8) == 1
    for abi in (0, 1, 2, 3, 4, 5, 6, 7, 9, 0x108):
        assert render_lib.abi_ok(abi) == 0, abi


def test_abi_8(render_lib):
    """Interface version 8: blr_init(abi, hooks_out, flush_out, more_out,
    night_out, ground_out, sprite_out, unlit_out, sprite01_out). A version-7
    exe (eight arguments) is declined; config.h agrees with
    render_lib.BLR_ABI."""
    from render_lib import BLR_ABI
    assert BLR_ABI == 8
    assert "#define BLR_ABI 8\n" in (ROOT / "native" / "render" / "config.h").read_text()
    assert render_lib.abi_ok(8) == 1
    assert render_lib.abi_ok(7) == 0 and render_lib.abi_ok(9) == 0


def test_shipped_ini_is_auto():
    cp = configparser.ConfigParser()
    cp.read(INI, encoding="ascii")
    assert cp["Render"]["Threads"] == "auto"
    comments = "\n".join(l for l in INI.read_text("ascii").splitlines()
                         if l.lstrip().startswith(";")).lower()
    for word in ("auto", "number", "off"):
        assert word in comments


# config.c's blr_parse_bgcache: `[Render] BackgroundCache` as bgcache.h's
# mode (0 off, 1 on, 2 verify). Cut at ';' and trimmed like Threads; anything
# else, a missing key included, is the default: on.
@pytest.mark.parametrize("value,mode", [
    (None, 1), ("", 1), ("on", 1), (" On ; x", 1), ("junk", 1), ("ON", 1),
    ("off", 0), ("OFF\r\n", 0), ("\toff ; the cache", 0), ("off;", 0),
    ("verify", 2), (" Verify\t", 2), ("verify ; slow", 2),
    ("offx", 1), ("verif", 1), ("; only a comment", 1), ("2", 1),
])
def test_parse_bgcache_values(render_lib, value, mode):
    assert render_lib.parse_bgcache(value) == mode


# config.c's blr_parse_bgcache_sea: `[Render] BackgroundCacheSea` as 0 / 1.
# The opposite default to BackgroundCache: only `on` (any case, trimmed, cut
# at ';') turns it on; anything else, a missing key included, is off.
@pytest.mark.parametrize("value,want", [
    (None, 0), ("", 0), ("on", 1), ("ON", 1), (" On\t", 1), (" on ; comment", 1),
    ("on\r\n", 1), ("off", 0), ("1", 0), ("yes", 0), ("true", 0), ("junk", 0),
    ("verify", 0), ("onx", 0), ("; on", 0), ("o n", 0),
])
def test_parse_bgcache_sea_values(render_lib, value, want):
    assert render_lib.parse_bgcache_sea(value) == want


def test_shipped_ini_has_sea_off_right_after_background_cache():
    lines = INI.read_text("ascii").splitlines()
    at = next(i for i, l in enumerate(lines) if l.startswith("BackgroundCache="))
    assert lines[at + 1] == "; BackgroundCacheSea=off  draw the sea at zoom 0 and 1 as before. This is the"
    assert lines[at + 5] == "BackgroundCacheSea=off"
    cp = configparser.ConfigParser()
    cp.read(INI, encoding="ascii")
    assert cp["Render"]["BackgroundCacheSea"] == "off"
    assert "draw the sea faster" not in INI.read_text("ascii")


def test_shipped_ini_has_background_cache_on():
    cp = configparser.ConfigParser()
    cp.read(INI, encoding="ascii")
    assert cp["Render"]["BackgroundCache"] == "on"
    lines = INI.read_text("ascii").splitlines()
    at = next(i for i, l in enumerate(lines) if l.startswith("BackgroundCache="))
    # its own comment block, in the file's style, right above it
    above = []
    for l in reversed(lines[:at]):
        if not l.lstrip().startswith(";"):
            break
        above.append(l.lower())
    comments = "\n".join(above)
    for word in ("backgroundcache=on", "backgroundcache=off",
                 "backgroundcache=verify"):
        assert word in comments, word
    # only off and verify change it: a user trying 0 / no / false is told
    # that those mean on (Threads= takes numbers, this does not)
    for word in ("anything else", "0", "no", "false"):
        assert word in comments, word


# ------------------------------------------------- the settings file's path
# config.c's blr_ini_path: the DLL's own path build, bounded by the buffer.
# dll.c's buffer is MAX_PATH + 16 = 276 bytes.
INI_CAP = 260 + 16


@pytest.mark.parametrize("exe,want", [
    ("C:\\Games\\Beach Life\\BeachLife.exe", "C:\\Games\\Beach Life\\BeachLifeRender.ini"),
    ("D:/x/BeachLife.exe", "D:/x/BeachLifeRender.ini"),
    ("BeachLife.exe", "BeachLifeRender.ini"),
])
def test_ini_path_beside_the_exe(render_lib, exe, want):
    assert render_lib.ini_path(exe, INI_CAP) == want


def test_ini_path_that_just_fits(render_lib):
    folder = "C:\\" + "d" * 253 + "\\"               # 257 chars
    assert len(folder) + len("BeachLifeRender.ini") + 1 == INI_CAP + 1
    folder = folder[:-2] + "\\"                       # 256: exactly INI_CAP
    assert render_lib.ini_path(folder + "a", INI_CAP) == folder + "BeachLifeRender.ini"


def test_ini_path_too_long_is_refused_without_overrun(render_lib):
    """A folder of 257 characters (an exe path of 258 or 259, still under
    MAX_PATH) needs 277 bytes: refused, and nothing written past the cap."""
    folder = "C:\\" + "d" * 253 + "\\"
    assert render_lib.ini_path(folder + "a", INI_CAP) is None


@pytest.mark.parametrize("pixels,nthreads,expected", [
    (0, 8, 1), (64 * 64, 8, 1), (65535, 8, 1), (65536, 8, 8),
    (2560 * 1440, 8, 8), (1920 * 1080, 4, 4), (2560 * 1440, 1, 1),
    (65535, 1, 1), (0xFFFFFFFF, 8, 8),
])
def test_small_jobs_stay_on_the_calling_thread(render_lib, pixels, nthreads,
                                               expected):
    """A job under BLR_MIN_PARALLEL_PIXELS never wakes the pool."""
    assert render_lib.threads_for(pixels, nthreads) == expected


# ------------------------------------------------ the conversion hooks' gates
# config.c's blr_haze_ok / blr_zoom0_ok: a version-3 conversion hook returns
# 0 (the exe then runs its own code) unless they hold. The original never ends
# on a zero or odd size (2^31 / 2^32 iterations: it faults), a pitch shorter
# than a row makes the output rows overlap (the result would depend on the
# band order), and a row count above BLR_MAX_ROWS is the unsigned H - 88 of
# a screen under 88 rows high.
H_UNDER_88 = (0 - 88) & 0xFFFFFFFF                  # rows = H - 88, H = 0


@pytest.mark.parametrize("width,rows,pitch,ok", [
    (1920, 992, 3840, 1), (2560, 1352, 5120, 1), (1366, 680, 2752, 1),
    (2, 1, 4, 1), (22, 0x8000, 44, 1),
    (0, 992, 3840, 0), (1921, 992, 3842, 0), (21, 5, 64, 0),
    (1920, 0, 3840, 0), (1920, H_UNDER_88, 3840, 0), (1920, 0x8001, 3840, 0),
    (1920, 992, 3838, 0), (0x80000000, 5, 0xFFFFFFFF, 0),
])
def test_haze_gate(render_lib, width, rows, pitch, ok):
    """Zoom 1/2 haze: width even and nonzero, rows 1 .. BLR_MAX_ROWS, pitch
    >= 2 * width (computed without overflow)."""
    assert render_lib.haze_ok(width, rows, pitch) == ok


@pytest.mark.parametrize("halfw,rows,pitch,ok", [
    (960, 496, 3840, 1), (1280, 676, 5120, 1), (683, 340, 2732, 1),
    (1, 1, 4, 1), (11, 0x8000, 44, 1),
    (0, 496, 3840, 0), (960, 0, 3840, 0), (960, 496, 3839, 0),
    (960, H_UNDER_88 >> 1, 3840, 0), (960, 0x8001, 3840, 0),
    (0x40000000, 5, 0xFFFFFFFF, 0),
])
def test_zoom0_gate(render_lib, halfw, rows, pitch, ok):
    """The zoom-0 conversion and the zoom-0 haze: halfW nonzero (odd is
    fine), rows 1 .. BLR_MAX_ROWS, pitch >= 4 * halfW (without overflow)."""
    assert render_lib.zoom0_ok(halfw, rows, pitch) == ok


@pytest.mark.parametrize("per_row,rows,want", [
    (1920, 992, 1920 * 992), (4 * 1280, 676, 4 * 1280 * 676), (0, 5, 0),
    (0xFFFFFFFF, 2, 0xFFFFFFFF), (0x10000, 0x10000, 0xFFFFFFFF),
])
def test_output_pixels_saturate(render_lib, per_row, rows, want):
    """The pixel count the hooks hand blr_threads_for: per_row * rows,
    saturated at 2^32 - 1."""
    assert render_lib.out_pixels(per_row, rows) == want


# ------------------------------------------------------- the CPUs it uses
# Threads=auto is sized from the CPUs in the process's affinity mask, and the
# main thread goes on the mask's lowest CPU (not CPU 0, which Process Lasso
# or `start /affinity` may have taken away).
@pytest.mark.parametrize("mask,count,lowest", [
    (0, 0, 0), (1, 1, 0), (0b110, 2, 1), (0xFFFF, 16, 0), (0xFFFE, 15, 1),
    (0xF0F0, 8, 4), (1 << 63, 1, 63), ((1 << 64) - 1, 64, 0),
])
def test_cpu_count_and_lowest_cpu(render_lib, mask, count, lowest):
    assert render_lib.cpu_count(mask) == count
    assert render_lib.lowest_cpu(mask) == lowest


@pytest.mark.parametrize("mask,workers", [
    (0b1, 0), (0b100, 0), (0b110, 1), (0xFFFE, 7), (0xF0, 3),
])
def test_auto_workers_follow_the_process_mask(render_lib, mask, workers):
    """A process restricted to 1 CPU gets 0 workers; the cap of 8 holds."""
    assert render_lib.parse_threads("auto", render_lib.cpu_count(mask)) == workers


# config.c's blr_worker_mask: the process's CPUs minus main_cpu, and minus
# main_cpu's SMT sibling(s) only when at least 2 CPUs remain after that; main_cpu
# alone when nothing else is left.
@pytest.mark.parametrize("proc,main_cpu,sib,want", [
    (0xFFFF, 0, 0b10, 0xFFFC),          # 16 CPUs, SMT: sibling dropped
    (0xFFFF, 0, 0, 0xFFFE),             # no SMT
    (0b111, 0, 0b10, 0b110),            # 3 CPUs, SMT: dropping it leaves one
    (0b1111, 0, 0b10, 0b1100),          # 4 CPUs, SMT: two remain
    (0b11, 0, 0b10, 0b10),              # main and its sibling only
    (0b1, 0, 0, 0b1),                   # one CPU: share it
    (0b1110, 1, 0b1, 0b1100),           # CPU 0 not in the mask: sib outside
    (0b11100, 2, 0b1000, 0b11000),      # 3 CPUs from 2, SMT: keep the sibling
    (0b111100, 2, 0b1000, 0b110000),    # 4 CPUs from 2, SMT: drop it
])
def test_worker_mask_rule(render_lib, proc, main_cpu, sib, want):
    assert render_lib.worker_mask(proc, main_cpu, sib) == want


# config.c's blr_conv_threads: blr_convert's thread count. A pitch shorter
# than a row (pitch < 2 * width bytes) makes the output rows overlap; the
# original handles it, top-down, without faulting, so the hook runs it on one
# thread in that order.
@pytest.mark.parametrize("width,rows,pitch,nthreads,want", [
    (1920, 992, 3840, 8, 8), (2560, 1352, 5200, 8, 8),
    (1920, 992, 3839, 8, 1), (1920, 992, 0, 8, 1), (1920, 992, 1920, 8, 1),
    (64, 64, 128, 8, 1),                # under BLR_MIN_PARALLEL_PIXELS
    (1920, 992, 3840, 1, 1), (0x80000000, 1, 0xFFFFFFFF, 8, 1),
])
def test_conv_threads(render_lib, width, rows, pitch, nthreads, want):
    assert render_lib.conv_threads(width, rows, pitch, nthreads) == want
