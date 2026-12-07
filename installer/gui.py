"""The launcher window: the remaster's key art, a frosted dock, three pills.

Widgets only -- every decision lives in installer.runner (and, from Task 9
on, launcher_state). Nothing here knows how to patch anything. The window
collects a folder and the options, hands them to `runner.install`, and shows
what comes back. That is deliberate: the install path this drives is the same
one `tests/test_install_fidelity.py` proves byte-for-byte, and a GUI with its
own copy of the sequence would not be covered by that proof.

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
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from tkinter import font as tkfont

from PIL import ImageTk

from installer import backup, cli, finder, gui_art, gui_fonts, preflight
from installer import runner, steps
from installer import gui_widgets as W
from installer.platforms.windows import launch_as_player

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
        "log": 12, "step": 18}

# A panel row (.opt: 1.25cqw text, .62cqw padding; 36 px apart in mockup 4)
# and the panel's buttons (.pill: 1.15cqw text, .6cqw 1.5cqw padding).
ROW_H, PANEL_TITLE_H = 36, 56
SMALL_BUTTON_H = 32

PANELS = {"options": "Options", "files": "Game files", "about": "About"}
PILL_PANEL = {title: name for name, title in PANELS.items()}

TITLE_BAR = 40          # base px kept free above the canvas for the title bar

NO_FOLDER = "Choose the folder BeachLife.exe is in."
NO_GAME = "Where is your Beach Life?"
FAILED = {"Install": "Install failed. Your game was put back as it was.",
          "Restore": "Uninstall failed. See Details."}

OPTIONS_NOTE = ("The menus are always 1920x1080. Some changes rebuild the "
                "game files (about a minute).")
CONTROLS_LABEL = "Modern controls (WASD, Q/E, 1/2/3)"
CURSORS_LABEL = "48 px colour cursors"
MULTICORE_LABEL = "Use multiple CPU cores (faster)"
WRAPPER_LABEL = "Install DDrawCompat (untick for dgVoodoo2)"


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
    def __init__(self, root, initial_dir=""):
        self.root = root
        self.family = _family()
        W.set_family(self.family)
        self.messages = queue.Queue()
        self.busy = False
        self.log_lines = []
        self.report = None
        self.can_restore = False
        self.screen = "home"         # home, installing, failed
        self.panel = None            # None or a PANELS key
        self.logo = "big"            # gui_art.scene's logo ("none" on the tiles)
        self.what = "Install"
        self.named = {}
        self.focusables = []
        self.focus_index = None
        self.details_open = False
        self.art_index = 0
        self.backdrop = None         # the composited PIL image on screen
        self.bar = None
        self.step_id = self.step_count_id = None
        self.dock_dot = self.dock_title_id = self.dock_detail_id = None
        self.dock_state = (NO_GAME, NO_FOLDER, "grey")
        self.main_spec = None        # (label, command, enabled) or None
        self._widgets = []
        self._photos = {}
        self._after = None
        self._panel_box = None       # Details' box while it is open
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
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        if not initial_dir:
            found = finder.find_game_dirs()
            if found:
                self.dir_var.set(str(found[0]))
        self.show_home()
        self._after = root.after(100, self.drain)
        if self.dir_var.get().strip():
            self.run_preflight()
        else:
            self._refresh_home()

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
        self._panel_box = self.log_text_id = None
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
        if self.screen == "installing":
            key = ("loading", self.art_index)
        else:
            key = (self.logo, self.panel is not None)
        if key not in self._photos:
            if key[0] == "loading":
                base = gui_art.loading_scene(self.art_index, size)
            else:
                base = gui_art.scene(size, self.logo)
            img = base.copy()
            glass = [(DOCK, DOCK_RADIUS, DOCK_WHITE)]
            if self.panel is not None and key[0] != "loading":
                glass.append((PANEL, PANEL_RADIUS, PANEL_WHITE))
            for b, r, white in glass:
                b = self.box(b)
                W.drop_shadow(img, b, self.px(r), self.px(SHADOW_DY),
                              self.px(SHADOW_BLUR))
                pane = gui_art.frosted(base, b, self.px(r),
                                       blur=self.px(FROST_BLUR), white=white)
                img.paste(pane, b[:2], pane)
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
        for name in names:
            w = self.named.get(name)
            if w is not None and self._reachable(w):
                self._set_focus(w)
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

    def back_home(self):
        """BACK after a failure: the frame again, the folder re-checked
        quietly (keeping what the player picked)."""
        self.screen = "home"
        self.show_home()
        self.run_preflight(quiet=True)

    # --- screens ------------------------------------------------------------

    def show_home(self):
        """The frame: art, pills, dock; the panel when one is open."""
        if self.screen != "failed":
            self.screen = "home"
        self._clear()
        self._backdrop()
        self._draw_pills()
        if self.panel is not None:
            self._draw_panel()
        self._draw_dock()
        if self.panel is not None:
            self._focus_first(*self._panel_focus_order())
        else:
            self._focus_first("main", "Options")

    def show_panel(self, name):
        """Open panel `name` ("options", "files" or "about") over the right
        side; the dock and its button stay."""
        if name not in PANELS:
            raise ValueError(f"no panel {name!r}; one of {sorted(PANELS)}")
        self.panel = name
        self.show_home()

    def close_panel(self):
        self.panel = None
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

    def _draw_dock(self):
        x = DOCK[0] + DOCK_PAD_LEFT
        dot = 10
        self.dock_dot = W.Dot(self.canvas, self.px(x + dot / 2),
                              self.px(DOCK_TITLE_Y), self.px(dot))
        self._widgets.append(self.dock_dot)
        self.dock_title_id = self._text(x + dot + 7, DOCK_TITLE_Y, "",
                                        SIZE["dock_title"], weight="heavy")
        self.dock_detail_id = self._text(x, DOCK_DETAIL_Y, "",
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
        if self.dock_title_id is None:
            return
        title, detail, dot = self.dock_state
        self.canvas.itemconfigure(self.dock_title_id, text=title,
                                  fill=W.RED if dot == "red" else W.INK)
        self.canvas.itemconfigure(self.dock_detail_id, text=detail)
        self.dock_dot.set(dot)

    def detail_room(self):
        """Pixels the dock's detail line may use: up to the main button."""
        left = self.px(DOCK[0] + DOCK_PAD_LEFT)
        main = self.named.get("main")
        right = (main.box[0] if main is not None
                 else self.px(DOCK[2] - DOCK_PAD_RIGHT))
        return right - left - self.px(24)

    def set_main(self, label, command=None, enabled=True):
        """The dock's main button: `label` (None for none), what it runs,
        and whether it is live. Its width follows the label; its right edge
        stays."""
        self.main_spec = None if label is None else (label, command, enabled)
        if self.dock_title_id is not None:
            had_focus = self.focused is self.named.get("main")
            self._draw_main()
            # A live main button is the default, unless a panel has focus.
            if had_focus or self.focused is None or (
                    self.panel is None and not self.details_open):
                self._focus_first("main")

    def _draw_main(self):
        self._drop("main")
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

    # --- the panel ------------------------------------------------------------

    def _draw_panel(self):
        x0, y0, x1, y1 = PANEL
        self._text(x0 + PANEL_PAD_X, y0 + PANEL_PAD_Y + 14, PANELS[self.panel],
                   SIZE["panel_title"], weight="heavy")
        body = (x0 + PANEL_PAD_X, y0 + PANEL_TITLE_H,
                x1 - PANEL_PAD_X, y1 - PANEL_PAD_Y - SMALL_BUTTON_H - 12)
        {"options": self._options_body, "files": self._files_body,
         "about": self._about_body}[self.panel](body)
        self._small_button("Close", x0 + PANEL_PAD_X,
                           y1 - PANEL_PAD_Y - SMALL_BUTTON_H, self.close_panel,
                           kind="secondary")

    def _panel_focus_order(self):
        """The panel's controls, first to last, for its first focus."""
        frame = set(PILLS) | {"main"}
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

    def _options_body(self, body):
        """Provisional: Task 11 owns the Options rows, Apply and its note."""
        x0, _, x1, _ = body
        width = self.px(x1 - x0)
        size = self.px(SIZE["row"])
        rows = [("resolution", "Resolution", self.res_var, steps.SLOTS),
                ("hud", "HUD size", self.hud_scale_var,
                 list(steps.HUD_SCALES.values())),
                ("scaling", "Picture scaling", self.display_filter_var,
                 list(steps.FILTER_LABELS.values()))]
        for i, (name, label, var, values) in enumerate(rows):
            self._add(name, W.Cycler(self.canvas, self.px(x0),
                                     self.px(self.row_y(body, i)), label, var,
                                     values, size=size, width=width))
            self._rule(body, i)
        ticks = [("controls", CONTROLS_LABEL, self.controls_var),
                 ("cursors", CURSORS_LABEL, self.cursors_var),
                 ("multicore", MULTICORE_LABEL, self.multicore_var),
                 ("wrapper", WRAPPER_LABEL, self.wrapper_var)]
        for j, (name, label, var) in enumerate(ticks, start=len(rows)):
            self._add(name, W.TickBox(self.canvas, self.px(x0),
                                      self.px(self.row_y(body, j)), label,
                                      var, size=size, width=width))
            self._rule(body, j)
        n = len(rows) + len(ticks)
        self._text(x0, body[1] + ROW_H * n + 8, OPTIONS_NOTE, SIZE["note"],
                   fill=W.NOTE, anchor="nw", width=width)
        self._sync_scaling()

    def _sync_scaling(self):
        w = self.named.get("scaling") if self.panel == "options" else None
        if w is not None:
            w.set_enabled(self.wrapper_var.get())

    def _files_body(self, body):
        """Provisional: Task 11 owns Repair, Uninstall, the folder and log."""
        x0, y0, _, _ = body
        self._small_button("Change game folder…", x0, y0 + 4, self.browse,
                           kind="secondary", name="change folder")
        self._small_button("Uninstall remaster", x0, y0 + 48, self.restore,
                           kind="secondary", name="uninstall",
                           enabled=self.can_restore and not self.busy)
        self._small_button("Show log", x0, y0 + 92, self.toggle_details,
                           kind="secondary", name="show log")

    def _about_body(self, body):
        """Provisional: Task 11 owns the versions, the link and licences."""
        x0, y0, x1, _ = body
        self._text(x0, y0 + 12, f"Beach Life Remaster {steps.REMASTER_VERSION}",
                   SIZE["row"], weight="bold")
        self._text(x0, y0 + 40, "beachlife-remaster.netlify.app", SIZE["row"],
                   fill=W.MUTED)

    # --- the folder's state (provisional: Task 9 replaces it with classify) ---

    def _refresh_home(self):
        if self.screen != "home" or self.busy:
            return
        game = self._game()
        ok = bool(self.report and self.report.ok)
        if self.report is None:
            self.set_dock(NO_GAME, NO_FOLDER, "grey")
            self.set_main("INSTALL", self.install, enabled=False)
            return
        if self.can_restore:
            title, dot = "Ready to play", "green"
            self.set_main("PLAY", self.play)
        elif ok:
            title, dot = "Not remastered yet", "amber"
            self.set_main("INSTALL REMASTER", self.install)
        else:
            title = (self.report.messages[0] if self.report.messages
                     else "This folder cannot be remastered.")
            dot = "amber"
            self.set_main("CHOOSE ANOTHER FOLDER", self.browse)
        detail = _fit(self.dock_font, "", game, self.detail_room())
        self.set_dock(title, detail, dot)

    # --- installing (provisional: Task 10 restyles it) ----------------------------

    def show_installing(self, what):
        self.screen = "installing"
        self.panel = None
        self.what = what
        self.art_index = 0
        self._draw_installing()

    def _draw_installing(self):
        self._clear()
        self._backdrop()
        x0, y0, x1, y1 = DOCK
        left, right = x0 + DOCK_PAD_LEFT, x1 - DOCK_PAD_LEFT
        details = W.text_width(self.canvas, "Details ▴",
                               self.px(SIZE["small_button"]))
        link_x = self.px(right) - details
        bar_right = link_x - self.px(27)
        self.step_id = self._text(left, 537, "Installing the remaster…"
                                  if self.what == "Install"
                                  else "Uninstalling the remaster…",
                                  SIZE["step"], weight="heavy")
        self.step_count_id = W.text(self.canvas, bar_right, self.px(537), "",
                                    self.px(SIZE["dock_detail"]),
                                    fill=W.MUTED, anchor="e")
        self.bar = W.Bar(self.canvas, self.px(left), self.px(558),
                         bar_right - self.px(left), self.px(15))
        self._widgets.append(self.bar)
        self._add("details", W.Button(
            self.canvas, link_x, self.px(555), details, self.px(24),
            "Details ▴", self.toggle_details, "link",
            size=self.px(SIZE["small_button"]), anchor="w"))

    def _progress(self, i, n, label):
        if self.screen != "installing":
            self.show_installing(self.what)
        k = min(len(gui_art.LOADING) - 1, (i * len(gui_art.LOADING)) // max(n, 1))
        if k != self.art_index:
            self.art_index = k
            self.canvas.delete("backdrop")
            self.canvas.tag_lower(self._backdrop())
        self.bar.set(i, n)
        self.canvas.itemconfigure(self.step_id, text=label)
        self.canvas.itemconfigure(self.step_count_id, text=f"step {i} of {n}")

    def show_failed(self, what):
        self.what = what
        self.screen = "failed"
        self.panel = None
        self.show_home()
        self.set_dock(FAILED.get(what, f"{what} failed."), "", "red")
        self.set_main("BACK", self.back_home)
        self.toggle_details()

    # --- the log (Details; Task 10 restyles it) -------------------------------

    def toggle_details(self):
        if self.details_open:
            self.canvas.delete("details")
            for w in self._widgets:
                if hasattr(w, "covered"):
                    w.covered = False
            self._panel_box = self.log_text_id = None
            self._drop("Copy log")
            self.details_open = False
            return
        x0, y0, x1, y1 = b = self.box(PANEL)
        self._panel_box = b
        art = self.backdrop if self.backdrop is not None else gui_art.gradient(
            (self.width, self.height))
        glass = gui_art.frosted(art, b, self.px(PANEL_RADIUS),
                                blur=self.px(FROST_BLUR), white=0.94)
        self._photos["details"] = ImageTk.PhotoImage(glass, master=self.root)
        self.canvas.create_image(x0, y0, anchor="nw",
                                 image=self._photos["details"],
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
        # Each message on its own, and the loop always rescheduled: an error
        # drawing one must not swallow a later "done", which would leave the
        # window busy, and busy refuses to close.
        try:
            while not self.messages.empty():
                kind, payload = self.messages.get()
                try:
                    if kind == "log":
                        self._append_log(payload)
                    elif kind == "progress":
                        self._progress(*payload)
                    elif kind == "done":
                        self.busy = False
                        self.finish(*payload)
                except Exception as exc:               # noqa: BLE001
                    self._append_log(f"(display error: {exc})")
        finally:
            self._after = self.root.after(100, self.drain)

    def _append_log(self, line):
        self.log_lines.append(line)
        if self.details_open:
            if self.log_scroll:
                self.log_scroll += 1     # reading back: keep the same lines
            self._render_log()

    def finish(self, ok, what):
        if ok:
            self.back_home()
        else:
            self.show_failed(what)

    # --- actions --------------------------------------------------------------

    def browse(self):
        start = self.dir_var.get() or next(
            (d for d in LIKELY_DIRS if Path(d).is_dir()), "")
        chosen = filedialog.askdirectory(
            parent=self.root, title="Where is Beach Life installed?",
            initialdir=start or None)
        if chosen:
            self.dir_var.set(chosen)
            self.run_preflight()

    def _game(self):
        return self.dir_var.get().strip().strip('"').strip()

    def run_preflight(self, quiet=False):
        game = self._game()
        if not game:
            self.report, self.can_restore = None, False
            self._refresh_home()
            return
        try:
            report = preflight.check(game)
        except Exception as exc:                       # noqa: BLE001
            report = preflight.Report(
                state=preflight.State.NOT_A_GAME_FOLDER, game_dir=game,
                messages=[f"Could not check this folder: {exc}"])
        self.report = report
        if not quiet:
            for message in report.messages:
                self.log(message)
            # The folder's current choices, shown when it is chosen. Not on a
            # quiet re-check (after an install, an uninstall, BACK): that
            # would undo what the player just picked.
            hud = steps.read_hud_scale(Path(game) / "BeachLife.ini") or "auto"
            self.hud_scale_var.set(steps.HUD_SCALES[hud])
            scaling = steps.read_display_filter(
                Path(game) / "DDrawCompat-BeachLife.ini") or "smooth"
            self.display_filter_var.set(steps.FILTER_LABELS[scaling])
            self.multicore_var.set(steps.read_multicore(game))
        try:
            self.can_restore = backup.exists(game)
        except OSError:
            self.can_restore = False
        self._refresh_home()

    def _start(self, work, what):
        if self.busy:
            return
        self.busy = True
        self.show_installing(what)

        def wrapped():
            try:
                ok = work()
            except Exception as exc:                       # noqa: BLE001
                self.log(f"Unexpected error: {exc}")
                ok = False
            self.messages.put(("done", (ok, what)))

        threading.Thread(target=wrapped, daemon=True).start()

    def install(self):
        if self.busy or not (self.report and self.report.ok):
            return
        hud = {v: k for k, v in steps.HUD_SCALES.items()}
        scaling = {v: k for k, v in steps.FILTER_LABELS.items()}
        options = steps.Options(
            resolution=self.res_var.get(),
            controls=self.controls_var.get(),
            cursors=self.cursors_var.get(),
            wrapper=self.wrapper_var.get(),
            multicore=self.multicore_var.get(),
            hud_scale=hud.get(self.hud_scale_var.get(), "auto"),
            # Greyed without DDrawCompat: its setting does not apply, and the
            # copied ini keeps the shipped value.
            display_filter=(scaling.get(self.display_filter_var.get(), "smooth")
                            if self.wrapper_var.get() else "smooth"))
        game = self._game()
        payload = cli.default_payload_dir()

        def work():
            return runner.install(
                game, payload, options, self.log,
                lambda i, n, label: self.messages.put(
                    ("progress", (i, n, label))))

        self._start(work, "Install")

    def restore(self):
        if self.busy or not self.can_restore:
            return
        game = self._game()
        if not messagebox.askyesno(
                TITLE,
                "This removes the remaster and puts the game back exactly "
                "as it was. The original game stays installed.\n\n"
                "Continue?", parent=self.root):
            return

        def work():
            return runner.restore(game, self.log)

        self._start(work, "Restore")

    def play(self):
        game = Path(self._game())
        try:
            launch_as_player(game / "BeachLife.exe", game)
        except Exception as exc:                       # noqa: BLE001
            messagebox.showerror(
                TITLE, f"Could not start the game:\n{exc}\n\nStart "
                       f"BeachLife.exe from {game} yourself.", parent=self.root)
            return
        self.on_close()

    def on_close(self):
        if self.busy:
            # Closing now would kill a half-done install; the runner's
            # rollback needs this process alive.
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


if __name__ == "__main__":
    # The frozen build has this module as its entry point. Any argument means
    # the headless path -- which is what the packaging test drives, and what a
    # player can fall back to if the window will not open.
    import sys

    if sys.argv[1:]:
        raise SystemExit(cli.main())
    raise SystemExit(main())
