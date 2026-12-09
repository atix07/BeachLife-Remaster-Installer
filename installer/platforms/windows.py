"""Windows: the game search as it has always been, no stand-in fonts."""
import ctypes
import ntpath
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from installer import finder

NAME = "windows"
DEFAULT_TARGET = "windows"

INTERFACE = ("NAME", "DEFAULT_TARGET", "default_game_dir", "find_game",
             "tool_fonts_dir", "data_dir", "config_dir", "screen_size", "game_running",
             "live_ini", "unwritable_advice", "is_elevated",
             "can_elevate", "restart_elevated", "start_game",
             "ensure_shortcut", "remove_shortcut", "shortcut_failure",
             "open_folder", "open_url")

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


def config_dir() -> Path:
    """The launcher's settings: the same folder as the data here."""
    return data_dir()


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
    arithmetic is ntpath, so it means the same on any system. A relative
    folder (`--game-dir ..`) is made absolute first: process images are
    full paths."""
    want = ntpath.normcase(ntpath.abspath(ntpath.join(str(game_dir), "BeachLife.exe")))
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


_SHORTCUT_PS = (
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:BLR_LNK);"
    "$s.TargetPath = $env:BLR_EXE; $s.WorkingDirectory = $env:BLR_CWD;"
    "$s.Save()")


def windows_dir() -> str:
    """The Windows folder, from the API rather than the environment."""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.kernel32.GetWindowsDirectoryW(buf, 260):
            return buf.value
    except (AttributeError, OSError):
        pass
    return r"C:\Windows"


def _system_program(*parts) -> str:
    """A Windows program by full path. Elevated, a bare name would be looked
    up in this installer's own folder first."""
    return os.path.join(windows_dir(), *parts)


def launch_as_player(exe, cwd) -> None:
    """Start `exe` in folder `cwd` as the signed-in player, not elevated.

    Used when the launcher itself runs elevated ("Restart as administrator"
    or a player's own "Run as administrator"); a game it started directly
    would be elevated too. Handing the start to explorer.exe drops the
    elevation but also the working folder: explorer starts programs in
    System32, and the game opens BeachLife.ini and Data\\ relative to its
    working folder. A shortcut carries a working folder, so one is written
    (through the shell's own COM object, paths passed in the environment so
    no quoting can break) and explorer opens that. If the shortcut cannot be
    made, the game is started directly, in its folder: elevated, but
    working."""
    exe, cwd = Path(exe), Path(cwd)
    try:
        lnk = Path(tempfile.gettempdir()) / "BeachLifeRemaster-play.lnk"
        env = dict(os.environ, BLR_LNK=str(lnk), BLR_EXE=str(exe),
                   BLR_CWD=str(cwd))
        if lnk.exists():
            lnk.unlink()
        subprocess.run(
            [_system_program("System32", "WindowsPowerShell", "v1.0",
                             "powershell.exe"),
             "-NoProfile", "-NonInteractive", "-Command", _SHORTCUT_PS],
            env=env, check=True, timeout=30, capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if not lnk.is_file():
            raise OSError("the shortcut was not written")
        subprocess.Popen([_system_program("explorer.exe"), str(lnk)])
    except Exception:                                  # noqa: BLE001
        subprocess.Popen([str(exe)], cwd=str(cwd))


def is_elevated() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:                                  # noqa: BLE001
        return False


def can_elevate() -> bool:
    return True


def restart_elevated(argv, cwd=None) -> bool:
    """Start this program again through the UAC prompt; True when it began.
    `cwd` is its working folder (lpDirectory); without one an elevated
    program starts in System32, where `python -m installer.gui` from source
    cannot import the package."""
    try:
        params = subprocess.list2cmdline(list(argv))
        return ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, params,
            None if cwd is None else str(cwd), 1) > 32
    except Exception:                                  # noqa: BLE001
        return False


# CreateProcess on an exe whose compatibility flags ask for administrator
# ("Run this program as an administrator"): ERROR_ELEVATION_REQUIRED.
ELEVATION_REQUIRED = 740


