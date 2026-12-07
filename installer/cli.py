r"""Headless entry point. The GUI is a shell over this, not a parallel path.

    python -m installer.cli --game-dir "C:\Games\Beach Life"
    python -m installer.cli --game-dir "..." --check
    python -m installer.cli --game-dir "..." --restore

Everything the GUI can do is here, which is what makes the install testable
without driving a window.
"""
import argparse
import os
import sys
from pathlib import Path

from installer import disc, platforms, preflight, runner, steps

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
    ap.add_argument("--game-dir", required=True,
                    help="the folder BeachLife.exe is in")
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
    ap.add_argument("--restore", action="store_true",
                    help="undo a previous install and exit")
    ap.add_argument("--check", action="store_true",
                    help="report what would happen, writing nothing")
    ap.add_argument("--log-file", default=None,
                    help="also write the log here. A frozen windowed build "
                         "has no console, so this is the only way to see what "
                         "happened -- and the right thing to attach to a bug "
                         "report")
    ap.add_argument("--quiet", action="store_true")
    return ap


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.from_disc and args.restore:
        parser.error("--restore cannot be combined with --from-disc")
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


def _run(args, payload, log) -> int:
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
        target=args.target)

    def progress(i, total, label):
        if args.quiet:
            return
        print(f"  ({i}/{total}) {label}", flush=True)

    if args.from_disc:
        # Command-line advice stays here, out of the runner, which the window
        # shares.
        if _holds_the_game(args.game_dir):
            log(f"Beach Life is already in {os.path.abspath(args.game_dir)}. "
                "Leave out --from-disc to remaster it.")
            return 1
        ok = runner.install_from_disc(args.from_disc, args.game_dir, payload,
                                      options, log, progress)
        if not ok and _holds_the_game(args.game_dir):
            # unpacked (the target held no game before), then a step failed
            log("Run again without --from-disc to retry the remaster.")
    else:
        ok = runner.install(args.game_dir, payload, options, log, progress)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
