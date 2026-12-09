"""The launcher window's copy, geometry and text fitting.

Every string the window shows and every number of its 1120x630 base layout
(from `mockups.html`, where 1 cqw is 11.2 base pixels), with the small pure
helpers that fit text into that layout. No Tk widgets here: `gui.py` and its
mixins (`gui_dock`, `gui_tiles`, `gui_panels`, `gui_runs`) read these.
"""
from pathlib import Path

from installer import finder, launcher_state
from installer.launcher_state import Kind

TITLE = "Beach Life Remaster"

# Kept for callers; the list lives in finder.
LIKELY_DIRS = finder.LIKELY_DIRS

# --- geometry, base px (mockups.html; 1 cqw = 11.2) ---------------------------
# .dock { inset: auto 2.2cqw 2.2cqw 2.2cqw; height: 9cqw; border-radius: 1.4cqw;
#         padding: 0 1.6cqw 0 2.4cqw }
DOCK = (25, 505, 1095, 605)
DOCK_RADIUS = 16
DOCK_PAD_LEFT, DOCK_PAD_RIGHT = 27, 18
# .links { right: 2.4cqw; top: 1.6cqw; gap: .8cqw }: the widths as rendered
# in mockup 4 (padding 1.3cqw around 1.2cqw bold text).
PILLS = {"Options": (837, 18, 914, 48),
         "Game files": (923, 18, 1018, 48),
         "About": (1027, 18, 1093, 48)}
# .panel { right: 2.2cqw; top: 5.2cqw; bottom: 13.2cqw; width: 45%;
#          border-radius: 1.4cqw; padding: 1.6cqw 2.2cqw }
PANEL = (591, 58, 1095, 482)
PANEL_RADIUS = 16
PANEL_PAD_X, PANEL_PAD_Y = 25, 18
# The frost: the mockups' rgba(255,255,255,.88) dock and .93 panel over an
# 8-10 px blur; gui_art.frosted blends toward white by this much.
DOCK_WHITE, PANEL_WHITE = 0.85, 0.9
FROST_BLUR = 10
# box-shadow: 0 .6cqw 2cqw rgba(0,40,90,.3)
SHADOW_DY, SHADOW_BLUR = 7, 11

# The dock's contents: .dock b 1.75cqw, small 1.15cqw, the dot .9cqw;
# .btn 2.1cqw text, padding 1.2cqw 4.6cqw, radius .9cqw (mockup 4: 162x60).
DOCK_TITLE_Y, DOCK_DETAIL_Y = 541, 570     # the lines' middles
MAIN_H, MAIN_MIN_W, MAIN_PAD_X, MAIN_RADIUS = 60, 162, 52, 10

# Type sizes, base px.
SIZE = {"dock_title": 20, "dock_detail": 13, "main": 23, "pill": 13,
        "panel_title": 21, "row": 14, "note": 11.5, "small_button": 13,
        "log": 12, "step": 18, "tile_title": 19, "tile_body": 13,
        "chip_title": 22, "chip_sub": 12.3}

# The first-start tiles (mockups 1 and 2):
# .tiles { left: 3.4cqw; top: 16cqw; width: 62%; height: 25cqw; gap: 1.6cqw }
# .tile  { border-radius: 1.4cqw; padding: 1.8cqw 2cqw; border: .3cqw }
TILES = ((38, 179, 376, 459), (394, 179, 732, 459))
TILE_RADIUS, TILE_RING = 16, 3
TILE_PAD_X, TILE_PAD_Y = 22, 20
TILE_ICON = 36                 # .ico 3.2cqw, line-height 1
TILE_ICON_X = 4                # the emoji's own left bearing, as rendered
TILE_TITLE_Y = 80              # the title's middle, from the tile's top
TILE_BODY_Y = 102              # the body's first line's top
TILE_LINE = 19                 # small 1.15cqw, line-height 1.5
TILE_BUTTON_H, TILE_BUTTON_GAP = 34, 9  # as rendered in mockups 1-2
TILE_WHITE = 0.85
TILE_TEXT = "#3d5a7d"          # .tile small
TILE_OK = "#1f8a4d"            # .tile .ok
TILE_WARN = "#9a5b00"          # preflight's warnings: an amber that reads
# box-shadow: 0 .6cqw 2cqw rgba(0,40,90,.25)
TILE_SHADOW_ALPHA = 0.25
# .chip { left: 3.4cqw; top: 3.2cqw; padding: .8cqw 2.2cqw .8cqw 1.2cqw;
#         gap: 1cqw } .chip img { height: 4.6cqw }; shadow 0 .4cqw 1.4cqw
CHIP_X, CHIP_Y, CHIP_H = 38, 36, 70
CHIP_MARK, CHIP_PAD_L, CHIP_GAP, CHIP_PAD_R = 52, 13, 11, 25
CHIP_SHADOW_DY, CHIP_SHADOW_BLUR = 4, 8
CHIP_TITLE = "Beach Life Remaster"
CHIP_SUB = "Widescreen remaster of the 2002 game"

