"""The runs, for `gui.LauncherWindow`: installing over the loading screens,
the failed screen, Details and its log, the worker thread and its queue, and
every button that changes the folder or starts the game (INSTALL, Repair,
Update, Uninstall, Apply, PLAY, Restart as administrator).

The work runs on a background thread and talks back through `self.messages`;
nothing here touches a widget from that thread.
"""
import dataclasses
import os
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

from PIL import ImageTk

from installer import cli, gui_art, launch, launcher_state, platforms
from installer import runner, steps
from installer import gui_widgets as W
from installer.launcher_state import Kind
from installer.gui_layout import (BACKDROP_EVERY, BUSY_BAR_H, BUSY_BAR_Y,
    BUSY_COUNT_Y, BUSY_LABELS, BUSY_LINK_GAP, BUSY_STEP_Y, DETAILS_LINK,
    DISC_KEPT, DOCK, DOCK_PAD_LEFT, DOCK_PAD_RIGHT, ELEVATION_REFUSED, FAILED,
    FAILED_BAR_H, FAILED_BAR_Y, FAILED_DETAIL_Y, FAILED_DISC_KEPT,
    FAILED_DISC_UPDATED, FAILED_TITLE_Y, FAILED_UPDATED, FROST_BLUR, GET_WINE,
    PANEL, PANEL_PAD_X, PANEL_PAD_Y, PANEL_RADIUS, PANEL_TITLE_H, RUNS, SIZE, SMALL_BUTTON_H, START_FAILED,
    STARTING, TITLE, UNINSTALL_ASK, UNPACKING, WINE_FAILED, _eta, _headline,
    _overlaps)


