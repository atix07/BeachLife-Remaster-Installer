"""The installer window, drawn to look like the game's own menus.

Widgets only -- every decision lives in installer.runner. Nothing here knows
how to patch anything. The window collects a folder and the options, hands
them to `runner.install`, and shows what comes back. That is deliberate: the
install path this drives is the same one `tests/test_install_fidelity.py`
proves byte-for-byte, and a GUI with its own copy of the sequence would not
be covered by that proof.

The look: one canvas, the remaster's own 1080p screens as backdrops
(`gui_art`), menu rows set on the rules painted into `mainmenu.tga` and the
progress bar filling the trough painted into the loading screens, at the
positions measured on that art (`align_menu.py`, `loading_frame.py`).

The work runs on a background thread so the window stays responsive, and it
talks back through a queue rather than touching widgets from that thread --
tkinter is not thread-safe, and a progress bar updated from a worker is a
classic way to hang a Windows app.
"""
import os
import queue
import subprocess
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from tkinter import font as tkfont

from PIL import ImageTk

from installer import backup, cli, finder, gui_art, preflight, runner, steps
from installer import gui_widgets as W

TITLE = "Beach Life Remaster – Mod Installer"

# Kept for callers; the list lives in finder.
LIKELY_DIRS = finder.LIKELY_DIRS

# Measured on the 1920x1080 art. mainmenu.tga's five lead-in rules
# (align_menu.rule_rows) and their span; a button sits 22 px above its rule
# (align_menu.CENTRE_OFFSET). The loading trough's bar rectangle
# (patch_beachlife LOADBAR_BAR_W / _H / _BOTTOM_GAP, centred).
MENU_RULES = (586, 658, 732, 806, 882)
MENU_X = (256, 858)
ABOVE_RULE = 22
LOADBAR = (350, 972, 1220, 30)
ART_W = 1920

RES_NOTE = ("The game starts in this; change it any time in the game's "
            "Options. The menus are always 1920x1080.")
HUD_NOTE = ("Auto sizes the HUD for your resolution: 1x below 1920x1080, "
            "1.25x at 1920x1080 and 1.75x at 2560x1440. It is the best "
            "choice for most players. The other choices are a maximum: pick "
            "one if you want a smaller HUD.")
SCALING_NOTE = ("Only matters when your screen is not the game's resolution. "
                "Smooth is the softest; Sharp is crisper with faint edges; "
                "Pixel-perfect never blurs but leaves black borders unless "
                "your screen is an exact multiple.")
CONTROLS_LABEL = ("Modern controls — WASD scrolls, Q/E zoom, 1/2/3 set "
                  "speed, scenery moves to V")
CURSORS_LABEL = "Higher-resolution mouse cursors (48 px instead of 32)"
WRAPPER_LABEL = "Install DDrawCompat — uncheck if you already use dgVoodoo2"

MULTICORE_LABEL = "Use multiple CPU cores (faster rendering)"
MULTICORE_NOTE = ("Uncheck if the game crashes, stutters or has sound "
                  "problems. You can rerun the installer to change it.")

NO_FOLDER = "Choose the folder BeachLife.exe is in."
FAILED = {"Install": "Install failed. Your game was put back as it was.",
          "Restore": "Uninstall failed. See Details."}


TITLE_BAR = 40          # base px kept free above the canvas for the title bar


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


_SHORTCUT_PS = (
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:BLR_LNK);"
    "$s.TargetPath = $env:BLR_EXE; $s.WorkingDirectory = $env:BLR_CWD;"
    "$s.Save()")


def windows_dir() -> str:
    """The Windows folder, from the API rather than the environment."""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.kernel32.GetWindowsDirectoryW(buf, 260):
            return buf.value
    except (AttributeError, OSError):
        pass
    return r"C:\Windows"


def _system_program(*parts) -> str:
    """A Windows program by full path. Elevated, a bare name would be looked
    up in this installer's own folder first."""
    return os.path.join(windows_dir(), *parts)


