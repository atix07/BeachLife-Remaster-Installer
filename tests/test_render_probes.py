"""probe_frame_time.py, sample_render.py, probe_light_stats.py and
probe_bg_cache.py: the profiling tools for the fast-render work. There is no
live game in a test, so the arithmetic and the function lookup are exercised
on plain data and on the pristine image."""
import ctypes
import re
import struct

import pytest

import probe_bg_cache as B
import probe_frame_time as F
import probe_light_stats as L
from paths import ROOT

ROOT_NATIVE = ROOT / "native" / "render"
import sample_render as S

PRISTINE_NEEDED = "no development Beach Life install"


def test_summarize_converts_kticks_to_ms():
    r = F.summarize([4600] * 3, [92000] * 3, 4600)
    assert r["update"]["avg"] == pytest.approx(1.0)
    assert r["render"]["median"] == pytest.approx(20.0)
    assert r["render_share"] == pytest.approx(20 / 21)


def test_summarize_has_every_statistic():
    r = F.summarize([4600, 9200], [46000, 92000], 4600)
    for key in ("update", "render", "total"):
        assert set(r[key]) == {"avg", "median", "p95", "max"}
    assert r["total"]["max"] == pytest.approx(22.0)


def test_function_start_finds_the_hot_pass():
    from paths import PRISTINE_EXE, have_game
    if not have_game():
        pytest.skip(PRISTINE_NEEDED)
    img = PRISTINE_EXE.read_bytes()
    assert S.function_start(img, 0x00401507) == 0x00401350
    assert S.function_start(img, 0x0040FD45) == 0x0040FB60
    assert S.function_start(img, 0x00405C4A) == 0x00405B20


def test_function_start_outside_text_is_none():
    img = bytes(0x2000)
    assert S.function_start(img, 0x00300000) is None
    assert S.function_start(img, 0x00500000) is None


def test_by_function_sums_and_sorts():
    from paths import PRISTINE_EXE, have_game
    if not have_game():
        pytest.skip(PRISTINE_NEEDED)
    img = PRISTINE_EXE.read_bytes()
    counts = {0x00401507: 5, 0x004013DE: 3, 0x0040FD45: 4}
    assert S.by_function(img, counts) == [(0x00401350, 8), (0x0040FB60, 4)]


def _mapped_dll():
    """The committed BeachLifeRender.dll laid out as the loader maps it, at
    an arbitrary base, and a read(va, n) over it like Process.read."""
    import pefile
    from paths import ROOT
    pe = pefile.PE(str(ROOT / "assets" / "render" / "BeachLifeRender.dll"))
    image = pe.get_memory_mapped_image()
    base = 0x6A000000

    def read(va, n):
        off = va - base
        if off < 0 or off + n > len(image):
            raise OSError(f"ReadProcessMemory 0x{va:08X} failed")
        return image[off:off + n]
    return pe, base, read


def test_export_address_resolves_the_stats():
    """The export-table walk finds blr_light_stats (and any other export) at
    the address the PE says, relative to wherever the DLL was loaded."""
    pe, base, read = _mapped_dll()
    want = {e.name.decode(): e.address for e in pe.DIRECTORY_ENTRY_EXPORT.symbols}
    assert L.export_address(read, base, L.STATS_EXPORT) == base + want["blr_light_stats"]
    assert L.export_address(read, base, "blr_init") == base + want["blr_init"]
    assert L.export_address(read, base, "blr_light") is None
    assert L.export_address(read, base, "no_such_export") is None


def test_summarize_light_counters():
    r = L.summarize([(10, 1, 4, 0), (30, 3, 2, 5), (20, 2, 9, 0), (20, 2, 9, 1)])
    assert r == {"queued": (10, 20, 30), "sync_flushes": (1, 2, 3),
                 "final_applied": (2, 9, 9), "late_applied": (0, 1, 5)}


