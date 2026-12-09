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

`LauncherWindow` is this module's core (start-up, the backdrop, focus, the
home screen) and four mixins, one per part of the window: `gui_dock` (the
dock, the pills, the folder's state), `gui_tiles` (the first-start tiles and
the choosers), `gui_panels` (Options, Game files, About) and `gui_runs` (the
runs, Details, PLAY). The copy and the geometry are in `gui_layout`.
"""
import queue
import random
import sys
import time
import tkinter as tk
from tkinter import font as tkfont

from PIL import ImageTk

from installer import cli, gui_art, gui_fonts, launcher_state, platforms, steps
from installer import gui_widgets as W
from installer.gui_layout import (CHECKING, CHIP_H, CHIP_SHADOW_BLUR,
    CHIP_SHADOW_DY, DOCK, DOCK_RADIUS, DOCK_WHITE, FROST_BLUR, PANEL,
    PANEL_RADIUS, PANEL_WHITE, REMASTERED, SHADOW_BLUR, SHADOW_DY, SIZE, TILES,
    TILE_RADIUS, TILE_SHADOW_ALPHA, TILE_WHITE, TITLE, TITLE_BAR, _is_dir)
from installer.gui_dock import DockMixin
from installer.gui_panels import PanelsMixin
from installer.gui_runs import RunsMixin
from installer.gui_tiles import TilesMixin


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


def _log_family(root, platform=None) -> str:
    """The log's monospace family: Consolas on Windows, the system's fixed
    font elsewhere (Consolas is not there)."""
    if (platform or sys.platform) == "win32":
        return "Consolas"
    return tkfont.nametofont("TkFixedFont", root=root).actual("family")


_registered = None


def _family() -> str:
    """The bundled font's family, registered once per process (before the
    window makes any Tk font)."""
    global _registered
    if _registered is None:
        _registered = gui_fonts.register()
    return _registered


class LauncherWindow(DockMixin, TilesMixin, PanelsMixin, RunsMixin):
    def __init__(self, root, initial_dir="", rng=None, clock=None):
        self.root = root
        self.family = _family()
        W.set_family(self.family)
        self.messages = queue.Queue()
        # One Wine lookup per window (Linux), held until a download or
        # "Check again" forgets it.
        self.wine_probe = launcher_state.WineProbe()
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
        self.files_note = ""         # Game files' line after Remove menu entry
        # The loading screens' draw and the ETA's clock (tests inject both).
        self.rng = rng if rng is not None else random.Random()
        self.clock = clock if clock is not None else time.monotonic
        self._art_block = 0          # the step block the backdrop is for
        self._step = (0, 0)          # the run's last (i, n)
        self._run_t0 = 0.0           # the run's start, on `clock`
        self._run_from = 0           # the run's first line in log_lines
        self._run_updated = False    # the run updated a v1.0 copy to 1.1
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
        self._advice_logged = {}     # kind -> the gamescope advice in Details
        self._logged_once = set()    # the facts' lines already in Details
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
        self._res_trace = None        # Options' watch on it (gui_panels)
        self._too_large_id = None
        self.controls_var = tk.BooleanVar(root, value=True)
        self.cursors_var = tk.BooleanVar(root, value=True)
        self.wrapper_var = tk.BooleanVar(root, value=True)
        self.multicore_var = tk.BooleanVar(root, value=True)
        self.hud_scale_var = tk.StringVar(root, value=steps.HUD_SCALES["auto"])
        self.display_filter_var = tk.StringVar(
            root, value=steps.FILTER_LABELS["smooth"])
        # Options -> Language: one of the remaster's languages ("" keeps the
        # current one; the row is there only when there is a choice).
        self.language_var = tk.StringVar(root, value="")
        # The disc tile's language, for a disc of more than one.
        self.disc_language_var = tk.StringVar(root, value="")
        self.wrapper_var.trace_add("write", lambda *_: self._sync_scaling())

        self.log_font = tkfont.Font(root=root, family=_log_family(root),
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
        if not self._windows():
            # X11 sends the wheel as buttons 4 (up) and 5 (down); on
            # Windows they are the mouse's side buttons
            self.canvas.bind("<Button-4>", lambda e: self._wheel_step(e, +3),
                             add="+")
            self.canvas.bind("<Button-5>", lambda e: self._wheel_step(e, -3),
                             add="+")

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

        self.config_dir = self._config_dir()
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
    def _config_dir():
        try:
            return platforms.current().config_dir()
        except Exception:                              # noqa: BLE001
            return None

    def _start_folder(self) -> str:
        """The folder saved last time, when it is still there; else the
        search's (a moved game or an unplugged drive is searched for, never
        an error)."""
        saved = None
        if self.config_dir is not None:
            saved = launcher_state.load_settings(self.config_dir).game_dir
        if saved and _is_dir(saved):
            return saved
        try:
            found = platforms.current().find_game()
        except Exception:                              # noqa: BLE001
            found = None
        return str(found) if found else ""

    def _save_folder(self, folder):
        """Remember the chosen folder for the next start. A read-only settings
        folder costs only that, and a line in the log."""
        if self.config_dir is None:
            return
        try:
            s = launcher_state.load_settings(self.config_dir)
            s.game_dir = folder
            launcher_state.save_settings(self.config_dir, s)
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

    @staticmethod
    def _windows():
        """Picture scaling and DDrawCompat are Windows choices (Wine gets
        no DDrawCompat)."""
        try:
            return platforms.current().NAME == "windows"
        except Exception:                              # noqa: BLE001
            return False

    @staticmethod
    def _linux():
        try:
            return platforms.current().NAME == "linux"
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
        if self.bar is not None:
            self.bar.stop_moving()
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
