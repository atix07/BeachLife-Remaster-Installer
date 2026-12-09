r"""Headless entry point. The GUI is a shell over this, not a parallel path.

    python -m installer.cli --game-dir "C:\Games\Beach Life"
    python -m installer.cli --game-dir "..." --check
    python -m installer.cli --game-dir "..." --restore
    python -m installer.cli --play                       # Linux: starts it through Wine

Everything the GUI can do is here, which is what makes the install testable
without driving a window.
"""
import argparse
import os
import shutil  # noqa: F401  (tests patch cli.shutil.which)
import subprocess
import sys
from pathlib import Path

from installer import disc, editions, launch, platforms, preflight, runner, steps

# What --from-disc accepts; README.md and docs/reference/installer.md use the
# same words.
DISC_PATH_IS = "an .iso image, or the folder or drive that holds the disc's files"


def default_payload_dir() -> Path:
    """Where the payload lives, frozen or not.

    PyInstaller unpacks a onefile bundle into a temporary directory and puts
    its path in sys._MEIPASS.
    """
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "payload"           # noqa: SLF001
    return Path(__file__).resolve().parents[1] / "payload"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="beachlife-remaster",
        description="Install the Beach Life remaster into your own copy of "
                    "the game. Nothing is overwritten without a backup.")
    ap.add_argument("--game-dir", default=None,
                    help="the folder BeachLife.exe is in. Left out: with "
                         "--from-disc the system's default folder; with "
                         "--play the game found there, else the default "
                         "folder")
    ap.add_argument("--payload-dir", default=None,
                    help="override the bundled payload (development)")
    ap.add_argument("--res", default="1920x1080", choices=steps.SLOTS,
                    help="in-game resolution; the front end is always 1920x1080")
    ap.add_argument("--no-controls", action="store_true",
                    help="keep the original keys only (no WASD/QE/123)")
    ap.add_argument("--no-cursors", action="store_true",
                    help="keep the original 32px mouse cursors")
    ap.add_argument("--no-wrapper", action="store_true",
                    help="do not install ddraw.dll (DDrawCompat)")
    ap.add_argument("--hud-scale", default=None, choices=list(steps.HUD_SCALES),
                    help="largest in-game HUD size: auto (by resolution, the "
                         "default for a new install), 1.25 or 1 (classic). "
                         "Left out: the value BeachLife.ini had before the "
                         "remaster was installed, else auto")
    ap.add_argument("--scaling", default="smooth",
                    choices=list(steps.DISPLAY_FILTERS),
                    help="how DDrawCompat scales the picture to your screen: "
                         "smooth (default), sharp or pixel (integer, with "
                         "black borders)")
    ap.add_argument("--target", default=platforms.current().DEFAULT_TARGET,
                    choices=steps.TARGETS,
                    help="windows (with DDrawCompat) or wine (without it: "
                         "DDrawCompat crashes the game under Wine). Default "
                         "by system")
    ap.add_argument("--no-multicore", action="store_true",
                    help="do not install the multi-core renderer; the game "
                         "runs single-core as before")
    ap.add_argument("--from-disc", default=None, metavar="PATH",
                    help="install the game from your own Beach Life disc into "
                         "--game-dir first, then remaster it. PATH is "
                         + DISC_PATH_IS + ". With --check: only say "
                         "whether the disc is recognised")
    ap.add_argument("--language", default=None, metavar="NAME",
                    help="the game's language: "
                         + ", ".join(e.name for e in editions.EDITIONS)
                         + " (any case). With --from-disc: the language the "
                           "disc's files are installed in (left out: the "
                           "system's when the disc has it, else its first); "
                           "otherwise the language the remastered game is "
                           "set to (left out: the one it is set to now)")
    ap.add_argument("--patch-file", default=None, metavar="PATH",
                    help="a version 1.0 copy: Eidos' official 1.1 patch "
                         "(the zip), used when it cannot be downloaded. Its "
                         "checksum is checked")
    ap.add_argument("--restore", action="store_true",
                    help="undo a previous install and exit")
    ap.add_argument("--check", action="store_true",
                    help="report what would happen, writing nothing")
    ap.add_argument("--play", action="store_true",
                    help="start the remastered game (on Linux, through Wine)")
    ap.add_argument("--get-wine", action="store_true",
                    help="Linux: download the Wine build the game runs on "
                         "into the installer's own data folder")
    ap.add_argument("--log-file", default=None,
                    help="also write the log here. A frozen windowed build "
                         "has no console, so this is the only way to see what "
                         "happened -- and the right thing to attach to a bug "
                         "report")
    ap.add_argument("--quiet", action="store_true")
    return ap