FOLDER_TITLE = "The game is installed"
FOUND_IT = "✓ Found it: "
NOT_FOUND = ("No Beach Life found on this PC. Point the launcher at the "
             "folder that holds BeachLife.exe.")
NO_EXE = ("No BeachLife.exe in this folder. Point the launcher at the folder "
          "that holds BeachLife.exe.")
DISC_TITLE = "Install from a disc image"
DISC_COPY = ("Pick your Beach Life .iso file or the disc drive. The launcher "
             "unpacks the game and remasters it in one go.")
CHOOSE_FOLDER = "Choose game folder…"
CHOOSE_OTHER_FOLDER = "Choose another folder…"
CHOOSE_DISC = "Choose disc image…"
OTHER_DISC = "Other image…"
CHANGE_TARGET = "Change folder…"
# A disc of more than one language (the European disc): the tile's Cycler,
# and Options' row for a remaster of more than one.
DISC_LANGUAGE = LANGUAGE_LABEL = "Language"
# "…or the disc drive": a link above the right tile's buttons, for a drive
# or a folder holding the disc's files (disc.open_source takes either).
USE_DRIVE = "Use a disc drive or folder…"
TILE_LINK_H = 22

CHECKING = "Checking the game folder…"
STARTING = "Starting Beach Life…"
START_FAILED = "Could not start the game"
CHECKING_DISC = "Checking the disc image…"
NO_GAME_DETAIL = "Choose your game folder or a disc image."
ELEVATION_REFUSED = ("Windows did not allow it. Run the launcher as "
                     "administrator yourself.")

# Linux: no Wine yet (its button, and the link that looks again), and a
# folder remastered for Windows.
GET_WINE = "DOWNLOAD WINE"
CHECK_AGAIN = "Check again"
INSTALL_HERE = "INSTALL HERE"
# Linux, a screen under 1920x1080 with no gamescope: the dock's link that
# opens Details (the advice with the install commands), after an install
# and before one.
HOW_TO_INSTALL = "How to install it"
NEEDS_GAMESCOPE = "Needs gamescope"
# The dock's main button for each View.action ("none" greys it).
MAIN_LABELS = {"install-remaster": "INSTALL REMASTER", "install": "INSTALL",
               "play": "PLAY", "update": "UPDATE",
               "choose-folder": "CHOOSE ANOTHER FOLDER",
               "restart-elevated": "RESTART AS ADMINISTRATOR",
               "get-wine": GET_WINE, "install-here": INSTALL_HERE}
# The status dot: green ready, grey nothing yet, amber anything to act on
# (red is the failure screen's).
DOTS = {Kind.READY: "green", Kind.NO_GAME: "grey"}
# A remastered game: the big logo and no tiles.
REMASTERED = (Kind.READY, Kind.OUTDATED, Kind.BLOCKED)

# A panel row (.opt: 1.25cqw text, .62cqw padding; 36 px apart in mockup 4)
# and the panel's buttons (.pill: 1.15cqw text, .6cqw 1.5cqw padding).
ROW_H, PANEL_TITLE_H = 36, 56
SMALL_BUTTON_H = 32

PANELS = {"options": "Options", "files": "Game files", "about": "About"}
PILL_PANEL = {title: name for name, title in PANELS.items()}

TITLE_BAR = 40          # base px kept free above the canvas for the title bar

# --- the runs (mockup 3, spec "Installing" and "When a reinstall fails") ----------
RUNS = ("install", "install-disc", "repair", "update", "uninstall",
        "apply", "apply-reinstall", "get-wine")
# The dock's first line until the runner reports a step.
BUSY_LABELS = {"install": "Installing the remaster…",
               "install-disc": "Installing from the disc…",
               "repair": "Repairing the remaster…",
               "update": "Updating the remaster…",
               "uninstall": "Uninstalling the remaster…",
               "apply": "Applying your options…",
               "apply-reinstall": "Applying your options…",
               "get-wine": "Downloading Wine…"}
UNPACKING = "Unpacking Wine…"
WINE_FAILED = "The Wine download failed: "     # Details, before the reason
# Linux, Details: no xrandr (a Wayland-only session) or no answer from it.
SCREEN_UNKNOWN = "Screen size unknown; the game starts normally."
# What a failure leaves, per run. A reinstall (repair, update, a full Apply)
# restores the original files first and again on a failure, so it ends on
# the original game, never the previous remaster.
_BACK_TO_ORIGINAL = ("Your game is back to the original version; your saves "
                     "are untouched. Install again to retry.")
