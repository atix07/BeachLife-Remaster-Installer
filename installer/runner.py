"""Drive the toolchain, in order, with rollback on any failure.

Tools are invoked by setting `sys.argv` and calling their `main()`. Not
subprocess: a frozen app has no `python.exe` to spawn. Every tool resolves its
paths against the current working directory rather than its own location, so
the runner `chdir`s to the game folder around each call -- that is the whole
reason the tools can be used unmodified.

EVERY INSTALL STARTS FROM PRISTINE
----------------------------------
`patch_beachlife.py` always rebuilds the exe from `BeachLife-backup.exe` and
refuses any other input. The same rule is applied here to everything else: if
a backup already exists, the install restores from it *first*, then proceeds.
Without that, a re-install would compound its own work -- islands re-cut from
already-re-cut art, photos enlarged from 346x200, camera strips extended
twice. Some tools guard against this individually by preferring the pristine
archive; relying on each of them to do so is not a design.
"""
import contextlib
import dataclasses
import datetime
import importlib.util
import io
import os
import shutil
import sys
from pathlib import Path

from installer import (backup, disc, editions, lock, manifest, platforms,
                       preflight, steps)

# One constant, owned by steps.py: the manifest records the same version the
# main-menu badge shows. Two copies used to be kept in step by hand.
REMASTER_VERSION = steps.REMASTER_VERSION
PRISTINE_EXE = "BeachLife-backup.exe"

# The player's settings, kept across a reinstall. backup.restore puts the
# original INIs back, so they are copied here first and put back after it.
# The folder outlives a failed run, so a later run still finds them.
CARRY_DIR = ".remaster/carry"
CARRIED = ("BeachLife.ini", "BeachLifeRender.ini")
RUNNING = "Close the game first"
BUSY = "Another launcher is working on this folder."
BUSY_WINE = "Another launcher is downloading Wine."
LOCK_NAME = "lock"


@dataclasses.dataclass(frozen=True)
class Refused:
    """A run that stopped before it changed anything, and why; handed to a
    run's `on_refused`. A run that started changing the folder and was
    rolled back is a failure instead, and calls nothing: the caller can
    tell "refused, nothing changed" from "failed" without reading the log.
    `code`: "running", "busy", "unwritable" or "refused" (any other
    reason)."""
    code: str
    reason: str


def _refuse(on_refused, log, code, reason, logged=False):
    """Log `reason` (unless it is already logged) and tell the caller."""
    if not logged:
        log(reason)
    if on_refused is not None:
        on_refused(Refused(code, reason))
    return False


class RefusedRun(Exception):
    """A run that returns a value (`get_wine`) refused before it started;
    `.refused` is the same Refused the other entry points hand to
    `on_refused`."""

    def __init__(self, refused):
        super().__init__(refused.reason)
        self.refused = refused


def lock_path(game_dir) -> Path:
    """The lock of a game folder: inside the folder the remaster owns."""
    return Path(game_dir) / manifest.REMASTER_DIR / LOCK_NAME


def disc_lock_path(target) -> Path:
    """The lock of a disc install: beside the target, which may not exist."""
    target = Path(target)
    return target.with_name(target.name + ".lock")


def _rmdir_quietly(path):
    with contextlib.suppress(OSError):
        path.rmdir()


def _locked(path, what, on_refused, log, body):
    """Run `body()` holding the lock at `path`; Refused("busy") when a live
    process has it. The lock is taken before anything is read or written, so
    a refused run changes nothing. A lock that cannot be made (a folder that
    cannot be written) is no lock: the run's own checks explain that."""
    made = not path.parent.exists()
    with contextlib.ExitStack() as stack:
        if made:
            # a folder made only for the lock goes with it, when still empty
            stack.callback(lambda: _rmdir_quietly(path.parent))
        try:
            stack.enter_context(lock.hold(path, what))
        except lock.Busy:
            return _refuse(on_refused, log, "busy", BUSY)
        except OSError:
            pass
        return body()


_loaded: dict[str, object] = {}


def _load_tool(script_name: str, scripts_dir: Path):
    """Import scripts/<name>.py once, with scripts/ on sys.path.

    The tools cross-import each other (`loading_frame` -> `patch_beachlife`,
    `make_islands` -> `blsprite`), which works because Python puts a script's
    own directory first on sys.path. Loading them this way has to reproduce
    that by hand.
    """
    key = str(scripts_dir / script_name)
    if key in _loaded:
        return _loaded[key]
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    path = scripts_dir / script_name
    if not path.is_file():
        raise FileNotFoundError(f"tool not found: {path}")
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    # Register before exec so a tool that imports itself by name resolves.
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)
    _loaded[key] = module
    return module


