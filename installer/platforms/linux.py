"""Linux (the game runs through Wine): paths, fonts and the screen size."""
import os
import re
import subprocess
from pathlib import Path

NAME = "linux"
DEFAULT_TARGET = "wine"

_OUTPUT = re.compile(r"^(\S+) connected( primary)?\s*(\d+)x(\d+)\+-?\d+\+-?\d+",
                     re.MULTILINE)
_SCREEN = re.compile(r"^Screen \d+:.*?\bcurrent (\d+) x (\d+)", re.MULTILINE)


def _home(home):
    return Path(home) if home else Path.home()


def default_game_dir(home=None) -> Path:
    return _home(home) / "Games" / "beach-life"


def find_game(home=None):
    """The default folder, when it holds a BeachLife.exe (any case)."""
    folder = default_game_dir(home)
    try:
        for entry in folder.iterdir():
            if entry.name.lower() == "beachlife.exe" and entry.is_file():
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
