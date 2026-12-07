#!/usr/bin/env python3
"""probe_light_stats.py -- sample the fast-render DLL's night-light counters.

READ-ONLY: it uses ReadProcessMemory and a module snapshot, nothing else.
Nothing is written to, injected into, or suspended in the game.

With --fast-render, BeachLifeRender.dll queues the world draw's night-light
stamps (0x004073A0 / 0x00407110) and applies them at the light sync points
(before the flagged sprites' and the buildings' light-map writers) and at
the end of the world draw. At the end of each frame it publishes four
counters for that frame in `blr_light_stats`, a DATA export of the DLL:

    queued          stamps queued in the frame
    sync_flushes    light sync points that found stamps queued (each applied
                    all of them early, before a writer)
    final_applied   stamps the end-of-frame flush applied
    late_applied    stamps a light-map reader's hook found still queued and
                    applied first (the safety net: a stamp drawn outside the
                    world draw); 0 in game is expected

queued - final_applied - late_applied stamps went out early at sync points. The exe never reads them; this
tool finds the loaded DLL's base in BeachLife.exe, resolves `blr_light_stats`
through the module's export table (read with ReadProcessMemory), and samples
the four counters over a few seconds.

Run it from the game root with the game in a scenario, at night:

    python installer/scripts/probe_light_stats.py [seconds]      (default 10)

It prints min / median / max of each counter, FAST_STATUS (0x0060BF20) and
whether the four night slots (0x0060BF28..0x0060BF37) are set. The night
slots are one group: an A/B tool toggles all four together. A frame in the
daytime publishes zeros. See docs/reference/render.md.
"""
import argparse
import ctypes
import os
import struct
import sys
import time
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_frame_time import fast_status_text  # noqa: E402
from probe_hud_state import PROCESS_NAME, Process, find_pids  # noqa: E402

DLL_NAME = "BeachLifeRender.dll"
STATS_EXPORT = "blr_light_stats"
COUNTERS = ("queued", "sync_flushes", "final_applied", "late_applied")
STATS_SIZE = 4 * len(COUNTERS)        # lightqueue.h BlrLightStats
NIGHT_SLOTS = 0x0060BF28              # stamp2, stamp01, end-of-frame, sync
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010


class MODULEENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("th32ModuleID", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("GlblcntUsage", wintypes.DWORD),
                ("ProccntUsage", wintypes.DWORD),
                ("modBaseAddr", ctypes.POINTER(ctypes.c_byte)),
                ("modBaseSize", wintypes.DWORD), ("hModule", wintypes.HMODULE),
                ("szModule", ctypes.c_wchar * 256), ("szExePath", ctypes.c_wchar * 260)]


def module_base(pid, name):
    """The base address of module `name` (case-insensitive) in process pid,
    32-bit modules included, or None."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.Module32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
    k.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)
    if snap in (None, wintypes.HANDLE(-1).value):
        raise OSError(ctypes.get_last_error(), "CreateToolhelp32Snapshot failed")
    try:
        e = MODULEENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = k.Module32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.szModule.lower() == name.lower():
                return ctypes.cast(e.modBaseAddr, ctypes.c_void_p).value
            ok = k.Module32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return None


def export_address(read, base, name):
    """The address of export `name` of the PE32 module mapped at `base`, read
    through read(va, n) -> bytes; None when it has no such export (or the
    export is a forwarder)."""
    pe = base + struct.unpack("<I", read(base + 0x3C, 4))[0]
    if read(pe, 4) != b"PE\0\0" or struct.unpack("<H", read(pe + 24, 2))[0] != 0x10B:
        raise ValueError(f"0x{base:08X} is not a PE32 image")
    rva, size = struct.unpack("<2I", read(pe + 24 + 96, 8))    # data directory 0
    if not rva:
        return None
    (nfuncs, nnames, funcs, names,
     ords) = struct.unpack("<5I", read(base + rva + 20, 20))
    want = name.encode("ascii")
    name_rvas = struct.unpack(f"<{nnames}I", read(base + names, 4 * nnames))
    for i, nrva in enumerate(name_rvas):
        if read(base + nrva, len(want) + 1) != want + b"\0":
            continue
        ordinal = struct.unpack("<H", read(base + ords + 2 * i, 2))[0]
        if ordinal >= nfuncs:
            return None
        frva = struct.unpack("<I", read(base + funcs + 4 * ordinal, 4))[0]
        if rva <= frva < rva + size:                    # a forwarder string
            return None
        return base + frva
    return None


def summarize(samples):
    """[(queued, sync_flushes, final_applied, late_applied), ...] ->
    {counter: (min, median, max)}."""
    out = {}
    for i, key in enumerate(COUNTERS):
        xs = sorted(s[i] for s in samples)
        out[key] = (xs[0], xs[len(xs) // 2], xs[-1])
    return out


def night_slots_text(p):
    try:
        slots = struct.unpack("<4I", p.read(NIGHT_SLOTS, 16))
    except OSError:
        return "unreadable"
    if all(slots):
        return "on (all four set)"
    if not any(slots):
        return "off (all four 0)"
    return "MIXED: " + " ".join(f"{v:08X}" for v in slots) + " (toggle all four together)"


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
    samples = []
    with Process(pid) as p:
        stats = export_address(p.read, base, STATS_EXPORT)
        if stats is None:
            print(f"{DLL_NAME} at 0x{base:08X} has no {STATS_EXPORT} export "
                  "(a DLL older than interface version 4)")
            return 1
        end = time.perf_counter() + a.seconds
        while time.perf_counter() < end:
            samples.append(struct.unpack(f"<{len(COUNTERS)}I", p.read(stats, STATS_SIZE)))
            time.sleep(0.013)                   # not a multiple of a frame
        status = fast_status_text(p)
        slots = night_slots_text(p)
    s = summarize(samples)
    print(f"{len(samples)} samples over {a.seconds:g} s of the last completed frame's "
          f"counters ({DLL_NAME} at 0x{base:08X}, {STATS_EXPORT} at 0x{stats:08X})")
    print(f"{'':14} {'min':>6} {'median':>7} {'max':>6}")
    for key in COUNTERS:
        lo, med, hi = s[key]
        print(f"{key:14} {lo:6} {med:7} {hi:6}")
    early = sorted(q - f - late for q, _, f, late in samples)
    print(f"=> stamps applied early by sync flushes: median {early[len(early) // 2]} "
          f"of {s['queued'][1]} a frame")
    if s["late_applied"][2]:
        print("   late_applied is not 0: stamps reached a light-map reader still "
              "queued (drawn outside the world draw?)")
    print(f"night slots 0x{NIGHT_SLOTS:08X}: {slots}")
    print(f"FAST_STATUS 0x0060BF20: {status}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
