"""Screenshots of the launcher window, one per state, for the owner's review
against the mockups (docs/superpowers/specs/2026-12-07-launcher-mockups/).

    python tools/launcher_shots.py --out E:/BeachLife-launcher-screenshots

Run from installer/. It opens the real `gui.LauncherWindow` once per state,
and every text on screen is the product's own: the states come from the real
`launcher_state.classify` and `preflight` on game folders built for the shot
in a temp folder from the pristine exe (`BeachLife-backup.exe` beside
installer/), the disc tile from the real `check_disc` (only the disc reading
is stood in: there is no disc image), the busy dock from the real install
plan's labels, and the failed update from the real `runner.install` with
one step made to fail. Shot 9 is the real unwritable folder: the folder
under "Program Files (x86)" with the write probe (`preflight.writable`)
denied.
Shots 10 to 12 are the every-copy states: a European disc of five languages
(the stand-in recognition reports the real disc's title, languages and
protection; the language is preselected by this PC's display language), a
v1.0 copy (the real preflight on a Polish folder whose exe is no v1.1
build, a SecuROM-wrapped stand-in made the pinned old exe of the official
patch, and whose text has no version-badge key), and
Options over a remaster made in five languages, set to Polish.

The window shows the paths a player would see (FOUND, GAME) in place of the
temp folders; nothing reads or writes a real game folder, the Start menu or
the real launcher settings (the data folder is a temp folder too). The
window is laid out at `--scale` (1.0: the mockups' 1120x630), and each state
is saved as OUT/<n>-<state>.png, grabbed from the screen over the window's
canvas with PIL.ImageGrab, so keep the window unobstructed while it runs.
The keyboard focus is cleared before each grab, as the mockups show none.

`--only NAME` (repeatable) grabs only those states; `--list` names them.
"""
import hashlib
import argparse
import dataclasses
import random
import shutil
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import tkinter as tk                                             # noqa: E402

from PIL import ImageGrab                                        # noqa: E402

from installer import (cli, disc, editions, gui, launcher_state,  # noqa: E402
                       manifest, preflight, runner, steps)

FOUND = r"C:\Program Files (x86)\Eidos Interactive\Beach Life"
GAME = r"C:\Games\Beach Life"
ISO = r"D:\Downloads\Beachlife.iso"
EURO_ISO = r"D:\Downloads\Beachlife_PL.iso"
VERSION = steps.REMASTER_VERSION
PRISTINE = ROOT.parent / "BeachLife-backup.exe"

STATES = ("first-start-nothing", "first-start-found", "disc-chosen",
          "installing", "options-over-ready", "ready", "outdated",
          "failed-update", "refused-restart-admin", "disc-languages",
          "first-start-v10", "options-language")
# The busy shot: this step of the real plan, about a minute left (mockup 3).
INSTALLING_AT = 41
# The failed shot: the real plan, failing at this step.
FAIL_AT = 14
# The European disc (shot 10) and the remaster made in its languages (12).
EUROPEAN = ["French", "Italian", "German", "Spanish", "Polish"]
EURO_TITLE = "Beach Life, European disc, version 1.0"


# --- stand-ins, undone after each shot ---------------------------------------

class Patches:
    """setattr with undo, so each state starts from the real modules."""

    def __init__(self):
        self._undo = []

    def set(self, obj, name, value):
        self._undo.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def undo(self):
        while self._undo:
            obj, name, value = self._undo.pop()
            setattr(obj, name, value)


def _platform(found, data):
    from installer.platforms import windows
    real = gui.platforms.current()
    fake = types.SimpleNamespace(**{n: getattr(real, n) for n in real.INTERFACE})
    fake.NAME = "windows"      # the shots are the Windows window's, on any system
    fake.unwritable_advice = windows.unwritable_advice
    fake.find_game = lambda: Path(found) if found else None
    fake.data_dir = lambda: data
    fake.config_dir = lambda: data     # never the developer's launcher.json
    fake.default_game_dir = lambda: Path(GAME)
    fake.ensure_shortcut = lambda target, **kw: None
    fake.restart_elevated = lambda argv, cwd=None: False
    fake.open_folder = lambda path, popen=None: None
    return fake


# --- real game folders ------------------------------------------------------------

