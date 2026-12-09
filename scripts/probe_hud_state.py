#!/usr/bin/env python3
"""probe_hud_state.py -- read the HUD tier state out of a running game.

Use it when the game ignores `BeachLife.ini [Video] HudScale=`, for example
when `HudScale=1` still shows the 1.75x HUD at 2560x1440. That happened once
(Q1, docs/reference/hud.md "HUD scale tiers"): the game's own settings save,
which rewrites the whole INI, ran before the first HUD load and dropped the
key. Since that fix HudScale is read once, right after the game's startup INI
load, and both settings saves write it back. Start the game with the INI as
you want to test it and get into a scenario, so that the in-game HUD has
loaded. Then, from any folder:

    python installer/scripts/probe_hud_state.py            # finds BeachLife.exe
    python installer/scripts/probe_hud_state.py --pid 1234

It prints what the --hud-scale getter (0x004E9CE0) works with and what it
last decided:

  HUD_TIER_STATE      0x0060BFF0  the tier of the last GUI load, 0 / 15 / 20.
                                  0 in the front end: a non-HUD load resets it.
  HUD_OVERRIDE_STATE  0x0060BFF4  0 = no in-game HUD loaded yet, else the
                                  cap + 1 (1 = HudScale=1, 16 = 1.25,
                                  21 = 1.75, 100 = auto), matched once per run
                                  from the value below.
  HUD_INI_VALUE       0x0060BFE0  [Video] HudScale as read at launch (8 bytes:
                                  up to 7 characters and a NUL).
  HUD_INI_STATE       0x0060BFE8  0 = not read (an exe without the load hook),
                                  1 = the key was absent at launch, 2 = present.
                                  Both saves write the value back when 2.
  the settings object [[0x005BB02C]+0x54]: the screen size at +0x2C / +0x30
                                  (the getter's input), the language at +0x3C
                                  (5 = Polish), and at +4 a pointer to the
                                  INI's full path, which the load hook passes
                                  to GetPrivateProfileStringA.
  the display object  [0x005A88B0]: the screen size at +4 / +8.

It also reads [Video] HudScale from that same path the same way the load hook
does (GetPrivateProfileStringA, 8 bytes). When the path is under Program Files
(or Windows, or ProgramData), an unelevated 2002 game without a manifest reads
and writes %LOCALAPPDATA%/VirtualStore/<the path without its drive> instead,
if that copy exists, so the probe reads that one too, and compares with the
copy the game uses. Then it prints the cap and tier the getter would choose
now, next to the ones it stored.

Read-only: it opens the process with PROCESS_VM_READ and
PROCESS_QUERY_LIMITED_INFORMATION and calls ReadProcessMemory, nothing else.
Nothing is written, injected or suspended. Windows only. The game is 32-bit
and loads at 0x00400000 (no relocations), so the addresses are fixed. A
64-bit Python reads it fine.
"""
import argparse
import ctypes
import os
import struct
import sys

from ctypes import wintypes

import hud_tier
import patch_beachlife as pb

PROCESS_NAME = "BeachLife.exe"
DISPLAY_PTR = 0x005A88B0             # the display object: screen size at +4 / +8
SETTINGS_OFF = 0x54                  # [app+0x54] -> the settings object
SET_INI_PATH, SET_W, SET_H, SET_LANG = 0x04, 0x2C, 0x30, 0x3C
POLISH = 5
LOADER_STATUS = 0x0060BFF8           # 0 = the loader never ran, 1 = applied
LOADER_BLOCK = 0x0060BFFC            # where the loader put the remaster block
BLOCK_VA = 0x0060E000                # where an on-disk build has the block


def probe_base(read) -> int:
    """Where the remaster block (.wzoom/.hudsc/.fastr) is in the game now:
    the loader's address, or BLOCK_VA for an older build that has it on disk.
    A probe adds `probe_base(read) - BLOCK_VA` to an address from the block.
    `read(va, n) -> bytes` is `Process.read`."""
    if struct.unpack("<I", read(LOADER_STATUS, 4))[0] == 0:
        return BLOCK_VA
    return struct.unpack("<I", read(LOADER_BLOCK, 4))[0]
PATH_MAX = 520

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
ACCESS = PROCESS_VM_READ | PROCESS_QUERY_LIMITED_INFORMATION     # read-only
TH32CS_SNAPPROCESS = 0x00000002

