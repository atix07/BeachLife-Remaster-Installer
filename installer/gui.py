"""The launcher window: the remaster's key art, a frosted dock, three pills.

Widgets only -- every decision lives in installer.runner and
installer.launcher_state. Nothing here knows how to patch anything. The
window asks `launcher_state.classify` what the game folder is (on the worker
thread: preflight hashes the exe), shows that state, collects the options,
hands them to `runner.install`, and shows what comes back. That is
deliberate: the install path this drives is the same one
`tests/test_install_fidelity.py` proves byte-for-byte, and a GUI with its own
copy of the sequence would not be covered by that proof.

Until the game is remastered the window shows the first-start screen
(mockups 1 and 2): a name chip where the big logo was, and two frosted tiles,
"The game is installed" and "Install from a disc image", each with its own
chooser. The chosen game folder is remembered in the launcher's settings
file (`launcher_state.save_settings`).

The look is the approved "style B" (docs/superpowers/specs/
2026-12-07-launcher-mockups/): the art fills the window (`gui_art.scene`), a
frosted white dock along the bottom holds the status on the left and one main
button on the right, three pills at the top right open Options, Game files
and About as a frosted panel over the right side, and the dock stays. All the
frosted glass is composited into the backdrop with Pillow once per screen
change (`_backdrop`); the controls are `gui_widgets` on top. Geometry is in
the 1120x630 base layout, scaled by `px`; the numbers come from
`mockups.html`, where 1 cqw is 11.2 base pixels.

The work runs on a background thread so the window stays responsive, and it
talks back through a queue rather than touching widgets from that thread --
tkinter is not thread-safe, and a progress bar updated from a worker is a
classic way to hang a Windows app.
"""
import dataclasses
import os
import queue
import random
import sys
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox
from tkinter import font as tkfont

from PIL import ImageTk

from installer import backup, cli, finder, gui_art, gui_fonts, launcher_state
from installer import launch, platforms, runner, steps, wine
from installer import gui_widgets as W
from installer.launcher_state import Kind, View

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
# "…or the disc drive": a link above the right tile's buttons, for a drive
# or a folder holding the disc's files (disc.open_source takes either).
USE_DRIVE = "Use a disc drive or folder…"
TILE_LINK_H = 22

CHECKING = "Checking the game folder…"
STARTING = "Starting Beach Life…"
CHECKING_DISC = "Checking the disc image…"
NO_GAME_DETAIL = "Choose your game folder or a disc image."
ELEVATION_REFUSED = ("Windows did not allow it. Run the launcher as "
                     "administrator yourself.")

# The dock's main button for each View.action ("none" greys it).
MAIN_LABELS = {"install-remaster": "INSTALL REMASTER", "install": "INSTALL",
               "play": "PLAY", "update": "UPDATE",
               "choose-folder": "CHOOSE ANOTHER FOLDER",
               "restart-elevated": "RESTART AS ADMINISTRATOR"}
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
        "apply", "apply-reinstall")
# The dock's first line until the runner reports a step.
BUSY_LABELS = {"install": "Installing the remaster…",
               "install-disc": "Installing from the disc…",
               "repair": "Repairing the remaster…",
               "update": "Updating the remaster…",
               "uninstall": "Uninstalling the remaster…",
               "apply": "Applying your options…",
               "apply-reinstall": "Applying your options…"}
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
                             f"{_BACK_TO_ORIGINAL}"}
# A disc install whose unpack worked and whose remaster step failed: the
# runner logs DISC_KEPT (runner.install_from_disc), and the text says so.
DISC_KEPT = ("The game itself is installed and original; only the remaster "
             "step failed.")
FAILED_DISC_KEPT = ("Install failed. The game is installed and original; "
                    "only the remaster step failed.")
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
# The failed dock: the red headline with the dot, the rest of the text, the
# bar red where the run stopped.
FAILED_TITLE_Y, FAILED_DETAIL_Y = 531, 556
FAILED_BAR_Y, FAILED_BAR_H = 572, 12

OPTIONS_NOTE = ("The menus are always 1920x1080. Some changes rebuild the "
                "game files (about a minute).")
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

# About.
SITE_URL = "https://beachlife-remaster.netlify.app"
SITE_LABEL = "beachlife-remaster.netlify.app"
LICENCES_TITLE = "Licences"
LICENCES = ("DDrawCompat: ISC", "Nunito: OFL", "Liberation Sans: OFL",
            "Wine (Linux): LGPL", "unshield (disc reader): MIT")
ABOUT_LINE = 20                # the licence lines' spacing, base px


def work_area(root):
    """(left, top, right, bottom) of the desktop minus the taskbar."""
    try:
        import ctypes
        from ctypes import wintypes
        rect = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
    except (AttributeError, OSError):
        pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def _scale_for(root, area) -> float:
    """The layout's scale: the display's DPI, capped so the window, with its
    title bar, fits the work area."""
    try:
        dpi = root.winfo_fpixels("1i") / 96
    except tk.TclError:
        dpi = 1.0
    left, top, right, bottom = area
    w, h = gui_art.SCREEN_SIZE
    fit_w = (right - left) * 0.96 / w
    fit_h = (bottom - top) / (h + TITLE_BAR)
    return max(0.5, min(dpi, fit_w, fit_h))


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


_registered = None


def _family() -> str:
    """The bundled font's family, registered once per process (before the
    window makes any Tk font)."""
    global _registered
    if _registered is None:
        _registered = gui_fonts.register()
    return _registered


def _overlaps(a, b):
    return a[2] > b[0] and a[0] < b[2] and a[3] > b[1] and a[1] < b[3]