def make_game(root, display):
    """A folder preflight accepts (the pristine exe, the data it checks),
    at `root` plus the display path without its drive, so a folder shown
    under Program Files is one there too (preflight's advisory)."""
    if not PRISTINE.is_file():
        raise SystemExit(f"needs {PRISTINE} to build the shots' game folders")
    game = Path(root) / display.split(":", 1)[-1].lstrip("\\/")
    for sub in ("Screens", "Fonts", "Sprites", "Script/GUI"):
        (game / "Data" / sub).mkdir(parents=True, exist_ok=True)
    (game / "Data" / "text_uk.ble").write_bytes(b"text")
    (game / "Data" / "Sprites" / "BLSprite.hdr").write_bytes(b"hdr")
    (game / "Data" / "Sprites" / "BLSprite.dat").write_bytes(b"dat")
    shutil.copy2(PRISTINE, game / preflight.EXE_NAME)
    (game / "BeachLife.ini").write_bytes(
        b"[Video]\r\nResWidth=1920\r\nResHeight=1080\r\n")
    return game


def wrapped_exe(size=4096):
    """A stand-in exe that is no v1.1 build and has SecuROM's sections
    (`protection.SECUROM_SECTIONS`), as a European v1.0 exe has: the header
    of a PE with .text, .cms_t and .cms_d, zero-padded."""
    names = (".text", ".cms_t", ".cms_d")
    pe = 0x80
    head = bytearray(pe)
    head[0:2] = b"MZ"
    head[0x3C:0x40] = pe.to_bytes(4, "little")
    head += b"PE\0\0"
    head += (0x14C).to_bytes(2, "little") + len(names).to_bytes(2, "little")
    head += bytes(12) + (0xE0).to_bytes(2, "little") + (0x102).to_bytes(2, "little")
    head += bytes(0xE0)
    for name in names:
        head += name.encode("latin-1").ljust(40, b"\0")
    return bytes(head) + bytes(size - len(head))


def make_v10(root, display):
    """A v1.0 copy as preflight sees one: `make_game`'s folder set to Polish
    (an English v1.0 is refused: no official patch the launcher uses takes
    it), with an exe that is no v1.1 build (wrapped, so the copy is
    protected too) and a text file without v1.1's version-badge key. The
    exe is a stand-in, so `accept_stand_in_v10` makes it the pinned one."""
    game = make_game(root, display)
    (game / preflight.EXE_NAME).write_bytes(wrapped_exe())
    (game / "Data" / "text_uk.ble").unlink()
    (game / "Data" / editions.by_name("Polish").text).write_bytes(b"text")
    with open(game / "BeachLife.ini", "ab") as ini:
        ini.write(b"[Language]\r\nLanguage=5\r\n")
    return game


def accept_stand_in_v10(p):
    """The pinned Polish patch's old exe made the stand-in `wrapped_exe()`
    (its patch checksum and size), so the real preflight takes `make_v10`'s
    folder as the v1.0 copy that patch updates."""
    from installer import patch_fetch, v11patch
    exe = wrapped_exe()
    real = patch_fetch.load_pinned

    def load(path=None):
        pinned = dict(real(path))
        pinned[preflight.PATCH_PL] = dataclasses.replace(
            pinned[preflight.PATCH_PL],
            old_exe=(v11patch.checksum(exe), len(exe)))
        return pinned
    p.set(patch_fetch, "load_pinned", load)


def remaster(game, payload, version=VERSION):
    """The real runner's install with the plan emptied: the backup, the
    pristine copy and the manifest a remastered folder has."""
    p = Patches()
    p.set(steps, "build", lambda *a, **k: [])
    p.set(runner, "_clear_radar_cache", lambda *a: None)
    try:
        if not runner.install(game, payload, steps.Options(), lambda m: None,
                              lambda *a: None):
            raise RuntimeError(f"could not prepare {game}")
    finally:
        p.undo()
    # the emptied plan puts no loader in: stand in the files the record names
    (game / "ijl15.dll").write_bytes(b"loader")
    (game / "ijl15_game.dll").write_bytes(b"jpeg")
    (game / "BeachLifeRemaster.blp").write_bytes(b"patch")
    made = manifest.read(game)
    made.loader = hashlib.sha256(b"loader").hexdigest()
    made.version = version
    manifest.write(game, made)
    return made