FAILED = {"install": "Install failed. Your game was put back as it was.",
          "update": f"The update failed. {_BACK_TO_ORIGINAL}",
          "repair": f"The repair failed. {_BACK_TO_ORIGINAL}",
          "uninstall": "Uninstall failed. See Details.",
          "install-disc": "Install failed. Nothing was installed.",
          # Apply's reconfigure (runner.reconfigure logs the same line): a
          # failure part way leaves the remaster half changed.
          "apply": "Apply failed. Use Repair in Game files.",
          "apply-reinstall": f"Applying your options failed. "
                             f"{_BACK_TO_ORIGINAL}",
          # nothing is taken for a Wine until it is whole (wine.download)
          "get-wine": "The Wine download failed. Nothing was installed."}
# A disc install whose unpack worked and whose remaster step failed: the
# runner logs DISC_KEPT (runner.install_from_disc), and the text says so.
DISC_KEPT = ("The game itself is installed and original; only the remaster "
             "step failed.")
FAILED_DISC_KEPT = ("Install failed. The game is installed and original; "
                    "only the remaster step failed.")
# A run that updated a v1.0 copy to 1.1 first (runner.install's on_updated):
# the update stays after the rollback (runner.UPDATED_KEPT), so neither "put
# back as it was" nor "original" would be true.
FAILED_UPDATED = ("Install failed. The game was updated to version 1.1, and "
                  "stays so; only the remaster's changes were undone.")
FAILED_DISC_UPDATED = ("Install failed. The game is installed and updated to "
                       "version 1.1; only the remaster step failed.")
UNINSTALL_ASK = ("This removes the remaster and puts the game back exactly as "
                 "it was. The original game stays installed.\n\nContinue?")
# The backdrop while busy: one of the six loading screens, a new one (never
# the same twice in a row) every BACKDROP_EVERY steps.
BACKDROP_EVERY = 4
DETAILS_LINK = "Details ▴"
# The busy dock (mockup 3: .bar .top b 1.6cqw, small 1.15cqw on its baseline,
# .track 1.3cqw high .9cqw below, .details 1.2cqw, .bar margin-right 2.4cqw).
BUSY_STEP_Y, BUSY_COUNT_Y = 541, 544       # the lines' middles
BUSY_BAR_Y, BUSY_BAR_H = 564, 15
BUSY_LINK_GAP = 27
# PLAY's long first start on Linux: an indeterminate bar on the home dock's
# detail line, from the text's left to the dock's right padding.
STARTING_BAR_Y, STARTING_BAR_H = 565, 10
# The failed dock: the red headline with the dot, the rest of the text, the
# bar red where the run stopped.
FAILED_TITLE_Y, FAILED_DETAIL_Y = 531, 556
FAILED_BAR_Y, FAILED_BAR_H = 572, 12

OPTIONS_NOTE = ("The menus are always 1920x1080. Some changes rebuild the "
                "game files (about a minute).")
# Base px the note (two lines, or why Apply could not run) keeps under the
# Options rows; with more rows than fit above it, the rows close up.
OPTIONS_NOTE_ROOM = 36
CONTROLS_LABEL = "Modern controls (WASD, Q/E, 1/2/3)"
CURSORS_LABEL = "48 px colour cursors"
MULTICORE_LABEL = "Use multiple CPU cores (faster)"
WRAPPER_LABEL = "Install DDrawCompat (untick for dgVoodoo2)"
# The Advanced fold (Windows): a link at the right of the panel's buttons;
# open, DDrawCompat's row slides in under the multi-core row.
ADVANCED = {False: "Advanced ▸", True: "Advanced ▾"}
ACTS_GAP = 9                   # .panel .acts { gap: .8cqw }
# Apply on a folder this launcher cannot write (launcher_state.check_run),
# then the platform's advice ("Use Restart as administrator, …" on Windows).
APPLY_UNWRITABLE = launcher_state.UNWRITABLE
RESTART_LABEL = "Restart as administrator"
# A BLOCKED folder (or a run refused because the game was running) is
# checked again when the window gets the focus back, at most this often.
RECHECK_EVERY = 2.0

# Game files: (name, label), top to bottom.
FILE_ROWS = (("repair", "Repair"), ("uninstall", "Uninstall remaster"),
             ("change folder", "Change game folder"),
             ("open folder", "Open game folder"), ("show log", "Show log"))