def test_light_stats_layout():
    """blr_light_stats as the DLL lays it out (lightqueue.h BlrLightStats):
    four uint32 in this order, the fourth appended after the original
    three."""
    assert L.COUNTERS == ("queued", "sync_flushes", "final_applied", "late_applied")
    assert L.STATS_SIZE == 16
    h = (ROOT_NATIVE / "lightqueue.h").read_text(encoding="ascii")
    body = h[h.index("typedef struct {\n    uint32_t queued;"):]
    body = body[:body.index("} BlrLightStats;")]
    fields = [line.split()[1].rstrip(";") for line in body.splitlines()
              if line.strip().startswith("uint32_t")]
    assert tuple(fields) == L.COUNTERS


def test_stat_without_samples_does_not_divide():
    assert F._stat([]) == {"avg": 0.0, "median": 0.0, "p95": 0.0, "max": 0.0}
    r = F.summarize([], [], 4600)
    assert r["total"]["avg"] == 0.0 and r["render_share"] == 0.0


class _FakeProcess:
    """probe_frame_time's Process over a game whose counters read `value`."""
    def __init__(self, value):
        self.value = value

    def __call__(self, pid):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, address, size):
        return self.value.to_bytes(4, "little") * (size // 4)


@pytest.mark.parametrize("seconds,value,want", [
    ("0", 0x1000, "no samples"),            # no time to take a sample
    ("0.05", 0, "n/a"),                     # samples, all zero: no fps
])
def test_frame_time_main_without_usable_samples(monkeypatch, capsys, seconds,
                                                value, want):
    monkeypatch.setattr(F.os, "name", "nt")
    monkeypatch.setattr(F, "find_pids", lambda name: [1234])
    monkeypatch.setattr(F, "tsc_mhz", lambda: 4600)
    monkeypatch.setattr(F, "Process", _FakeProcess(value))
    rc = F.main([seconds])
    out = capsys.readouterr().out
    assert want in out
    assert rc == (1 if want == "no samples" else 0)


def _bgc_header_fields():
    """BlrBgcStats as bgcache.h declares it: [(name, count)] in order, and
    BLR_BGC_SITES."""
    h = (ROOT_NATIVE / "bgcache.h").read_text(encoding="ascii")
    sites = int(re.search(r"#define BLR_BGC_SITES (\d+)", h).group(1))
    body = h[h.index("typedef struct {"):h.index("} BlrBgcStats;")]
    body = body[len("typedef struct {"):].replace("uint32_t", "").replace(";", "")
    out = []
    for name in (n.strip() for n in body.split(",")):
        m = re.fullmatch(r"(\w+)\[BLR_BGC_SITES\]", name)
        out.append((m.group(1), sites) if m else (name, 1))
    return out, sites


def test_bg_cache_stats_layout():
    """blr_bg_cache_stats as the DLL lays it out (bgcache.h BlrBgcStats):
    twelve uint32 in the probe's order, then site_writes[BLR_BGC_SITES], 100
    bytes, the same as a packed C struct of those fields."""
    fields, sites = _bgc_header_fields()
    assert fields[-1] == ("site_writes", sites)
    assert tuple(n for n, c in fields[:-1]) == B.FIELDS
    assert all(c == 1 for _, c in fields[:-1])
    assert len(B.SITES) == sites == 13

    class Packed(ctypes.Structure):
        _pack_ = 1
        _fields_ = [(n, ctypes.c_uint32 * c if c > 1 else ctypes.c_uint32)
                    for n, c in fields]
    assert B.STATS_SIZE == ctypes.sizeof(Packed) == 100
    assert Packed.site_writes.offset == 4 * len(B.FIELDS)

    raw = struct.pack("<25I", *range(1, 26))
    s = B.parse(raw)
    assert [s[k] for k in B.FIELDS] == list(range(1, 13))
    assert s["site_writes"] == tuple(range(13, 26))


def test_bg_cache_site_names_are_the_patch_order():
    """The probe's site names are the patch's dirty sites (FAST_GROUND_SITES,
    unmap rows left out) in their order, which is dll.c's DIRTY_RET order:
    the return address site + 5 of each, so a counter cannot be shown under
    another site's name."""
    import patch_beachlife as P
    dirty = [(k, v[0]) for k, v in P.FAST_GROUND_SITES.items()
             if v[2] == P.FAST_HOOK_DIRTY]
    assert B.SITES == tuple(k for k, _ in dirty)
    src = (ROOT_NATIVE / "dll.c").read_text(encoding="ascii")
    table = src[src.index("DIRTY_RET[BLR_BGC_SITES] = {"):]
    table = table[:table.index("};")]
    rets = [int(x, 16) for x in re.findall(r"0x([0-9A-Fa-f]{8})u", table)]
    assert rets == [site + 5 for _, site in dirty]


def _snap(**kw):
    s = {k: 0 for k in B.FIELDS}
    s["site_writes"] = (0,) * len(B.SITES)
    s.update(kw)
    return s


def test_bg_cache_summary():
    """The window between two snapshots: frames, frames off and their share,
    writes per second by site name (and the writes at no known site), the
    other counters' increase; a counter that wrapped still subtracts."""
    sw0 = [0] * 13
    sw1 = [0] * 13
    sw1[B.SITES.index("restore_tile")] = 10
    sw1[B.SITES.index("bake_bld_a")] = 2
    a = _snap(mode=1, frames=1000, frames_off=100, longest_off=30, writes=5,
              unmaps=7, handed_back=0xFFFFFFF0, mismatches=0, site_writes=tuple(sw0))
    b = _snap(mode=1, frames=1000 + 1650, frames_off=100 + 330, longest_off=45,
              writes=5 + 13, unmaps=9, handed_back=0x10, mismatches=0,
              site_writes=tuple(sw1))
    w = B.window(a, b, 10.0)
    assert w["frames"] == 1650 and w["frames_off"] == 330
    assert w["share_off"] == pytest.approx(0.2)
    assert w["fps"] == pytest.approx(165.0)
    assert w["writes"] == 13
    assert w["writes_per_s"]["restore_tile"] == pytest.approx(1.0)
    assert w["writes_per_s"]["bake_bld_a"] == pytest.approx(0.2)
    assert w["writes_per_s"][B.OTHER] == pytest.approx(0.1)
    assert set(w["writes_per_s"]) == set(B.SITES) | {B.OTHER}
    assert w["unmaps"] == 2 and w["handed_back"] == 0x20 and w["mismatches"] == 0
    assert w["longest_off_since_start"] == 45


def test_bg_cache_summary_without_frames():
    """No frame in the window (the front end, or a minimised game): no share,
    no division."""
    a = _snap(frames=50)
    w = B.window(a, dict(a), 0.0)
    assert w["frames"] == 0 and w["share_off"] == 0.0 and w["fps"] == 0.0
    assert all(v == 0.0 for v in w["writes_per_s"].values())


def test_bg_cache_longest_run_in_the_window():
    """The longest run of frames off, from consecutive samples: whole
    intervals off add up, an interval partly off ends a run (its off frames
    first) or starts one (its off frames last)."""
    def seq(steps):
        out, f, o = [_snap()], 0, 0
        for df, do in steps:
            f, o = f + df, o + do
            out.append(_snap(frames=f, frames_off=o))
        return out
    # on, a run of 1 + 3 + 3 + 2 = 9 frames, on, a run of 2 + 3 = 5 still going
    assert B.longest_run(seq([(3, 0), (3, 1), (3, 3), (3, 3), (3, 2), (3, 0),
                              (3, 2), (3, 3)])) == 9
    assert B.longest_run(seq([(3, 0), (2, 0)])) == 0
    assert B.longest_run(seq([(0, 0), (4, 4), (0, 0), (4, 4)])) == 8
    assert B.longest_run(seq([])) == 0


def test_bg_cache_per_frame_counters():
    snaps = [_snap(calls=c, served=s, built=b)
             for c, s, b in ((900, 880, 0), (910, 0, 0), (905, 890, 12))]
    r = B.per_frame(snaps)
    assert r == {"calls": (900, 905, 910), "served": (0, 880, 890), "built": (0, 0, 12)}


def test_bg_cache_export_lookup():
    """Both DATA exports resolve in the committed DLL laid out as the loader
    maps it, at the address the PE says."""
    pe, base, read = _mapped_dll()
    want = {e.name.decode(): e.address for e in pe.DIRECTORY_ENTRY_EXPORT.symbols}
    assert B.export_address(read, base, B.STATS_EXPORT) == base + want["blr_bg_cache_stats"]
    assert B.export_address(read, base, B.CTL_EXPORT) == base + want["blr_bg_cache_ctl"]


@pytest.mark.parametrize("pids,base,export,want", [
    ([], None, None, "is not running"),
    ([1234], None, None, "is not loaded"),
    ([1234], 0x6A000000, None, "has no blr_bg_cache_stats export"),
])
def test_bg_cache_main_exits_1_without_game_or_export(monkeypatch, capsys, pids,
                                                       base, export, want):
    monkeypatch.setattr(B.os, "name", "nt")
    monkeypatch.setattr(B, "find_pids", lambda name: pids)
    monkeypatch.setattr(B, "module_base", lambda pid, name: base)
    monkeypatch.setattr(B, "export_address", lambda read, b, name: export)
    monkeypatch.setattr(B, "Process", _FakeProcess(0))
    assert B.main(["0"]) == 1
    assert want in capsys.readouterr().out


def test_bg_cache_main_prints_the_window(monkeypatch, capsys):
    """A run over a fake game whose counters advance with every read: the
    report has the mode, the window and the site names."""
    state = {"n": 0}
    sw = [0] * 13

    class Game(_FakeProcess):
        def read(self, address, size):
            if address == 0x7000:                         # the stats
                state["n"] += 1
                n = state["n"]
                sw[B.SITES.index("restore_tile")] = n
                return struct.pack("<25I", 1, 3 * n, n, 30, 900, 880, 2, 870,
                                   n, 0, 4 * n, 0, *sw)
            if address == 0x7100:                         # the switch
                return struct.pack("<I", 1)
            return bytes(size)

    monkeypatch.setattr(B.os, "name", "nt")
    monkeypatch.setattr(B, "find_pids", lambda name: [1234])
    monkeypatch.setattr(B, "module_base", lambda pid, name: 0x6A000000)
    monkeypatch.setattr(B, "export_address",
                        lambda read, b, name: {B.STATS_EXPORT: 0x7000,
                                               B.CTL_EXPORT: 0x7100}[name])
    monkeypatch.setattr(B, "Process", Game(0))
    assert B.main(["0.05"]) == 0
    out = capsys.readouterr().out
    assert "mode: on" in out
    assert "restore_tile" in out
    assert "frames off" in out and "mismatches" in out


def test_sample_args_without_a_thread(monkeypatch, capsys):
    """No thread of the game could be opened: main_thread finds none, and
    `args` says so instead of failing on handles[None]."""
    import argparse
    monkeypatch.setattr(S, "open_threads", lambda k, pid: {})
    assert S.main_thread(None, {}) is None
    assert S.cmd_args(argparse.Namespace(seconds=0), None, 1234) == 1
    assert "no thread" in capsys.readouterr().out


def test_probe_base_reads_the_loaders_block_address():
    import probe_hud_state as P
    mem = {0x0060BFF8: struct.pack("<I", 1), 0x0060BFFC: struct.pack("<I", 0x02A30000)}
    assert P.probe_base(lambda va, n: mem[va][:n]) == 0x02A30000


def test_probe_base_of_an_older_on_disk_build():
    import probe_hud_state as P
    mem = {0x0060BFF8: bytes(4), 0x0060BFFC: struct.pack("<I", 0x02A30000)}
    assert P.probe_base(lambda va, n: mem[va][:n]) == 0x0060E000