def in_languages(game, languages, edition):
    """The folder's manifest as an install of `languages` writes it,
    `edition` the current one (Options -> Language offers them)."""
    made = manifest.read(game)
    made.languages, made.edition = list(languages), edition
    made.options = {**made.options, "language": edition}
    manifest.write(game, made)


def real_plan(game, payload):
    """The labels of the real install plan for this folder."""
    return [s.label for s in steps.build(game, payload, steps.Options(),
                                         edition=editions.ENGLISH)]


def shown(view, game, display):
    """`view` as the window shows it for the folder at `display`."""
    if view.detail and str(game) in view.detail:
        view = dataclasses.replace(
            view, detail=view.detail.replace(str(game), display))
    return view


class BusyRunner:
    """runner.install for the busy shot: once `go` is set (the run's clock
    started), the real plan's labels up to INSTALLING_AT, then it waits on
    the gate."""

    def __init__(self, labels):
        self.labels = labels
        self.go, self.gate = threading.Event(), threading.Event()

    def install(self, game, payload, options, log, progress, on_refused=None,
                pick_patch=None, on_updated=None):
        self.go.wait(60)
        for i, label in enumerate(self.labels[:INSTALLING_AT], 1):
            log(f"[{i}/{len(self.labels)}] {label}")
            progress(i, len(self.labels), label)
        self.gate.wait(60)
        return True


def failing_install(game, display, labels):
    """The real runner.install on the shot's folder, its plan the real
    labels with step FAIL_AT failing as a tool does (run_tool's words)."""
    real = runner.install

    def fail():
        raise RuntimeError("make_islands.py returned 1")

    def plan(*a, **k):
        return [steps.Step(label, fail if i == FAIL_AT else (lambda: None))
                for i, label in enumerate(labels, 1)]

    def install(_game, payload, options, log, progress, on_refused=None,
                pick_patch=None, on_updated=None):
        p = Patches()
        p.set(steps, "build", plan)
        p.set(runner, "_clear_radar_cache", lambda *a: None)
        try:
            return real(game, payload, options,
                        lambda m: log(m.replace(str(game), display)),
                        progress, on_refused=on_refused)
        finally:
            p.undo()
    return install


# --- one state ---------------------------------------------------------------------