INI_STATE_NAMES = {0: "not read: this exe has no HudScale load hook (rebuild it)",
                   1: "the key was absent at launch: auto, nothing written back",
                   2: "present at launch: both saves write it back"}

# cap + 1 as the getter stores it (patch_beachlife.build_hud_getter_stub)
OVERRIDE_NAMES = {1: "HudScale=1 (stock HUD)", 16: "HudScale=1.25 (or 1.5)",
                  21: "HudScale=1.75 (or 2)", 100: "auto (no cap)"}


# --------------------------------------------------------------------------
# what the getter would decide (the stub's rules, in Python)

def cap_for(value):
    """The cap a HudScale string gives, as the getter matches it: exact
    strings only, anything else is auto (99)."""
    return {"1": 0, "1.5": 15, "2": 20, "1.25": 15, "1.75": 20}.get(value, 99)


def tier_for_size(w, h):
    if w >= 2560 and h >= 1440:
        return 20
    if w >= 1920 and h >= 1080:
        return 15
    return 0


def tier_name(t):
    if t == 0:
        return "0 (stock, 1x)"
    if str(t) in hud_tier.TIERS:
        return f"{t} ({hud_tier.TIERS[str(t)]}x)"
    return f"{t} (not a tier: read as 0)"


# --------------------------------------------------------------------------
# reading

def read_cstr(read, va, limit=PATH_MAX):
    """A NUL-terminated string at va, read 16 bytes at a time so a read never
    runs far past its end into an unmapped page."""
    out = bytearray()
    while len(out) < limit:
        chunk = read(va + len(out), 16)
        k = chunk.find(b"\0")
        if k >= 0:
            out += chunk[:k]
            return bytes(out)
        out += chunk
    return bytes(out)


def read_state(read):
    """Everything the report shows, from read(va, n) -> bytes. A read that
    fails raises OSError; pointers that are still 0 (the game not far enough
    in) leave their fields None."""
    def u32(va):
        return struct.unpack("<I", read(va, 4))[0]

    def i32(va):
        return struct.unpack("<i", read(va, 4))[0]

    load = read(pb.SETTINGS_LOAD_SITE, 5)
    raw = read(pb.HUD_INI_VALUE, pb.HUD_INI_BUF)
    st = {"tier": u32(pb.HUD_TIER_STATE), "override": u32(pb.HUD_OVERRIDE_STATE),
          "ini_state": u32(pb.HUD_INI_STATE),
          "ini_value": raw.split(b"\0", 1)[0].decode("latin-1"),
          "load_hooked": load[:1] == b"\xe8" and load != pb._call_bytes(
              pb.SETTINGS_LOAD_SITE, pb.SETTINGS_LOAD_VA),
          "getter_patched": read(pb.HUD_GETTER_VA, 1) == b"\xe9",
          "app": u32(pb.HUD_APP_PTR), "settings": None, "size": None,
          "language": None, "ini_ptr": None, "ini_path": None,
          "display": u32(DISPLAY_PTR), "display_size": None}
    if st["app"]:
        st["settings"] = u32(st["app"] + SETTINGS_OFF)
    s = st["settings"]
    if s:
        st["size"] = (i32(s + SET_W), i32(s + SET_H))
        st["language"] = u32(s + SET_LANG)
        st["ini_ptr"] = u32(s + SET_INI_PATH)
        if st["ini_ptr"]:
            st["ini_path"] = read_cstr(read, st["ini_ptr"]).decode("mbcs" if os.name == "nt"
                                                                  else "latin-1", "replace")
    if st["display"]:
        st["display_size"] = (i32(st["display"] + 4), i32(st["display"] + 8))
    return st


ABSENT = "(absent)"


def ini_hudscale(path):
    """[Video] HudScale from path, read as the load hook reads it: through
    GetPrivateProfileStringA with an 8-byte buffer and a default no INI line
    can hold. ABSENT if the key (or the file) is not there; None if the API
    is not there (not Windows)."""
    if os.name != "nt" or not path:
        return None
    buf = ctypes.create_string_buffer(pb.HUD_INI_BUF)
    ctypes.windll.kernel32.GetPrivateProfileStringA(
        b"Video", pb.HUD_INI_KEY.encode(), pb.HUD_INI_ABSENT, buf, pb.HUD_INI_BUF,
        path.encode("mbcs"))
    return ABSENT if buf.value == pb.HUD_INI_ABSENT else buf.value.decode("latin-1")