def parse_args(argv=None):
    """Parse, then fill in --game-dir where it may be left out."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.from_disc and args.restore:
        parser.error("--restore cannot be combined with --from-disc")
    if args.play and (args.check or args.restore or args.from_disc):
        parser.error("--play cannot be combined with --check, --restore "
                     "or --from-disc")
    if args.get_wine and not args.play and args.game_dir is not None:
        parser.error("--get-wine with --game-dir would drop the install; "
                     "use --get-wine alone, or with --play")
    if args.get_wine and (args.check or args.restore or args.from_disc):
        parser.error("--get-wine can only be combined with --play")
    if args.language is not None:
        names = {e.name.lower(): e.name for e in editions.EDITIONS}
        found = names.get(args.language.strip().lower())
        if found is None:
            parser.error(f"--language: {args.language!r} is not a language "
                         f"of the game; one of "
                         f"{', '.join(e.name for e in editions.EDITIONS)}")
        args.language = found
    if args.game_dir is None:
        plat = platforms.current()
        if args.from_disc:
            args.game_dir = str(plat.default_game_dir())
        elif args.play:
            found = plat.find_game()
            args.game_dir = str(found or plat.default_game_dir())
        elif not args.get_wine:
            parser.error("--game-dir is required")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    payload = Path(args.payload_dir) if args.payload_dir \
        else default_payload_dir()

    log_file = None
    if args.log_file:
        log_file = open(args.log_file, "w", encoding="utf-8", newline="\n")

    def log(message):
        if log_file:
            log_file.write(message + "\n")
            log_file.flush()
        if args.quiet:
            return
        try:
            print(message, flush=True)
        except (OSError, ValueError, AttributeError):
            # A frozen windowed build has no stdout at all; writing to it
            # raises rather than being ignored. The log file is the output.
            pass

    try:
        return _run(args, payload, log)
    finally:
        if log_file:
            log_file.close()


def _check_disc(args, payload, log) -> int:
    """Recognise the disc against the payload's manifest; write nothing."""
    try:
        manifest_file = disc.manifest_path(payload)
        if not manifest_file.is_file():
            raise disc.DiscError("payload is missing disc/english.json")
        known = disc.load_manifest(manifest_file)
        with disc.open_source(args.from_disc) as source:
            report = disc.recognise(source, known)
    except disc.DiscError as exc:
        log(str(exc))
        log("state: disc-refused")
        return 1
    for message in report.messages:
        log(message)
    log("state: disc-ok" if report.ok else "state: disc-refused")
    return 0 if report.ok else 1


def _holds_the_game(game_dir) -> bool:
    """Is there a BeachLife.exe in `game_dir` (any case)?"""
    try:
        return any(p.name.lower() == preflight.EXE_NAME.lower() and p.is_file()
                   for p in Path(game_dir).iterdir())
    except OSError:
        return False


PLAY_CHECK_SECONDS = launch.PLAY_CHECK_SECONDS
_popen = subprocess.Popen        # tests replace it; nothing real starts


def _is_linux() -> bool:
    return platforms.current().NAME == "linux"


def _small_screen_warning():
    return launch.small_screen_advice()


def _get_wine(log) -> int:
    if not _is_linux():
        log("Wine is only used on Linux.")
        return 1
    from installer import wine      # Linux only: it pulls in urllib, ssl, lzma
    try:
        last = [-1]

        def progress(phase, done, total):
            if phase != "download":
                return
            pct = done * 100 // total if total else 100
            if pct // 10 != last[0]:
                last[0] = pct // 10
                log(f"  {pct}%")
        got = runner.get_wine(log, progress)
    except KeyboardInterrupt:
        log("Cancelled.")
        return 1
    except runner.RefusedRun:
        log("state: wine-busy")      # the runner logged why
        return 1
    except wine.WineError as exc:
        log("state: wine-failed")
        log(str(exc))
        return 1
    log(f"state: wine-ok {_dotted(got.version)}")
    return 0


def _dotted(version) -> str:
    return f"{version[0]}.{version[1]}"


def _download_offer() -> str:
    """The advice next to a missing Wine, for the command line ("Run again
    with --get-wine ..."); the window's is `launch.wine_download_offer`."""
    from installer import wine
    try:
        pinned = wine.load_pinned()
    except wine.WineError as exc:
        return str(exc)
    mb = round(pinned.size / (1 << 20))
    return (f"Run again with --get-wine to download Wine {pinned.version} "
            f"({mb} MB), or install Wine 10.0 or newer from your "
            "distribution.")


def _wine_error():
    """wine.WineError on Linux; on Windows an exception nothing raises, so
    wine (urllib, ssl, lzma) stays unimported."""
    if not _is_linux():
        return ()
    from installer import wine
    return wine.WineError


def _stopped_at_once(stopped, log) -> int:
    log(f"The game stopped right away (exit code {stopped.code}). Wine's log "
        f"is {stopped.logfile}.")
    for line in stopped.tail:
        log("  " + line)
    if stopped.system_wine:
        log("This Wine is the one from your system. Run again with "
            "--play --get-wine to use the launcher's own Wine.")
    return 1