# Linux adds the menu entry the launcher wrote (spec 3), and says what Wine
# runs the game.
MENU_ROW = ("remove entry", "Remove menu entry")
ADD_MENU_ROW = ("add entry", "Add menu entry")     # once the player removed it
MENU_ADDED = "Menu entry added."
MENU_REMOVED = "Menu entry removed."
NO_MENU_ENTRY = "There was no menu entry to remove."
# Options on Linux: a saved resolution the screen cannot hold.
TOO_LARGE = "Larger than this screen"
ABOUT_LINUX = " · Linux (experimental)"

# About.
SITE_URL = "https://beachlife-remaster.netlify.app"
SITE_LABEL = "beachlife-remaster.netlify.app"
LICENCES_TITLE = "Licences"
LICENCES = ("DDrawCompat: ISC", "Nunito: OFL", "Liberation Sans: OFL",
            "Wine (Linux): LGPL")
ABOUT_LINE = 20                # the licence lines' spacing, base px


def _fit(font, prefix: str, path: str, width: int) -> str:
    """`prefix + path`, the path shortened from the left with an ellipsis
    until it fits `width` pixels in `font` (the drive end goes first; the
    folder name, the part a player recognises, stays)."""
    text = prefix + path
    if font.measure(text) <= width:
        return text
    for cut in range(1, len(path)):
        text = prefix + "…" + path[cut:]
        if font.measure(text) <= width:
            return text
    return prefix + "…" + path[-12:]


def _eta(elapsed: float, i: int, n: int) -> str:
    """" · about a minute left" and the like: the time left at the pace so
    far (`elapsed` seconds for `i` of `n` steps). Empty before any step."""
    if i <= 0:
        return ""
    left = elapsed / i * max(0, n - i)
    if left < 45:
        return " · less than a minute left"
    if left < 90:
        return " · about a minute left"
    return f" · about {int(left / 60 + 0.5)} minutes left"


def _headline(text: str):
    """(the first sentence, the rest) of a failure text."""
    head, sep, rest = text.partition(". ")
    return (head + "." if sep else head), rest


def _fit_end(font, text: str, width: int) -> str:
    """`text`, cut at the end with an ellipsis until it fits `width`."""
    if font.measure(text) <= width:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.measure(text[:mid].rstrip() + "…") <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"


def _fit_clause(font, text: str, width: int) -> str:
    """`text`, or when it does not fit `width`, its longest head that ends a
    clause (before ", ", ". " or "; ") with an ellipsis; else `_fit_end`.
    A long dock title then reads as a thought, not a cut word."""
    if font.measure(text) <= width:
        return text
    best = None
    for i, ch in enumerate(text):
        if ch in ",.;" and text[i + 1:i + 2] == " ":
            head = text[:i].rstrip() + "…"
            if font.measure(head) > width:
                break
            best = head
    return best if best is not None else _fit_end(font, text, width)


BREAKS = " \\/"


def _break(font, text: str, width: int):
    """(the first line, the rest): the longest head of `text` that fits
    `width`, ended after a space or a path separator when there is one in
    its second half. The line keeps that separator, so the lines joined are
    the text."""
    if font.measure(text) <= width:
        return text, ""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.measure(text[:mid]) <= width:
            lo = mid
        else:
            hi = mid - 1
    for i in range(lo, lo // 2, -1):
        if text[i - 1] in BREAKS:
            return text[:i], text[i:]
    return text[:lo], text[lo:]


def _wrap(font, text: str, width: int, lines: int) -> list[str]:
    """`text` in at most `lines` lines of `width`; the last one cut with an
    ellipsis when the text does not fit."""
    out, rest = [], text
    while rest and len(out) < lines:
        line, rest = _break(font, rest, width)
        if not line:
            break
        out.append(line)
    if rest and out:
        out[-1] = _fit_end(font, out[-1] + rest, width)
    return out


def _fit_lines(font, path: str, widths) -> list[str]:
    """`path` over lines as wide as `widths` (the first one is what is left
    after a label), shortened from the left with an ellipsis, as `_fit`
    does, until it fits. The lines joined are the (shortened) path."""
    for cut in range(len(path)):
        text = path if cut == 0 else "…" + path[cut:]
        out, rest = [], text
        for w in widths:
            line, rest = _break(font, rest, w)
            out.append(line)
            if not rest:
                return out
    return ["…" + path[-12:]]


def _is_dir(path) -> bool:
    try:
        return Path(path).is_dir()
    except (OSError, ValueError):
        return False


def _overlaps(a, b):
    return a[2] > b[0] and a[0] < b[2] and a[3] > b[1] and a[1] < b[3]
