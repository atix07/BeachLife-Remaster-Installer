"""probe_frame_time.py, sample_render.py and probe_light_stats.py: the
profiling tools for the fast-render work. There is no live game in a test, so the arithmetic and the
function lookup are exercised on plain data and on the pristine image."""
import pytest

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


def test_sample_args_without_a_thread(monkeypatch, capsys):
    """No thread of the game could be opened: main_thread finds none, and
    `args` says so instead of failing on handles[None]."""
    import argparse
    monkeypatch.setattr(S, "open_threads", lambda k, pid: {})
    assert S.main_thread(None, {}) is None
    assert S.cmd_args(argparse.Namespace(seconds=0), None, 1234) == 1
    assert "no thread" in capsys.readouterr().out