# The folders Windows virtualises for a legacy (manifest-less) 32-bit
# program run unelevated. Its writes there go to, and its reads come first
# from, %LOCALAPPDATA%\VirtualStore\<the path without its drive>.
VIRTUALISED = ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "SystemRoot",
               "ProgramData")


def virtual_store_path(path, env=None):
    """The VirtualStore copy of path, or None if path is not in a
    virtualised folder (or the environment does not say where they are)."""
    env = os.environ if env is None else env
    local = env.get("LOCALAPPDATA")
    if not path or not local:
        return None
    norm = os.path.normcase(os.path.normpath(path))
    for var in VIRTUALISED:
        root = env.get(var)
        if not root:
            continue
        root = os.path.normcase(os.path.normpath(root))
        if norm.startswith(root.rstrip("\\/") + os.sep):
            rest = os.path.splitdrive(os.path.normpath(path))[1].lstrip("\\/")
            return os.path.join(local, "VirtualStore", rest)
    return None


def ini_the_game_reads(path, exists=os.path.isfile, env=None):
    """(the file the game reads, its VirtualStore copy or None). An
    unelevated game reads the VirtualStore copy when there is one."""
    vs = virtual_store_path(path, env)
    if vs and exists(vs):
        return vs, vs
    return path, vs


def report(st, ini_value=None, ini_exists=None, used=None, virtual=None):
    """The printable lines for a read_state() result. ini_value is the INI's
    HudScale now (ABSENT, or None if not read), from the file `used`;
    virtual is its VirtualStore copy's path, if the INI is in a virtualised
    folder."""
    out = []
    out.append(f"getter 0x{pb.HUD_GETTER_VA:08X}: "
               + ("patched (--hud-scale build)" if st["getter_patched"]
                  else "STOCK -- this exe was not built with --hud-scale"))
    out.append(f"HUD_TIER_STATE     0x{pb.HUD_TIER_STATE:08X} = {tier_name(st['tier'])}")
    ov = st["override"]
    if ov == 0:
        what = "0: not matched yet (no in-game HUD loaded this run)"
    elif ov in OVERRIDE_NAMES:
        what = f"{ov}: cap {ov - 1}, from {OVERRIDE_NAMES[ov]}"
    else:
        what = f"{ov}: not a value the getter stores"
    out.append(f"HUD_OVERRIDE_STATE 0x{pb.HUD_OVERRIDE_STATE:08X} = {what}")
    ist = st.get("ini_state")
    if ist is not None:
        out.append(f"HUD_INI_STATE      0x{pb.HUD_INI_STATE:08X} = {ist}: "
                   + INI_STATE_NAMES.get(ist, "not a value the load hook stores"))
        out.append(f"HUD_INI_VALUE      0x{pb.HUD_INI_VALUE:08X} = {st['ini_value']!r}"
                   + (f" -> cap {cap_for(st['ini_value'])}" if ist == 2 else ""))
    if st.get("load_hooked") is False:
        out.append(f"startup load 0x{pb.SETTINGS_LOAD_SITE:08X}: STOCK -- HudScale is "
                   "read by nothing, and the game's saves drop it (Q1)")
    if st["settings"] is None:
        out.append(f"settings object: not created yet ([0x{pb.HUD_APP_PTR:08X}] = "
                   f"0x{st['app']:08X})")
    else:
        w, h = st["size"]
        lang = st["language"]
        out.append(f"settings object 0x{st['settings']:08X}: screen {w}x{h} "
                   f"(+0x2C / +0x30), language {lang}"
                   + (" (Polish: GUI_Polish*.PIS)" if lang == POLISH else ""))
        if st["ini_path"] is None:
            out.append("  INI path [+4]: NULL")
        else:
            out.append(f"  INI path [+4] 0x{st['ini_ptr']:08X}: {st['ini_path']}")
    if st["display_size"] is not None:
        out.append(f"display object 0x{st['display']:08X}: screen "
                   f"{st['display_size'][0]}x{st['display_size'][1]} (+4 / +8)")
    if virtual is not None:
        out.append(f"  VirtualStore copy: {virtual}"
                   + (" -- the game reads THIS one (unelevated)" if virtual == used
                      else " (none: the game reads the path above)"))
    if ini_exists is False:
        out.append("  that INI file does not exist: the key is absent (auto)")
    if ini_value is not None:
        out.append(f"  [Video] HudScale in {'it' if used is None else used}, read as "
                   f"the load hook does: "
                   + ("absent -> auto" if ini_value == ABSENT
                      else f"{ini_value!r} -> cap {cap_for(ini_value)}"))
    if st["size"] is not None:
        size_tier = tier_for_size(*st["size"])
        stored = st["ini_value"] if st.get("ini_state") == 2 else None
        cap = (ov - 1) if ov else (cap_for(stored) if stored is not None else 99)
        want = min(size_tier, cap)
        out.append(f"the getter now: size tier {size_tier}, cap {cap} -> tier {want}")
        if st.get("ini_state") in (1, 2) and ini_value is not None:
            now = None if ini_value == ABSENT else ini_value
            if now != stored:
                out.append("  NOTE: the INI now differs from the HudScale read at launch "
                           f"({'absent' if stored is None else repr(stored)}). "
                           "It is read once, at launch: the change "
                           "counts from the next start, and the game's next "
                           "settings save (Options, entering a game, or its exit) "
                           "writes the launch value back over it.")
        if ov and st.get("ini_state") == 2 and cap_for(stored) != ov - 1:
            out.append("  NOTE: the cap the getter stored is not the launch value's: "
                       "this is the bug to chase.")
        if st["tier"] != want:
            out.append(f"  NOTE: the stored tier is {st['tier']}, not {want}. "
                       "In the front end the tier is 0 by design (a non-HUD "
                       "script loaded); in a scenario this is the bug to chase.")
    return out


