#!/usr/bin/env python3
"""sample_render.py -- a sampling profiler for the 32-bit BeachLife.exe.

READ-ONLY with respect to the game's memory and code: nothing is written,
injected or patched. It briefly suspends a game thread (Wow64SuspendThread),
reads its registers (Wow64GetThreadContext), reads memory
(ReadProcessMemory) and resumes it. Run it from 64-bit Python, from the game
root, with the game in a scenario.

    python installer/scripts/sample_render.py eip  [seconds] [--out FILE]
    python installer/scripts/sample_render.py args [seconds]

eip   samples Eip of every game thread, takes the main thread (the one most
      often inside the exe's .text), and prints its share by module and by
      function of BeachLife.exe (a function starts after the run of 0xCC / 0x90
      padding before it). The profile that found the two hot passes:
      0x00401350 (background copy) and 0x0040FB60 (conversion).
args  while the main thread is inside 0x00401350's loops
      (Eip 0x00401360..0x00401531) reads its 11 stack arguments (esp+0x14)
      and prints the most common combinations: whether the pass runs once per
      frame over the whole screen or as many small calls.

See docs/reference/render.md.
"""
import argparse
import collections
import ctypes
import os
import struct
import sys
import time
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_hud_state import PROCESS_NAME, Process, find_pids  # noqa: E402

TEXT_START, TEXT_END = 0x00401000, 0x004F3000   # file offset == VA - 0x400000
IMAGE_BASE = 0x00400000
PAD = (0xCC, 0x90)
BG_COPY_LOOPS = (0x00401360, 0x00401531)

TH32CS_SNAPTHREAD = 0x4
THREAD_ACCESS = 0x0002 | 0x0008 | 0x0040   # SUSPEND_RESUME | GET_CONTEXT | QUERY_INFORMATION
PROC_ACCESS = 0x0400 | 0x0010              # QUERY_INFORMATION | VM_READ
WOW64_CONTEXT_CONTROL = 0x00010001


def function_start(image, va):
    """The start of the function containing `va`: walk back to the padding
    (a run of 0xCC / 0x90) before it. `image` is the exe file (file offset == VA -
    0x400000 in .text). None when `va` is outside .text."""
    if not TEXT_START <= va < TEXT_END or va - IMAGE_BASE >= len(image):
        return None
    i = va - IMAGE_BASE
    lo = TEXT_START - IMAGE_BASE
    # a run of two or more padding bytes: one 0x90 / 0xCC alone occurs inside code
    while i > lo + 1 and not (image[i - 1] in PAD and image[i - 2] in PAD):
        i -= 1
    return i + IMAGE_BASE


def by_function(image, counts):
    """Sum {eip: samples} per function: [(function va, samples)], most first."""
    acc = collections.Counter()
    for eip, n in counts.items():
        fn = function_start(image, eip)
        if fn is not None:
            acc[fn] += n
    return sorted(acc.items(), key=lambda kv: (-kv[1], kv[0]))


# ---- Windows plumbing (live only) ------------------------------------------

def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.OpenThread.restype = wintypes.HANDLE
    k.OpenProcess.restype = wintypes.HANDLE
    k.Wow64SuspendThread.argtypes = [wintypes.HANDLE]
    k.Wow64SuspendThread.restype = wintypes.DWORD
    k.ResumeThread.argtypes = [wintypes.HANDLE]
    return k


class THREADENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ThreadID", wintypes.DWORD), ("th32OwnerProcessID", wintypes.DWORD),
                ("tpBasePri", ctypes.c_long), ("tpDeltaPri", ctypes.c_long),
                ("dwFlags", wintypes.DWORD)]