@contextlib.contextmanager
def _in_dir(path):
    prev = os.getcwd()
    os.chdir(str(path))
    try:
        yield
    finally:
        os.chdir(prev)


class _LineLog(io.TextIOBase):
    """Forward a tool's stdout to the log, a line at a time.

    The log callback usually prints, and stdout is redirected here while a
    tool runs -- so calling it naively recurses until the stack blows. Real
    stdout is restored around each call for exactly that reason.
    """

    def __init__(self, log, real_stdout):
        self._log = log
        self._real = real_stdout
        self._buf = ""

    def _emit(self, line):
        saved = sys.stdout
        sys.stdout = self._real
        try:
            self._log("    " + line.rstrip())
        finally:
            sys.stdout = saved

    def write(self, text):
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._emit(line)
        return len(text)

    def flush(self):
        if self._buf.strip():
            self._emit(self._buf)
        self._buf = ""


def run_tool(script_name, argv, game_dir, scripts_dir, log=None):
    """Call a tool's main() as if it had been run from the game folder."""
    module = _load_tool(script_name, Path(scripts_dir))
    prev_argv = sys.argv
    sys.argv = [script_name] + [str(a) for a in argv]
    sink = _LineLog(log, sys.stdout) if log else io.StringIO()
    try:
        with _in_dir(game_dir), contextlib.redirect_stdout(sink):
            try:
                rc = module.main()
            except SystemExit as exc:
                # argparse and sys.exit("message") both land here. A string
                # code is a message, and always means failure.
                code = exc.code
                if code in (0, None):
                    rc = 0
                else:
                    raise RuntimeError(f"{script_name}: {code}") from exc
    finally:
        sys.argv = prev_argv
        with contextlib.suppress(Exception):
            sink.flush()
    if rc not in (0, None):
        raise RuntimeError(f"{script_name} returned {rc}")