class LauncherWindow:
    def __init__(self, root, initial_dir="", rng=None, clock=None):
        self.root = root
        self.family = _family()
        W.set_family(self.family)
        self.messages = queue.Queue()
        self.busy = False
        self.playing = False         # PLAY is starting the game
        self.prechecking = False     # a run's check_run is out on the worker
        # A run refused before it changed anything (launcher_state.Refusal):
        # the home dock says why, in amber, until the next run or choice.
        self.note = None
        self.log_lines = []
        self.report = None
        self.can_restore = False
        self.screen = "home"         # home, installing, failed
        self.panel = None            # None or a PANELS key
        self.logo = "big"            # gui_art.scene's logo ("none" on the tiles)
        self.kind = "install"        # the run on screen (a RUNS name)
        self.failure = ""            # the failed screen's text
        self.advanced_open = False   # Options' Advanced fold
        self.apply_refused = False   # Apply found the folder unwritable
        # The loading screens' draw and the ETA's clock (tests inject both).
        self.rng = rng if rng is not None else random.Random()
        self.clock = clock if clock is not None else time.monotonic
        self._art_block = 0          # the step block the backdrop is for
        self._step = (0, 0)          # the run's last (i, n)
        self._run_t0 = 0.0           # the run's start, on `clock`
        self._run_from = 0           # the run's first line in log_lines
        self._focus_checked = None   # `clock` at the last focus re-check
        self.named = {}
        self.focusables = []
        self.focus_index = None
        self._focus_chosen = False   # the focus was put there by the player
        self.details_open = False
        self.art_index = None        # the loading screen while busy (0-5)
        self.backdrop = None         # the composited PIL image on screen
        self.bar = None
        self.step_id = self.step_count_id = None
        self.dock_dot = self.dock_title_id = self.dock_detail_id = None
        self.dock_state = (CHECKING, "", "grey")
        self.main_spec = None        # (label, command, enabled) or None
        self.link_spec = None        # OUTDATED's "Play 1.x": (label, command)
        # What the window knows: the folder's View (classify), the disc
        # image's (check_disc), which of the two the dock speaks for.
        self.view = None
        self.disc_path = self.disc_view = self.disc_target = None
        self.source = "folder"       # "folder" or "disc"
        self.tiles_shown = False
        self.selected_tile = None    # "folder", "disc" or None
        self._tokens = {"folder": 0, "disc": 0}
        self._checking = set()       # the kinds whose latest check is out
        self._pending = 0            # worker checks not yet drained
        self._installed_to = None    # a disc install's folder, until done
        self._shortcut_checked = False   # the start's Start-menu check ran
        self._widgets = []
        self._photos = {}
        self._after = None
        self._panel_box = None       # Details' box while it is open
        self._glass_id = None        # Details' frosted pane
        self._hidden = []            # (item, state) Details hid under it
        self.log_text_id = None

        area = work_area(root)
        self.s = _scale_for(root, area)
        self.width = round(gui_art.SCREEN_SIZE[0] * self.s)
        self.height = round(gui_art.SCREEN_SIZE[1] * self.s)
        root.title(TITLE)
        root.resizable(False, False)
        self._icon()
        # Centred in the work area, title bar included, so a window that is
        # nearly the screen's height at 150 % never ends under the taskbar.
        left, top, right, bottom = area
        bar = self.px(TITLE_BAR)
        x = left + max(0, (right - left - self.width) // 2)
        y = top + max(0, (bottom - top - self.height - bar) // 2)
        root.geometry(f"{self.width}x{self.height}+{x}+{y}")
        root.update_idletasks()
        root.configure(bg=W.ABYSS)
        self.canvas = tk.Canvas(root, width=self.width, height=self.height,
                                highlightthickness=0, bd=0, bg=W.ABYSS)
        self.canvas.pack(fill="both", expand=True)
        W._HitMap.of(self.canvas).on_hover = self._hovered  # noqa: SLF001

        self.dir_var = tk.StringVar(root, value=initial_dir)
        self.res_var = tk.StringVar(root, value="1920x1080")
        self.controls_var = tk.BooleanVar(root, value=True)
        self.cursors_var = tk.BooleanVar(root, value=True)
        self.wrapper_var = tk.BooleanVar(root, value=True)
        self.multicore_var = tk.BooleanVar(root, value=True)
        self.hud_scale_var = tk.StringVar(root, value=steps.HUD_SCALES["auto"])
        self.display_filter_var = tk.StringVar(
            root, value=steps.FILTER_LABELS["smooth"])
        self.wrapper_var.trace_add("write", lambda *_: self._sync_scaling())

        self.log_font = tkfont.Font(root=root, family="Consolas",
                                    size=-self.px(SIZE["log"]))
        self.dock_font = tkfont.Font(root=root,
                                     font=W.font(self.px(SIZE["dock_detail"]),
                                                 "normal"))
        self.title_font = tkfont.Font(root=root,
                                      font=W.font(self.px(SIZE["dock_title"]),
                                                  "heavy"))
        self.body_font = tkfont.Font(root=root,
                                     font=W.font(self.px(SIZE["tile_body"]),
                                                 "normal"))
        self.body_bold = tkfont.Font(root=root,
                                     font=W.font(self.px(SIZE["tile_body"]),
                                                 "bold"))
        self.log_scroll = 0          # lines back from the newest
        self.canvas.bind("<MouseWheel>", self._wheel, add="+")

        for key, call in (("<Up>", lambda: self.move_focus(-1)),
                          ("<Down>", lambda: self.move_focus(+1)),
                          ("<Left>", lambda: self._step_focused(-1)),
                          ("<Right>", lambda: self._step_focused(+1)),
                          ("<Return>", self.activate),
                          ("<Escape>", self.back),
                          ("<F1>", self.toggle_details)):
            root.bind(key, lambda _e, c=call: c())
        root.bind("<FocusIn>", self._focus_in, add="+")
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.data_dir = self._data_dir()
        game = initial_dir or self._start_folder()
        self.dir_var.set(game)
        self.dock_state = (CHECKING, game, "grey")
        self.show_home()
        self._after = root.after(100, self.drain)
        if game:
            self._preselect(game)
        self._check_folder(log=True)

    # --- the game folder: the settings file, the search ------------------------

    @staticmethod
    def _data_dir():
        try:
            return platforms.current().data_dir()
        except Exception:                              # noqa: BLE001
            return None

    def _start_folder(self) -> str:
        """The folder saved last time, when it is still there; else the
        search's (a moved game or an unplugged drive is searched for, never
        an error)."""
        saved = None
        if self.data_dir is not None:
            saved = launcher_state.load_settings(self.data_dir).game_dir
        if saved and _is_dir(saved):
            return saved
        try:
            found = platforms.current().find_game()
        except Exception:                              # noqa: BLE001
            found = None
        return str(found) if found else ""

    def _save_folder(self, folder):
        """Remember the chosen folder for the next start. A read-only data
        folder costs only that, and a line in the log."""
        if self.data_dir is None:
            return
        try:
            s = launcher_state.load_settings(self.data_dir)
            s.game_dir = folder
            launcher_state.save_settings(self.data_dir, s)
        except Exception as exc:                       # noqa: BLE001
            self.log(f"Could not save the launcher settings: {exc}")

    def _icon(self):
        """The logomark in the title bar; cosmetic, so never fatal."""
        try:
            img = gui_art.layer("logomark", (64, 64))
            if img is not None:
                self._photos["icon"] = ImageTk.PhotoImage(img, master=self.root)
                self.root.iconphoto(False, self._photos["icon"])
        except (tk.TclError, OSError, ValueError):
            pass

    # --- layout helpers -----------------------------------------------------

    def px(self, v):
        """A length in the 1120x630 base layout, scaled."""
        return round(v * self.s)

    def box(self, b):
        """A base-pixel box, scaled."""
        return tuple(self.px(v) for v in b)

    def _clear(self):
        for w in self._widgets:
            w.destroy()
        self._widgets = []
        self.bar = None
        self.canvas.delete("all")
        self.named, self.focusables, self.focus_index = {}, [], None
        self.details_open = False
        self._panel_box = self.log_text_id = self._glass_id = None
        self._hidden = []
        self.step_id = self.step_count_id = None
        self.dock_dot = self.dock_title_id = self.dock_detail_id = None

    def _add(self, name, widget, focusable=True):
        self._widgets.append(widget)
        self.named[name] = widget
        if focusable:
            self.focusables.append(widget)
        return widget

    def _drop(self, name):
        """Take one named widget out of the screen."""
        w = self.named.pop(name, None)
        if w is None:
            return None
        if w in self.focusables:
            if self.focused is w:
                self._set_focus(None)
            idx = self.focusables.index(w)
            self.focusables.remove(w)
            if self.focus_index is not None and self.focus_index > idx:
                self.focus_index -= 1
        if w in self._widgets:
            self._widgets.remove(w)
        w.destroy()
        return w

    def _text(self, x, y, text, size, **kw):
        """Text at base-pixel (x, y), `size` in base px."""
        return W.text(self.canvas, self.px(x), self.px(y), text,
                      self.px(size), **kw)

    def _backdrop(self):
        """The art with the frosted dock (and the open panel) composited in,
        once per screen change; cached per look."""
        size = (self.width, self.height)
        tiles = self._tiles_drawn()
        if self.screen in ("installing", "failed"):
            key = ("loading", self.art_index)
        else:
            key = (self.logo, self.panel is not None, tiles,
                   self.selected_tile if tiles else None)
        if key not in self._photos:
            if key[0] == "loading":
                base = gui_art.loading_scene(self.art_index, size)
            else:
                base = gui_art.scene(size, self.logo)
            img = base.copy()
            # (box, radius, white, shadow dy, shadow blur, shadow alpha)
            glass = [(DOCK, DOCK_RADIUS, DOCK_WHITE, SHADOW_DY, SHADOW_BLUR, .3)]
            if key[0] == "none":
                chip = self._chip_box()
                glass.append((chip, CHIP_H / 2, DOCK_WHITE, CHIP_SHADOW_DY,
                              CHIP_SHADOW_BLUR, TILE_SHADOW_ALPHA))
            if tiles:
                glass += [(t, TILE_RADIUS, TILE_WHITE, SHADOW_DY, SHADOW_BLUR,
                           TILE_SHADOW_ALPHA) for t in TILES]
            if self.panel is not None and key[0] != "loading":
                glass.append((PANEL, PANEL_RADIUS, PANEL_WHITE, SHADOW_DY,
                              SHADOW_BLUR, .3))
            for b, r, white, dy, blur, alpha in glass:
                b = self.box(b)
                W.drop_shadow(img, b, self.px(r), self.px(dy), self.px(blur),
                              alpha=alpha)
                pane = gui_art.frosted(base, b, self.px(r),
                                       blur=self.px(FROST_BLUR), white=white)
                img.paste(pane, b[:2], pane)
            if key[0] == "none":
                self._paint_chip(img)
            if tiles:
                self._paint_tiles(img)
            self._photos[key] = (img, ImageTk.PhotoImage(img, master=self.root))
        self.backdrop, photo = self._photos[key]
        return self.canvas.create_image(0, 0, anchor="nw", image=photo,
                                        tags=("backdrop",))

    def _tiles_drawn(self):
        """The tiles are on screen: the first-start look with no panel open
        (the panel would cover the right tile)."""
        return (self.screen == "home" and self.tiles_shown
                and self.panel is None)

    def _chip_box(self):
        """The name chip's box (base px); its width follows its text."""
        text = max(W.text_width(self.canvas, CHIP_TITLE,
                                self.px(SIZE["chip_title"]), "bold"),
                   W.text_width(self.canvas, CHIP_SUB,
                                self.px(SIZE["chip_sub"]), "normal")) / self.s
        w = CHIP_PAD_L + CHIP_MARK + CHIP_GAP + text + CHIP_PAD_R
        return (CHIP_X, CHIP_Y, round(CHIP_X + w), CHIP_Y + CHIP_H)

    def _paint_chip(self, img):
        """The logomark on the chip; its two lines are canvas text."""
        d = self.px(CHIP_MARK)
        mark = gui_art.layer("logomark", (d, d))
        if mark is not None:
            x = self.px(CHIP_X + CHIP_PAD_L)
            y = self.px(CHIP_Y + (CHIP_H - CHIP_MARK) / 2)
            img.paste(mark, (x, y), mark)

    def _paint_tiles(self, img):
        """The tiles' icons, and the chosen tile's amber border."""
        for (x0, y0, x1, y1), name in zip(TILES, gui_art.ICONS):
            icon = gui_art.icon(name, self.px(TILE_ICON))
            img.paste(icon, (self.px(x0 + TILE_RING + TILE_PAD_X
                                     + TILE_ICON_X),
                             self.px(y0 + TILE_RING + TILE_PAD_Y)), icon)
        if self.selected_tile is not None:
            b = self.box(TILES[0 if self.selected_tile == "folder" else 1])
            ring, _ = W.surface((b[2] - b[0], b[3] - b[1]),
                                self.px(TILE_RADIUS), outline=W._rgba(W.AMBER),
                                ring=max(1, self.px(TILE_RING)))
            img.paste(ring, b[:2], ring)

    # --- focus: the keyboard and the mouse share it -------------------------

    @property
    def focused(self):
        if self.focus_index is None:
            return None
        return self.focusables[self.focus_index]

    def _set_focus(self, widget):
        # One lit control: the keyboard taking focus clears the mouse's.
        hit = W._HitMap.of(self.canvas)                    # noqa: SLF001
        if hit.hovered is not None and hit.hovered is not widget:
            hit.hovered.hover(False)
            hit.hovered = None
        if self.focused is not None:
            self.focused.focus(False)
        self.focus_index = (self.focusables.index(widget)
                            if widget in self.focusables else None)
        if widget is not None:
            widget.focus(True)
        # The keyboard or the mouse put it there (`_focus_first`, the
        # default, clears this again): a redraw keeps such a focus.
        self._focus_chosen = widget is not None

    def _hovered(self, widget):
        if widget in self.focusables:
            self._set_focus(widget)

    def focus_on(self, name):
        self._set_focus(self.named[name])

    def move_focus(self, delta):
        if not self.focusables:
            return
        n = len(self.focusables)
        i = self.focus_index if self.focus_index is not None else (
            -1 if delta > 0 else 0)
        for _ in range(n):
            i = (i + delta) % n
            if self._reachable(self.focusables[i]):
                self._set_focus(self.focusables[i])
                return

    @staticmethod
    def _reachable(widget):
        return widget.enabled and not widget.covered

    def _focus_first(self, *names):
        """The default focus: the first of `names` in reach."""
        for name in names:
            w = self.named.get(name)
            if w is not None and self._reachable(w):
                self._set_focus(w)
                self._focus_chosen = False
                return

    def _step_focused(self, delta):
        w = self.focused
        if w is not None and hasattr(w, "step"):
            w.step(delta)

    def activate(self):
        if self.focused is not None and not self.focused.covered:
            self.focused.invoke()

    def back(self):
        """Escape: Details first, then the open panel, then a failure."""
        if self.details_open:
            self.toggle_details()
        elif self.panel is not None:
            self.close_panel()
        elif self.screen == "failed":
            self.back_home()

    def back_home(self, keep_details=False, note=None):
        """BACK after a failure (and the end of every successful run): the
        frame again, the folder re-checked quietly (keeping what the player
        picked). The dock says "Checking" until the answer comes, never the
        failure's or the old state's; then `note` over it, when a run was
        refused. BACK closes Details; a success keeps it open when the
        player opened it."""
        if self.details_open and not keep_details:
            self.toggle_details()
        self.note = note
        self.screen = "home"
        self.refresh()
        self._show_state()

    # --- screens ------------------------------------------------------------

    def show_home(self, keep=None):
        """The frame: art, pills, dock; the chip and the tiles on the first
        start; the panel when one is open. `keep` names the widget to keep
        the focus on, when it is still there."""
        self.screen = "home"
        self._clear()
        self._backdrop()
        if self.logo == "none":
            self._draw_chip()
        self._draw_pills()
        if self._tiles_drawn():
            self._draw_tiles()
        if self.panel is not None:
            self._draw_panel()
        self._draw_dock()
        kept = self.named.get(keep) if keep is not None else None
        if kept is not None and self._reachable(kept):
            self._set_focus(kept)
        elif self.panel is not None:
            self._focus_first(*self._panel_focus_order())
        else:
            self._focus_first("main", "Options")

    def _focused_name(self):
        w = self.focused
        return next((n for n, v in self.named.items() if v is w), None)

    def _redraw(self):
        """The whole screen again, the focus where the player put it, and
        Details still open if it was."""
        details, scroll = self.details_open, self.log_scroll
        self.show_home(keep=self._focused_name() if self._focus_chosen
                       else None)
        if details:
            self.toggle_details()
            self.scroll_log(scroll)

    def show_panel(self, name):
        """Open panel `name` ("options", "files" or "about") over the right
        side; the dock and its button stay."""
        if name not in PANELS:
            raise ValueError(f"no panel {name!r}; one of {sorted(PANELS)}")
        self.panel = name
        self.apply_refused = False
        if name == "options":
            # DDrawCompat off is shown, not hidden under the fold (it is
            # also why Picture scaling is grey).
            self.advanced_open = not self.wrapper_var.get()
        self.show_home()

    def close_panel(self):
        self.panel = None
        self.apply_refused = False
        self.show_home()

    def _pill(self, title):
        name = PILL_PANEL[title]
        if self.panel == name:
            self.close_panel()
        else:
            self.show_panel(name)

    def _draw_pills(self):
        for title, b in PILLS.items():
            x0, y0, x1, y1 = self.box(b)
            self._add(title, W.Pill(
                self.canvas, x0, y0, title, lambda t=title: self._pill(t),
                active=self.panel == PILL_PANEL[title],
                size=self.px(SIZE["pill"]), width=x1 - x0, height=y1 - y0))

    # --- the dock -------------------------------------------------------------

    def _draw_dock(self, title_y=DOCK_TITLE_Y, detail_y=DOCK_DETAIL_Y):
        x = DOCK[0] + DOCK_PAD_LEFT
        dot = 10
        self.dock_dot = W.Dot(self.canvas, self.px(x + dot / 2),
                              self.px(title_y), self.px(dot))
        self._widgets.append(self.dock_dot)
        self.dock_title_id = self._text(x + dot + 7, title_y, "",
                                        SIZE["dock_title"], weight="heavy")
        self.dock_detail_id = self._text(x, detail_y, "",
                                         SIZE["dock_detail"], fill=W.MUTED)
        self._draw_main()
        self._paint_dock()

    def set_dock(self, title=None, detail=None, dot=None):
        """The dock's status: a bold title, a detail line, the dot ("green",
        "amber", "grey", "red" or a colour). None keeps that part."""
        old = self.dock_state
        self.dock_state = tuple(o if n is None else n
                                for o, n in zip(old, (title, detail, dot)))
        self._paint_dock()

    def _paint_dock(self):
        """The dock's texts, fitted to the room left of the main button: a
        long title is cut at a clause's end, a folder at the end of the detail is
        shortened from the left (`_fit`)."""
        if self.dock_title_id is None:
            return
        title, detail, dot = self.dock_state
        room = self.detail_room()
        title = _fit_clause(self.title_font, title, room - self.px(17))
        game = self._game()
        if game and detail.endswith(game):
            detail = _fit(self.dock_font, detail[:-len(game)], game, room)
        else:
            detail = _fit_end(self.dock_font, detail, room)
        self.canvas.itemconfigure(self.dock_title_id, text=title,
                                  fill=W.RED if dot == "red" else W.INK)
        self.canvas.itemconfigure(self.dock_detail_id, text=detail)
        self.dock_dot.set(dot)

    def detail_room(self):
        """Pixels the dock's detail line may use: up to the main button (or
        the "Play 1.x" or the failed dock's Details link left of it)."""
        left = self.px(DOCK[0] + DOCK_PAD_LEFT)
        rights = [self.named[n].box[0] for n in ("main", "play-old", "details")
                  if n in self.named]
        right = min(rights) if rights else self.px(DOCK[2] - DOCK_PAD_RIGHT)
        return right - left - self.px(24)

    def set_main(self, label, command=None, enabled=True, link=None):
        """The dock's main button: `label` (None for none), what it runs,
        and whether it is live; `link` an optional (label, command) shown as
        a link left of it. Its width follows the label; its right edge
        stays."""
        self.main_spec = None if label is None else (label, command, enabled)
        self.link_spec = link
        if self.dock_title_id is not None:
            # The focus stays where the player put it, unless that was the
            # main button: a refresh must not pull it off a pill or a tile.
            # A default focus (Options while the button was grey) moves to
            # a live button, as long as no panel or Details holds it.
            before = self.focused
            had_focus = before is not None and before in (
                self.named.get("main"), self.named.get("play-old"))
            default = (not self._focus_chosen and self.panel is None
                       and not self.details_open)
            self._draw_main()
            if had_focus or before is None or default:
                self._focus_first("main")
            self._paint_dock()

    def _draw_main(self):
        self._drop("main")
        self._drop("play-old")
        if self.main_spec is None:
            return
        label, command, enabled = self.main_spec
        size = self.px(SIZE["main"])
        w = max(self.px(MAIN_MIN_W),
                W.text_width(self.canvas, label, size, "heavy")
                + 2 * self.px(MAIN_PAD_X))
        mid = (DOCK[1] + DOCK[3]) / 2
        button = W.Button(
            self.canvas, self.px(DOCK[2] - DOCK_PAD_RIGHT), self.px(mid), w,
            self.px(MAIN_H), label, command, "primary", size=size,
            weight="heavy", radius=self.px(MAIN_RADIUS), enabled=enabled,
            anchor="e")
        self._add("main", button)
        if self.link_spec is not None:
            text, run = self.link_spec
            size = self.px(SIZE["small_button"] + 1)
            lw = W.text_width(self.canvas, text, size)
            self._add("play-old", W.Button(
                self.canvas, button.box[0] - self.px(22), self.px(mid), lw,
                self.px(24), text, run, "link", size=size, anchor="e"))

    # --- the panel ------------------------------------------------------------

    def _draw_panel(self):
        x0, y0, x1, y1 = PANEL
        self._text(x0 + PANEL_PAD_X, y0 + PANEL_PAD_Y + 14, PANELS[self.panel],
                   SIZE["panel_title"], weight="heavy")
        body = (x0 + PANEL_PAD_X, y0 + PANEL_TITLE_H,
                x1 - PANEL_PAD_X, y1 - PANEL_PAD_Y - SMALL_BUTTON_H - 12)
        {"options": self._options_body, "files": self._files_body,
         "about": self._about_body}[self.panel](body)
        # The buttons along the bottom (.panel .acts): Apply (once the game
        # is remastered; Restart as administrator when Apply found the
        # folder unwritable), Close; Options' Advanced fold at the right.
        x, y = x0 + PANEL_PAD_X, y1 - PANEL_PAD_Y - SMALL_BUTTON_H
        if self.panel == "options" and self._can_apply():
            if self.apply_refused and self._can_elevate():
                b = self._small_button(RESTART_LABEL, x, y,
                                       self.restart_elevated, name="restart")
            else:
                b = self._small_button("Apply", x, y, self.apply)
            x = b.box[2] / self.s + ACTS_GAP
        self._small_button("Close", x, y, self.close_panel, kind="secondary")
        if self.panel == "options" and self._windows():
            size = self.px(SIZE["small_button"])
            label = ADVANCED[self.advanced_open]
            self._add("advanced", W.Button(
                self.canvas, self.px(x1 - PANEL_PAD_X),
                self.px(y + SMALL_BUTTON_H / 2),
                W.text_width(self.canvas, label, size), self.px(24), label,
                self.toggle_advanced, "link", size=size, anchor="e"))

    def _panel_focus_order(self):
        """The panel's controls, first to last, for its first focus."""
        frame = set(PILLS) | {"main", "play-old"}
        return [n for n, w in self.named.items()
                if n not in frame and w in self.focusables]

    def _small_button(self, label, x, y, command, kind="primary",
                      enabled=True, name=None):
        """A panel's pill button at base (x, y): Apply, Close, the choosers."""
        size = self.px(SIZE["small_button"])
        w = W.text_width(self.canvas, label, size) + 2 * self.px(17)
        return self._add(name or label, W.Button(
            self.canvas, self.px(x), self.px(y), w, self.px(SMALL_BUTTON_H),
            label, command, kind, size=size, enabled=enabled))

    def row_y(self, body, i):
        """The middle of panel row `i` in `body` (base px)."""
        return body[1] + ROW_H * i + ROW_H / 2

    def _rule(self, body, i):
        y = self.px(body[1] + ROW_H * (i + 1))
        self.canvas.create_line(self.px(body[0]), y, self.px(body[2]), y,
                                fill=W.RULE, width=max(1, self.px(1.3)))

    @staticmethod
    def _windows():
        """Picture scaling and DDrawCompat are Windows choices (Wine gets
        no DDrawCompat)."""
        try:
            return platforms.current().NAME == "windows"
        except Exception:                              # noqa: BLE001
            return False

    @staticmethod
    def _can_elevate():
        try:
            return bool(platforms.current().can_elevate())
        except Exception:                              # noqa: BLE001
            return False

    def _remastered(self):
        """The folder holds a remaster this launcher may change (not one
        made by a newer launcher). BLOCKED counts (the game running, say):
        Apply and Repair stay live there, and pressing one is refused by
        the pre-run check with "Close the game first" on the dock."""
        v = self.view
        return v is not None and v.made is not None and v.kind in REMASTERED

    def _can_apply(self):
        """Apply is offered once the game is remastered; before that the
        choices are simply what the install will use."""
        return self._remastered() and not self.busy

    def _options_body(self, body):
        """Mockup 4: Resolution, HUD size, Picture scaling (Windows), the
        three tick boxes, DDrawCompat when the Advanced fold is open, the
        note (or why Apply could not run)."""
        x0, _, x1, _ = body
        width = self.px(x1 - x0)
        size = self.px(SIZE["row"])
        windows = self._windows()
        rows = [("resolution", "Resolution", self.res_var, steps.SLOTS),
                ("hud", "HUD size", self.hud_scale_var,
                 list(steps.HUD_SCALES.values()))]
        if windows:
            rows.append(("scaling", "Picture scaling", self.display_filter_var,
                         list(steps.FILTER_LABELS.values())))
        for i, (name, label, var, values) in enumerate(rows):
            self._add(name, W.Cycler(self.canvas, self.px(x0),
                                     self.px(self.row_y(body, i)), label, var,
                                     values, size=size, width=width))
            self._rule(body, i)
        ticks = [("controls", CONTROLS_LABEL, self.controls_var),
                 ("cursors", CURSORS_LABEL, self.cursors_var),
                 ("multicore", MULTICORE_LABEL, self.multicore_var)]
        if windows and self.advanced_open:
            ticks.append(("wrapper", WRAPPER_LABEL, self.wrapper_var))
        for j, (name, label, var) in enumerate(ticks, start=len(rows)):
            self._add(name, W.TickBox(self.canvas, self.px(x0),
                                      self.px(self.row_y(body, j)), label,
                                      var, size=size, width=width))
            self._rule(body, j)
        n = len(rows) + len(ticks)
        if self.apply_refused:
            note = f"{APPLY_UNWRITABLE} {self._unwritable_advice()}".strip()
            fill = W.RED
        else:
            note, fill = OPTIONS_NOTE, W.NOTE
        self._text(x0, body[1] + ROW_H * n + 8, note, SIZE["note"],
                   fill=fill, anchor="nw", width=width)
        self._sync_scaling()

    @staticmethod
    def _unwritable_advice():
        try:
            return platforms.current().unwritable_advice()
        except Exception:                              # noqa: BLE001
            return ""

    def toggle_advanced(self):
        """Options' Advanced fold: DDrawCompat's row in or out."""
        self.advanced_open = not self.advanced_open
        self._redraw()

    def _sync_scaling(self):
        w = self.named.get("scaling") if self.panel == "options" else None
        if w is not None:
            w.set_enabled(self.wrapper_var.get())

    def _files_body(self, body):
        """Game files: Repair, Uninstall remaster, Change game folder (the
        folder in use beside it), Open game folder, Show log; rows as the
        Options rows. Repair and Uninstall are grey until the game is
        remastered."""
        x0, _, x1, _ = body
        width = self.px(x1 - x0)
        size = self.px(SIZE["row"])
        game = self._game()
        live = {"repair": self._remastered() and not self.busy,
                "uninstall": self.can_restore and not self.busy,
                "open folder": bool(game) and _is_dir(game)}
        commands = {"repair": lambda: self.run("repair"),
                    "uninstall": lambda: self.run("uninstall"),
                    "change folder": self.browse,
                    "open folder": self.open_folder,
                    "show log": self.toggle_details}
        for i, (name, label) in enumerate(FILE_ROWS):
            hint = ""
            if name == "change folder" and game:
                room = (width - W.text_width(self.canvas, label, size, "normal")
                        - self.px(48))
                hint = _fit(self.dock_font, "", game, room)
            self._add(name, W.ActionRow(
                self.canvas, self.px(x0), self.px(self.row_y(body, i)), label,
                commands[name], size=size, width=width, hint=hint,
                enabled=live.get(name, True)))
            self._rule(body, i)

    def _game_line(self):
        """"Game v1.1 English" when the game is known: a remaster's manifest,
        else preflight's edition of a game it accepts (only v1.1 is)."""
        v = self.view
        if v is None:
            return ""
        if v.made is not None and getattr(v.made, "edition", None):
            return f"Game v1.1 {v.made.edition}"
        r = v.report
        if r is not None and r.ok and r.edition:
            return f"Game v1.1 {r.edition}"
        return ""

    def _about_body(self, body):
        """About: the launcher's version, the game's, the website (opened
        only on a click), the licences."""
        x0, y0, x1, _ = body
        self._text(x0, y0 + 14, f"Beach Life Remaster {steps.REMASTER_VERSION}",
                   SIZE["row"] + 2, weight="bold")
        y = y0 + 14
        line = self._game_line()
        if line:
            y += 24
            self._text(x0, y, line, SIZE["dock_detail"], fill=W.MUTED)
        y += 26
        size = self.px(SIZE["dock_detail"])
        self._add("website", W.Button(
            self.canvas, self.px(x0), self.px(y),
            W.text_width(self.canvas, SITE_LABEL, size), self.px(22),
            SITE_LABEL, self.open_site, "link", size=size, anchor="w"))
        y += 22
        rule = self.px(y)
        self.canvas.create_line(self.px(x0), rule, self.px(x1), rule,
                                fill=W.RULE, width=max(1, self.px(1.3)))
        y += 22
        self._text(x0, y, LICENCES_TITLE, SIZE["dock_detail"], weight="bold")
        for k, text in enumerate(LICENCES, start=1):
            self._text(x0, y + ABOUT_LINE * k, text, SIZE["dock_detail"],
                       fill=W.MUTED)

    def open_site(self):
        """The website, in the player's browser: the only network the
        window ever causes, and only on this click."""
        try:
            webbrowser.open(SITE_URL)
        except Exception as exc:                       # noqa: BLE001
            self.log(f"Could not open the website: {exc}")

    def open_folder(self):
        """Open game folder: Explorer on Windows, the desktop's file
        manager elsewhere."""
        game = self._game()
        if not game:
            return
        try:
            platforms.current().open_folder(game)
        except (OSError, AttributeError) as exc:
            self.log(f"Could not open the game folder: {exc}")

    # --- the state: classify on the worker, then the dock and the tiles ------

    @property
    def refreshing(self):
        """A check is out on the worker thread, or its answer not drawn."""
        return self._pending > 0

    def refresh(self):
        """Classify the current folder on the worker thread and redraw
        when the answer comes back. Runs at start and after every action."""
        self._check_folder(log=False)

    def _focus_in(self, _event=None):
        """<FocusIn>: back in the window after closing the game, a BLOCKED
        folder (or a run refused with "Close the game first") is checked
        again, so PLAY is live without a restart. At most once per
        RECHECK_EVERY seconds (every widget's focus fires it), and only on
        the home screen with nothing running."""
        if (self.screen != "home" or self.busy or self.playing
                or self.prechecking or self.source != "folder"):
            return
        running = self.note is not None and self.note.code == "running"
        blocked = self.view is not None and self.view.kind is Kind.BLOCKED
        if not (running or blocked):
            return
        now = self.clock()
        if (self._focus_checked is not None
                and now - self._focus_checked < RECHECK_EVERY):
            return
        self._focus_checked = now
        if running:
            self.note = None
        self.refresh()

    def _check_folder(self, log):
        game = self._game() or None
        self._check("folder", lambda: launcher_state.classify(game),
                    game=game, log=log)

    def _check(self, kind, work, game=None, log=False):
        """Run `work` (a View) on the worker; the answer is posted to the
        queue as ("view", ...) and only the latest of each kind is shown."""
        self._tokens[kind] += 1
        token = self._tokens[kind]
        self._checking.add(kind)
        self._pending += 1

        def run():
            can_restore = False
            try:
                view = work()
            except Exception as exc:                   # noqa: BLE001
                view = View(Kind.REFUSED, f"Could not check this: {exc}", "",
                            "choose-folder")
            if kind == "folder" and game:
                try:
                    can_restore = backup.exists(game)
                except OSError:
                    can_restore = False
            self.messages.put(("view", (kind, token, view, can_restore, log)))

        threading.Thread(target=run, daemon=True).start()

    def _on_view(self, kind, token, view, can_restore, log):
        self._pending = max(0, self._pending - 1)
        if token != self._tokens[kind]:
            return                       # an older check, overtaken
        self._checking.discard(kind)
        if kind == "folder":
            self.view, self.report = view, view.report
            self.can_restore = can_restore or view.made is not None
            if view.made is not None:
                # A remastered game: Options start from what it was made
                # with (after an Apply, that is what was applied).
                self._preselect_made(view.made)
                self._shortcut_on_start()
            if log:
                for message in ((view.report.messages if view.report
                                 is not None else []) + list(view.log)):
                    self._append_log(message)
        else:
            self.disc_view = view
        self._show_state()

    def _active(self):
        """The View the dock speaks for: the disc image once one is chosen
        (and the player has not gone back to a folder), else the folder."""
        if self.source == "disc":
            return self.disc_view
        return self.view

    def _show_state(self):
        """The dock, the main button, the tiles for the current Views."""
        if self.screen != "home" or self.busy or self.playing:
            return
        v = self.view
        self.tiles_shown = (v is not None and v.made is None
                            and v.kind not in REMASTERED)
        self.logo = "none" if self.tiles_shown else "big"
        self.selected_tile = self._selected()
        self.dock_state, self.main_spec, self.link_spec = self._dock_for(
            self._active())
        self._redraw()

    def _selected(self):
        if not self.tiles_shown:
            return None
        if (self.source == "disc" and self.disc_view is not None
                and self.disc_view.kind is Kind.DISC_READY):
            return "disc"
        if (self.source == "folder" and self.view is not None
                and self.view.kind is Kind.ORIGINAL):
            return "folder"
        return None

    def _dock_for(self, v):
        """(dock state, main button, link) for View `v` (None: checking),
        with a refused run's note over it: its reason in amber, and its
        Restart as administrator in place of the state's button when it
        offers one (otherwise the state's buttons stay live)."""
        state, main, link = self._state_dock(v)
        n = self.note
        if n is None or v is None or self.source in self._checking:
            return state, main, link
        detail = n.detail or (self.disc_path or "" if self.source == "disc"
                              else self._game())
        if n.action == "restart-elevated":
            main = (MAIN_LABELS["restart-elevated"], self.restart_elevated,
                    True)
        return (n.title, detail, "amber"), main, link

    def _state_dock(self, v):
        """(dock state, main button, link) for View `v` itself."""
        game = self._game()
        if v is None or self.source in self._checking:
            if self.source == "disc":
                return ((CHECKING_DISC, self.disc_path or "", "grey"), None,
                        None)
            return (CHECKING, game, "grey"), None, None
        dot = DOTS.get(v.kind, "amber")
        if self.source == "disc":
            detail = v.detail or self.disc_path or ""
            live = v.kind is Kind.DISC_READY
            return ((v.title, detail, dot),
                    ("INSTALL", lambda: self.run("install-disc"), live), None)
        detail = v.detail or (NO_GAME_DETAIL if v.kind is Kind.NO_GAME
                              else game)
        link = None
        if v.kind is Kind.OUTDATED and v.made is not None:
            link = (f"Play {v.made.version}", self.play)
        if v.action not in MAIN_LABELS:
            label = "PLAY" if v.made is not None else "INSTALL"
            return (v.title, detail, dot), (label, None, False), link
        run = {"install-remaster": lambda: self.run("install"),
               "install": lambda: self.run("install-disc"),
               "play": self.play, "update": lambda: self.run("update"),
               "choose-folder": self.browse,
               "restart-elevated": self.restart_elevated}[v.action]
        return (v.title, detail, dot), (MAIN_LABELS[v.action], run, True), link

    # --- the first-start screen: the chip and the two tiles ---------------------

    def _draw_chip(self):
        x = CHIP_X + CHIP_PAD_L + CHIP_MARK + CHIP_GAP
        mid = CHIP_Y + CHIP_H / 2
        self._text(x, mid - 10, CHIP_TITLE, SIZE["chip_title"], fill=W.NAVY,
                   weight="bold", tags=("chip",))
        self._text(x, mid + 14, CHIP_SUB, SIZE["chip_sub"], fill=W.MUTED,
                   tags=("chip",))

    def _tile_inner(self, i):
        """(left, top, inner width, body bottom) of tile `i`, base px. The
        disc tile's body stops above its drive link."""
        x0, y0, x1, y1 = TILES[i]
        inset = TILE_RING + TILE_PAD_X
        bottom = y1 - TILE_RING - TILE_PAD_Y - TILE_BUTTON_H - 8
        if i == 1:
            bottom -= TILE_LINK_H
        return x0 + inset, y0, x1 - x0 - 2 * inset, bottom

    def _line(self, i, n, x, text, font, fill, tag, bold=False):
        """Body line `n` of tile `i`, at base x; returns its right edge in
        base px."""
        _, y0, _, _ = self._tile_inner(i)
        y = y0 + TILE_BODY_Y + TILE_LINE * n + TILE_LINE / 2
        self._text(x, y, text, SIZE["tile_body"], fill=fill,
                   weight="bold" if bold else "normal", tags=(tag,))
        return x + font.measure(text) / self.s

    def _paragraph(self, i, n, text, tag, fill=TILE_TEXT):
        """`text` wrapped from body line `n` down to the tile's buttons;
        the number of lines it took."""
        left, y0, width, bottom = self._tile_inner(i)
        room = int((bottom - (y0 + TILE_BODY_Y)) // TILE_LINE) - n
        lines = _wrap(self.body_font, text, self.px(width), max(1, room))
        for k, line in enumerate(lines):
            self._line(i, n + k, left, line, self.body_font, fill, tag)
        return len(lines)

    def _tile_button(self, i, label, command, name, x=None):
        """A tile's chooser, a ghost pill on its bottom left; returns its
        right edge in base px."""
        left, _, _, _ = self._tile_inner(i)
        x = left if x is None else x
        y = TILES[i][3] - TILE_RING - TILE_PAD_Y - TILE_BUTTON_H
        size = self.px(SIZE["small_button"])
        w = W.text_width(self.canvas, label, size) + 2 * self.px(17)
        self._add(name, W.Button(self.canvas, self.px(x), self.px(y), w,
                                 self.px(TILE_BUTTON_H), label, command,
                                 "secondary", size=size))
        return x + w / self.s

    def _draw_tiles(self):
        # The tiles themselves are clickable when they hold a choice that is
        # not the dock's: a found game after a disc was chosen, or the other
        # way round. Made first, so the tiles' own buttons win their clicks.
        folder_ok = self.view is not None and self.view.kind is Kind.ORIGINAL
        disc_ok = (self.disc_view is not None
                   and self.disc_view.kind is Kind.DISC_READY)
        for i, name, command, live in (
                (0, "folder-tile", self.use_folder_tile,
                 folder_ok and self.source != "folder"),
                (1, "disc-tile", self.use_disc_tile,
                 disc_ok and self.source != "disc")):
            self._add(name, W.Area(self.canvas, self.box(TILES[i]), command,
                                   enabled=live), focusable=False)
        for i, (title, tag) in enumerate(((FOLDER_TITLE, "tile-folder"),
                                          (DISC_TITLE, "tile-disc"))):
            left, y0, _, _ = self._tile_inner(i)
            self._text(left, y0 + TILE_TITLE_Y, title, SIZE["tile_title"],
                       weight="bold", tags=(tag,))
        self._folder_tile()
        self._disc_tile()

    def _folder_tile(self):
        tag, left = "tile-folder", self._tile_inner(0)[0]
        width = self.px(self._tile_inner(0)[2])
        v, game = self.view, self._game()
        if v is None or v.kind is Kind.NO_GAME:
            self._paragraph(0, 0, NO_EXE if game else NOT_FOUND, tag)
            self._tile_button(0, CHOOSE_FOLDER, self.browse, "folder-choose")
            return
        # "✓ Found it: <path>" for a game that can be remastered, the bare
        # path for a refused one; the path over two lines at most, then
        # preflight's message.
        start = left
        if v.kind is Kind.ORIGINAL:
            start = self._line(0, 0, left, FOUND_IT, self.body_bold, TILE_OK,
                               tag, bold=True)
        # preflight's line for this state (its refusal when it refused, not
        # the first message: that is "original and unmodified" even then)
        message = (v.report.reason if v.report is not None else "") or v.title
        widths = [width - self.px(start - left), width]
        path = _fit_lines(self.body_font, game, widths) if game else []
        if len(path) > 1:
            # A long message (the unwritable folder's) keeps its last words:
            # the path gives up its second line (the dock shows it whole).
            _, y0, _, bottom = self._tile_inner(0)
            room = int((bottom - (y0 + TILE_BODY_Y)) // TILE_LINE)
            if len(_wrap(self.body_font, message, width, room)) + 2 > room:
                path = _fit_lines(self.body_font, game, widths[:1])
        for k, line in enumerate(path):
            if line:
                self._line(0, k, start if k == 0 else left, line,
                           self.body_font, TILE_TEXT, tag)
        used = len(path) + self._paragraph(0, len(path), message, tag)
        # preflight's warnings (low disk space, Program Files, a localised
        # edition), in amber, while there is room; all of them are in
        # Details too.
        _, y0, _, bottom = self._tile_inner(0)
        room = int((bottom - (y0 + TILE_BODY_Y)) // TILE_LINE)
        for advice in (v.report.advisories if v.report is not None else []):
            if used >= room:
                break
            used += self._paragraph(0, used, advice, tag, fill=TILE_WARN)
        self._tile_button(0, CHOOSE_OTHER_FOLDER, self.browse, "folder-choose")

    def _disc_tile(self):
        tag, (left, _, width, _) = "tile-disc", self._tile_inner(1)
        width = self.px(width)
        # the drive link, above the buttons, whatever the tile holds
        size = self.px(SIZE["small_button"])
        y = (TILES[1][3] - TILE_RING - TILE_PAD_Y - TILE_BUTTON_H - 6
             - TILE_LINK_H / 2)
        self._add("disc-drive", W.Button(
            self.canvas, self.px(left), self.px(y),
            W.text_width(self.canvas, USE_DRIVE, size), self.px(TILE_LINK_H),
            USE_DRIVE, self.browse_drive, "link", size=size, anchor="w"))
        if self.disc_path is None:
            self._paragraph(1, 0, DISC_COPY, tag)
            self._tile_button(1, CHOOSE_DISC, self.browse_disc, "disc-choose")
            return
        name = Path(self.disc_path).name or self.disc_path    # a drive: D:\
        v = self.disc_view
        if v is None or "disc" in self._checking:
            self._paragraph(1, 0, f"Checking {name}…", tag)
        elif v.kind is Kind.DISC_READY:
            facts = v.facts
            tail = f" · {facts.get('disc', launcher_state.DISC_NAME)}"
            room = width - self.body_font.measure(tail)
            x = self._line(1, 0, left, _fit(self.body_bold, "✓ ", name, room),
                           self.body_bold, TILE_OK, tag, bold=True)
            self._line(1, 0, x, tail, self.body_font, TILE_TEXT, tag)
            head = "Install to: "
            needs = f" · needs {facts.get('needs_gb', 0):.1f} GB"
            room = (width - self.body_font.measure(head)
                    - self.body_font.measure(needs))
            target = str(facts.get("target") or self.disc_target)
            x = self._line(1, 1, left, head, self.body_font, TILE_TEXT, tag)
            x = self._line(1, 1, x, _fit(self.body_bold, "", target, room),
                           self.body_bold, TILE_TEXT, tag, bold=True)
            self._line(1, 1, x, needs, self.body_font, TILE_TEXT, tag)
            right = self._tile_button(1, CHANGE_TARGET, self.browse_target,
                                      "disc-target")
            self._tile_button(1, OTHER_DISC, self.browse_disc, "disc-choose",
                              x=right + TILE_BUTTON_GAP)
            return
        else:
            self._line(1, 0, left, _fit(self.body_bold, "✗ ", name, width),
                       self.body_bold, W.RED, tag, bold=True)
            self._paragraph(1, 1, v.title, tag)
        self._tile_button(1, OTHER_DISC, self.browse_disc, "disc-choose")

    # --- installing (mockup 3) and failing ------------------------------------------

    @property
    def backdrop_name(self):
        """The loading screen behind a run (a gui_art.LOADING name), else
        None."""
        if self.screen not in ("installing", "failed") or self.art_index is None:
            return None
        return gui_art.LOADING[self.art_index]

    def _next_backdrop(self):
        """A loading screen picked at random, never the one on screen."""
        others = [k for k in range(len(gui_art.LOADING)) if k != self.art_index]
        self.art_index = self.rng.choice(others)

    def show_installing(self, kind):
        """The busy screen: no pills, tiles, chip or logo; a loading screen
        behind; the dock is the step, "step i of n", the bar and Details."""
        self.screen = "installing"
        self.panel = None
        self.kind = kind
        self._art_block = 0
        self._step = (0, 0)
        self._next_backdrop()
        self._draw_installing()

    def _busy_link_x(self):
        """Canvas x of the busy dock's Details link (its right end at the
        dock's padding)."""
        w = W.text_width(self.canvas, DETAILS_LINK,
                         self.px(SIZE["small_button"]))
        return self.px(DOCK[2] - DOCK_PAD_RIGHT) - w, w

    def _draw_installing(self):
        details = self.details_open
        self._clear()
        self._backdrop()
        left = DOCK[0] + DOCK_PAD_LEFT
        link_x, link_w = self._busy_link_x()
        bar_right = link_x - self.px(BUSY_LINK_GAP)
        self.step_id = self._text(left, BUSY_STEP_Y, BUSY_LABELS[self.kind],
                                  SIZE["step"], weight="bold")
        self.step_count_id = W.text(self.canvas, bar_right,
                                    self.px(BUSY_COUNT_Y), "",
                                    self.px(SIZE["dock_detail"]),
                                    fill=W.MUTED, anchor="e")
        self.bar = W.Bar(self.canvas, self.px(left), self.px(BUSY_BAR_Y),
                         bar_right - self.px(left), self.px(BUSY_BAR_H))
        self._widgets.append(self.bar)
        mid = (DOCK[1] + DOCK[3]) / 2
        self._add("details", W.Button(
            self.canvas, link_x, self.px(mid), link_w, self.px(24),
            DETAILS_LINK, self.toggle_details, "link",
            size=self.px(SIZE["small_button"]), anchor="w"))
        if details:
            self.toggle_details()

    def _progress(self, i, n, label):
        """A step from the runner: the label, the count with the time left,
        the bar, and every BACKDROP_EVERY steps another loading screen."""
        if self.screen != "installing":
            return                       # not a run (or a late message)
        self._step = (i, n)
        block = i // BACKDROP_EVERY
        if block != self._art_block:
            self._art_block = block
            self._next_backdrop()
            self._swap_backdrop()
        self.bar.set(i, n)
        self.canvas.itemconfigure(self.step_id, text=label)
        count = f"step {i} of {n}"
        if i >= 3:
            count += _eta(self.clock() - self._run_t0, i, n)
        self.canvas.itemconfigure(self.step_count_id, text=count)

    def _swap_backdrop(self):
        """The art under everything replaced (composited once per look and
        cached); Details' glass follows it."""
        self.canvas.delete("backdrop")
        self.canvas.tag_lower(self._backdrop())
        self._bury()
        if self._glass_id is not None:
            self.canvas.itemconfigure(self._glass_id, image=self._glass())

    def show_failed(self, kind):
        """The failed screen: the loading screen stays, the dock says in red
        what failed and what is left, the bar turns red where it stopped,
        BACK, and Details open."""
        text = FAILED[kind]
        if kind == "install-disc" and any(
                DISC_KEPT in line for line in self.log_lines[self._run_from:]):
            text = FAILED_DISC_KEPT
        self.kind, self.failure = kind, text
        self.screen = "failed"
        self.panel = None
        self._draw_failed()
        if not self.details_open:
            self.toggle_details()

    def _draw_failed(self):
        details = self.details_open
        self._clear()
        self._backdrop()
        head, rest = _headline(self.failure)
        self.main_spec, self.link_spec = ("BACK", self.back_home, True), None
        self.dock_state = (head, rest, "red")
        self._draw_dock(FAILED_TITLE_Y, FAILED_DETAIL_Y)
        main = self.named["main"]
        mid = (DOCK[1] + DOCK[3]) / 2
        size = self.px(SIZE["small_button"])
        w = W.text_width(self.canvas, DETAILS_LINK, size)
        link = self._add("details", W.Button(
            self.canvas, main.box[0] - self.px(22), self.px(mid), w,
            self.px(24), DETAILS_LINK, self.toggle_details, "link",
            size=size, anchor="e"))
        left = self.px(DOCK[0] + DOCK_PAD_LEFT)
        self.bar = W.Bar(self.canvas, left, self.px(FAILED_BAR_Y),
                         link.box[0] - self.px(BUSY_LINK_GAP) - left,
                         self.px(FAILED_BAR_H))
        self._widgets.append(self.bar)
        self.bar.set(*self._step)
        self.bar.set_failed(True)
        self._paint_dock()
        self._focus_first("main")
        if details:
            self.toggle_details()

    # --- the log (Details) -------------------------------------------------------

    def _glass(self):
        """Details' frosted pane over the art on screen, as a PhotoImage."""
        art = self.backdrop if self.backdrop is not None else gui_art.gradient(
            (self.width, self.height))
        glass = gui_art.frosted(art, self.box(PANEL), self.px(PANEL_RADIUS),
                                blur=self.px(FROST_BLUR), white=0.94)
        self._photos["details"] = ImageTk.PhotoImage(glass, master=self.root)
        return self._photos["details"]

    def _bury(self):
        """What Details covers, under the art (bottom of the stack)."""
        for item in reversed(self._hidden):
            self.canvas.tag_lower(item)

    def toggle_details(self):
        """Details: the log slid over the art (the panel's place), with Copy
        log. What it covers is hidden outright (an open panel's text and
        rules, a tile) and out of reach until it closes."""
        if self.details_open:
            self.canvas.delete("details")
            art = self.canvas.find_withtag("backdrop")
            for item in reversed(self._hidden):      # back in their order
                if art:
                    self.canvas.tag_raise(item, art[0])
                else:
                    self.canvas.tag_raise(item)
            self._hidden = []
            for w in self._widgets:
                if hasattr(w, "covered"):
                    w.covered = False
            self._panel_box = self.log_text_id = self._glass_id = None
            self._drop("Copy log")
            self.details_open = False
            return
        x0, y0, x1, y1 = b = self.box(PANEL)
        self._panel_box = b
        # What lies wholly under the pane (an open panel's text, rules and
        # buttons) goes under the art, so nothing of it can show, whatever
        # is redrawn while Details is open; the widgets keep working (a
        # hidden item would have no bbox to paint by). A tile's line that
        # runs out from under the pane stays, under the opaque glass.
        c = self.canvas
        self._hidden = [i for i in c.find_enclosed(x0 - 1, y0 - 1, x1 + 1, y1 + 1)
                        if "backdrop" not in c.gettags(i)]
        self._bury()
        self._glass_id = c.create_image(x0, y0, anchor="nw",
                                        image=self._glass(),
                                        tags=("details",))
        pad_x, pad_y = self.px(PANEL_PAD_X), self.px(PANEL_PAD_Y)
        W.text(self.canvas, x0 + pad_x, y0 + pad_y + self.px(14), "Details",
               self.px(SIZE["panel_title"]), weight="heavy", tags=("details",))
        self.log_text_id = self.canvas.create_text(
            x0 + pad_x, y0 + self.px(PANEL_TITLE_H), anchor="nw",
            width=x1 - x0 - 2 * pad_x, font=self.log_font, fill=W.INK,
            text="", tags=("details",))
        # What the panel hides is out of reach until it closes.
        for w in self._widgets:
            if hasattr(w, "covered"):
                w.covered = _overlaps(w.box, b)
        self._small_button("Copy log", PANEL[0] + PANEL_PAD_X,
                           PANEL[3] - PANEL_PAD_Y - SMALL_BUTTON_H,
                           self.copy_log, kind="secondary")
        self.details_open = True
        self.log_scroll = 0
        self._render_log()
        if self.focused is None or self.focused.covered:
            self._set_focus(self.named["Copy log"])

    def _render_log(self):
        """As many of the newest lines (less `log_scroll`) as fit."""
        if self.log_text_id is None:
            return
        room = self._log_room()
        end = len(self.log_lines) - self.log_scroll
        start = max(0, end - room // max(1, self.log_font.metrics("linespace")))
        while True:
            self.canvas.itemconfigure(
                self.log_text_id, text="\n".join(self.log_lines[start:end]))
            bx = self.canvas.bbox(self.log_text_id)
            if not bx or bx[3] - bx[1] <= room or start >= end - 1:
                return
            start += 1

    def _log_room(self):
        x0, y0, x1, y1 = self._panel_box
        return (y1 - y0 - self.px(PANEL_TITLE_H) - self.px(PANEL_PAD_Y)
                - self.px(SMALL_BUTTON_H) - self.px(12))

    def scroll_log(self, lines):
        """Positive goes back in time. Clamped so the furthest back still
        fills the panel from the first line."""
        if self._panel_box is None:
            return
        page = max(1, self._log_room() // max(1, self.log_font.metrics("linespace")))
        top = max(0, len(self.log_lines) - page)
        self.log_scroll = max(0, min(top, self.log_scroll + lines))
        self._render_log()

    def _wheel(self, e):
        if self._panel_box is None:
            return
        x0, y0, x1, y1 = self._panel_box
        if x0 <= e.x <= x1 and y0 <= e.y <= y1:
            self.scroll_log(+3 if e.delta > 0 else -3)

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(self.log_lines))

    # --- talking to the worker thread ---------------------------------------

    def log(self, message):
        """Thread-safe: the worker calls this, the main loop drains it."""
        self.messages.put(("log", message))

    def drain(self):
        try:
            if not self.root.winfo_exists():
                return
        except tk.TclError:
            return
        # The loop is always rescheduled: an error drawing one message must
        # not swallow a later "done", which would leave the window busy, and
        # busy refuses to close.
        try:
            self.process_messages()
        finally:
            self._after = self.root.after(100, self.drain)

    def process_messages(self):
        """Handle what the worker posted, each message on its own."""
        while not self.messages.empty():
            kind, payload = self.messages.get()
            try:
                if kind == "log":
                    self._append_log(payload)
                elif kind == "progress":
                    self._progress(*payload)
                elif kind == "view":
                    self._on_view(*payload)
                elif kind == "play":
                    self._on_play(*payload)
                elif kind == "precheck":
                    self._on_precheck(*payload)
                elif kind == "done":
                    self.busy = False
                    self.finish(*payload)
            except Exception as exc:                   # noqa: BLE001
                self._append_log(f"(display error: {exc})")

    def _append_log(self, line):
        self.log_lines.append(line)
        if self.details_open:
            if self.log_scroll:
                self.log_scroll += 1     # reading back: keep the same lines
            self._render_log()

    def finish(self, ok, kind, refused=None):
        """A run is over: a success re-checks the folder (the dock then says
        what it is now, PLAY after an install); a failure says so. A run the
        runner refused (`refused`, a runner.Refused: nothing was changed)
        is no failure: the home dock says why, as a refused pre-check
        does, and never "back to the original version"."""
        target, self._installed_to = self._installed_to, None
        if not ok and refused is not None:
            self._refused(kind, launcher_state.explain(refused), home=True)
            return
        kept = any(DISC_KEPT in line for line in self.log_lines[self._run_from:])
        if target and (ok or kept):
            # The disc install made a game there (remastered, or original
            # when only the remaster step failed): that is the folder now.
            self.disc_path = self.disc_view = None
            self.source = "folder"
            self.dir_var.set(target)
            self._save_folder(target)
        if ok:
            self.back_home(keep_details=True)
        else:
            self.show_failed(kind)

    # --- choosing: the game folder, the disc image, the disc's target -----------

    def browse(self):
        """The game folder chooser (the left tile, CHOOSE ANOTHER FOLDER)."""
        start = self._game() or next(
            (d for d in LIKELY_DIRS if _is_dir(d)), "")
        chosen = filedialog.askdirectory(
            parent=self.root, title="Where is Beach Life installed?",
            initialdir=start or None)
        if chosen:
            self.set_folder(os.path.normpath(chosen))

    def set_folder(self, folder, save=True):
        """Use game folder `folder`: remembered for the next start, its
        current choices read into Options, classified on the worker."""
        folder = str(folder)
        self.dir_var.set(folder)
        self.source = "folder"
        self.note = None
        if save:
            self._save_folder(folder)
        self._preselect(folder)
        self._check_folder(log=True)
        self._show_state()

    def _preselect(self, game):
        """The folder's current choices, shown when it is chosen: what its
        INIs and files say, else the defaults (a remaster's manifest then
        overrides them, `_preselect_made`). Not on a quiet re-check (after
        an install, an uninstall, BACK): that would undo what the player
        just picked."""
        d = steps.Options()
        self._set_choices(d)
        try:
            # The INI the game reads (its VirtualStore copy when there is
            # one), for both of the keys the installer owns.
            live = platforms.current().live_ini(game)[0]
            res = steps.read_resolution(live)
            if res in steps.SLOTS:
                self.res_var.set(res)
            hud = steps.read_hud_scale(live) or "auto"
            self.hud_scale_var.set(steps.HUD_SCALES.get(
                hud, steps.HUD_SCALES["auto"]))
            scaling = steps.read_display_filter(
                Path(game) / "DDrawCompat-BeachLife.ini") or "smooth"
            self.display_filter_var.set(steps.FILTER_LABELS[scaling])
            self.multicore_var.set(steps.read_multicore(game))
        except Exception as exc:                       # noqa: BLE001
            self.log(f"Could not read this folder's settings: {exc}")

    def _preselect_made(self, made):
        """The choices a remaster was made with (its manifest's options;
        keys an older manifest lacks keep the defaults), the resolution as
        the game has it now (`_made_options`)."""
        try:
            self._set_choices(self._made_options(made))
        except Exception as exc:                       # noqa: BLE001
            self.log(f"Could not read the remaster's options: {exc}")

    def _live_resolution(self):
        """The resolution in the INI the game reads, when it is one of the
        slots (a resolution the player picked in the game), else None."""
        try:
            found = steps.read_resolution(
                platforms.current().live_ini(self._game())[0])
        except Exception:                              # noqa: BLE001
            return None
        return found if found in steps.SLOTS else None

    def _set_choices(self, o):
        """The Options panel's variables from steps.Options `o`."""
        d = steps.Options()
        self.res_var.set(o.resolution if o.resolution in steps.SLOTS
                         else d.resolution)
        self.controls_var.set(bool(o.controls))
        self.cursors_var.set(bool(o.cursors))
        self.wrapper_var.set(bool(o.wrapper))
        self.multicore_var.set(bool(o.multicore))
        self.hud_scale_var.set(steps.HUD_SCALES.get(o.hud_scale or "auto",
                                                    steps.HUD_SCALES["auto"]))
        self.display_filter_var.set(steps.FILTER_LABELS.get(
            o.display_filter, steps.FILTER_LABELS["smooth"]))

    def browse_disc(self):
        """The disc image chooser (the right tile)."""
        start = str(Path(self.disc_path).parent) if self.disc_path else ""
        chosen = filedialog.askopenfilename(
            parent=self.root, title="Choose your Beach Life disc image",
            initialdir=start or None,
            filetypes=[("Disc images", "*.iso"), ("All files", "*.*")])
        if chosen:
            self.set_disc(os.path.normpath(chosen))

    def set_disc(self, path):
        """Use disc image `path`: checked against the payload's manifest on
        the worker, for the target folder (by default the platform's)."""
        self.disc_path = str(path)
        self.disc_view = None
        self.source = "disc"
        self.note = None
        if self.disc_target is None:
            self.disc_target = str(platforms.current().default_game_dir())
        disc, target = self.disc_path, self.disc_target
        payload = cli.default_payload_dir()
        self._check("disc",
                    lambda: launcher_state.check_disc(disc, target, payload))
        self._show_state()

    def browse_drive(self):
        """"…or the disc drive": a drive, or a folder holding the disc's
        files, checked as the disc is."""
        chosen = filedialog.askdirectory(
            parent=self.root, title="Choose the Beach Life disc drive or "
                                    "a folder with the disc's files",
            initialdir=None)
        if chosen:
            self.set_disc(os.path.normpath(chosen))

    def use_folder_tile(self):
        """A click on the left tile: the found game, back in the dock."""
        if self.view is not None and self.view.kind is Kind.ORIGINAL:
            self.source, self.note = "folder", None
            self._show_state()

    def use_disc_tile(self):
        """A click on the right tile: the checked disc, back in the dock."""
        if self.disc_view is not None and self.disc_view.kind is Kind.DISC_READY:
            self.source, self.note = "disc", None
            self._show_state()

    def browse_target(self):
        """Change folder…: where the disc is installed to."""
        chosen = filedialog.askdirectory(
            parent=self.root, title="Where should Beach Life be installed?",
            initialdir=self.disc_target or None)
        if not chosen:
            return
        self.disc_target = os.path.normpath(chosen)
        self.note = None
        v = self.disc_view
        if v is not None and v.kind is Kind.DISC_READY:
            self.disc_view = dataclasses.replace(
                v, facts={**v.facts, "target": self.disc_target})
        self._show_state()

    def _game(self):
        return self.dir_var.get().strip().strip('"').strip()

    def restart_elevated(self):
        """RESTART AS ADMINISTRATOR: this launcher again, elevated, on the
        same folder; this window closes when Windows started it."""
        argv = ["--window", "--game-dir", self._game()]
        cwd = None
        if not getattr(sys, "frozen", False):
            # From source: `python -m installer.gui`, started in the project
            # folder so the package imports (elevated, Windows would start
            # it in System32).
            argv = ["-m", "installer.gui"] + argv
            cwd = str(Path(__file__).resolve().parents[1])
        try:
            started = platforms.current().restart_elevated(argv, cwd=cwd)
        except Exception:                              # noqa: BLE001
            started = False
        if started:
            self.on_close()
        else:
            self.set_dock(detail=ELEVATION_REFUSED, dot="red")

    # --- the runs ---------------------------------------------------------------

    def run(self, kind, options=None):
        """Run `kind` (one of RUNS) through the runner on the worker thread,
        with the busy screen up until it is done:

        - "install": `runner.install` with the window's options;
        - "install-disc": `runner.install_from_disc` from the chosen disc
          image into its target folder, with the window's options;
        - "repair", "update": `runner.install` with the options the
          installed remaster was made with (its manifest);
        - "apply": `runner.reconfigure` with `options` (Options' Apply
          when the change needs no rebuild);
        - "apply-reinstall": `runner.install` with `options` (Options'
          Apply when the change needs a full reinstall);
        - "uninstall": `runner.restore`, after asking.

        Every run is checked first, on the worker (`launcher_state.
        check_run`: the game running, a folder this process cannot write,
        nothing to repair or undo); a refused one stays on the home screen
        with the reason in the dock (`_refused`). Each `work` takes the
        runner's `on_refused`, so a refusal the runner finds itself is
        shown the same way, not as a failure.
        """
        if kind not in RUNS:
            raise ValueError(f"no run {kind!r}; one of {RUNS}")
        if self.busy or self.playing or self.prechecking:
            return
        game, payload = self._game(), cli.default_payload_dir()
        target = None
        if kind == "install-disc":
            v = self.disc_view
            if v is None or v.kind is not Kind.DISC_READY:
                return
            disc = self.disc_path
            target = str(v.facts.get("target") or self.disc_target)
            opts = options if options is not None else self._options()

            def work(refused):
                return runner.install_from_disc(disc, target, payload, opts,
                                                self.log, self._progress_post,
                                                on_refused=refused)
        elif not game:
            return
        elif kind == "uninstall":
            if not self.can_restore or not messagebox.askyesno(
                    TITLE, UNINSTALL_ASK, parent=self.root):
                return

            def work(refused):
                return runner.restore(game, self.log, on_refused=refused)
        elif kind == "apply":
            if options is None:
                return
            opts = options

            def work(refused):
                return runner.reconfigure(game, payload, opts, self.log,
                                          self._progress_post,
                                          on_refused=refused)
        else:
            if kind in ("repair", "update"):
                made = self.view.made if self.view is not None else None
                if made is None:
                    return
                opts = self._made_options(made)
            elif kind == "apply-reinstall" and options is not None:
                opts = options
            else:
                opts = self._options()

            def work(refused):
                return runner.install(game, payload, opts, self.log,
                                      self._progress_post, on_refused=refused)
        self._precheck(kind, game, target, work)

    def _precheck(self, kind, game, target, work):
        """`launcher_state.check_run` on the worker (it probes the folder
        and the process list); its answer comes back as ("precheck", ...)
        and the run starts, or is refused, on the Tk thread."""
        self.prechecking = True
        self.note = None
        self.apply_refused = False

        def check():
            try:
                refusal = launcher_state.check_run(kind, game or None,
                                                   target=target)
            except Exception:                          # noqa: BLE001
                refusal = None
            self.messages.put(("precheck", (kind, refusal, work, target)))

        threading.Thread(target=check, daemon=True).start()

    def _on_precheck(self, kind, refusal, work, target):
        self.prechecking = False
        if refusal is not None:
            self._refused(kind, refusal)
            return
        if kind == "install-disc":
            self._installed_to = target
        self._start(work, kind)

    def _refused(self, kind, refusal, home=False):
        """A run refused before it changed anything: the home screen (from
        the busy one when the runner refused it), the reason in the dock in
        amber, and Restart as administrator where the refusal offers it.
        Options' Apply also shows it in the panel."""
        self._append_log(f"Not started: {refusal.title} {refusal.detail}"
                         .rstrip())
        if (kind in ("apply", "apply-reinstall") and refusal.code ==
                "unwritable" and not home):
            self.apply_refused = self.panel == "options"
        if home:
            self.back_home(keep_details=True, note=refusal)
            return
        self.note = refusal
        self._show_state()
        if self.apply_refused:
            self._focus_first("restart", "Apply")

    def apply(self):
        """Options' Apply: the least the change needs (`runner.apply_kind`
        against the manifest): nothing (the panel closes), a reconfigure
        (seconds), or a full reinstall. The target stays the one the game
        was made for. A folder this launcher cannot write (the run's
        pre-check) gets the reason and, where there is one, Restart as
        administrator instead."""
        if self.busy or self.prechecking or not self._can_apply():
            return
        v = self.view
        old = dict(v.made.options or {})
        # What the game has now: a resolution picked in the game is not a
        # change to apply (the panel started from it).
        live = self._live_resolution()
        if live:
            old["resolution"] = live
        target = old.get("target") or platforms.current().DEFAULT_TARGET
        new = dataclasses.replace(self._options(), target=target)
        what = runner.apply_kind(old, new)
        if what == "reconfigure" and v.kind is Kind.OUTDATED:
            # An older remaster takes this launcher's files in one go: a
            # reconfigure would mix this payload's renderer with its exe.
            what = "reinstall"
        if what == "none":
            self.close_panel()
            return
        self.run("apply" if what == "reconfigure" else "apply-reinstall", new)

    def _start(self, work, kind):
        """`work(on_refused)` on the worker thread; the busy screen
        meanwhile. The worker only posts to the queue: the log, the
        progress, then ("done", (ok, kind, the runner's Refused or
        None))."""
        if self.busy:
            return
        self.busy = True
        self._run_t0 = self.clock()
        self._run_from = len(self.log_lines)
        self.show_installing(kind)
        frozen = bool(getattr(sys, "frozen", False))

        def wrapped():
            refusals = []
            try:
                ok = bool(work(refusals.append))
            except Exception as exc:                       # noqa: BLE001
                self.log(f"Unexpected error: {exc}")
                ok = False
            if ok and frozen and kind != "uninstall":
                self._shortcut()
            self.messages.put(("done", (ok, kind,
                                        refusals[0] if refusals else None)))

        threading.Thread(target=wrapped, daemon=True).start()

    def _shortcut_on_start(self):
        """Tk thread, once per start, when a remastered game is known: if the
        Start-menu shortcut does not point at this launcher (never made, or
        the launcher was moved or updated into another folder), make it again
        on the worker. Only the frozen build has a launcher to point at."""
        if self._shortcut_checked or not getattr(sys, "frozen", False):
            return
        self._shortcut_checked = True
        if self.data_dir is None:
            return
        saved = launcher_state.load_settings(self.data_dir).shortcut_target
        if saved == str(sys.executable):
            return
        threading.Thread(target=self._shortcut, daemon=True).start()

    def _shortcut(self):
        """Worker thread, after a successful install of the frozen build (or
        on start, see `_shortcut_on_start`): the Start-menu shortcut to this
        launcher, its target remembered in the settings. Never fatal: a
        failure costs a line in the log."""
        target = Path(sys.executable)
        try:
            link = platforms.current().ensure_shortcut(target)
        except Exception:                              # noqa: BLE001
            link = None
        if link is None:
            self.log("Could not make the Start-menu shortcut.")
            return
        if self.data_dir is None:
            return
        try:
            s = launcher_state.load_settings(self.data_dir)
            s.shortcut_target = str(target)
            launcher_state.save_settings(self.data_dir, s)
        except Exception as exc:                       # noqa: BLE001
            self.log(f"Could not save the launcher settings: {exc}")

    def _made_options(self, made):
        """The options the installed remaster was made with (its manifest's,
        the keys this version still knows), for this system's target; the
        resolution is the live INI's when it holds a slot, so one the player
        picked in the game survives Repair, Update and Apply (the owner's
        call, made by the controller: M3)."""
        known = {f.name for f in dataclasses.fields(steps.Options)}
        options = steps.Options(**{k: v for k, v in (made.options or {}).items()
                                   if k in known})
        live = self._live_resolution()
        return dataclasses.replace(
            options, target=platforms.current().DEFAULT_TARGET,
            resolution=live or options.resolution)

    def _options(self):
        """The Options from the window's choices, for this system's target."""
        hud = {v: k for k, v in steps.HUD_SCALES.items()}
        scaling = {v: k for k, v in steps.FILTER_LABELS.items()}
        return steps.Options(
            resolution=self.res_var.get(),
            controls=self.controls_var.get(),
            cursors=self.cursors_var.get(),
            wrapper=self.wrapper_var.get(),
            multicore=self.multicore_var.get(),
            hud_scale=hud.get(self.hud_scale_var.get(), "auto"),
            # Greyed without DDrawCompat: its setting does not apply, and the
            # copied ini keeps the shipped value.
            display_filter=(scaling.get(self.display_filter_var.get(), "smooth")
                            if self.wrapper_var.get() else "smooth"),
            target=platforms.current().DEFAULT_TARGET)

    def _progress_post(self, i, n, label):
        self.messages.put(("progress", (i, n, label)))

    def play(self):
        """PLAY, and UPDATE's "Play 1.x": `launch.check`, then `launch.start`,
        both on the worker. The dock says "Starting Beach Life…" meanwhile;
        a start closes the window, anything else keeps it and says why."""
        if self.busy or self.playing:
            return
        self.playing = True
        game = str(self._game())
        self.dock_state = (STARTING, "", "grey")
        self.main_spec = self.link_spec = None
        self._redraw()
        threading.Thread(target=self._play_work, args=(game,),
                         daemon=True).start()

    def _play_work(self, game):
        """Worker thread: only posts to the queue."""
        try:
            result = launch.check(game)
            if isinstance(result, launch.Blocked):
                outcome = ("blocked", result)
            else:
                result = launch.start(result, self.log)
                outcome = (("started" if isinstance(result, launch.Started)
                            else "stopped"), result)
        except (OSError, wine.WineError) as exc:
            outcome = ("error", str(exc))
        except Exception as exc:                       # noqa: BLE001
            outcome = ("error", str(exc))
        self.messages.put(("play", outcome))

    def _on_play(self, what, result):
        self.playing = False
        if what == "started":
            self.on_close()
            return
        if what == "blocked":
            self._play_note(result.detail, "amber")
            return
        if what == "stopped":
            title = f"The game stopped right away (exit code {result.code})."
            self._append_log(f"{title} Log: {result.logfile}")
            for line in result.tail:
                self._append_log(line)
        else:
            title = f"Could not start the game: {result}"
            self._append_log(title)
        self._play_note(title, "red")
        if not self.details_open:
            self.toggle_details()

    def _play_note(self, title, dot):
        """The dock says `title` (the home dock's button and link stay, so
        PLAY can be tried again)."""
        _, self.main_spec, self.link_spec = self._dock_for(self._active())
        self.dock_state = (title, "", dot)
        self._redraw()

    def on_close(self):
        if self.busy or self.playing:
            # Closing now would kill a half-done install; the runner's
            # rollback needs this process alive. While the game starts, the
            # start would go on with no window left to say what came of it
            # (a start closes the window itself).
            self.root.bell()
            return
        if self._after is not None:
            try:
                self.root.after_cancel(self._after)
            except tk.TclError:
                pass
        self.root.destroy()


def _dpi_aware():
    """Sharp text on a scaled display; must run before Tk opens a window."""
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


def main(initial_dir="") -> int:
    _dpi_aware()
    _family()                    # the bundled font, before Tk makes any font
    root = tk.Tk()
    LauncherWindow(root, initial_dir)
    root.mainloop()
    return 0


def entry(argv) -> int:
    """The program's command line. No argument, or `--window [--game-dir
    DIR]` (what "Restart as administrator" passes), opens the window; any
    other argument is the headless installer (`cli.main`), which is what
    the packaging test drives and what a player can fall back to if the
    window will not open."""
    argv = list(argv)
    if not argv:
        return main()
    if argv[0] == "--window":
        game = ""
        if "--game-dir" in argv[1:]:
            i = argv.index("--game-dir", 1)
            game = argv[i + 1] if i + 1 < len(argv) else ""
        return main(game)
    return cli.main(argv)


if __name__ == "__main__":
    # The frozen build has this module as its entry point.
    raise SystemExit(entry(sys.argv[1:]))