class Shot:
    """One window, a Toplevel of the run's one Tk (a second Tk in a process
    can fail on Windows)."""

    def __init__(self, master):
        self.master = master
        self.root = self.win = None
        self.now = [0.0]

    def open(self):
        self.root = tk.Toplevel(self.master)
        self.win = gui.LauncherWindow(self.root, "", rng=random.Random(3),
                                      clock=lambda: self.now[0])
        self.pump(lambda: not self.win.refreshing)
        return self.win

    def pump(self, until, timeout=20.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            self.win.process_messages()
            if until():
                return True
            time.sleep(0.02)
        raise RuntimeError("the window did not reach the state in time")

    def grab(self, path):
        win, root = self.win, self.root
        win._set_focus(None)                           # noqa: SLF001
        root.attributes("-topmost", True)
        root.lift()
        for _ in range(20):
            root.update()
            time.sleep(0.05)
        x, y = win.canvas.winfo_rootx(), win.canvas.winfo_rooty()
        img = ImageGrab.grab(bbox=(x, y, x + win.width, y + win.height),
                             all_screens=True)
        img.save(path)
        return img.size

    def close(self):
        if self.win is not None:
            self.win.busy = self.win.playing = False
            self.win.on_close()


class _Disc:
    """A disc source that is never read (the recognition is stood in)."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def take(name, out_path, scale, master):
    p = Patches()
    work = Path(tempfile.mkdtemp(prefix="blr-shots-"))
    data = work / "data"
    payload = cli.default_payload_dir()
    display = {"first-start-nothing": None, "disc-chosen": None,
               "disc-languages": None}.get(name, FOUND)
    if name in ("options-over-ready", "ready", "outdated", "failed-update",
                "options-language"):
        display = GAME
    busy = None
    shot = Shot(master)
    try:
        build = make_v10 if name == "first-start-v10" else make_game
        if name == "first-start-v10":
            accept_stand_in_v10(p)
        game = build(work / "games", display) if display else None
        if name in ("options-over-ready", "ready", "options-language"):
            remaster(game, payload)
        if name == "options-language":
            in_languages(game, EUROPEAN, "Polish")
        elif name in ("outdated", "failed-update"):
            remaster(game, payload, version="1.1")
        if name == "refused-restart-admin":
            p.set(preflight, "writable", lambda folder: False)
        real_classify = launcher_state.classify
        p.set(gui.platforms, "current",
              lambda fake=_platform(display, data): fake)
        p.set(gui.launcher_state, "classify",
              lambda g: shown(real_classify(game), game, display)
              if g and game else real_classify(None))
        # the disc: the real check against the payload's manifest; only
        # the image itself is stood in
        p.set(launcher_state.disc, "open_source", lambda path: _Disc())
        if name == "disc-languages":
            p.set(launcher_state.disc, "recognise",
                  lambda source, known: disc.DiscReport(
                      True, [EURO_TITLE, "Its languages: "
                             + ", ".join(EUROPEAN) + ".",
                             preflight.V10_NOTICE,
                             preflight.PROTECTED_ADVISORY],
                      layout=disc.EURO, version="1.0",
                      languages=list(EUROPEAN), protected=True,
                      files={n: known for n in EUROPEAN}))
        else:
            p.set(launcher_state.disc, "recognise",
                  lambda source, known: disc.DiscReport(
                      True, [known.title], layout=disc.UK, version="1.1",
                      languages=["English"], files={"English": known}))
        p.set(gui, "_is_dir", lambda path: bool(path))
        p.set(gui, "_scale_for", lambda root, area: scale)
        if name == "installing":
            busy = BusyRunner(real_plan(game, payload))
            p.set(runner, "install", busy.install)
        elif name == "failed-update":
            p.set(runner, "install",
                  failing_install(game, display, real_plan(game, payload)))
        # the run's real pre-check, on the shot's folder (the window passes
        # the path it shows)
        real_check = launcher_state.check_run
        p.set(gui.launcher_state, "check_run",
              lambda kind, g, target=None: real_check(kind, game,
                                                      target=target))
        win = shot.open()
        if name in ("disc-chosen", "disc-languages"):
            win.set_disc(EURO_ISO if name == "disc-languages" else ISO)
            shot.pump(lambda: not win.refreshing)
        elif name == "installing":
            win.named["main"].invoke()
            shot.pump(lambda: win.busy)       # the run's clock starts at 0
            shot.now[0] = 440.0               # the pace: about a minute left
            busy.go.set()
            shot.pump(lambda: win.step_count_id is not None and
                      f"step {INSTALLING_AT} " in
                      win.canvas.itemcget(win.step_count_id, "text"))
        elif name == "failed-update":
            win.named["main"].invoke()
            shot.pump(lambda: win.screen == "failed")
        elif name in ("options-over-ready", "options-language"):
            win.show_panel("options")
        size = shot.grab(out_path)
    finally:
        if busy is not None:
            busy.go.set()
            busy.gate.set()
        shot.close()
        p.undo()
        shutil.rmtree(work, ignore_errors=True)
    return size


def main(argv=None, master=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, help="the folder for the PNGs")
    ap.add_argument("--scale", type=float, default=1.0,
                    help="the layout scale (1.0 = 1120x630, the mockups')")
    ap.add_argument("--only", action="append", choices=STATES,
                    help="grab only this state (repeatable)")
    ap.add_argument("--list", action="store_true", help="name the states")
    args = ap.parse_args(argv)
    if args.list:
        for n, name in enumerate(STATES, 1):
            print(f"{n}-{name}")
        return 0
    if args.out is None:
        ap.error("--out is required")
    args.out.mkdir(parents=True, exist_ok=True)
    own = master is None
    if own:
        gui._dpi_aware()                               # noqa: SLF001
        gui._family()                                  # noqa: SLF001
        master = tk.Tk()
        master.withdraw()
    try:
        for n, name in enumerate(STATES, 1):
            if args.only and name not in args.only:
                continue
            path = args.out / f"{n}-{name}.png"
            size = take(name, path, args.scale, master)
            print(f"{path}  {size[0]}x{size[1]}")
    finally:
        if own:
            master.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