class _CleanDllSearch:
    """The frozen launcher's bootloader points the DLL search at its own
    _internal folder (SetDllDirectoryW), and a child process inherits that:
    the 32-bit game would find the launcher's 64-bit runtime DLLs ahead of
    the system's. Reset for the start and put back after, as PyInstaller's
    documentation asks of programs that start others. Only when frozen,
    never fatal; `dll` is kernel32 (tests pass a stand-in)."""

    def __init__(self, dll=None):
        self.dll, self.saved, self.reset = dll, None, False

    def __enter__(self):
        if not getattr(sys, "frozen", False):
            return self
        try:
            dll = self.dll if self.dll is not None else ctypes.windll.kernel32
            buf = ctypes.create_unicode_buffer(1024)
            got = dll.GetDllDirectoryW(len(buf), buf)
            self.saved = buf.value if got else None
            dll.SetDllDirectoryW(None)
            self.dll, self.reset = dll, True
        except Exception:                              # noqa: BLE001
            self.reset = False
        return self

    def __exit__(self, *exc):
        if self.reset:
            try:
                self.dll.SetDllDirectoryW(self.saved)
            except Exception:                          # noqa: BLE001
                pass
        return False


def start_game(game_dir, popen=None, dll=None):
    """Start BeachLife.exe in its folder: as the player when elevated.
    Returns the started process, or None when the hand-off has none.

    An exe marked "Run as administrator" cannot be started directly by an
    unelevated launcher (WinError 740); the shell's start, as 1.2 always
    used, shows the UAC prompt instead."""
    exe = Path(ntpath.join(str(game_dir), "BeachLife.exe"))
    if is_elevated():
        launch_as_player(exe, Path(game_dir))
        return None
    with _CleanDllSearch(dll):
        try:
            return (popen or subprocess.Popen)([str(exe)], cwd=str(game_dir))
        except OSError as exc:
            if getattr(exc, "winerror", None) != ELEVATION_REQUIRED:
                raise
            launch_as_player(exe, Path(game_dir))
            return None


def open_folder(path, popen=None):
    """Show `path` in Explorer."""
    os.startfile(str(path))                            # noqa: S606


def open_url(url, popen=None):
    """Open `url` in the player's browser (About's website link)."""
    import webbrowser
    webbrowser.open(url)


_failure = None
_LINK_PARTS = ("Microsoft", "Windows", "Start Menu", "Programs",
               "Beach Life Remaster.lnk")


def shortcut_failure():
    """Why the last ensure_shortcut failed, for the log; None when it did not."""
    return _failure


def ensure_shortcut(target, *, icon=None, run=None):
    """Write the Start-menu link to `target`; its path, None on any failure
    (the reason in shortcut_failure()). `icon` is for the Linux signature:
    the link takes the program's own icon."""
    global _failure
    try:
        target = Path(target)
        appdata = os.environ.get("APPDATA")
        if not appdata:
            _failure = "Could not make the Start-menu shortcut: no APPDATA folder."
            return None
        lnk = ntpath.join(appdata, *_LINK_PARTS)
        os.makedirs(ntpath.dirname(lnk), exist_ok=True)
        env = dict(os.environ, BLR_LNK=lnk, BLR_EXE=str(target),
                   BLR_CWD=str(target.parent))
        (run or subprocess.run)(
            [_system_program("System32", "WindowsPowerShell", "v1.0",
                             "powershell.exe"),
             "-NoProfile", "-NonInteractive", "-Command", _SHORTCUT_PS],
            env=env, check=True, timeout=30, capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        _failure = None
        return Path(lnk)
    except Exception as exc:                           # noqa: BLE001
        _failure = f"Could not make the Start-menu shortcut: {exc}"
        return None


def remove_shortcut() -> bool:
    """Remove the Start-menu link this launcher wrote; True when it did."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return False
    try:
        os.remove(ntpath.join(appdata, *_LINK_PARTS))
        return True
    except OSError:
        return False
