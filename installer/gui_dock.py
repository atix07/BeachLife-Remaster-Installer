"""The dock, the pills and the folder's state, for `gui.LauncherWindow`.

The frosted dock along the bottom (status on the left, one main button on the
right), the three pills, and the state machine behind them: the worker-thread
checks (`launcher_state.classify` / `check_disc`), what each View shows in the
dock, and the focus re-check when the window comes back to the front.
"""
import threading

from installer import launch, launcher_state
from installer import gui_widgets as W
from installer.launcher_state import Kind, View
from installer.gui_layout import (CHECKING, CHECKING_DISC, DOCK, DOCK_DETAIL_Y,
    CHECK_AGAIN, DOCK_PAD_LEFT, DOCK_PAD_RIGHT, DOCK_TITLE_Y, DOTS,
    HOW_TO_INSTALL, MAIN_H, MAIN_LABELS, MAIN_MIN_W, MAIN_PAD_X, MAIN_RADIUS,
    NEEDS_GAMESCOPE, NO_GAME_DETAIL, PILLS, PILL_PANEL, STARTING_BAR_H,
    RECHECK_EVERY, REMASTERED, SCREEN_UNKNOWN, SIZE, STARTING_BAR_Y, _fit,
    _fit_clause, _fit_end)


class DockMixin:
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
        if self.playing and self._linux():
            self._draw_starting_bar()

    def _draw_starting_bar(self):
        """PLAY's long first start (Wine makes its prefix, minutes the first
        time): an indeterminate bar under the title."""
        left = self.px(DOCK[0] + DOCK_PAD_LEFT)
        right = self.px(DOCK[2] - DOCK_PAD_RIGHT)
        self.bar = W.Bar(self.canvas, left, self.px(STARTING_BAR_Y),
                         right - left, self.px(STARTING_BAR_H))
        self._widgets.append(self.bar)
        self.bar.start_moving()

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
        if self._linux():
            probe = self.wine_probe          # one lookup per window
            work = lambda: launcher_state.classify(     # noqa: E731
                game, wine_probe=probe)
        else:
            work = lambda: launcher_state.classify(game)    # noqa: E731
        self._check("folder", work, game=game, log=log)

    def check_again(self):
        """"Check again" (no Wine found): look for Wine afresh."""
        self.wine_probe.forget()
        self.refresh()

    def _check(self, kind, work, game=None, log=False):
        """Run `work` (a View) on the worker; the answer is posted to the
        queue as ("view", ...) and only the latest of each kind is shown."""
        self._tokens[kind] += 1
        token = self._tokens[kind]
        self._checking.add(kind)
        self._pending += 1

        def run():
            try:
                view = work()
            except Exception as exc:                   # noqa: BLE001
                view = View(Kind.REFUSED, f"Could not check this: {exc}", "",
                            "choose-folder")
            self.messages.put(("view", (kind, token, view, log)))

        threading.Thread(target=run, daemon=True).start()

    def _on_view(self, kind, token, view, log):
        self._pending = max(0, self._pending - 1)
        if token != self._tokens[kind]:
            return                       # an older check, overtaken
        self._checking.discard(kind)
        self._log_facts(view)
        if kind == "folder":
            self.view, self.report = view, view.report
            self.can_restore = view.can_restore
            if view.made is not None:
                # A remastered game: Options start from what it was made
                # with (after an Apply, that is what was applied).
                self._preselect_made(view.made)
                self._shortcut_on_start()
            self._log_advice(kind, view)
            if log:
                for message in ((view.report.messages if view.report
                                 is not None else []) + list(view.log)):
                    self._append_log(message)
        else:
            self.disc_view = view
            # The disc tile's language starts on the one the check took with
            # no choice: the system's display language when the disc has it,
            # else the disc's first in the game's order.
            languages = view.facts.get("languages") or []
            language = view.facts.get("language", "")
            self.disc_language_var.set(
                language if language in languages
                else (languages[0] if languages else ""))
            self._log_advice(kind, view)
            if log:
                for message in view.log:
                    self._append_log(message)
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

    @staticmethod
    def _gamescope_advice(v):
        """Linux: the gamescope advice (`launch.gamescope_advice`, with the
        install commands) for a View on a screen under 1920x1080 with no
        gamescope: before an install (ORIGINAL, DISC_READY; never refused
        for it) and after one (BLOCKED "small-screen"). Decided from
        `View.facts` alone (read on the worker); None elsewhere."""
        if v is None or v.facts.get("gamescope"):
            return None
        small = (v.kind in (Kind.ORIGINAL, Kind.DISC_READY)
                 or (v.kind is Kind.BLOCKED and v.blocked is not None
                     and v.blocked.code == "small-screen"))
        return launch.gamescope_advice(v.facts.get("screen")) if small else None

    def _show_details(self):
        """Open Details (the advice links): never closes them."""
        if not self.details_open:
            self.toggle_details()

    def _log_facts(self, view):
        """Linux: an unknown screen (PLAY is allowed), or facts that could
        not be read, once per window in Details."""
        lines = []
        if self._linux() and "screen" in view.facts and not view.facts["screen"]:
            lines.append(SCREEN_UNKNOWN)
        if view.facts.get("facts_error"):
            lines.append(view.facts["facts_error"])
        for line in lines:
            if line not in self._logged_once:
                self._logged_once.add(line)
                self._append_log(line)

    def _log_advice(self, kind, view):
        """The gamescope advice into Details once per change of the
        `kind` ("folder" or "disc") check's advice."""
        advice = self._gamescope_advice(view)
        if advice != self._advice_logged.get(kind):
            self._advice_logged[kind] = advice
            if advice:
                self._append_log(advice)

    def _state_dock(self, v):
        """(dock state, main button, link) for View `v` itself."""
        game = self._game()
        if v is None or self.source in self._checking:
            if self.source == "disc":
                return ((CHECKING_DISC, self.disc_path or "", "grey"), None,
                        None)
            return (CHECKING, game, "grey"), None, None
        dot = DOTS.get(v.kind, "amber")
        advice = None
        if self._gamescope_advice(v):
            advice = (HOW_TO_INSTALL if v.kind is Kind.BLOCKED
                      else NEEDS_GAMESCOPE, self._show_details)
        if self.source == "disc":
            detail = v.detail or self.disc_path or ""
            live = v.kind is Kind.DISC_READY
            return ((v.title, detail, dot),
                    ("INSTALL", lambda: self.run("install-disc"), live),
                    advice)
        detail = v.detail or (NO_GAME_DETAIL if v.kind is Kind.NO_GAME
                              else game)
        link = advice
        if v.kind is Kind.OUTDATED and v.made is not None:
            link = (f"Play {v.made.version}", self.play)
        elif v.action == "get-wine":
            link = (CHECK_AGAIN, self.check_again)
        if v.action not in MAIN_LABELS:
            label = "PLAY" if v.made is not None else "INSTALL"
            return (v.title, detail, dot), (label, None, False), link
        run = {"install-remaster": lambda: self.run("install"),
               "install": lambda: self.run("install-disc"),
               "play": self.play, "update": lambda: self.run("update"),
               "choose-folder": self.browse,
               "restart-elevated": self.restart_elevated,
               "get-wine": lambda: self.run("get-wine"),
               "install-here": lambda: self.run("repair")}[v.action]
        return (v.title, detail, dot), (MAIN_LABELS[v.action], run, True), link