def _play(args, log) -> int:
    game_dir = Path(args.game_dir)
    state = launch.check(game_dir)
    if isinstance(state, launch.Blocked):
        if state.code == "no-wine":
            log(state.detail)
            log(_download_offer())
        elif state.code == "small-screen":
            size = launch.small_screen()
            log(f"This screen is {size[0]}x{size[1]}. Beach Life needs "
                "1920x1080, or gamescope to scale it: install gamescope "
                "and run this again.")
        elif state.code == "windows-copy":
            log(f"{game_dir} was remastered for Windows. Run the installer "
                "on it here first (without --play). Windows will then need "
                "its own installer run again.")
        else:
            log(state.detail)
        return 1
    if _is_linux() and platforms.current().screen_size() is None:
        log("Screen size unknown; starting normally.")
    wine_error = _wine_error()
    try:
        # The seams tests use: this module's _popen and PLAY_CHECK_SECONDS.
        result = launch.start(state, log, popen=_popen,
                              wait=PLAY_CHECK_SECONDS)
    except wine_error as exc:
        log(str(exc))
        return 1
    except OSError as exc:
        if _is_linux():
            log(f"could not start the game: {exc}")
        else:
            log(f"could not start {game_dir / preflight.EXE_NAME}: {exc}")
        return 1
    if isinstance(result, launch.Stopped):
        return _stopped_at_once(result, log)
    if result.logfile is None:
        log("Started.")
    else:
        log(f"Started. Wine's output goes to {result.logfile}.")
    return 0


def _md5_of(path) -> str | None:
    """The file's md5, None when it cannot be read."""
    import hashlib
    digest = hashlib.md5(usedforsecurity=False)
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _pick_patch(patch_file, log):
    """The command line's `pick_patch` for runner.install: the official 1.1
    patch could not be downloaded, so `--patch-file` is the player's file.
    It is hashed once and offered only to the patch whose pinned md5 it has
    (None to the others: the runner tries every candidate, and a file meant
    for one is no wrong file for another). A file that is none of the
    candidates is offered to the first one asked for, so the fetcher refuses
    it with the wrong-file sentence naming that patch; a file that cannot
    be read too, so the fetcher says why. Without --patch-file: how to give
    one."""
    seen = {}

    def pick(pinned):
        if not patch_file:
            log(f"If you have {pinned.name}, run again with --patch-file and "
                "its path.")
            return None
        if "md5" not in seen:
            seen["md5"] = _md5_of(patch_file)
            try:
                from installer import patch_fetch
                known = {p.md5 for p in patch_fetch.load_pinned().values()}
            except Exception:                          # noqa: BLE001
                known = set()
            seen["known"] = seen["md5"] in known
        if seen["md5"] == pinned.md5:
            return Path(patch_file)
        if not seen["known"] and not seen.get("offered"):
            seen["offered"] = pinned.name
            return Path(patch_file)
        return None
    return pick


def _run(args, payload, log) -> int:
    if args.get_wine:
        code = _get_wine(log)
        if code or not args.play:
            return code
    if args.play:
        return _play(args, log)

    if args.check and args.from_disc:
        return _check_disc(args, payload, log)

    if args.check:
        report = preflight.check(args.game_dir)
        for message in report.messages:
            log(message)
        log(f"state: {report.state.value}")
        return 0 if report.ok else 1

    if args.restore:
        return 0 if runner.restore(args.game_dir, log) else 1

    if not payload.is_dir():
        log(f"payload not found at {payload}")
        return 1

    options = steps.Options(
        resolution=args.res,
        controls=not args.no_controls,
        cursors=not args.no_cursors,
        wrapper=not args.no_wrapper,
        hud_scale=args.hud_scale,
        display_filter=args.scaling,
        multicore=not args.no_multicore,
        target=args.target,
        # A disc install's language is its group's (the unpacked INI says
        # it): passed to install_from_disc instead.
        language="" if args.from_disc else (args.language or ""))

    def progress(i, total, label):
        if args.quiet:
            return
        print(f"  ({i}/{total}) {label}", flush=True)

    pick_patch = _pick_patch(args.patch_file, log)

    if args.from_disc:
        # Command-line advice stays here, out of the runner, which the window
        # shares.
        if _holds_the_game(args.game_dir):
            log(f"Beach Life is already in {os.path.abspath(args.game_dir)}. "
                "Leave out --from-disc to remaster it.")
            return 1
        warning = _small_screen_warning()
        if warning:
            log(warning)
        try:
            ok = runner.install_from_disc(args.from_disc, args.game_dir,
                                          payload, options, log, progress,
                                          language=args.language or "",
                                          pick_patch=pick_patch)
        finally:
            if warning:
                log(warning)
        if not ok and _holds_the_game(args.game_dir):
            # unpacked (the target held no game before), then a step failed
            log("Run again without --from-disc to retry the remaster.")
    else:
        warning = _small_screen_warning()
        if warning:
            log(warning)
        try:
            ok = runner.install(args.game_dir, payload, options, log, progress,
                                pick_patch=pick_patch)
        finally:
            if warning:
                log(warning)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
