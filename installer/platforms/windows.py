"""Windows: the game search as it has always been, no stand-in fonts."""
import os
from pathlib import Path

from installer import finder

NAME = "windows"
DEFAULT_TARGET = "windows"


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
