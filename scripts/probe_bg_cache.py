#!/usr/bin/env python3
"""probe_bg_cache.py -- sample the fast-render DLL's background-cache counters.

READ-ONLY: it uses ReadProcessMemory and a module snapshot, nothing else.
Nothing is written to, injected into, or suspended in the game.

With --fast-render (interface version 5), BeachLifeRender.dll keeps the
zoom-2 background copy's result for each ground tile (a 64 x 64 block) and
reuses it until the tile is written or unmapped. A write anywhere drops every
block and keeps the cache off for a cool-down of 4 frames; the refill then
builds at most 128 blocks a frame. At the end of
each frame the DLL publishes its counters in `blr_bg_cache_stats`, a DATA
export (bgcache.h BlrBgcStats, 100 bytes):

    mode          0 off, 1 on, 2 verify (BeachLifeRender.ini BackgroundCache=,
                  or what a tool wrote to the switch `blr_bg_cache_ctl`)
    frames        frames ended since start
    frames_off    of those, frames in the cool-down (mode not off)
    longest_off   the longest run of such frames since start
    calls         the last frame's zoom-2 copy calls (one per visible tile)
    served        of those, calls given a block
    built         blocks built in the last frame
    blocks        blocks held now (at most 1,024)
    writes        ground writes since start (each one drops every block)
    unmaps        unmaps of a tile since start (each drops that tile's block)
    handed_back   rows handed back to the original kernel since start, by a
                  cached zoom-2 call or by the zoom 0/1 sea path: a row whose
                  tint table holds a mode above 1 (the game's sea uses 0 and
                  1 only, so 0 is expected)
    mismatches    blocks that differed from a fresh build in verify mode
                  (each was repaired); must stay 0
    site_writes   writes by call site, 13 counters in the patch's order
                  (patch_beachlife.FAST_GROUND_SITES); a write from any other
                  return address counts in `writes` only ("other" below)

Run it from the game root with the game in a scenario, in the foreground:

    python installer/scripts/probe_bg_cache.py [seconds]      (default 10)

It prints the mode, min / median / max of the per-frame counters, and over
the window: frames and the frame rate, frames off and their share, the
longest run off (from the samples, accurate to the frames between two
samples), writes per second by site, unmaps, hand-backs and mismatches; and
FAST_STATUS and the two ground slots (0x0060BF10 dirty, 0x0060BF14 unmap).
The counters move only while the game draws a scenario (the flush at the end
of the background ends a frame). See docs/reference/render.md, "The
background cache".
"""
import argparse
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from patch_beachlife import FAST_GROUND_SITES, FAST_HOOK_DIRTY  # noqa: E402
from probe_frame_time import fast_status_text  # noqa: E402
from probe_hud_state import PROCESS_NAME, Process, find_pids  # noqa: E402
from probe_light_stats import DLL_NAME, export_address, module_base  # noqa: E402

STATS_EXPORT = "blr_bg_cache_stats"
CTL_EXPORT = "blr_bg_cache_ctl"
FIELDS = ("mode", "frames", "frames_off", "longest_off", "calls", "served",
          "built", "blocks", "writes", "unmaps", "handed_back", "mismatches")
# blr_bg_dirty's site indices 0..12 (dll.c DIRTY_RET): the dirty rows of the
# patch's table, in its order
SITES = tuple(k for k, v in FAST_GROUND_SITES.items() if v[2] == FAST_HOOK_DIRTY)
OTHER = "other"
STATS_SIZE = 4 * (len(FIELDS) + len(SITES))      # bgcache.h BlrBgcStats
MODES = {0: "off", 1: "on", 2: "verify"}
BLOCKS_MAX = 1024                                # bgcache.h BLR_BGC_CAP
GROUND_SLOTS = 0x0060BF10                        # dirty, unmap
PER_FRAME = ("calls", "served", "built")


def parse(raw):
    """blr_bg_cache_stats' bytes -> {field: value, "site_writes": tuple}."""
    v = struct.unpack(f"<{len(FIELDS) + len(SITES)}I", raw[:STATS_SIZE])
    out = dict(zip(FIELDS, v))
    out["site_writes"] = tuple(v[len(FIELDS):])
    return out


def _delta(a, b):
    """b - a for two readings of a uint32 counter that may have wrapped."""
    return (b - a) & 0xFFFFFFFF


def window(first, last, seconds):
    """The window between two snapshots `seconds` apart: frames, frames_off,
    share_off, fps, writes, writes_per_s {site name or OTHER: per second},
    unmaps, handed_back, mismatches (increases), longest_off_since_start."""
    d = {k: _delta(first[k], last[k]) for k in
         ("frames", "frames_off", "writes", "unmaps", "handed_back", "mismatches")}
    by_site = [_delta(x, y) for x, y in zip(first["site_writes"], last["site_writes"])]
    counts = dict(zip(SITES, by_site))
    counts[OTHER] = max(d["writes"] - sum(by_site), 0)
    rate = (lambda n: n / seconds) if seconds > 0 else (lambda n: 0.0)
    return {
        **d,
        "share_off": d["frames_off"] / d["frames"] if d["frames"] else 0.0,
        "fps": rate(d["frames"]),
        "writes_by_site": counts,
        "writes_per_s": {k: rate(n) for k, n in counts.items()},
        "longest_off_since_start": last["longest_off"],
    }


