"""Linux (the game runs through Wine): paths, fonts and the screen size."""
import os
import re
import subprocess
from pathlib import Path

NAME = "linux"
DEFAULT_TARGET = "wine"

INTERFACE = ("NAME", "DEFAULT_TARGET", "default_game_dir", "find_game",
             "tool_fonts_dir", "data_dir", "screen_size", "game_running",
             "live_ini", "unwritable_advice", "is_elevated",
             "can_elevate", "restart_elevated", "start_game",
             "ensure_shortcut", "open_folder")

_OUTPUT = re.compile(r"^(\S+) connected( primary)?\s*(\d+)x(\d+)\+-?\d+\+-?\d+",
                     re.MULTILINE)
_SCREEN = re.compile(r"^Screen \d+:.*?\bcurrent (\d+) x (\d+)", re.MULTILINE)


def _home(home):
    return Path(home) if home else Path.home()


def default_game_dir(home=None) -> Path:
    return _home(home) / "Games" / "beach-life"


def find_game(home=None):
    """The default folder, when it holds BeachLife.exe: the exact name, the
    one rule preflight applies."""
    folder = default_game_dir(home)
    try:
        for entry in folder.iterdir():
            if entry.name == "BeachLife.exe" and entry.is_file():
                return folder
    except OSError:
        pass
    return None


def tool_fonts_dir(payload_dir):
    """The stand-in fonts the tools read in place of the Windows fonts folder."""
    return Path(payload_dir) / "fonts"


def data_dir(env=None, home=None) -> Path:
    env = os.environ if env is None else env
    base = env.get("XDG_DATA_HOME")        # XDG: a relative value is ignored
    root = Path(base) if base and base.startswith("/") else _home(home) / ".local" / "share"
    return root / "beachlife-remaster"


def _xrandr():
    out = subprocess.run(["xrandr", "--current"], capture_output=True,
                         text=True, timeout=10, check=True)
    return out.stdout


def screen_size(run=None):
    """(width, height) of the primary output, else the first connected one,
    else the current size of screen 0; None when it cannot be told."""
    try:
        text = (run or _xrandr)()
        if not text:
            return None
        outputs = _OUTPUT.findall(text)
        pick = next((o for o in outputs if o[1]), outputs[0] if outputs else None)
        if pick:
            return int(pick[2]), int(pick[3])
        m = _SCREEN.search(text)
        if m:
            return int(m.group(1)), int(m.group(2))
    except Exception:                                  # noqa: BLE001
        pass
    return None


def _proc_pairs():
    """(cwd, cmdline) of every process we may read; cmdline's NULs kept."""
    out = []
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return out
    for pid in pids:
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = None
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().decode("utf-8", "replace")
        except OSError:
            cmd = ""
        out.append((cwd, cmd))
    return out


def game_running(game_dir, processes=None) -> bool:
    """True when a process runs BeachLife.exe from this folder: its command
    line names beachlife.exe (any case, any path form: under Wine it is a
    Windows path) and either its cwd is the game folder or the command line
    holds <game>/BeachLife.exe. A shell sitting in the folder does not count."""
    given = Path(game_dir)
    game = given
    try:
        game = given.resolve()
    except OSError:
        pass
    exes = set()
    for g in (given, game):
        exes |= {str(g / "BeachLife.exe"), g.as_posix() + "/BeachLife.exe"}
    for cwd, cmd in (processes or _proc_pairs)():
        if not cmd or "beachlife.exe" not in cmd.lower():
            continue
        if any(e in cmd for e in exes):
            return True
        if cwd:
            try:
                if Path(cwd).resolve() == game:
                    return True
            except OSError:
                pass
    return False


def live_ini(game_dir, env=None, exists=None):
    """(the BeachLife.ini the game reads, None): no VirtualStore here."""
    return Path(game_dir) / "BeachLife.ini", None


def unwritable_advice() -> str:
    return "Check that the folder is yours and not on a read-only drive."


def is_elevated() -> bool:
    try:
        return os.geteuid() == 0
    except AttributeError:
        return False


def can_elevate() -> bool:
    return False


def restart_elevated(argv, cwd=None) -> bool:
    """No elevation on Linux (`cwd` kept for the same signature)."""
    return False


def start_game(game_dir, popen=None):
    raise NotImplementedError("the Linux start is launch.start")


def open_folder(path, popen=None):
    """Show `path` in the desktop's file manager."""
    (popen or subprocess.Popen)(["xdg-open", str(path)])


def ensure_shortcut(target, *, run=None):
    """The menu entry is stage 4."""
    return None
