"""Can the game start, and start it. The CLI and the window share this: the
decision lives here, each caller keeps its own wording.

`check` decides (it never runs the slow Wine prefix setup); `start` does it.
Every `Blocked.detail` is one plain player-facing sentence with no command-line
flags, because the window shows it.
"""
import hashlib
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from installer import backup, manifest, platforms

MIN_SCREEN = (1920, 1080)
PLAY_CHECK_SECONDS = 5           # how long to wait to see the game stay up
LOG_TAIL_LINES = 20


@dataclass
class Blocked:
    code: str   # "not-remastered" | "windows-copy" | "no-display" | "no-wine"
    #             | "small-screen" | "running" | "loader-missing"
    #             | "language-not-remastered"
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


def sentence(text) -> str:
    """`text` as one sentence: the first letter upper case, a full stop at
    the end (a trailing colon or semicolon gives way to it). Empty stays
    empty."""
    text = str(text or "").strip().rstrip(":;,").rstrip()
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text[-1] in ".!?" else text + "."


def _is_linux() -> bool:
    return platforms.current().NAME == "linux"


_ASK = object()     # "read the screen yourself" (None means: size unknown)


def small_screen(size=_ASK):
    """(w, h) when this is Linux and the screen is known and under 1920x1080.
    `size` is a screen already read (the caller's one `screen_size()`)."""
    if not _is_linux():
        return None
    if size is _ASK:
        size = platforms.current().screen_size()
    if size and (size[0] < MIN_SCREEN[0] or size[1] < MIN_SCREEN[1]):
        return size
    return None


def small_screen_advice(size=_ASK):
    """The install-time advice, or None (big or unknown screen, Windows, or
    gamescope already installed)."""
    size = small_screen(size)
    if not size or shutil.which("gamescope"):
        return None
    return gamescope_advice(size)


def gamescope_advice(size):
    """`small_screen_advice`'s words for a screen `size` under 1920x1080
    (else None), with no look for gamescope itself: for a caller that
    already knows it is missing (the window, from `View.facts`)."""
    if not size or (size[0] >= MIN_SCREEN[0] and size[1] >= MIN_SCREEN[1]):
        return None
    return (f"This screen is {size[0]}x{size[1]}. Beach Life's menus need "
            "1920x1080, so on this screen the game starts through gamescope. "
            "Install it before playing: Debian/Ubuntu `sudo apt install "
            "gamescope`, Fedora `sudo dnf install gamescope`, Arch `sudo "
            "pacman -S gamescope`. A Steam Deck already has it.")


def wine_download_offer() -> str:
    """The window's words for DOWNLOAD WINE after a system Wine failed (the
    launcher's own may do better); the CLI has its own. Linux only: it
    loads `wine` (urllib, ssl, lzma) when asked."""
    from installer import wine
    try:
        pinned = wine.load_pinned()
    except wine.WineError as exc:
        return str(exc)
    mb = round(pinned.size / (1 << 20))
    return (f"Download Wine {pinned.version} ({mb} MB) with the button "
            "below, or install Wine 10.0 or newer from your distribution.")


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


LOADER_MISSING = ("The remaster's loader files are missing or were replaced; "
                  "an antivirus may have removed them. Use Repair in Game "
                  "files.")


def _loader_damaged(game_dir, made) -> bool:
    """A loader install (the manifest names the loader's hash) whose files are
    not all as the install left them. The original ijl15.dll put back under
    its own name hashes differently, so the game would start unpatched."""
    if not made.loader:
        return False
    try:
        have = hashlib.sha256(
            (game_dir / backup.GAME_LIBRARY).read_bytes()).hexdigest()
    except OSError:
        return True
    return (have != made.loader.lower()
            or not (game_dir / backup.RENAMED_LIBRARY).is_file()
            or not (game_dir / backup.PATCH_FILE).is_file())


LANGUAGE_NOT_REMASTERED = ("BeachLife.ini sets {language}, which this "
                           "remaster does not cover. Choose a language in "
                           "Options.")


def _unremastered_language(plat, game_dir, made):
    """What the live INI sets (an edition name, or the raw `Language=7`) when
    that is a language the install did not remaster, else None. No
    `Language=` at all is the game's own default: not blocked."""
    from installer import editions, preflight
    try:
        live = plat.live_ini(game_dir)[0]
    except OSError:
        return None
    text = preflight.ini_language_text(live)
    if text is None:
        return None
    # An old manifest (v2.0 before languages) holds the one language.
    names = made.languages or [made.edition or "English"]
    wanted = {n.lower() for n in names}
    # As the game reads it: atoi, and an out-of-range value (or none, or not
    # a number: 0) takes the text switch's default branch, English.
    index = preflight._atoi(text)
    if 0 <= index < len(editions.EDITIONS) and (
            text.lstrip("+-")[:1].isdigit()):
        name = editions.EDITIONS[index].name
        shown = name
    else:
        name = editions.ENGLISH.name
        shown = f"Language={text}"
    return None if name.lower() in wanted else shown


def check(game_dir, wine_probe=None, screen=_ASK):
    """Blocked (and why), or Ready (and how to start). `wine_probe`: a
    callable returning `(Wine | None, code)` that replaces `find_wine` (the
    window's cached one); `screen`: a screen size already read."""
    game_dir = Path(game_dir)
    try:
        made = manifest.read(game_dir)
    except manifest.ManifestError:
        made = None
    if made is None:
        return Blocked("not-remastered",
                       f"{game_dir} is not remastered yet. Install first.")
    plat = platforms.current()
    if plat.game_running(game_dir):
        return Blocked("running", "Beach Life is already running.")
    if _loader_damaged(game_dir, made):
        return Blocked("loader-missing", LOADER_MISSING)
    shown = _unremastered_language(plat, game_dir, made)
    if shown:
        return Blocked("language-not-remastered",
                       LANGUAGE_NOT_REMASTERED.format(language=shown))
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
    from installer import wine      # Linux only: it pulls in urllib, ssl, lzma
    found, code = (wine_probe() if wine_probe is not None
                   else wine.find_wine(plat.data_dir()))
    if found is None:
        return Blocked("no-wine", sentence(wine.explain(code)) or
                       "Wine 10.0 or newer is needed to run the game.")
    size = plat.screen_size() if screen is _ASK else screen
    gamescope = None
    if size and (size[0] < MIN_SCREEN[0] or size[1] < MIN_SCREEN[1]):
        if not shutil.which("gamescope"):
            return Blocked("small-screen",
                           f"This screen is {size[0]}x{size[1]}. Beach Life "
                           "needs 1920x1080, or gamescope to scale it. If your "
                           "desktop is scaled, the size above is after "
                           "scaling.")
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
        plat.start_game(ready.game_dir, popen=popen)
        return Started(None)

    from installer import wine      # Linux only, as in check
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
