"""The loader DLL's native tests (tests/test_loader_apply.py): a scratch game
folder, a report-mode run, the report parser.

A scratch folder holds a copy of the game exe (the pristine one unless a
changed copy is given), `Mss32.dll` (a static import of the exe), the loader
as `ijl15.dll`, the player's JPEG library as `ijl15_game.dll` and, when given,
the patch file as `BeachLifeRemaster.blp`. `run` starts the exe there with
`BLR_LOADER_REPORT` set to a file in the folder: the loader applies or
refuses at the game's first `__set_app_type` call, writes its report and ends
the process before WinMain, with no window and no message box.
"""
import ctypes
import os
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

from paths import GAME_ROOT, PRISTINE_EXE, ROOT

ASSET_DLL = ROOT / "assets" / "loader" / "ijl15.dll"
BLP = "BeachLifeRemaster.blp"
LOG = "BeachLifeRemaster.log"
REPORT = "report.txt"
REPORT_ENV = "BLR_LOADER_REPORT"


def game_library() -> Path:
    """The player's JPEG library: ijl15_game.dll when the game root has been
    switched to the loader, else its ijl15.dll."""
    for name in ("ijl15_game.dll", "ijl15.dll"):
        p = GAME_ROOT / name
        if p.is_file():
            return p
    pytest.skip("no game ijl15.dll (needs the game)")


def need_game() -> None:
    if not (PRISTINE_EXE.is_file() and (GAME_ROOT / "Mss32.dll").is_file()):
        pytest.skip("needs the game (pristine exe and Mss32.dll)")


def scratch(tmp: Path, blp_bytes, exe=None, *, loader: Path = None) -> Path:
    """A new game folder under `tmp`: the exe (`exe`'s bytes, else the
    pristine exe), Mss32.dll, `loader` (default the committed plain build) as
    ijl15.dll, the player's library as ijl15_game.dll and, unless `blp_bytes`
    is None, the patch file."""
    need_game()
    tmp = Path(tmp)
    folder = tmp / "game"
    n = 1
    while folder.exists():
        n += 1
        folder = tmp / f"game{n}"
    folder.mkdir(parents=True)
    (folder / "BeachLife.exe").write_bytes(
        exe if exe is not None else PRISTINE_EXE.read_bytes())
    (folder / "Mss32.dll").write_bytes((GAME_ROOT / "Mss32.dll").read_bytes())
    (folder / "ijl15.dll").write_bytes(Path(loader or ASSET_DLL).read_bytes())
    (folder / "ijl15_game.dll").write_bytes(game_library().read_bytes())
    if blp_bytes is not None:
        (folder / BLP).write_bytes(blp_bytes)
    return folder


@contextmanager
def no_error_boxes():
    """No 'DLL not found' or crash box from a child: the error mode is
    inherited."""
    k32 = ctypes.windll.kernel32
    old = k32.SetErrorMode(0)           # read it (and set 0 for a moment)
    k32.SetErrorMode(old | 0x8003)      # FAILCRITICALERRORS, NOGPFAULTERRORBOX,
                                        # NOOPENFILEERRORBOX
    try:
        yield
    finally:
        k32.SetErrorMode(old)


def parse(text: str) -> dict:
    """The report's `key=value` lines as a dict of strings."""
    out = {}
    for line in text.splitlines():
        if line.strip():
            key, sep, value = line.partition("=")
            assert sep, f"not a key=value line: {line!r}"
            out[key] = value
    return out


def log_lines(folder: Path):
    """The loader's log beside the exe, as lines, or None when there is none."""
    p = Path(folder) / LOG
    if not p.is_file():
        return None
    return p.read_text(encoding="ascii").splitlines()


def run(folder: Path, timeout=30, exe: str = "BeachLife.exe") -> dict:
    """Start `exe` in `folder` in report mode. The report's keys (strings),
    plus "exit" (the process's exit code, an int) and "stdout"."""
    folder = Path(folder)
    report = folder / REPORT
    if report.exists():
        report.unlink()
    env = dict(os.environ)
    env[REPORT_ENV] = str(report)
    with no_error_boxes():
        r = subprocess.run([str(folder / exe)], cwd=folder, env=env,
                           capture_output=True, text=True, timeout=timeout)
    out = parse(report.read_text(encoding="ascii")) if report.is_file() else {}
    out["exit"] = r.returncode
    out["stdout"] = r.stdout
    return out
