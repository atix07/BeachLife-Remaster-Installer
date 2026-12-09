"""The frosted panels, for `gui.LauncherWindow`: Options (and its
pre-selection from the manifest or the live INI), Game files and About.
"""
import sys
from pathlib import Path

from installer import editions, platforms, steps
from installer import gui_widgets as W
from installer.gui_layout import (ABOUT_LINE, ACTS_GAP, ADD_MENU_ROW, ADVANCED,
    APPLY_UNWRITABLE, CONTROLS_LABEL, CURSORS_LABEL, FILE_ROWS, LANGUAGE_LABEL,
    LICENCES, LICENCES_TITLE, MENU_ADDED, MENU_REMOVED, MENU_ROW,
    MULTICORE_LABEL, NO_MENU_ENTRY, OPTIONS_NOTE, OPTIONS_NOTE_ROOM, PANEL,
    PANELS, PANEL_PAD_X, PANEL_PAD_Y, PANEL_TITLE_H,
    PILLS, RESTART_LABEL, ROW_H, SITE_LABEL, SITE_URL, SIZE, SMALL_BUTTON_H,
    TOO_LARGE, ABOUT_LINUX, WRAPPER_LABEL, _fit, _is_dir)


class PanelsMixin:
    def show_panel(self, name):
        """Open panel `name` ("options", "files" or "about") over the right
        side; the dock and its button stay."""
        if name not in PANELS:
            raise ValueError(f"no panel {name!r}; one of {sorted(PANELS)}")
        self.panel = name
        self.apply_refused = False
        self.files_note = ""
        self._watch_resolution(name == "options")
        if name == "options":
            # DDrawCompat off is shown, not hidden under the fold (it is
            # also why Picture scaling is grey).
            self.advanced_open = not self.wrapper_var.get()
        self.show_home()

    def close_panel(self):
        self.panel = None
        self.apply_refused = False
        self.files_note = ""
        self._watch_resolution(False)
        self.show_home()

    def _watch_resolution(self, on):
        """While Options is open, a write to `res_var` (the cycler, a
        pre-selection) shows or hides "Larger than this screen"."""
        if on and self._res_trace is None:
            self._res_trace = self.res_var.trace_add(
                "write", lambda *_: self._show_too_large())
        elif not on and self._res_trace is not None:
            self.res_var.trace_remove("write", self._res_trace)
            self._res_trace = None

    def _show_too_large(self):
        """The note for the resolution chosen now; the note under it moves
        down to make room for it, or back up."""
        if self.panel != "options":
            self._watch_resolution(False)  # Options went without close_panel
            return
        c, note = self.canvas, self._too_large_id
        if note is None or not c.type(note):
            return
        large = self._slots_for_screen()[1]
        c.itemconfigure(note, state="normal" if large else "hidden")
        x = c.coords(self._options_note_id)[0]
        c.coords(self._options_note_id, x, self._options_note_y[large])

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

    def row_y(self, body, i, pitch=ROW_H):
        """The middle of panel row `i` in `body` (base px), rows `pitch`
        apart."""
        return body[1] + pitch * i + pitch / 2

    def _rule(self, body, i, pitch=ROW_H):
        y = self.px(body[1] + pitch * (i + 1))
        self.canvas.create_line(self.px(body[0]), y, self.px(body[2]), y,
                                fill=W.RULE, width=max(1, self.px(1.3)))

    def _language_choices(self):
        """Options -> Language: the languages the installed remaster was made
        in (its manifest's), in the game's order; [] before an install, and
        for a remaster of one language (nothing to switch)."""
        made = self.view.made if self._remastered() else None
        held = set(getattr(made, "languages", None) or [])
        names = [e.name for e in editions.EDITIONS if e.name in held]
        return names if len(names) > 1 else []

    def _options_body(self, body):
        """Mockup 4: Resolution, HUD size, Picture scaling (Windows), the
        Language of a remaster made in more than one, the three tick boxes,
        DDrawCompat when the Advanced fold is open, the note (or why Apply
        could not run). Rows are ROW_H apart, closer when there are so many
        that the note would reach the buttons."""
        x0, _, x1, y1 = body
        width = self.px(x1 - x0)
        size = self.px(SIZE["row"])
        windows = self._windows()
        slots, _ = self._slots_for_screen()
        rows = [("resolution", "Resolution", self.res_var, slots),
                ("hud", "HUD size", self.hud_scale_var,
                 list(steps.HUD_SCALES.values()))]
        if windows:
            rows.append(("scaling", "Picture scaling", self.display_filter_var,
                         list(steps.FILTER_LABELS.values())))
        languages = self._language_choices()
        if languages:
            rows.append(("language", LANGUAGE_LABEL, self.language_var,
                         languages))
        ticks = [("controls", CONTROLS_LABEL, self.controls_var),
                 ("cursors", CURSORS_LABEL, self.cursors_var),
                 ("multicore", MULTICORE_LABEL, self.multicore_var)]
        if windows and self.advanced_open:
            ticks.append(("wrapper", WRAPPER_LABEL, self.wrapper_var))
        n = len(rows) + len(ticks)
        skipped = len(slots) < len(steps.SLOTS)
        room = y1 - body[1] - 8 - OPTIONS_NOTE_ROOM - (20 if skipped else 0)
        pitch = min(ROW_H, int(room // n))
        for i, (name, label, var, values) in enumerate(rows):
            self._add(name, W.Cycler(self.canvas, self.px(x0),
                                     self.px(self.row_y(body, i, pitch)),
                                     label, var, values, size=size,
                                     width=width))
            self._rule(body, i, pitch)
        for j, (name, label, var) in enumerate(ticks, start=len(rows)):
            self._add(name, W.TickBox(self.canvas, self.px(x0),
                                      self.px(self.row_y(body, j, pitch)),
                                      label, var, size=size, width=width))
            self._rule(body, j, pitch)
        top = body[1] + pitch * n + 8
        # "Larger than this screen" is drawn whenever slots were skipped,
        # and shown for the slot chosen now (`_show_too_large`).
        self._too_large_id = None
        if skipped:
            self._too_large_id = self._text(x0, top, TOO_LARGE, SIZE["note"],
                                            fill=W.AMBER, anchor="nw",
                                            width=width)
        self._options_note_y = (self.px(top), self.px(top + 20))
        if self.apply_refused:
            note = f"{APPLY_UNWRITABLE} {self._unwritable_advice()}".strip()
            fill = W.RED
        else:
            note, fill = OPTIONS_NOTE, W.NOTE
        self._options_note_id = self._text(x0, top, note, SIZE["note"],
                                           fill=fill, anchor="nw", width=width)
        self._show_too_large()
        self._sync_scaling()

    def _slots_for_screen(self):
        """(the resolutions the cycler offers, whether the saved one is
        too large for the screen). On Linux, with the screen known and no
        gamescope to scale it, the slots wider or taller than the screen
        are skipped (the screen was read on the worker: `View.facts`); a
        saved one among them stays shown. Elsewhere every slot."""
        facts = self.view.facts if self.view is not None else {}
        screen = facts.get("screen")
        if not (self._linux() and screen and not facts.get("gamescope")):
            return steps.SLOTS, False
        fits = [s for s in steps.SLOTS if all(
            int(a) <= b for a, b in zip(s.split("x"), screen))]
        return fits, self.res_var.get() not in fits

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
        linux = self._linux()
        menu = ADD_MENU_ROW if self._menu_removed() else MENU_ROW
        rows = FILE_ROWS + (menu,) if linux else FILE_ROWS
        commands = {"remove entry": self.remove_menu_entry,
                    "add entry": self.add_menu_entry,
                    "repair": lambda: self.run("repair"),
                    "uninstall": lambda: self.run("uninstall"),
                    "change folder": self.browse,
                    "open folder": self.open_folder,
                    "show log": self.toggle_details}
        for i, (name, label) in enumerate(rows):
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
        if linux:
            wine = (self.view.facts.get("wine") if self.view is not None
                    else None)
            y = body[1] + ROW_H * len(rows) + 14
            if wine:
                self._text(x0, y, f"Wine {wine}", SIZE["dock_detail"],
                           fill=W.MUTED, anchor="nw")
                y += 22
            if self.files_note:
                self._text(x0, y, self.files_note, SIZE["dock_detail"],
                           fill=W.MUTED, anchor="nw")

    def remove_menu_entry(self):
        """Linux: remove the menu entry and icon the launcher wrote, and
        remember it: no start or run writes them back (`_shortcut`)."""
        try:
            removed = platforms.current().remove_shortcut()
        except Exception as exc:                       # noqa: BLE001
            self.log(f"Could not remove the menu entry: {exc}")
            removed = False
        self._set_menu_removed(True)
        self.files_note = MENU_REMOVED if removed else NO_MENU_ENTRY
        self._redraw()

    def add_menu_entry(self):
        """Linux, after Remove menu entry: write the entry again (the
        frozen build's; from source there is no launcher to point at) and
        forget the removal."""
        self._set_menu_removed(False)
        added = getattr(sys, "frozen", False) and self._shortcut()
        self.files_note = MENU_ADDED if added else ""
        self._redraw()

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
        title = f"Beach Life Remaster {steps.REMASTER_VERSION}"
        if self._linux():
            title += ABOUT_LINUX
        self._text(x0, y0 + 14, title, SIZE["row"] + 2, weight="bold")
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
            platforms.current().open_url(SITE_URL)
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
            # Options -> Language starts on the language the game is set to
            # now (the manifest's edition), when there is one to switch.
            choices = self._language_choices()
            edition = getattr(made, "edition", "")
            self.language_var.set(edition if edition in choices else "")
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
        self.language_var.set(o.language or "")
