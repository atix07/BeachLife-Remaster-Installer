"""Screenshots of the launcher window, one per state, for the owner's review
against the mockups (docs/superpowers/specs/2026-12-07-launcher-mockups/).

    python tools/launcher_shots.py --out E:/BeachLife-launcher-screenshots

Run from installer/. It opens the real `gui.LauncherWindow` once per state,
with stand-ins for the game search, `launcher_state.classify` /
`check_disc`, `backup.exists` and the runner, so nothing reads or writes a
game folder, the Start menu or the real launcher settings (the data folder
is a fresh temp folder). The window is laid out at `--scale` (1.0: the
mockups' 1120x630), and each state is saved as OUT/<n>-<state>.png,
grabbed from the screen over the window's canvas with PIL.ImageGrab, so
keep the window unobstructed while it runs. The keyboard focus is cleared
before each grab, as the mockups show none.

`--only NAME` (repeatable) grabs only those states; `--list` names them.
"""
import argparse
import random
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

from installer import gui, launcher_state, preflight, steps     # noqa: E402
from installer.launcher_state import Kind, View                 # noqa: E402

FOUND = r"C:\Program Files (x86)\Eidos Interactive\Beach Life"
GAME = r"C:\Games\Beach Life"
ISO = r"D:\Downloads\Beachlife.iso"
VERSION = steps.REMASTER_VERSION

MADE = {"resolution": "1920x1080", "controls": True, "cursors": True,
        "wrapper": True, "multicore": True, "hud_scale": "auto",
        "display_filter": "smooth", "target": "windows"}

STATES = ("first-start-nothing", "first-start-found", "disc-chosen",
          "installing", "options-over-ready", "ready", "outdated",
          "failed-update", "refused-restart-admin")


# --- the Views classify would give -------------------------------------------

def _made(version):
    return types.SimpleNamespace(version=version, edition="English",
                                 options=dict(MADE))


def no_game(game):
    return View(Kind.NO_GAME, "Where is your Beach Life?", "", "none")


def original(game):
    report = preflight.Report(
        state=preflight.State.FRESH, game_dir=str(game),
        messages=["Beach Life v1.1, English, original and unmodified."])
    return View(Kind.ORIGINAL, "Not remastered yet",
                "Your original files are backed up first, and one click "
                "puts them back.", "install-remaster", report=report)


def ready(game):
    return View(Kind.READY, "Ready to play",
                f"Remaster {VERSION} · Game v1.1 English · 1920x1080 · {game}",
                "play", made=_made(VERSION))


def outdated(game):
    return View(Kind.OUTDATED,
                f"Remaster 1.1 installed; this launcher has {VERSION}", "",
                "update", made=_made("1.1"))


def refused_unwritable(game):
    title = ("This folder cannot be written to, so the install would fail "
             "part way through. Close the game if it is running. "
             + gui.platforms.current().unwritable_advice())
    report = preflight.Report(state=preflight.State.NOT_WRITABLE,
                              game_dir=str(game), messages=[title])
    return View(Kind.REFUSED, title, "", "restart-elevated", report=report)


def disc_ready(disc, target, payload):
    return View(Kind.DISC_READY, "Ready to install",
                "The game is unpacked from your disc image and checked file "
                "by file, then remastered.", "install",
                facts={"disc": "Beach Life, English disc", "needs_gb": 1.2,
                       "target": str(target)})


# --- stand-ins -----------------------------------------------------------------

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
    real = gui.platforms.current()
    fake = types.SimpleNamespace(**{n: getattr(real, n) for n in real.INTERFACE})
    fake.find_game = lambda: Path(found) if found else None
    fake.data_dir = lambda: data
    fake.default_game_dir = lambda: Path(GAME)
    fake.ensure_shortcut = lambda target, **kw: None
    fake.restart_elevated = lambda argv, cwd=None: False
    fake.open_folder = lambda path, popen=None: None
    return fake


class FakeRunner:
    """runner.install: reports steps up to `stop` of `n`, then waits on the
    gate (the installing shot) or fails (the failed shot)."""

    def __init__(self, stop, n=52, label="Building the 1.25x HUD", fail=False):
        self.stop, self.n, self.label, self.fail = stop, n, label, fail
        self.gate = threading.Event()

    def install(self, game, payload, options, log, progress, on_refused=None):
        log(f"Installing the remaster into {game}")
        for i in range(1, self.stop + 1):
            progress(i, self.n, self.label if i == self.stop else f"Step {i}")
        if self.fail:
            log("Patching BeachLife.exe …")
            log("ERROR: the HUD build failed: tool exited with status 1")
            log("Rolling back: restoring the original files …")
            log("Rolled back. The game is the original again.")
            return False
        self.gate.wait(60)
        return True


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

    def pump(self, until, timeout=10.0):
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
            self.win.busy = False
            self.win.on_close()


def take(name, out_path, scale, master):
    p = Patches()
    data = Path(tempfile.mkdtemp(prefix="blr-shots-"))
    found = {"first-start-nothing": None, "disc-chosen": None}.get(name, FOUND)
    if name in ("options-over-ready", "ready", "outdated", "failed-update"):
        found = GAME
    table = {"first-start-nothing": no_game, "first-start-found": original,
             "disc-chosen": no_game, "installing": original,
             "options-over-ready": ready, "ready": ready,
             "outdated": outdated, "failed-update": outdated,
             "refused-restart-admin": refused_unwritable}
    view = table[name]
    p.set(gui.platforms, "current", lambda fake=_platform(found, data): fake)
    p.set(gui.launcher_state, "classify",
          lambda game: view(game) if game else no_game(game))
    p.set(gui.launcher_state, "check_disc", disc_ready)
    p.set(gui.launcher_state, "check_run",
          lambda kind, game_dir, target=None: None)
    p.set(gui.backup, "exists", lambda game: view in (ready, outdated))
    p.set(gui, "_is_dir", lambda path: bool(path))
    p.set(gui, "_scale_for", lambda root, area: scale)
    runner = None
    if name == "installing":
        runner = FakeRunner(41)
    elif name == "failed-update":
        runner = FakeRunner(13, label="Step 13", fail=True)
    if runner is not None:
        p.set(gui.runner, "install", runner.install)
    shot = Shot(master)
    try:
        win = shot.open()
        if name == "disc-chosen":
            win.set_disc(ISO)
            shot.pump(lambda: not win.refreshing)
        elif name == "installing":
            win.named["main"].invoke()
            shot.now[0] = 205.0                    # the ETA's pace: ~1 min left
            shot.pump(lambda: win.step_count_id is not None and "41" in
                      win.canvas.itemcget(win.step_count_id, "text"))
        elif name == "failed-update":
            win.named["main"].invoke()
            shot.pump(lambda: win.screen == "failed")
        elif name == "options-over-ready":
            win.show_panel("options")
        size = shot.grab(out_path)
    finally:
        if runner is not None:
            runner.gate.set()
        shot.close()
        p.undo()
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