class WOW64_CONTEXT(ctypes.Structure):
    _fields_ = [("ContextFlags", wintypes.DWORD), ("Dr", wintypes.DWORD * 6),
                ("FloatSave", ctypes.c_byte * 112), ("SegGs", wintypes.DWORD),
                ("SegFs", wintypes.DWORD), ("SegEs", wintypes.DWORD), ("SegDs", wintypes.DWORD),
                ("Edi", wintypes.DWORD), ("Esi", wintypes.DWORD), ("Ebx", wintypes.DWORD),
                ("Edx", wintypes.DWORD), ("Ecx", wintypes.DWORD), ("Eax", wintypes.DWORD),
                ("Ebp", wintypes.DWORD), ("Eip", wintypes.DWORD), ("SegCs", wintypes.DWORD),
                ("EFlags", wintypes.DWORD), ("Esp", wintypes.DWORD), ("SegSs", wintypes.DWORD),
                ("ExtendedRegisters", ctypes.c_byte * 512)]


class MODULEINFO(ctypes.Structure):
    _fields_ = [("lpBaseOfDll", ctypes.c_void_p), ("SizeOfImage", wintypes.DWORD),
                ("EntryPoint", ctypes.c_void_p)]


def threads(k, pid):
    snap = k.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    e = THREADENTRY32()
    e.dwSize = ctypes.sizeof(e)
    out = []
    ok = k.Thread32First(wintypes.HANDLE(snap), ctypes.byref(e))
    while ok:
        if e.th32OwnerProcessID == pid:
            out.append(e.th32ThreadID)
        ok = k.Thread32Next(wintypes.HANDLE(snap), ctypes.byref(e))
    k.CloseHandle(wintypes.HANDLE(snap))
    return out


