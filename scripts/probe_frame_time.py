#!/usr/bin/env python3
"""probe_frame_time.py -- sample Beach Life's own per-frame timers.

READ-ONLY: it uses ReadProcessMemory and nothing else. Nothing is written to,
injected into, or suspended in the game.

The main loop at 0x004A0A1E brackets each phase with an rdtsc stopwatch
(0x004ECF40 / 0x004ECF60) and stores the delta / 1000, i.e. kilo-TSC-ticks,
in the stats object [0x005BB0A0]:

    +0x24  update (0x004E3900): simulation, input, GUI logic
    +0x20  render (0x004E3A50): drawing and the flip

Run it from the game root with the game in a scenario:

    python installer/scripts/probe_frame_time.py [seconds]      (default 10)

It prints avg / median / p95 / max of update, render and the two together,
the fps the frame would allow if nothing else waited, and the share of the
frame that is render. It also prints FAST_STATUS (0x0060BF20), which the
--fast-render stub writes: 0 = not patched, or the stub was not reached,
1 = BeachLifeRender.dll not found, 2 = the DLL's blr_init is missing or
declined, 3 = active. Use it before and after to compare render ms.
See docs/reference/render.md.
"""
import argparse
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_hud_state import PROCESS_NAME, Process, find_pids  # noqa: E402

STATS_PTR = 0x005BB0A0
FAST_STATUS = 0x0060BF20
FAST_STATUS_TEXT = {
    0: "0 (not patched, or not reached)",
    1: "1 (DLL not found)",
    2: "2 (blr_init missing or declined)",
    3: "3 (active)",
}


def tsc_mhz():
    """The invariant TSC runs at the CPU's nominal clock, which Windows records."""
    import winreg
    k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                       r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
    return winreg.QueryValueEx(k, "~MHz")[0]


def _stat(xs_ms):
    if not xs_ms:                               # no samples: zeros, no division
        return {"avg": 0.0, "median": 0.0, "p95": 0.0, "max": 0.0}
    xs = sorted(xs_ms)
    pct = lambda q: xs[min(len(xs) - 1, int(q * len(xs)))]
    return {"avg": sum(xs) / len(xs), "median": pct(.5), "p95": pct(.95), "max": xs[-1]}


def summarize(update_kticks, render_kticks, tsc_mhz):
    """Kilo-ticks -> ms statistics. kticks * 1000 ticks / (mhz * 1e6 ticks/s) = ms."""
    upd = [k / tsc_mhz for k in update_kticks]
    ren = [k / tsc_mhz for k in render_kticks]
    tot = [a + b for a, b in zip(upd, ren)]
    return {"update": _stat(upd), "render": _stat(ren), "total": _stat(tot),
            "render_share": sum(ren) / sum(tot) if sum(tot) else 0.0}


def fast_status_text(p):
    try:
        v = struct.unpack("<I", p.read(FAST_STATUS, 4))[0]
    except OSError:
        v = 0
    return FAST_STATUS_TEXT.get(v, f"{v} (unknown)")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("seconds", nargs="?", type=float, default=10)
    ap.add_argument("--pid", type=int, help="the game's process id (default: find it)")
    a = ap.parse_args(argv)
    if os.name != "nt":
        print("Windows only: it reads a running BeachLife.exe")
        return 1
    if a.pid is None:
        pids = find_pids(PROCESS_NAME)
        if not pids:
            print(f"{PROCESS_NAME} is not running")
            return 1
        pid = pids[0]
    else:
        pid = a.pid
    mhz = tsc_mhz()
    upd, ren = [], []
    with Process(pid) as p:
        stats = struct.unpack("<I", p.read(STATS_PTR, 4))[0]
        end = time.perf_counter() + a.seconds
        while time.perf_counter() < end:
            r, u = struct.unpack("<ii", p.read(stats + 0x20, 8))
            ren.append(r)
            upd.append(u)
            time.sleep(0.013)                   # not a multiple of a frame
        status = fast_status_text(p)
    if not upd:
        print(f"no samples taken in {a.seconds:g} s: give it a few seconds")
        return 1
    s = summarize(upd, ren, mhz)
    print(f"{len(upd)} samples over {a.seconds:g} s, TSC taken as {mhz} MHz")
    for name in ("update", "render", "total"):
        d = s[name]
        print(f"{name:7} avg {d['avg']:6.2f} ms   median {d['median']:6.2f}"
              f"   p95 {d['p95']:6.2f}   max {d['max']:6.2f}")
    avg = s["total"]["avg"]
    fps = f"about {1000 / avg:.0f} fps" if avg > 0 else "fps n/a (no frame time)"
    print(f"=> {fps} if nothing else waited; "
          f"render is {100 * s['render_share']:.0f}% of the frame")
    print(f"FAST_STATUS 0x{FAST_STATUS:08X}: {status}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
