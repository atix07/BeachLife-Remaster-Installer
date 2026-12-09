"""The first-start screen, for `gui.LauncherWindow`: the name chip, the two
tiles ("The game is installed", "Install from a disc image") and every way
of choosing a folder, a disc image or a target.
"""
import dataclasses
import os
from pathlib import Path
from tkinter import filedialog

from installer import cli, gui_art, launcher_state, platforms, preflight
from installer import gui_widgets as W
from installer.launcher_state import Kind
from installer.gui_layout import (CHANGE_TARGET, CHIP_GAP, CHIP_H, CHIP_MARK,
    CHIP_PAD_L, CHIP_PAD_R, CHIP_SUB, CHIP_TITLE, CHIP_X, CHIP_Y, CHOOSE_DISC,
    CHOOSE_FOLDER, CHOOSE_OTHER_FOLDER, DISC_COPY, DISC_LANGUAGE, DISC_TITLE,
    FOLDER_TITLE,
    FOUND_IT, LIKELY_DIRS, NOT_FOUND, NO_EXE, OTHER_DISC, SIZE, TILES,
    TILE_BODY_Y, TILE_BUTTON_GAP, TILE_BUTTON_H, TILE_ICON, TILE_ICON_X,
    TILE_LINE, TILE_LINK_H, TILE_OK, TILE_PAD_X, TILE_PAD_Y, TILE_RADIUS,
    TILE_RING, TILE_TEXT, TILE_TITLE_Y, TILE_WARN, USE_DRIVE, _fit, _fit_lines,
    _is_dir, _wrap)


class TilesMixin:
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
        message, fill = self._folder_message(v)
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
        used = len(path) + self._paragraph(0, len(path), message, tag,
                                           fill=fill)
        # preflight's warnings (low disk space, Program Files, a localised
        # edition), in amber, while there is room; all of them are in
        # Details too.
        _, y0, _, bottom = self._tile_inner(0)
        room = int((bottom - (y0 + TILE_BODY_Y)) // TILE_LINE)
        for advice in (v.report.advisories if v.report is not None else []):
            if used >= room:
                break
            if advice != message:
                used += self._paragraph(0, used, advice, tag, fill=TILE_WARN)
        self._tile_button(0, CHOOSE_OTHER_FOLDER, self.browse, "folder-choose")

    def _folder_message(self, v):
        """(the folder tile's line, its colour). A run refused on this
        folder (`note`: the runner's reason, such as the official patch's
        download failing) in amber, whole: the dock's title has room for its
        first clause only. Else, for a v1.0 copy the launcher can install,
        the notice (internet is needed; it says the copy is v1.0, so it
        stands for the state's line). Else preflight's line for the state
        (its refusal when it refused, not the first message: that is
        "original and unmodified" even then; a v1.0 copy in a folder that
        cannot be written keeps its refusal and the advice, fix round 1)."""
        if self.note is not None and self.source == "folder":
            return self.note.title, TILE_WARN
        r = v.report
        if r is not None and r.ok and r.needs_update:
            return preflight.V10_NOTICE, TILE_TEXT
        return (r.reason if r is not None else "") or v.title, TILE_TEXT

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
            languages = facts.get("languages") or []
            if len(languages) > 1:
                # the language group the unpack takes (a European disc)
                _, y0, _, _ = self._tile_inner(1)
                y = y0 + TILE_BODY_Y + TILE_LINE * 2.5 + 4
                self._add("disc-language", W.Cycler(
                    self.canvas, self.px(left), self.px(y), DISC_LANGUAGE,
                    self.disc_language_var, languages,
                    size=self.px(SIZE["tile_body"]), width=width))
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

    # --- choosing: the game folder, the disc image, the disc's target -----------

    def _start_dir(self, windows_start, *choices):
        """Where a dialog opens: on Windows `windows_start` (None: the
        dialog's own default), as ever; on Linux the nearest existing folder
        at or above the first of `choices` given (the current choice, then
        the default target), else the home folder (the launcher's own
        folder, where a dialog opens by default, is no place to look)."""
        if not self._linux():
            return windows_start
        for choice in choices:
            if choice:
                path = Path(choice)
                for folder in (path, *path.parents):
                    if _is_dir(folder):
                        return str(folder)
        return str(Path.home())

    def browse(self):
        """The game folder chooser (the left tile, CHOOSE ANOTHER FOLDER)."""
        start = self._game() or next(
            (d for d in LIKELY_DIRS if _is_dir(d)), "")
        chosen = filedialog.askdirectory(
            parent=self.root, title="Where is Beach Life installed?",
            initialdir=self._start_dir(
                start or None, self._game(),
                platforms.current().default_game_dir()))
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

    def browse_disc(self):
        """The disc image chooser (the right tile)."""
        start = str(Path(self.disc_path).parent) if self.disc_path else ""
        chosen = filedialog.askopenfilename(
            parent=self.root, title="Choose your Beach Life disc image",
            initialdir=self._start_dir(start or None, start),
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
        # a disc is checked once per choice, so its lines are logged
        self._check("disc",
                    lambda: launcher_state.check_disc(disc, target, payload),
                    log=True)
        self._show_state()

    def browse_drive(self):
        """"…or the disc drive": a drive, or a folder holding the disc's
        files, checked as the disc is."""
        chosen = filedialog.askdirectory(
            parent=self.root, title="Choose the Beach Life disc drive or "
                                    "a folder with the disc's files",
            initialdir=self._start_dir(None, self.disc_path))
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
            initialdir=self._start_dir(
                self.disc_target or None, self.disc_target,
                platforms.current().default_game_dir()))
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
