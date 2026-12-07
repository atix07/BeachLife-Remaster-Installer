"""The launcher's one font: Nunito, bundled (`assets/launcher/fonts`, OFL).

`register()` makes the bundled TTFs available to Tk and says which family to
ask for. Call it once, before any Tk font is created. On Windows each TTF is
added with `AddFontResourceExW(path, FR_PRIVATE, 0)`: visible to this process
only, nothing installed, gone when it exits. On Linux each is added to
fontconfig's application font set (`FcConfigAppFontAddFile`), again for
this process only. Elsewhere it returns the fallback.

A missing or refused font is cosmetic: the fallback is a system font, and
the window opens either way. ctypes is imported only inside the two registration calls.

The static ExtraBold carries its own GDI family name, "Nunito ExtraBold"
(name ID 1; "Nunito" is only its typographic family), so `heavy()` gives the
family and weight to ask Tk for when the heaviest weight is wanted.
"""
import sys
from pathlib import Path

from installer import gui_art

FAMILY = "Nunito"
HEAVY_FAMILY = "Nunito ExtraBold"
FILES = ("Nunito-Regular.ttf", "Nunito-Bold.ttf", "Nunito-ExtraBold.ttf")
FR_PRIVATE = 0x10


def font_dirs() -> list[Path]:
    """Where the TTFs may be: `fonts/` under each launcher art folder."""
    return [d / "fonts" for d in gui_art.launcher_dirs()]


def fallback() -> str:
    return "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"


def _add_private_font(path: str) -> bool:
    import ctypes
    return ctypes.windll.gdi32.AddFontResourceExW(path, FR_PRIVATE, 0) > 0


def _add_app_font(path: str) -> bool:
    """Linux: fontconfig's application font set for this process. False when
    libfontconfig or the function is not there, or fontconfig refuses."""
    import ctypes
    try:
        add = ctypes.CDLL("libfontconfig.so.1").FcConfigAppFontAddFile
    except (OSError, AttributeError):
        return False
    return bool(add(None, path.encode("utf-8")))


def register(dirs=None) -> str:
    """Register the bundled Nunito from the first folder holding all three
    weights; "Nunito" when that worked, else the system fallback."""
    if sys.platform == "win32":
        add = _add_private_font
    elif sys.platform.startswith("linux"):
        add = _add_app_font
    else:
        return fallback()
    for d in (font_dirs() if dirs is None else dirs):
        paths = [Path(d) / name for name in FILES]
        if not all(p.is_file() for p in paths):
            continue
        try:
            added = [add(str(p)) for p in paths]
        except Exception:                              # noqa: BLE001
            return fallback()
        return FAMILY if all(added) else fallback()
    return fallback()


def heavy(family: str) -> tuple[str, str]:
    """(family, weight) for the heaviest text: the ExtraBold face when
    Nunito is registered, bold in the fallback."""
    if family == FAMILY:
        return HEAVY_FAMILY, "normal"
    return family, "bold"
