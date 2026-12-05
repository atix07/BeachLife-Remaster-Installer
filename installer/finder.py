"""Find the game before asking the player where it is. Read-only.

The 2002 InstallShield setup records the folder in the registry:
`HKLM\\SOFTWARE\\Eidos Interactive\\Beach Life`, value `PATH` (32-bit view:
`WOW6432Node` on 64-bit Windows). Localised or re-badged editions may use
another subkey, so every subkey of `Eidos Interactive` is read, and then the
Windows uninstall list for anything named Beach Life or Virtual Resort.
Last come the usual folders. Only a folder that holds a BeachLife.exe
counts; preflight still decides whether it can be installed.
"""
import os
import re
from pathlib import Path

try:
    import winreg
except ImportError:                                    # not Windows
    winreg = None

EIDOS = r"SOFTWARE\Eidos Interactive"
UNINSTALL = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
NAMES = re.compile(r"beach life|virtual resort", re.IGNORECASE)
VIEWS = ("32", "64")

# Where the game usually ends up, under Program Files: only an administrator
# can create these, so a game found there is pre-selected. The installer runs
# elevated, and a folder anyone can create (C:\Games, C:\Beach Life) must not
# be chosen without the player picking it.
AUTO_DIRS = [
    r"C:\Program Files (x86)\Deep Red Games\Beach Life",
    r"C:\Program Files (x86)\Eidos Interactive\Beach Life",
    r"C:\Program Files (x86)\Eidos\Beach Life",
]
# Where the folder picker opens when nothing was found: suggestions only.
LIKELY_DIRS = AUTO_DIRS + [
    r"C:\Games\Beach Life",
    r"C:\Beach Life",
]


class _WinReg:
    """HKEY_LOCAL_MACHINE through winreg, in the 32- or 64-bit view."""

    def _open(self, path, view):
        flag = winreg.KEY_WOW64_32KEY if view == "32" else winreg.KEY_WOW64_64KEY
        return winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0,
                              winreg.KEY_READ | flag)

    def subkeys(self, path, view):
        with self._open(path, view) as key:
            n = winreg.QueryInfoKey(key)[0]
            return [winreg.EnumKey(key, i) for i in range(n)]

    def value(self, path, name, view):
        with self._open(path, view) as key:
            try:
                data, kind = winreg.QueryValueEx(key, name)
            except OSError:
                return None
        return data if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else None


def _safe(call, default):
    try:
        return call()
    except Exception:                                  # noqa: BLE001
        return default


def _candidates(reg):
    for view in VIEWS:
        for sub in _safe(lambda: reg.subkeys(EIDOS, view), []):
            yield _safe(lambda: reg.value(rf"{EIDOS}\{sub}", "PATH", view), None)
    for view in VIEWS:
        for sub in _safe(lambda: reg.subkeys(UNINSTALL, view), []):
            path = rf"{UNINSTALL}\{sub}"
            name = _safe(lambda: reg.value(path, "DisplayName", view), None)
            if name and NAMES.search(str(name)):
                yield _safe(lambda: reg.value(path, "InstallLocation", view), None)


def find_game_dirs(reg=None, likely=None) -> list[Path]:
    """Folders holding a BeachLife.exe: the registry (HKLM, written by the
    game's setup as administrator) first, then `likely` (by default the
    Program Files folders, AUTO_DIRS). Deduplicated, in order. Never raises."""
    if reg is None:
        reg = _WinReg() if winreg is not None else None
    raw = list(_candidates(reg)) if reg is not None else []
    raw += list(AUTO_DIRS if likely is None else likely)
    found, seen = [], set()
    for entry in raw:
        if not entry:
            continue
        try:
            p = Path(os.path.expandvars(str(entry)).strip().strip('"'))
            key = os.path.normcase(os.path.normpath(str(p.resolve())))
            if key in seen or not (p / "BeachLife.exe").is_file():
                continue
        except (OSError, ValueError):
            continue
        seen.add(key)
        found.append(Path(os.path.normpath(str(p))))
    return found