def launch_as_player(exe, cwd) -> None:
    """Start `exe` in folder `cwd` as the signed-in player, not elevated.

    The installer runs as administrator (uac_admin=True), and so would a
    game it started directly. Handing the start to explorer.exe drops the
    elevation but also the working folder: explorer starts programs in
    System32, and the game opens BeachLife.ini and Data\\ relative to its
    working folder. A shortcut carries a working folder, so one is written
    (through the shell's own COM object, paths passed in the environment so
    no quoting can break) and explorer opens that. If the shortcut cannot be
    made, the game is started directly, in its folder: elevated, but
    working."""
    exe, cwd = Path(exe), Path(cwd)
    try:
        lnk = Path(tempfile.gettempdir()) / "BeachLifeRemaster-play.lnk"
        env = dict(os.environ, BLR_LNK=str(lnk), BLR_EXE=str(exe),
                   BLR_CWD=str(cwd))
        if lnk.exists():
            lnk.unlink()
        subprocess.run(
            [_system_program("System32", "WindowsPowerShell", "v1.0",
                             "powershell.exe"),
             "-NoProfile", "-NonInteractive", "-Command", _SHORTCUT_PS],
            env=env, check=True, timeout=30, capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if not lnk.is_file():
            raise OSError("the shortcut was not written")
        subprocess.Popen([_system_program("explorer.exe"), str(lnk)])
    except Exception:                                  # noqa: BLE001
        subprocess.Popen([str(exe)], cwd=str(cwd))


class InstallerWindow:
    def __init__(self, root, initial_dir=""):
        self.root = root
        self.messages = queue.Queue()
        self.busy = False
        self.log_lines = []
        self.report = None
        self.can_restore = False
        self.screen = None
        self.what = "Install"
        self.named = {}
        self.focusables = []
        self.focus_index = None
        self.details_open = False
        self.art_index = 0
        self.status_id = self.step_id = None
        self._widgets = []
        self._photos = {}
        self._bar = None
        self._after = None

        area = work_area(root)
        self.s = _scale_for(root, area)
        self.width = round(gui_art.SCREEN_SIZE[0] * self.s)
        self.height = round(gui_art.SCREEN_SIZE[1] * self.s)
        root.title(TITLE)
        root.resizable(False, False)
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

        # The log is canvas text over a darkened copy of the backdrop, so the
        # art shows through the panel; a Text widget is always opaque.
        self.log_font = tkfont.Font(root=root, family="Consolas",
                                    size=-round(12 * self.s))
        self.log_scroll = 0          # lines back from the newest
        self.log_text_id = None
        self._art_img = None         # the current backdrop, for the panel
        self._panel = None           # (x0, y0, x1, y1) while Details is open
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
        self.show_main()
        self._after = root.after(100, self.drain)
        if self.dir_var.get().strip():
            self.run_preflight()

    # --- layout helpers -----------------------------------------------------

    def px(self, v):
        """A length in the 1120x630 base layout, scaled."""
        return round(v * self.s)

    def art(self, v):
        """A length measured on the 1920x1080 art, scaled to the window."""
        return round(v * self.width / ART_W)

    def _clear(self):
        for w in self._widgets:
            w.destroy()
        self._widgets = []
        self._bar = None
        self.canvas.delete("all")
        self.named, self.focusables, self.focus_index = {}, [], None
        self.details_open = False
        self._panel = self.log_text_id = None
        self.status_id = self.step_id = self.status_dot = None

    def _backdrop(self, name, dim=0.0):
        img = gui_art.load(name, size=(self.width, self.height))
        if dim:
            img = gui_art.dimmed(img, dim)
        self._art_img = img
        key = (name, dim)
        if key not in self._photos:
            self._photos[key] = ImageTk.PhotoImage(img, master=self.root)
        return self.canvas.create_image(0, 0, anchor="nw",
                                        image=self._photos[key],
                                        tags=("backdrop",))

    def _add(self, name, widget, focusable=True):
        self._widgets.append(widget)
        self.named[name] = widget
        if focusable:
            self.focusables.append(widget)
        return widget

    def _row(self, name, x, y, width, command, label=None, size=20, **kw):
        return self._add(name, W.Row(self.canvas, x, y, width,
                                     label if label is not None else name,
                                     command, size=self.px(size), **kw))

    def _text(self, x, y, text, size, **kw):
        return W.shadow_text(self.canvas, x, y, text, self.px(size), **kw)[1]

    # --- focus: the keyboard and the mouse share it -------------------------

    @property
    def focused(self):
        if self.focus_index is None:
            return None
        return self.focusables[self.focus_index]

    def _set_focus(self, widget):
        # One highlighted row: the keyboard taking focus clears the mouse's.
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
        if self.screen == "failed" or (self.screen == "done"
                                       and self.what == "Restore"):
            self.show_main()
            self.run_preflight(quiet=True)
        elif self.details_open:
            self.toggle_details()
        elif self.screen == "options":
            self.show_main()

    # --- screens ------------------------------------------------------------

    def show_main(self):
        self._clear()
        self.screen = "main"
        self._backdrop(gui_art.MAIN)
        x0, x1 = self.art(MENU_X[0]), self.art(MENU_X[1])
        ys = [self.art(r - ABOVE_RULE) for r in MENU_RULES]
        width = x1 - x0
        self._row("folder", x0, ys[0], width, self.browse,
                  label="", size=15, rule=False)
        self._row("INSTALL MOD", x0, ys[1], width, self.install, rule=False)
        self._row("OPTIONS", x0, ys[2], width, self.show_options, rule=False)
        self._row("UNINSTALL MOD", x0, ys[3], width, self.restore,
                  rule=False)
        self._row("QUIT", x0, ys[4], width, self.on_close, rule=False)
        self._badge()
        sy = self.art(MENU_RULES[-1]) + self.px(20)
        r = self.px(6)
        dot_y = sy + self.px(9)
        self.status_dot = self.canvas.create_oval(
            x0 + 2, dot_y - r, x0 + 2 + 2 * r, dot_y + r,
            fill=W.WHITE, outline=W.SHADOW, width=2)
        self.status_shadow, self.status_id = W.shadow_text(
            self.canvas, x0 + self.px(22), sy, "", self.px(14), anchor="nw",
            width=self.width // 2 - x0 - self.px(32))   # clear of the log panel
        self._footer()
        self._refresh_main()
        self._focus_first("INSTALL MOD", "folder")

    def _badge(self):
        """A label in the top-left corner: this installs a mod, not the game."""
        x, y, pad = self.px(18), self.px(18), self.px(10)
        text = self.canvas.create_text(
            x + pad, y + pad, anchor="nw", fill=W.SUN,
            text=f"REMASTER MOD  v{steps.REMASTER_VERSION}",
            font=W.font(self.px(18)))
        x0, y0, x1, y1 = self.canvas.bbox(text)
        box = (x0 - pad, y0 - pad // 2, x1 + pad, y1 + pad // 2)
        self.canvas.create_rectangle(box[0] + 3, box[1] + 3, box[2] + 3,
                                     box[3] + 3, fill=W.ABYSS, outline="")
        back = self.canvas.create_rectangle(*box, fill=W.SHADOW,
                                            outline=W.SUN, width=2)
        self.canvas.tag_lower(back, text)
        self.canvas.tag_raise(text)

    def _footer(self):
        """Remaster version, and the way to the log."""
        self._text(self.width - self.px(16), self.height - self.px(16),
                   f"Remaster v{steps.REMASTER_VERSION}", 12, anchor="e",
                   weight="normal")
        self._row("details", self.px(16), self.height - self.px(20),
                  self.px(130), self.toggle_details, label="Details (F1)",
                  size=12, rule=False)

    def _refresh_main(self):
        if self.screen != "main":
            return
        game = self.dir_var.get().strip()
        row = self.named["folder"]
        if game:
            measure = tkfont.Font(root=self.root, font=W.font(self.px(15)))
            room = row.box[2] - row.box[0] - 12
            label = _fit(measure, "GAME FOLDER   ", game, room)
        else:
            label = "CHOOSE YOUR GAME FOLDER…"
        row.set_label(label)
        ok = bool(self.report and self.report.ok)
        self.named["INSTALL MOD"].set_enabled(ok and not self.busy)
        self.named["UNINSTALL MOD"].set_enabled(
            self.can_restore and not self.busy)
        if self.report is None:
            text, colour = NO_FOLDER, W.WHITE
        else:
            text = self.report.messages[0] if self.report.messages else ""
            colour = W.GREEN if ok else W.RED
        self.canvas.itemconfigure(self.status_id, text=text, fill=colour)
        self.canvas.itemconfigure(self.status_shadow, text=text)
        self.canvas.itemconfigure(self.status_dot, fill=colour)
        # INSTALL is the default once there is something to install.
        if self.focused in (None, self.named["folder"]) or not self.focused.enabled:
            self._focus_first("INSTALL MOD", "folder")

    def show_options(self):
        self._clear()
        self.screen = "options"
        self._backdrop(gui_art.MAIN, dim=0.55)
        x = self.px(150)
        note_w = self.px(660)
        self._text(x, self.px(62), "OPTIONS", 30)

        def cycler(name, y, label, var, values):
            return self._add(name, W.Cycler(
                self.canvas, x, y, label, var, values, size=self.px(18),
                value_x=self.px(250), value_width=self.px(230)))

        def note(y, text):
            self._text(x, y, text, 12, anchor="nw", width=note_w,
                       weight="normal")

        cycler("resolution", self.px(122), "Resolution", self.res_var,
               steps.SLOTS)
        note(self.px(138), RES_NOTE)
        cycler("hud", self.px(186), "HUD size", self.hud_scale_var,
               list(steps.HUD_SCALES.values()))
        note(self.px(202), HUD_NOTE)
        cycler("scaling", self.px(268), "Picture scaling",
               self.display_filter_var, list(steps.FILTER_LABELS.values()))
        note(self.px(284), SCALING_NOTE)
        for name, y, label, var in (
                ("controls", 366, CONTROLS_LABEL, self.controls_var),
                ("cursors", 396, CURSORS_LABEL, self.cursors_var),
                ("wrapper", 426, WRAPPER_LABEL, self.wrapper_var),
                ("multicore", 456, MULTICORE_LABEL, self.multicore_var)):
            self._add(name, W.TickBox(self.canvas, x, self.px(y), label, var,
                                      size=self.px(16)))
        self._text(x, self.px(470), MULTICORE_NOTE, 12, anchor="nw",
                   width=self.px(820), weight="normal")
        # On the art's last lead-in rule, as on the main screen.
        self._row("BACK", self.art(MENU_X[0]),
                  self.art(MENU_RULES[-1] - ABOVE_RULE),
                  self.art(MENU_X[1] - MENU_X[0]), self.show_main, rule=False)
        self._footer()
        self._sync_scaling()
        self._focus_first("resolution")

    def _sync_scaling(self):
        w = self.named.get("scaling") if self.screen == "options" else None
        if w is not None:
            w.set_enabled(self.wrapper_var.get())

    def show_installing(self, what):
        self._clear()
        self.screen = "installing"
        self.what = what
        self.art_index = 0
        self._art_item = self._backdrop(gui_art.LOADING[0])
        bx, by, bw, bh = LOADBAR
        self._bar = W.Bar(self.canvas, self.art(bx), self.art(by),
                          self.art(bw), self.art(bh), frame=False)
        self._widgets.append(self._bar)
        self.step_shadow, self.step_id = W.shadow_text(
            self.canvas, self.width // 2, self.art(by) - self.px(18),
            "Installing the remaster mod…" if what == "Install"
            else "Uninstalling the mod…",
            self.px(16), anchor="center")
        self._row("details", self.width // 2 - self.px(65),
                  self.art(by + bh) + self.px(24), self.px(130),
                  self.toggle_details, label="Details (F1)", size=12,
                  rule=False)

    def _progress(self, i, n, label):
        if self.screen != "installing":
            self.show_installing(self.what)
        k = min(len(gui_art.LOADING) - 1, (i * len(gui_art.LOADING)) // max(n, 1))
        if k != self.art_index:
            self.art_index = k
            self.canvas.delete("backdrop")
            item = self._backdrop(gui_art.LOADING[k])
            self.canvas.tag_lower(item)
        self._bar.set(i, n)
        for item in (self.step_shadow, self.step_id):
            self.canvas.itemconfigure(item, text=f"{label}   ({i}/{n})")

    def show_done(self, what):
        self._clear()
        self.screen = "done"
        self.what = what
        if what == "Install":
            self._backdrop(gui_art.DONE)
            x, w = self.px(790), self.px(300)
            self._text(x, self.px(392), "The remaster mod is installed.", 24,
                       anchor="w", width=w)
            self._row("PLAY BEACH LIFE", x, self.px(448), w, self.play)
            self._row("CLOSE", x, self.px(494), w, self.on_close)
            self._focus_first("PLAY BEACH LIFE")
        else:
            self._backdrop(gui_art.MAIN)
            x0, x1 = self.art(MENU_X[0]), self.art(MENU_X[1])
            self._text(x0, self.art(MENU_RULES[0] - ABOVE_RULE),
                       "The mod is uninstalled. Your game is as it was.", 17,
                       width=x1 - x0)
            self._row("BACK", x0, self.art(MENU_RULES[1] - ABOVE_RULE),
                      x1 - x0, self.back, rule=False)
            self._row("QUIT", x0, self.art(MENU_RULES[2] - ABOVE_RULE),
                      x1 - x0, self.on_close, rule=False)
            self._focus_first("BACK")
        self._footer()

    def show_failed(self, what):
        self._clear()
        self.screen = "failed"
        self.what = what
        self._backdrop(gui_art.LOADING[self.art_index])
        x, w = self.px(48), self.px(440)
        self._text(x, self.px(440), FAILED.get(what, f"{what} failed."), 18,
                   fill=W.RED, anchor="w", width=w)
        self._row("BACK", x, self.px(500), self.px(300), self.back)
        self._footer()
        self._focus_first("BACK")
        self.toggle_details()

    # --- the log --------------------------------------------------------------

    def toggle_details(self):
        if self.details_open:
            self.canvas.delete("details")
            for w in self._widgets:
                if hasattr(w, "covered"):
                    w.covered = False
            self._panel = self.log_text_id = None
            copy = self.named.pop("COPY LOG", None)
            if copy is not None:
                if copy in self.focusables:
                    if self.focused is copy:
                        self._set_focus(None)
                    idx = self.focusables.index(copy)
                    self.focusables.remove(copy)
                    if self.focus_index is not None and self.focus_index > idx:
                        self.focus_index -= 1
                self._widgets.remove(copy)
                copy.destroy()
            self.details_open = False
            return
        x0, y0 = self.width // 2 + self.px(10), self.px(20)
        x1, y1 = self.width - self.px(20), self.height - self.px(56)
        self._panel = (x0, y0, x1, y1)
        # See-through: the backdrop under the panel, darkened, as its fill.
        art = self._art_img if self._art_img is not None else gui_art.gradient(
            (self.width, self.height))
        glass = gui_art.dimmed(art.crop((x0, y0, x1, y1)), 0.78)
        self._photos["details"] = ImageTk.PhotoImage(glass, master=self.root)
        self.canvas.create_image(x0, y0, anchor="nw",
                                 image=self._photos["details"],
                                 tags=("details",))
        self.canvas.create_rectangle(x0, y0, x1, y1, outline=W.WHITE,
                                     tags=("details",))
        pad = self.px(12)
        self.log_text_id = self.canvas.create_text(
            x0 + pad, y0 + pad, anchor="nw", width=x1 - x0 - 2 * pad,
            font=self.log_font, fill="#eaf6ff", text="", tags=("details",))
        # What the panel hides is out of reach until it closes.
        for w in self._widgets:
            if hasattr(w, "covered"):
                bx0, by0, bx1, by1 = w.box
                w.covered = bx1 > x0 and bx0 < x1 and by1 > y0 and by0 < y1
        self._row("COPY LOG", x0 + pad, y1 - self.px(24), self.px(140),
                  self.copy_log, size=13, rule=False)
        self.details_open = True
        self.log_scroll = 0
        self._render_log()
        if self.focused is None or self.focused.covered:
            self._set_focus(self.named["COPY LOG"])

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
        x0, y0, x1, y1 = self._panel
        return y1 - y0 - 2 * self.px(12) - self.px(34)

    def scroll_log(self, lines):
        """Positive goes back in time. Clamped so the furthest back still
        fills the panel from the first line."""
        if self._panel is None:
            return
        page = max(1, self._log_room() // max(1, self.log_font.metrics("linespace")))
        top = max(0, len(self.log_lines) - page)
        self.log_scroll = max(0, min(top, self.log_scroll + lines))
        self._render_log()

    def _wheel(self, e):
        if self._panel is None:
            return
        x0, y0, x1, y1 = self._panel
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
            self.show_done(what)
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
            self._refresh_main()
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
        self._refresh_main()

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
                "This removes the remaster mod and puts the game back "
                "exactly as it was before the mod was installed.\n\n"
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
    root = tk.Tk()
    InstallerWindow(root, initial_dir)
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