def modules(k, pid):
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    h = k.OpenProcess(PROC_ACCESS, False, pid)
    arr = (ctypes.c_void_p * 1024)()
    need = wintypes.DWORD()
    psapi.EnumProcessModulesEx(wintypes.HANDLE(h), arr, ctypes.sizeof(arr),
                               ctypes.byref(need), 0x01)
    mods = []
    for m in arr[: need.value // ctypes.sizeof(ctypes.c_void_p)]:
        name = ctypes.create_unicode_buffer(260)
        psapi.GetModuleBaseNameW(wintypes.HANDLE(h), ctypes.c_void_p(m), name, 260)
        mi = MODULEINFO()
        psapi.GetModuleInformation(wintypes.HANDLE(h), ctypes.c_void_p(m), ctypes.byref(mi),
                                   ctypes.sizeof(mi))
        mods.append((mi.lpBaseOfDll or 0, mi.SizeOfImage, name.value))
    k.CloseHandle(wintypes.HANDLE(h))
    return mods


def snapshot(k, h, ctx):
    """(Eip, Esp) of a thread, or None; the thread is suspended only for the read."""
    if k.Wow64SuspendThread(h) == 0xFFFFFFFF:
        return None
    ctx.ContextFlags = WOW64_CONTEXT_CONTROL
    ok = k.Wow64GetThreadContext(h, ctypes.byref(ctx))
    k.ResumeThread(h)
    return (ctx.Eip, ctx.Esp) if ok else None


def open_threads(k, pid):
    hs = {}
    for tid in threads(k, pid):
        h = k.OpenThread(THREAD_ACCESS, False, tid)
        if h:
            hs[tid] = wintypes.HANDLE(h)
    return hs


def main_thread(k, handles, probes=50):
    """The thread most often inside the exe's .text."""
    ctx = WOW64_CONTEXT()
    best, tid_best = -1, None
    for tid, h in handles.items():
        n = 0
        for _ in range(probes):
            s = snapshot(k, h, ctx)
            n += bool(s and TEXT_START <= s[0] < TEXT_END)
            time.sleep(0.001)
        if n > best:
            best, tid_best = n, tid
    return tid_best


def find_pid(a):
    if a.pid is not None:
        return a.pid
    pids = find_pids(PROCESS_NAME)
    return pids[0] if pids else None


def cmd_eip(a, k, pid):
    mods = modules(k, pid)
    handles = open_threads(k, pid)
    per_thread = collections.defaultdict(collections.Counter)
    ctx = WOW64_CONTEXT()
    end = time.perf_counter() + a.seconds
    while time.perf_counter() < end:
        for tid, h in handles.items():
            s = snapshot(k, h, ctx)
            if s:
                per_thread[tid][s[0]] += 1
        time.sleep(0.001)
    for h in handles.values():
        k.CloseHandle(h)

    def where(eip):
        for base, size, name in mods:
            if base <= eip < base + size:
                return name, eip - base
        return "?", eip

    # the main thread: most samples inside the exe's .text
    in_text = {t: sum(n for e, n in c.items() if TEXT_START <= e < TEXT_END)
               for t, c in per_thread.items()}
    if not in_text:
        print("no samples taken")
        return 1
    tid = max(in_text, key=in_text.get)
    c = per_thread[tid]
    total = sum(c.values())
    lines = [f"thread {tid}: {total} samples", "by module:"]
    bymod = collections.Counter()
    for eip, n in c.items():
        bymod[where(eip)[0]] += n
    for name, n in bymod.most_common(12):
        lines.append(f"  {100 * n / total:5.1f}%  {name}")
    exe = {e: n for e, n in c.items() if where(e)[0].lower() == PROCESS_NAME.lower()}
    image = _read_exe_image(a)
    if image:
        lines.append("by function in BeachLife.exe:")
        for fn, n in by_function(image, exe)[:12]:
            lines.append(f"  {100 * n / total:5.1f}%  0x{fn:08X}  ({n})")
    lines.append("raw exe eips (top 40):")
    for eip, n in sorted(exe.items(), key=lambda kv: -kv[1])[:40]:
        lines.append(f"  0x{eip:08X} {n}")
    text = "\n".join(lines)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
    print(text)
    return 0


def _read_exe_image(a):
    """The pristine exe for the function lookup (the build's .text differs only
    in patched stubs and padding; pristine is the one whose layout the docs use)."""
    for name in ("BeachLife-backup.exe", "BeachLife.exe"):
        if os.path.isfile(name):
            with open(name, "rb") as f:
                return f.read()
    return None


def cmd_args(a, k, pid):
    handles = open_threads(k, pid)
    tid = main_thread(k, handles)
    if tid is None:
        print("no thread of the game could be opened")
        return 1
    h = handles[tid]
    ctx = WOW64_CONTEXT()
    seen = collections.Counter()
    calls = 0
    with Process(pid) as p:
        end = time.perf_counter() + a.seconds
        while time.perf_counter() < end:
            s = snapshot(k, h, ctx)
            if s and BG_COPY_LOOPS[0] <= s[0] < BG_COPY_LOOPS[1]:
                try:
                    args = struct.unpack("<11I", p.read(s[1] + 0x14, 44))
                except OSError:
                    args = None
                if args:
                    calls += 1
                    loop = "tint" if s[0] < 0x004014B1 else "plain"
                    # arguments the function does not rewrite: 1 src stride, 2 dst,
                    # 4/5 src x/y, 6/7 dst x/y, 8 width, 10 the tint table
                    key = (loop,) + tuple(hex(v) if v > 0x10000 else v for v in
                                          (args[1], args[2], args[4], args[5],
                                           args[6], args[8], args[10]))
                    seen[key] += 1
            time.sleep(0.0007)
    for hh in handles.values():
        k.CloseHandle(hh)
    print(f"{calls} samples inside 0x00401350's loops; key = (loop, args 1, 2, 4, 5, 6, 8, 10)")
    for key, n in seen.most_common(25):
        print(n, key)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("eip", "args"):
        sp = sub.add_parser(name)
        sp.add_argument("seconds", nargs="?", type=float, default=10)
        sp.add_argument("--pid", type=int, help="the game's process id (default: find it)")
    sub.choices["eip"].add_argument("--out", help="also write the report to this file")
    a = ap.parse_args(argv)
    if os.name != "nt":
        print("Windows only: it samples a running BeachLife.exe")
        return 1
    pid = find_pid(a)
    if pid is None:
        print(f"{PROCESS_NAME} is not running")
        return 1
    k = _kernel32()
    return {"eip": cmd_eip, "args": cmd_args}[a.cmd](a, k, pid)


if __name__ == "__main__":
    sys.exit(main())