# --------------------------------------------------------------------------
# the process (Windows)

class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260)]


def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.ReadProcessMemory.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.LPVOID,
                                    ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def find_pids(name):
    """Process ids whose executable is `name` (case-insensitive)."""
    k = _kernel32()
    snap = k.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap in (None, wintypes.HANDLE(-1).value):
        raise OSError(ctypes.get_last_error(), "CreateToolhelp32Snapshot failed")
    pids = []
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.szExeFile.lower() == name.lower():
                pids.append(e.th32ProcessID)
            ok = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return pids


class Process:
    """A read-only handle on a process: read(va, n) -> bytes."""

    def __init__(self, pid):
        self.k = _kernel32()
        self.h = self.k.OpenProcess(ACCESS, False, pid)
        if not self.h:
            raise OSError(ctypes.get_last_error(), f"OpenProcess({pid}) failed "
                          "(run as the same user as the game, or as administrator)")

    def read(self, va, n):
        buf = ctypes.create_string_buffer(n)
        got = ctypes.c_size_t(0)
        if not self.k.ReadProcessMemory(self.h, ctypes.c_void_p(va), buf, n,
                                        ctypes.byref(got)) or got.value != n:
            raise OSError(ctypes.get_last_error(), f"ReadProcessMemory 0x{va:08X} failed")
        return buf.raw

    def close(self):
        if self.h:
            self.k.CloseHandle(self.h)
            self.h = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pid", type=int, help="the game's process id (default: find it)")
    ap.add_argument("--name", default=PROCESS_NAME,
                    help=f"the executable to look for (default {PROCESS_NAME})")
    return ap.parse_args(argv)


def main(argv=None):
    a = parse_args(argv)
    if os.name != "nt":
        print("Windows only: it reads a running BeachLife.exe")
        return 1
    if a.pid is None:
        pids = find_pids(a.name)
        if not pids:
            print(f"{a.name} is not running. Start the game, load a scenario, "
                  f"then run this again.")
            return 1
        if len(pids) > 1:
            print(f"several {a.name} processes: {pids}; probing {pids[0]} "
                  f"(pass --pid to choose)")
        pid = pids[0]
    else:
        pid = a.pid
    with Process(pid) as p:
        try:
            st = read_state(p.read)
        except OSError as exc:
            print(f"could not read process {pid}: {exc}")
            return 1
    path = st["ini_path"]
    used, virtual = ini_the_game_reads(path) if path else (None, None)
    exists = os.path.isfile(used) if used else None
    print(f"process {pid} ({a.name})")
    for line in report(st, ini_hudscale(used) if used else None, exists, used, virtual):
        print(line)
    if virtual and virtual == used and path:
        print(f"  (the path above, as Python sees it, holds HudScale "
              f"{ini_hudscale(path)!r})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
