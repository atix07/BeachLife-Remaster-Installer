"""Can the game start, and start it. The CLI and the window share this: the
decision lives here, each caller keeps its own wording.

`check` decides (it never runs the slow Wine prefix setup); `start` does it.
Every `Blocked.detail` is one plain player-facing sentence with no command-line
flags, because the window shows it.
"""
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from installer import manifest, platforms, preflight, wine

MIN_SCREEN = (1920, 1080)
PLAY_CHECK_SECONDS = 5           # how long to wait to see the game stay up
LOG_TAIL_LINES = 20


@dataclass
class Blocked:
    code: str   # "not-remastered" | "windows-copy" | "no-display" | "no-wine"
    #             | "small-screen" | "running"
    detail: str


@dataclass
class Ready:
    game_dir: Path
    wine: "wine.Wine | None"
    gamescope: "tuple[int, int] | None"


@dataclass
class Started:
    logfile: "Path | None"


@dataclass
class Stopped:
    code: int
    logfile: Path
    tail: list
    system_wine: bool


def _is_linux() -> bool:
    return platforms.current().NAME == "linux"


def small_screen():
    """(w, h) when this is Linux and the screen is known and under 1920x1080."""
    if not _is_linux():
        return None
    size = platforms.current().screen_size()
    if size and (size[0] < MIN_SCREEN[0] or size[1] < MIN_SCREEN[1]):
        return size
    return None


def small_screen_advice():
    """The install-time advice, or None (big or unknown screen, Windows, or
    gamescope already installed)."""
    size = small_screen()
    if not size or shutil.which("gamescope"):
        return None
    return (f"This screen is {size[0]}x{size[1]}. Beach Life's menus need "
            "1920x1080, so on this screen the game starts through gamescope. "
            "Install it before playing: Debian/Ubuntu `sudo apt install "
            "gamescope`, Fedora `sudo dnf install gamescope`, Arch `sudo "
            "pacman -S gamescope`. A Steam Deck already has it.")


def _windows_copy(game_dir, made) -> bool:
    """Was this folder remastered for Windows (DDrawCompat in it)? A manifest
    with no target (a stage 1 install) counts as Windows."""
    if (made.options or {}).get("target") != "wine":
        return True
    try:
        return any(p.name.lower() == "ddraw.dll"
                   for p in Path(game_dir).iterdir())
    except OSError:
        return False


def check(game_dir):
    """Blocked (and why), or Ready (and how to start)."""
    game_dir = Path(game_dir)
    try:
        made = manifest.read(game_dir)
    except manifest.ManifestError:
        made = None
    if made is None:
        return Blocked("not-remastered",
                       f"{game_dir} is not remastered yet. Install first.")
    plat = platforms.current()
    running = getattr(plat, "game_running", None)
    if running is not None and running(game_dir):
        return Blocked("running", "Beach Life is already running.")
    if plat.NAME != "linux":
        return Ready(game_dir, None, None)

    if _windows_copy(game_dir, made):
        return Blocked("windows-copy",
                       f"{game_dir} was remastered for Windows. Run the "
                       "installer on it here first. Windows will then need "
                       "its own installer run again.")
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return Blocked("no-display",
                       "No display found. Start the game from your desktop "
                       "session.")
    found, reason = wine.find_wine(plat.data_dir())
    if found is None:
        return Blocked("no-wine", reason or
                       "Wine 10.0 or newer is needed to run the game.")
    size = plat.screen_size()
    gamescope = None
    if size and (size[0] < MIN_SCREEN[0] or size[1] < MIN_SCREEN[1]):
        if not shutil.which("gamescope"):
            return Blocked("small-screen",
                           f"This screen is {size[0]}x{size[1]}. Beach Life "
                           "needs 1920x1080, or gamescope to scale it.")
        gamescope = tuple(size)
    return Ready(game_dir, found, gamescope)


def _log_tail(logfile):
    try:
        text = Path(logfile).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[-LOG_TAIL_LINES:]


def start(ready, log, *, popen=None, wait=PLAY_CHECK_SECONDS):
    """Start the game. Windows: hand it to the platform and return at once.
    Linux: set up the prefix, start through Wine, wait `wait` seconds to see
    it stay up. Raises OSError (or wine.WineError) when it cannot start."""
    plat = platforms.current()
    if plat.NAME != "linux":
        starter = getattr(plat, "start_game", None)
        if starter is not None:
            starter(ready.game_dir, popen=popen)
        else:                       # a stand-in platform without the method
            exe = Path(ready.game_dir) / preflight.EXE_NAME
            (popen or subprocess.Popen)([str(exe)], cwd=str(ready.game_dir))
        return Started(None)

    data = plat.data_dir()
    wine.ensure_prefix(ready.wine, data, log)
    proc = wine.start(ready.wine, ready.game_dir, data,
                      gamescope=ready.gamescope,
                      popen=popen or subprocess.Popen)
    logfile = Path(data) / "logs" / "wine.log"
    try:
        code = proc.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        return Started(logfile)
    return Stopped(code, logfile, _log_tail(logfile),
                   ready.wine.source == "system")
