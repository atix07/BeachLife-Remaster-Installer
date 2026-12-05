"""HUD scale tiers: naming and size rules.

Tiers are "15" (1.25x) and "20" (1.75x); None means the stock 1x HUD. The
ids are slot names (GUI15.ble, u15_, x15, the exe's tier dword 15/20), kept
from the first build's 1.5x / 2x factors; TIERS is the one place the factors
live.
Scaled assets are named by inserting the tier code:
  sprites  "UI3_x" -> "u15_x" (same length as "UI3_"), others -> "u15_<name>"
  fonts    "GuiFontPol14b" -> "GuiFontPol14bx20"
  scripts  "GUI_Polish.ble" -> "GUI_Polish15.ble"

tier_for() is the Python model of the exe's tier-selection stub (Task 5):
the size tier is 20 at >=2560x1440, 15 at >=1920x1080, else stock; an INI
override ("1", "1.25", "1.75", or the first build's "1.5" / "2", which mean
the same tiers) can only lower it; anything else means auto. The exe matches
the whole value GetPrivateProfileString returns, terminator included (and
Windows trims the blanks around it, as strip() does here), so "1.250" or
"1.25x" is auto.
"""
import math

TIERS = {"15": 1.25, "20": 1.75}
# The smallest screen each tier is chosen at (tier_for): the size its
# script is validated at. A bigger screen only adds room.
TIER_SCREENS = {"15": (1920, 1080), "20": (2560, 1440)}
_ORDER = [None, "15", "20"]
# HudScale values: the tier factors, and the first build's "1.5" / "2" as
# aliases of the same tiers, so an INI written then keeps working.
_OVERRIDE = {"1": None, "1.25": "15", "1.75": "20", "1.5": "15", "2": "20"}


def sc(v: int, f: float) -> int:
    """Scale v by f, rounding half up."""
    return math.floor(v * f + 0.5)


def scaled_sprite_name(name: str, tier: str) -> str:
    if name.lower().startswith("ui3_"):
        name = name[4:]
    return f"u{tier}_{name}".lower()


def scaled_font_name(name: str, tier: str) -> str:
    return f"{name}x{tier}"


def tier_script_name(stock: str, tier: str) -> str:
    stem, dot, ext = stock.rpartition(".")
    return f"{stem}{tier}{dot}{ext}"


def tier_for(width: int, height: int, override: str | None) -> str | None:
    if width >= 2560 and height >= 1440:
        size = "20"
    elif width >= 1920 and height >= 1080:
        size = "15"
    else:
        size = None
    key = override.strip() if isinstance(override, str) else None
    if key not in _OVERRIDE:
        return size
    return min(size, _OVERRIDE[key], key=_ORDER.index)
