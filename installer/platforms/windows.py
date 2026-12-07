"""Windows: the game search as it has always been, no stand-in fonts."""
import ctypes
import ntpath
import os
from pathlib import Path

from installer import finder

NAME = "windows"
DEFAULT_TARGET = "windows"

INTERFACE = ("NAME", "DEFAULT_TARGET", "default_game_dir", "find_game",
             "tool_fonts_dir", "data_dir", "screen_size", "game_running",
             "live_ini", "unwritable_advice")

# The folders Windows virtualises for a legacy (manifest-less) 32-bit program
# run unelevated: its writes there go to, and its reads come first from,
# %LOCALAPPDATA%\VirtualStore\<the path without its drive>. (Same rule as
# scripts/probe_hud_state.py; copied because the scripts are payload data.)
VIRTUALISED = ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "SystemRoot",
               "ProgramData")


def default_game_dir() -> Path:
    return Path(r"C:\Games\Beach Life")


def find_game():
    found = finder.find_game_dirs()
    return found[0] if found else None


def tool_fonts_dir(payload_dir):
    """Windows has its own fonts; the tools read them from %WINDIR%."""
    return None


def data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "BeachLifeRemaster"


def screen_size():
    return None


def _process_images():
    """The image path of every process that can be opened."""
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD)]
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    pids = (wintypes.DWORD * 4096)()
    got = wintypes.DWORD()
    if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(got)):
        return []
    out = []
    for pid in pids[:got.value // ctypes.sizeof(wintypes.DWORD)]:
        handle = k32.OpenProcess(0x1000, False, pid)   # QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                out.append(buf.value)
        finally:
            k32.CloseHandle(handle)
    return out


def game_running(game_dir, processes=None) -> bool:
    """True when a process runs this folder's BeachLife.exe. All path
    arithmetic is ntpath, so it means the same on any system."""
    want = ntpath.normcase(ntpath.normpath(ntpath.join(str(game_dir), "BeachLife.exe")))
    for image in (processes or _process_images)():
        if ntpath.normcase(ntpath.normpath(image)) == want:
            return True
    return False


def _virtual_store_path(path, env):
    local = env.get("LOCALAPPDATA")
    if not path or not local:
        return None
    norm = ntpath.normcase(ntpath.normpath(path))
    for var in VIRTUALISED:
        root = env.get(var)
        if not root:
            continue
        root = ntpath.normcase(ntpath.normpath(root))
        if norm.startswith(root.rstrip(r"\/") + "\\"):
            rest = ntpath.splitdrive(ntpath.normpath(path))[1].lstrip(r"\/")
            return ntpath.join(local, "VirtualStore", rest)
    return None


def live_ini(game_dir, env=None, exists=None):
    """(the BeachLife.ini the game reads, its VirtualStore copy or None).
    An unelevated game reads the VirtualStore copy when there is one."""
    env = os.environ if env is None else env
    exists = os.path.isfile if exists is None else exists
    ini = ntpath.join(str(game_dir), "BeachLife.ini")
    vs = _virtual_store_path(ini, env)
    if vs is None:
        return Path(ini), None
    copy = Path(vs)
    return (copy, copy) if exists(vs) else (Path(ini), copy)


def unwritable_advice() -> str:
    return ("Use Restart as administrator, or move the game out of "
            "Program Files.")