class RunsMixin:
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

    def _progress(self, i, n, label, count=None):
        """A step from the runner: the label, the count with the time left,
        the bar, and every BACKDROP_EVERY steps another loading screen.
        `count` is the count's own text (the Wine download counts bytes:
        no "step i of n", no ETA, and the art stays)."""
        if self.screen != "installing":
            return                       # not a run (or a late message)
        self._step = (i, n)
        if count is None:
            block = i // BACKDROP_EVERY
            if block != self._art_block:
                self._art_block = block
                self._next_backdrop()
                self._swap_backdrop()
            count = f"step {i} of {n}"
            if i >= 3:
                count += _eta(self.clock() - self._run_t0, i, n)
        self.bar.set(i, n)
        self.canvas.itemconfigure(self.step_id, text=label)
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
        kept = kind == "install-disc" and any(
            DISC_KEPT in line for line in self.log_lines[self._run_from:])
        if kept:
            text = FAILED_DISC_UPDATED if self._run_updated else FAILED_DISC_KEPT
        elif kind == "install" and self._run_updated:
            # the update to 1.1 stays after the rollback (runner.UPDATED_KEPT)
            text = FAILED_UPDATED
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
        self._wheel_step(e, +3 if e.delta > 0 else -3)

    def _wheel_step(self, e, lines):
        """The wheel over the log's pane: `lines` (positive goes back in
        time). Windows sends <MouseWheel>, X11 buttons 4 and 5."""
        if self._panel_box is None:
            return
        x0, y0, x1, y1 = self._panel_box
        if x0 <= e.x <= x1 and y0 <= e.y <= y1:
            self.scroll_log(lines)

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
                elif kind == "pick":
                    self._ask_patch(*payload)
                elif kind == "updated":
                    self._run_updated = True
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
        if kind == "get-wine":
            self.wine_probe.forget()     # the next look finds the download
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
            # A disc of several languages: the one the tile's Cycler shows
            # (its group's BeachLife.ini sets the game's language); one
            # language: the disc's own ("").
            languages = v.facts.get("languages") or []
            language = (self.disc_language_var.get() if len(languages) > 1
                        and self.disc_language_var.get() in languages else "")

            def work(refused):
                return runner.install_from_disc(disc, target, payload, opts,
                                                self.log, self._progress_post,
                                                on_refused=refused,
                                                language=language,
                                                pick_patch=self._pick_patch,
                                                on_updated=self._updated_post)
        elif kind == "get-wine":
            if not self._linux():
                return

            def work(refused):
                try:
                    runner.get_wine(self.log, self._wine_progress_post)
                except runner.RefusedRun as exc:
                    refused(exc.refused)
                    return False
                except Exception as exc:               # noqa: BLE001
                    # wine.WineError (one sentence), or anything else; a
                    # network error already says the download failed
                    reason = str(exc)
                    if reason.lower().startswith(WINE_FAILED.lower()):
                        reason = reason[len(WINE_FAILED):]
                    self.log(f"{WINE_FAILED}{reason}")
                    return False
                return True
            self._start(work, kind)      # no folder, so no pre-check
            return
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
                                      self._progress_post, on_refused=refused,
                                      pick_patch=self._pick_patch,
                                      on_updated=self._updated_post)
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
        was made for (on Linux a "Remastered for Windows" folder takes this
        system's). A folder this launcher cannot write (the run's
        pre-check) gets the reason and, where there is one, Restart as
        administrator instead."""
        if self.busy or self.prechecking or not self._can_apply():
            return
        v = self.view
        old = dict(v.made.options or {})
        # What the game has now: a resolution picked in the game is not a
        # change to apply (the panel started from it); the language is the
        # manifest's edition when its options do not name one.
        live = self._live_resolution()
        if live:
            old["resolution"] = live
        old.setdefault("language", getattr(v.made, "edition", "") or "")
        target = old.get("target") or platforms.current().DEFAULT_TARGET
        if v.blocked is not None and v.blocked.code == "windows-copy":
            # remastered for Windows, here on Linux: Apply makes it this
            # system's (as INSTALL HERE does)
            target = platforms.current().DEFAULT_TARGET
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
        self._run_updated = False    # the runner's on_updated, this run
        self.show_installing(kind)
        frozen = bool(getattr(sys, "frozen", False))

        def wrapped():
            refusals = []
            try:
                ok = bool(work(refusals.append))
            except Exception as exc:                       # noqa: BLE001
                self.log(f"Unexpected error: {exc}")
                ok = False
            if ok and frozen and kind not in ("uninstall", "get-wine"):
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
        if self.config_dir is None:
            return
        saved = launcher_state.load_settings(self.config_dir).shortcut_target
        if saved == str(sys.executable):
            return
        threading.Thread(target=self._shortcut, daemon=True).start()

    @staticmethod
    def _logomark_file():
        """The launcher's logomark PNG for the menu entry's icon: the first
        copy over the art folders; None when there is none."""
        for d in gui_art.launcher_dirs():
            path = Path(d) / "logomark.png"
            if path.is_file():
                return path
        return None

    def _menu_removed(self):
        """Linux: the player removed the menu entry (the settings say so)."""
        if not self._linux() or self.config_dir is None:
            return False
        return (launcher_state.load_settings(self.config_dir).menu_entry
                == launcher_state.MENU_REMOVED)

    def _set_menu_removed(self, removed):
        """Remember (or forget) that the player removed the menu entry."""
        if self.config_dir is None:
            return
        try:
            s = launcher_state.load_settings(self.config_dir)
            s.menu_entry = launcher_state.MENU_REMOVED if removed else None
            launcher_state.save_settings(self.config_dir, s)
        except Exception as exc:                       # noqa: BLE001
            self.log(f"Could not save the launcher settings: {exc}")

    def _shortcut(self):
        """Worker thread, after a successful install of the frozen build (or
        on start, see `_shortcut_on_start`; Add menu entry): the Start-menu
        shortcut to this launcher, its target remembered in the settings;
        its path, else None. A menu entry the player removed (Linux) is not
        written back. Never fatal: a failure costs a line in the log."""
        if self._menu_removed():
            return None
        target = Path(sys.executable)
        try:
            link = platforms.current().ensure_shortcut(
                target, icon=self._logomark_file())
        except Exception:                              # noqa: BLE001
            link = None
        if link is None:
            try:
                reason = platforms.current().shortcut_failure()
            except Exception:                          # noqa: BLE001
                reason = None
            self.log(reason or "Could not make the Start-menu shortcut.")
            return None
        if self.config_dir is None:
            return link
        try:
            s = launcher_state.load_settings(self.config_dir)
            s.shortcut_target = str(target)
            launcher_state.save_settings(self.config_dir, s)
        except Exception as exc:                       # noqa: BLE001
            self.log(f"Could not save the launcher settings: {exc}")
        return link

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
            target=platforms.current().DEFAULT_TARGET,
            # Options -> Language, on a remaster of more than one; "" keeps
            # the language the game is set to (before an install: its INI's)
            language=(self.language_var.get()
                      if self.language_var.get() in self._language_choices()
                      else ""))

    def _progress_post(self, i, n, label):
        self.messages.put(("progress", (i, n, label)))

    def _updated_post(self):
        """Worker thread, the runner's `on_updated`: a v1.0 copy is now 1.1,
        and stays so whatever the run does next (the failed text says so)."""
        self.messages.put(("updated", None))

    def _pick_patch(self, pinned):
        """Worker thread, `runner.install`'s `pick_patch`: the official 1.1
        patch `pinned` (a patch_fetch.Pinned) could not be downloaded, so the
        player is asked for the file. The dialog opens on the Tk thread
        (`_ask_patch`, through the queue), titled with the download-failed
        sentence for this file; this thread waits for the answer: the path,
        or None. The fetcher checks the file's md5. patch_fetch is imported
        here, on the worker, never at the window's start."""
        from installer import patch_fetch
        title = patch_fetch.DOWNLOAD_FAILED.format(name=pinned.name,
                                                   size=pinned.size)
        answer, answered = [], threading.Event()
        self.messages.put(("pick", (title, answer, answered)))
        answered.wait()
        return answer[0] if answer else None

    def _ask_patch(self, title, answer, answered):
        """Tk thread: the file dialog for `_pick_patch`; the worker always
        gets an answer, also when the dialog fails."""
        try:
            chosen = filedialog.askopenfilename(
                parent=self.root, title=title,
                initialdir=self._start_dir(None),
                filetypes=[("Zip files", "*.zip"), ("All files", "*.*")])
            if chosen:
                answer.append(os.path.normpath(chosen))
        finally:
            answered.set()

    def _wine_progress_post(self, phase, done, total):
        """The Wine download's progress (`runner.get_wine`): bytes while
        downloading, then members while unpacking."""
        if phase == "download":
            mb = 1 << 20
            count = (f"{done // mb} of {-(-total // mb)} MB" if total
                     else f"{done // mb} MB")
            self.messages.put(("progress", (done, total, BUSY_LABELS[
                "get-wine"], count)))
        else:
            self.messages.put(("progress", (done, total, UNPACKING,
                                            f"{done} of {total} files")))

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
        system_wine = False
        try:
            result = launch.check(game)
            if isinstance(result, launch.Blocked):
                outcome = ("blocked", result)
            else:
                system_wine = (result.wine is not None
                               and result.wine.source == "system")
                result = launch.start(result, self.log)
                outcome = (("started" if isinstance(result, launch.Started)
                            else "stopped"), result)
        except Exception as exc:                       # noqa: BLE001
            # OSError, wine.WineError (launch.start's), or anything else:
            # the dock says it, the window stays. A system Wine that could
            # not make its prefix gets the download offered.
            outcome = ("error", (str(exc), system_wine))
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
            advice = self._download_advice() if result.system_wine else None
            self._play_note(title, "red", advice or "", get_wine=bool(advice))
        else:
            # The dock: the error's first line as a sentence; Details: all
            # of it (Wine's tail after a prefix failure).
            text, system_wine = result
            lines = text.splitlines() or [""]
            self._append_log(f"{START_FAILED}: {lines[0]}")
            for line in lines[1:]:
                self._append_log(line)
            advice = self._download_advice() if system_wine else None
            self._play_note(START_FAILED, "red", launch.sentence(lines[0]),
                            get_wine=bool(advice))
        if not self.details_open:
            self.toggle_details()

    def _download_advice(self):
        """A system Wine stopped at once, or could not make its prefix: the
        download offer in the window's words (the launcher's own Wine may
        do better); it is also kept in the log. Linux only, at the moment of
        failure, so `wine` is loaded only there."""
        try:
            advice = launch.wine_download_offer()
        except Exception:                              # noqa: BLE001
            return None
        self._append_log(advice)
        return advice

    def _play_note(self, title, dot, detail="", get_wine=False):
        """The dock says `title` and `detail` (the home dock's button and
        link stay, so PLAY can be tried again); with `get_wine` DOWNLOAD
        WINE is the main button."""
        _, self.main_spec, self.link_spec = self._dock_for(self._active())
        if get_wine:
            self.main_spec = (GET_WINE, lambda: self.run("get-wine"), True)
            self.link_spec = None
        self.dock_state = (title, detail, dot)
        self._redraw()