def _clear_radar_cache(payload_dir, log):
    """Remove make_hud_tier's minimap cache (radar_art.CACHE_DIR, about 75 MB
    in the temp folder). It only speeds up the make_hud_tier runs of one
    install. radar_art is loaded under a private name and not registered in
    sys.modules, so nothing that imports it later is affected. A failure here
    only leaves the cache, never fails the install."""
    path = Path(payload_dir) / "scripts" / "radar_art.py"
    try:
        spec = importlib.util.spec_from_file_location("_remaster_radar_art", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        freed = module.clear_cache()
    except Exception:                                  # noqa: BLE001
        return
    if freed:
        log(f"Removed the minimap cache ({freed // 2 ** 20} MB in the temp folder).")


def _carry_save(game_dir):
    """Keep the player's INIs in CARRY_DIR across the restore.

    The manifest says which source is current. With one, the folder is a
    complete remaster and the live files are the player's: the carry is
    refreshed from them, file by file and atomically (a copy beside it, then
    os.replace), and a carry file whose live source is gone is deleted -- so
    a stale or partial carry never wins. Without one, the carry came from a
    failed run (the live INI is then the original's) and is left alone.
    """
    if not manifest.path_for(game_dir).is_file():
        return
    carry = game_dir / CARRY_DIR
    carry.mkdir(parents=True, exist_ok=True)
    live = platforms.current().live_ini(game_dir)[0]
    for name in CARRIED:
        src = Path(live) if name == "BeachLife.ini" else game_dir / name
        dst = carry / name
        if src.is_file():
            tmp = carry / (name + ".tmp")
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
        else:
            dst.unlink(missing_ok=True)


def _carry_back(game_dir):
    carry = game_dir / CARRY_DIR
    if carry.is_dir():
        for name in CARRIED:
            if (carry / name).is_file():
                shutil.copy2(carry / name, game_dir / name)


def _write_owned_keys(game_dir, options) -> None:
    """Write the keys the installer owns (resolution, HudScale) to the
    VirtualStore copy of BeachLife.ini too, when there is one: that is the
    file an unelevated game reads."""
    copy = platforms.current().live_ini(game_dir)[1]
    if copy is not None and Path(copy).is_file():
        steps.set_resolution(copy, options.resolution)
        steps.set_hud_scale(copy, options.hud_scale)


_UNFINISHED = ("The game folder may be partly restored; run the install "
               "again to finish.")


def _roll_back(game_dir, payload_dir, log) -> None:
    """Put the original back. The manifest goes first: a restore that raises
    must not leave a manifest on a half-restored folder. CARRY_DIR stays."""
    log("Rolling back; your game is being restored...")
    try:
        manifest.remove(game_dir)
        backup.restore(game_dir, log)
        log("Rolled back. Your game is as it was.")
    except Exception as rollback_error:                # noqa: BLE001
        log(f"ROLLBACK FAILED: {rollback_error}")
        log(f"Restore by hand from {backup.backup_root(game_dir)}, "
            f"or reinstall the game.")
    _clear_radar_cache(payload_dir, log)


def install(game_dir, payload_dir, options, log, progress,
            on_refused=None) -> bool:
    """Install the remaster. Returns False and rolls back on any failure.
    A refusal before anything is changed (another launcher on the folder,
    the game running, preflight's verdict, a folder that cannot be written)
    also calls `on_refused`."""
    game_dir = Path(game_dir)
    return _locked(lock_path(game_dir), "install", on_refused, log,
                   lambda: _install(game_dir, Path(payload_dir), options, log,
                                    progress, on_refused))


def _install(game_dir, payload_dir, options, log, progress, on_refused):

    if platforms.current().game_running(game_dir):
        return _refuse(on_refused, log, "running", RUNNING)

    report = preflight.check(game_dir, steps.ble_dir(payload_dir))
    for message in report.messages:
        log(message)
    if not report.ok:
        code = ("unwritable" if report.state is preflight.State.NOT_WRITABLE
                else "refused")
        return _refuse(on_refused, log, code,
                       report.reason or report.state.value, logged=True)

    # On Linux the tools read their fonts through %WINDIR%\Fonts. They are
    # imported once per process and read WINDIR at import, so it is set before
    # the first tool runs, and before anything is backed up.
    fonts = platforms.current().tool_fonts_dir(payload_dir)
    if fonts is not None:
        for name in ("arial.ttf", "arialbd.ttf", "tahomabd.ttf"):
            if not (fonts / "Fonts" / name).is_file():
                missing = f"The installer's fonts are missing from {fonts}."
                log(missing)
                log(f"  not found: {name}")
                return _refuse(on_refused, log, "refused", missing,
                               logged=True)
        os.environ["WINDIR"] = str(fonts)

    # Everything before the step loop can fail too -- creating .remaster in a
    # read-only folder raises WinError 5 -- and an exception here used to
    # escape as a bare "Unexpected error" after preflight had already
    # explained the problem.
    touched = False
    try:
        if backup.exists(game_dir):
            # Start from a known state; see the module docstring.
            log("Found a previous install; restoring the original files first...")
            _carry_save(game_dir)
            # No manifest on a folder that is only partly restored.
            manifest.remove(game_dir)
            touched = True
            backup.restore(game_dir, log)
        else:
            log("Backing up the files this will change...")
            backup.create(game_dir, log)

        pristine = game_dir / PRISTINE_EXE
        if not pristine.is_file():
            shutil.copy2(game_dir / preflight.EXE_NAME, pristine)
            log(f"  saved your original exe as {PRISTINE_EXE}")
    except PermissionError as exc:
        log(f"Could not write to the game folder: {exc}")
        if touched:
            log(_UNFINISHED)
            return False
        log("Nothing has been changed. "
            + platforms.current().unwritable_advice())
        return _refuse(on_refused, log, "unwritable",
                       f"Could not write to the game folder: {exc}",
                       logged=True)
    except OSError as exc:
        log(f"Could not prepare the backup: {exc}")
        if touched:
            log(_UNFINISHED)
            return False
        log("Nothing has been changed.")
        return _refuse(on_refused, log, "refused",
                       f"Could not prepare the backup: {exc}", logged=True)

    # From here on the folder may differ from the original, so any failure
    # rolls back the same way.
    try:
        _carry_back(game_dir)
        plan = steps.build(game_dir, payload_dir, options, log=log,
                           edition=editions.by_name(report.edition))
    except Exception as exc:                           # noqa: BLE001
        log(f"FAILED before the first step: {exc}")
        _roll_back(game_dir, payload_dir, log)
        return False
    total = len(plan)
    for i, step in enumerate(plan, 1):
        progress(i, total, step.label)
        log(f"[{i}/{total}] {step.label}")
        try:
            step.run()
        except Exception as exc:                       # noqa: BLE001
            log(f"FAILED at step {i}: {step.label}")
            log(f"  {exc}")
            _roll_back(game_dir, payload_dir, log)
            return False

    _clear_radar_cache(payload_dir, log)

    try:
        _write_owned_keys(game_dir, options)
    except OSError as exc:
        log(f"Could not update the game's saved settings copy: {exc}")

    manifest.write(game_dir, manifest.Manifest(
        version=REMASTER_VERSION,
        installed_at=datetime.datetime.now().isoformat(timespec="seconds"),
        source_md5=report.md5,
        edition=report.edition or editions.ENGLISH.name,
        options={"resolution": options.resolution,
                 "controls": options.controls,
                 "cursors": options.cursors,
                 "wrapper": options.wrapper,
                 "multicore": options.multicore,
                 "hud_scale": options.hud_scale,
                 "display_filter": options.display_filter,
                 "target": options.target},
        dat_appended=True,
        files=list(backup.BACKED_UP)))
    # After the manifest, and harmless if it stays: with a manifest, the
    # next run refreshes the carry from the live files.
    shutil.rmtree(game_dir / CARRY_DIR, ignore_errors=True)
    log("Done.")
    return True


_REINSTALL_KEYS = ("controls", "cursors", "wrapper", "target")
_RECONFIGURE_KEYS = ("resolution", "hud_scale", "display_filter", "multicore")


def apply_kind(old: dict, new: steps.Options) -> str:
    """Which apply an option change needs: "none", "reconfigure" (seconds) or
    "reinstall". A key missing from `old` (an older manifest) counts as
    different."""
    missing = object()

    def differs(key):
        return old.get(key, missing) != getattr(new, key)

    if any(differs(k) for k in _REINSTALL_KEYS):
        return "reinstall"
    if any(differs(k) for k in _RECONFIGURE_KEYS):
        return "reconfigure"
    return "none"


def reconfigure(game_dir, payload_dir, options, log, progress,
                on_refused=None) -> bool:
    """Apply a resolution / HUD size / picture scaling / multi-core change to
    an installed game without a reinstall. Returns False, changing the
    manifest not at all, when it cannot; `on_refused` is called when it
    stopped before changing anything."""
    game_dir = Path(game_dir)
    return _locked(lock_path(game_dir), "reconfigure", on_refused, log,
                   lambda: _reconfigure(game_dir, Path(payload_dir), options,
                                        log, progress, on_refused))


def _reconfigure(game_dir, payload_dir, options, log, progress, on_refused):
    try:
        current = manifest.read(game_dir)
    except manifest.ManifestError as exc:
        return _refuse(on_refused, log, "refused", str(exc))
    if current is None:
        return _refuse(on_refused, log, "refused",
                       "This game is not remastered yet; install it first.")
    if platforms.current().game_running(game_dir):
        return _refuse(on_refused, log, "running", RUNNING)

    # A reconfigure never changes the target; that is a reinstall.
    options = dataclasses.replace(options, target=current.options.get(
        "target", platforms.current().DEFAULT_TARGET))

    try:
        plan = steps.reconfigure_plan(
            game_dir, payload_dir, options, log=log,
            edition=editions.by_name(current.edition))
        total = len(plan)
        for i, step in enumerate(plan, 1):
            progress(i, total, step.label)
            log(f"[{i}/{total}] {step.label}")
            step.run()
    except Exception as exc:                           # noqa: BLE001
        log(f"  {exc}")
        log("Apply failed. Use Repair in Game files.")
        return False

    try:
        _write_owned_keys(game_dir, options)
    except OSError as exc:
        log(f"Could not update the game's saved settings copy: {exc}")

    current.options = {**current.options,
                       "resolution": options.resolution,
                       "controls": options.controls,
                       "cursors": options.cursors,
                       "wrapper": options.wrapper,
                       "multicore": options.multicore,
                       "hud_scale": options.hud_scale,
                       "display_filter": options.display_filter,
                       "target": options.target}
    try:
        manifest.write(game_dir, current)
    except OSError as exc:
        log(f"  {exc}")
        log("Apply failed. Use Repair in Game files.")
        return False
    log("Done.")
    return True


UNPACK_TICKS = 8
UNPACK_LABEL = "Unpacking the game from your disc"


def install_from_disc(disc_path, game_dir, payload_dir, options, log, progress,
                      on_refused=None) -> bool:
    """Unpack the game from the player's disc image or folder into `game_dir`,
    then run `install`. The unpack counts as `UNPACK_TICKS` ticks ahead of the
    install's own steps. Returns False, with the reason logged, on any failure.
    A refusal before the unpack calls `on_refused`; once the unpack has run,
    the target holds the game, so the remaster step's own refusal is a
    failure (DISC_KEPT).
    """
    game_dir = Path(game_dir)
    return _locked(disc_lock_path(game_dir), "install from disc", on_refused,
                   log, lambda: _install_from_disc(
                       disc_path, game_dir, Path(payload_dir), options, log,
                       progress, on_refused))


def _install_from_disc(disc_path, game_dir, payload_dir, options, log,
                       progress, on_refused):
    manifest_file = disc.manifest_path(payload_dir)
    if not manifest_file.is_file():
        return _refuse(on_refused, log, "refused",
                       "payload is missing disc/english.json")
    try:
        source = disc.open_source(disc_path)
    except disc.DiscError as exc:
        return _refuse(on_refused, log, "refused", str(exc))
    with source:
        try:
            known = disc.load_manifest(manifest_file)
        except disc.DiscError as exc:
            return _refuse(on_refused, log, "refused", str(exc))
        report = disc.recognise(source, known)
        for message in report.messages:
            log(message)
        if not report.ok:
            return _refuse(on_refused, log, "refused",
                           report.messages[0] if report.messages
                           else "This is not the Beach Life disc.",
                           logged=bool(report.messages))

        total = UNPACK_TICKS + len(steps.build(game_dir, payload_dir, options))
        last = [-1]

        def unpack_progress(done, size):
            tick = min(UNPACK_TICKS, done * UNPACK_TICKS // size) if size else 0
            if tick != last[0]:
                last[0] = tick
                progress(tick, total, UNPACK_LABEL)

        unpack_progress(0, 1)
        try:
            disc.unpack(source, game_dir, known, log, unpack_progress)
        except disc.DiscError as exc:
            log(str(exc))
            log("Nothing has been installed.")
            return False

    log(f"The game is installed in {game_dir}.")
    ok = install(game_dir, payload_dir, options, log,
                 lambda i, n, label: progress(UNPACK_TICKS + i, UNPACK_TICKS + n, label))
    if not ok:
        log("The game itself is installed and original; only the remaster step failed.")
    return ok


def restore(game_dir, log, on_refused=None) -> bool:
    """Put the game back as it was before the install. `on_refused` is
    called when it stopped before changing anything."""
    game_dir = Path(game_dir)
    return _locked(lock_path(game_dir), "restore", on_refused, log,
                   lambda: _restore(game_dir, log, on_refused))


def _restore(game_dir, log, on_refused):
    if platforms.current().game_running(game_dir):
        return _refuse(on_refused, log, "running", RUNNING)
    if not backup.exists(game_dir):
        return _refuse(on_refused, log, "refused",
                       f"No backup in {backup.backup_root(game_dir)} -- "
                       f"nothing to undo.")
    # The manifest goes first, as in _roll_back: a restore that stops half
    # way must not leave a manifest (and PLAY) on a mixed folder. The carry
    # folder stays: a later install may still use the player's INIs.
    try:
        manifest.remove(game_dir)
        backup.restore(game_dir, log)
    except OSError as exc:
        log(f"Could not put the original files back: {exc}")
        log("The game folder may be partly restored; run Uninstall remaster "
            "again to finish.")
        return False
    log("Restored. BLSprite.dat keeps a few MB of unused space, which the "
        "game ignores.")
    return True


def get_wine(log, progress=None):
    """The launcher's own Wine: the downloaded one when it is there, else
    fetch the pinned build, holding <data>/wine/lock. Raises wine.WineError,
    or RefusedRun (code "busy") when another launcher is downloading. `progress(phase, done,
    total)` as wine.download. `wine` is imported here, not at module level:
    the Windows window imports this module and must not load urllib."""
    from installer import wine
    plat = platforms.current()
    if plat.NAME != "linux":
        raise wine.WineError("Wine is only used on Linux.")
    data = plat.data_dir()
    found, _ = wine.find_wine(data)
    if found is not None and found.source == "downloaded":
        return found
    try:
        with lock.hold(Path(data) / "wine" / LOCK_NAME, "downloading Wine"):
            # another launcher may have finished while this one waited
            found, _ = wine.find_wine(data)
            if found is not None and found.source == "downloaded":
                return found
            return wine.download(data, wine.load_pinned(), log, progress)
    except lock.Busy:
        log(BUSY_WINE)
        raise RefusedRun(Refused("busy", BUSY_WINE)) from None
    except OSError as exc:
        raise wine.WineError(f"could not make the folder for Wine: {exc}")