def longest_run(snaps):
    """The longest run of frames off in a list of snapshots taken in order.
    An interval wholly off adds to the run; one partly off either ends the
    run under way (its off frames came first) or, with no run under way,
    starts one (they came last). Exact while no interval holds both the end
    of a run and the start of the next; a run under way when the samples
    stop counts as far as it got."""
    best = run = 0
    for a, b in zip(snaps, snaps[1:]):
        df = _delta(a["frames"], b["frames"])
        do = _delta(a["frames_off"], b["frames_off"])
        if not df:
            continue
        if do == df:
            run += do
        elif run:
            best = max(best, run + do)
            run = 0
        else:
            run = do
        best = max(best, run)
    return best


def per_frame(snaps):
    """{calls / served / built: (min, median, max)} over the snapshots."""
    out = {}
    for key in PER_FRAME:
        xs = sorted(s[key] for s in snaps)
        out[key] = (xs[0], xs[len(xs) // 2], xs[-1])
    return out


def ground_slots_text(p):
    try:
        slots = struct.unpack("<2I", p.read(GROUND_SLOTS, 8))
    except OSError:
        return "unreadable"
    if all(slots):
        return "on (both set)"
    if not any(slots):
        return ("off (both 0: blr_init declined, or a tool cleared them; with the "
                "cache on, ground writes would then go unseen)")
    return "MIXED: " + " ".join(f"{v:08X}" for v in slots)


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
    base = module_base(pid, DLL_NAME)
    if base is None:
        print(f"{DLL_NAME} is not loaded in {PROCESS_NAME} (pid {pid})")
        return 1
    with Process(pid) as p:
        stats = export_address(p.read, base, STATS_EXPORT)
        ctl = export_address(p.read, base, CTL_EXPORT) if stats is not None else None
        if stats is None or ctl is None:
            print(f"{DLL_NAME} at 0x{base:08X} has no {STATS_EXPORT} export "
                  "(a DLL older than interface version 5)")
            return 1

        def sample():
            return time.perf_counter(), parse(p.read(stats, STATS_SIZE))
        samples = [sample()]
        end = samples[0][0] + a.seconds
        while True:
            time.sleep(0.013)                   # not a multiple of a frame
            samples.append(sample())
            if samples[-1][0] >= end:
                break
        switch = struct.unpack("<I", p.read(ctl, 4))[0]
        status = fast_status_text(p)
        slots = ground_slots_text(p)
    (t0, first), (t1, last) = samples[0], samples[-1]
    snaps = [s for _, s in samples]
    w = window(first, last, t1 - t0)
    pf = per_frame(snaps)
    run = longest_run(snaps)

    print(f"{len(samples)} samples over {t1 - t0:.1f} s ({DLL_NAME} at 0x{base:08X}, "
          f"{STATS_EXPORT} at 0x{stats:08X})")
    mode = MODES.get(last["mode"], f"{last['mode']} (unknown)")
    print(f"mode: {mode}; the switch {CTL_EXPORT} holds {switch} "
          f"({MODES.get(switch, 'off: any other value')})")
    if (switch if switch in MODES else 0) != last["mode"]:
        print("   the switch and the mode differ: a new value applies at the end of "
              "the next frame" + ("; if the mode stays off, the blocks' allocation "
                                  "failed and the cache is off for the run"
                                  if last["mode"] == 0 else ""))
    print(f"blocks held: {last['blocks']} of {BLOCKS_MAX}")
    print("per frame (the last completed frame, sampled):")
    print(f"{'':14} {'min':>6} {'median':>7} {'max':>6}")
    for key in PER_FRAME:
        lo, med, hi = pf[key]
        print(f"{key:14} {lo:6} {med:7} {hi:6}")
    print("   calls are zoom-2 tile copies (0 at zoom 0 / 1); served were given a "
          "block; built were (re)built")
    if not w["frames"]:
        print("no frame ended in the window: is a scenario on screen, and the game "
              "in the foreground?")
    else:
        print(f"window: {w['frames']} frames ({w['fps']:.1f} a second); frames off "
              f"(cool-down) {w['frames_off']} = {100 * w['share_off']:.1f}%")
        secs = f" = {run / w['fps']:.2f} s" if w["fps"] else ""
        print(f"longest run off: {run} frames in the window{secs} "
              f"(since start: {w['longest_off_since_start']} frames)")
    if last["mode"] == 0:
        print("   the mode is off: frames off are not counted")
    print(f"ground writes: {w['writes']} in the window "
          f"({w['writes'] / (t1 - t0) if t1 > t0 else 0.0:.2f} a second)")
    for name in (*SITES, OTHER):
        n = w["writes_by_site"][name]
        if n:
            print(f"   {name:14} {n:6}  {w['writes_per_s'][name]:7.2f} a second")
    print(f"unmaps: {w['unmaps']}; rows handed back (zoom 2 cached and zoom 0/1 sea): "
          f"{w['handed_back']}; verify mismatches: {w['mismatches']} "
          f"(since start {last['mismatches']})")
    if last["mismatches"]:
        print("   MISMATCHES: a block differed from its tile, so a ground writer is "
              "not hooked (verify repaired each one; with the cache on, that tile "
              "would have shown stale ground)")
    print(f"ground slots 0x{GROUND_SLOTS:08X}: {slots}")
    print(f"FAST_STATUS 0x0060BF20: {status}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
