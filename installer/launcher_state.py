"""What the launcher window shows: the state of a game folder, the
settings file, the disc check. No GUI here; classify never raises."""
import json
import os
import shutil
import tempfile
from dataclasses import asdict, dataclass, field, fields
from enum import Enum
from pathlib import Path

from installer import (backup, disc, launch, lock, manifest, platforms, preflight,
                       runner, steps)

SETTINGS_NAME = "launcher.json"
DISC_NAME = "Beach Life, English disc"


class Kind(Enum):
    NO_GAME = "no-game"
    ORIGINAL = "original"
    READY = "ready"
    OUTDATED = "outdated"
    REFUSED = "refused"
    BLOCKED = "blocked"
    DISC_READY = "disc-ready"


@dataclass
class View:
    kind: Kind
    title: str
    detail: str
    action: str   # install-remaster | install | play | update | choose-folder
                  # | restart-elevated | none
    report: "preflight.Report | None" = None
    made: "manifest.Manifest | None" = None
    blocked: "launch.Blocked | None" = None
    facts: dict = field(default_factory=dict)
    log: list = field(default_factory=list)   # raw lines for Details
    # Uninstall is possible: a backup (after a failed run, the player's only
    # way back to the original) or a remaster.
    can_restore: bool = False


MENU_REMOVED = "removed"


@dataclass
class Settings:
    game_dir: str | None = None
    shortcut_target: str | None = None
    # Linux: MENU_REMOVED once the player removed the menu entry; neither a
    # start nor a run writes it back until Add menu entry.
    menu_entry: str | None = None


def load_settings(data_dir) -> Settings:
    try:
        data = json.loads((Path(data_dir) / SETTINGS_NAME)
                          .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Settings()
    if not isinstance(data, dict):
        return Settings()
    out = {}
    for f in fields(Settings):
        v = data.get(f.name)
        if isinstance(v, str):
            out[f.name] = v
    return Settings(**out)


def save_settings(data_dir, s: Settings) -> None:
    """Write atomically, as manifest.write does."""
    path = Path(data_dir) / SETTINGS_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(asdict(s), f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


VERSION_PARTS = 4
# The way out for a remaster this launcher cannot read: Uninstall puts the
# original back from the backup, then an install starts clean.
WAY_OUT = "In Game files, use Uninstall remaster, then install again."
DAMAGED = "This folder's remaster record is damaged."


def _version(text) -> tuple | None:
    """A version as numbers, padded with zeros ("1.2" == "1.2.0"), or None
    when it is not plain digits and dots ("1.3-rc1")."""
    parts = str(text).strip().split(".")
    if not 1 <= len(parts) <= VERSION_PARTS or not all(
            p.isascii() and p.isdigit() for p in parts):
        return None
    numbers = [int(p) for p in parts]
    return tuple(numbers + [0] * (VERSION_PARTS - len(numbers)))


def _holds_the_game(game_dir) -> bool:
    try:
        return any(p.name.lower() == preflight.EXE_NAME.lower() and p.is_file()
                   for p in Path(game_dir).iterdir())
    except OSError:
        return False


def _refused(title, action="choose-folder", **kw) -> View:
    return View(Kind.REFUSED, title, "", action, **kw)


def _resolution(game_dir, made) -> str:
    try:
        live, _ = platforms.current().live_ini(game_dir)
        found = steps.read_resolution(live)
    except Exception:
        found = None
    return found or str((made.options or {}).get("resolution") or "?")


class WineProbe:
    """One Wine lookup per window: `find_wine` runs on the first call and its
    `(Wine | None, code)` is held until `forget()` (after a Wine download).
    `wine` is imported inside the call: the Windows window never loads it."""

    def __init__(self):
        self._result = None

    def __call__(self):
        if self._result is None:
            from installer import wine
            self._result = wine.find_wine(platforms.current().data_dir())
        return self._result

    def forget(self) -> None:
        self._result = None


def _wine_text(found) -> str:
    return f"{'.'.join(str(n) for n in found.version)} ({found.source})"


def _blocked_view(result, made, facts) -> View:
    """The BLOCKED View for `launch.Blocked`: its own words, but the
    Linux states offer their way out."""
    code = result.code
    if code == "no-wine":
        return View(Kind.BLOCKED, "Wine is needed to play",
                    result.detail + " The launcher can download it for you "
                    "(about 70 MB).", "get-wine", made=made, blocked=result,
                    facts=facts)
    if code == "small-screen":
        # One line; the install commands are in Details (the window's "How
        # to install it" opens them).
        screen = facts.get("screen")
        detail = (f"This screen is {screen[0]}x{screen[1]}. Beach Life needs "
                  "1920x1080, or gamescope to fit it." if screen
                  else result.detail)
        return View(Kind.BLOCKED, "This screen needs gamescope", detail,
                    "none", made=made, blocked=result, facts=facts)
    if code == "windows-copy":
        return View(Kind.BLOCKED, "Remastered for Windows",
                    "Install again here to play it on Linux. Windows will "
                    "need its own install run again.", "install-here",
                    made=made, blocked=result, facts=facts)
    if code == "loader-missing":
        return View(Kind.BLOCKED, "The remaster's files are incomplete",
                    result.detail, "choose-folder", made=made, blocked=result,
                    facts=facts)
    if code == "language-not-remastered":
        return View(Kind.BLOCKED, "This language is not remastered",
                    result.detail, "choose-folder", made=made, blocked=result,
                    facts=facts)
    return View(Kind.BLOCKED, result.detail, "", "none", made=made,
                blocked=result, facts=facts)


def _classify(game_dir, probe=None, screen=launch._ASK) -> View:
    if game_dir is None or not _holds_the_game(game_dir):
        return View(Kind.NO_GAME, "Where is your Beach Life?", "", "none")
    try:
        made = manifest.read(game_dir)
    except manifest.ManifestError as exc:
        # A player-facing title and the way out; the path and the JSON
        # error go to Details.
        return View(Kind.REFUSED, DAMAGED, WAY_OUT, "choose-folder",
                    log=[str(exc)])

    if made is not None:
        have, mine = _version(made.version), _version(steps.REMASTER_VERSION)
        if have is None or mine is None:
            return View(Kind.REFUSED,
                        f"Cannot compare this game's remaster ({made.version}) "
                        f"with this launcher's ({steps.REMASTER_VERSION}).",
                        WAY_OUT, "none", made=made)
        if have > mine:
            return View(Kind.REFUSED,
                        "This game was remastered by a newer launcher "
                        f"({made.version}).", "", "none", made=made)
        if have < mine or not made.loader:
            # An empty loader is a 1.2 to 1.4 install, which patched the exe
            # on disk: outdated whatever the version number says.
            return View(Kind.OUTDATED,
                        f"Remaster {made.version} installed; this launcher "
                        f"has {steps.REMASTER_VERSION}", "", "update",
                        made=made)
        extra = {}
        if probe is not None:
            extra["wine_probe"] = probe
        if screen is not launch._ASK:
            extra["screen"] = screen
        result = launch.check(game_dir, **extra)
        facts = {}
        if screen is not launch._ASK:
            facts["screen"] = screen
        if isinstance(result, launch.Blocked):
            if result.code == "small-screen" and probe is not None:
                found, _ = probe()          # held: check just asked it
                if found is not None:
                    facts["wine"] = _wine_text(found)
            return _blocked_view(result, made, facts)
        if result.wine is not None:
            facts["wine"] = _wine_text(result.wine)
        detail = (f"Remaster {made.version} · Game v1.1 {made.edition} · "
                  f"{_resolution(game_dir, made)} · {game_dir}")
        return View(Kind.READY, "Ready to play", detail, "play", made=made,
                    facts=facts)

    report = preflight.check(game_dir)
    if report.ok:
        return View(Kind.ORIGINAL, "Not remastered yet", _original_detail(report),
                    "install-remaster", report=report)
    # By the state, not the messages' order: for an unwritable folder the
    # first line is still "original and unmodified".
    title = report.reason or report.state.value
    if (report.state is preflight.State.NOT_WRITABLE
            and platforms.current().can_elevate()):
        return _refused(title, "restart-elevated", report=report)
    return _refused(title, report=report)


BACKED_UP_FIRST = ("Your original files are backed up first, and one click "
                   "puts them back.")


def _original_detail(report) -> str:
    """The dock's one line for a game the launcher can remaster. A
    copy-protected copy says so (`PROTECTED_ADVISORY`, one dock line). A
    v1.0 copy's notice is the folder tile's line (four tile lines: it does
    not fit the dock), and its update stays after Uninstall, so the backup
    line would not be true: "" (the window shows the folder)."""
    if report.protected:
        return preflight.PROTECTED_ADVISORY
    if report.needs_update:
        return ""
    return BACKED_UP_FIRST


def _can_restore(game_dir, view) -> bool:
    if view.kind is Kind.NO_GAME:
        return False
    if view.made is not None:
        return True
    try:
        return bool(backup.exists(game_dir))
    except Exception:                                  # noqa: BLE001
        return False


def _linux_facts() -> dict:
    """On Linux the screen (read once: `(w, h)` or None) and whether
    gamescope is installed; on Windows nothing. Runs on the worker. When
    they cannot be read, only why ("facts_error", for the window's log)."""
    try:
        plat = platforms.current()
        if plat.NAME != "linux":
            return {}
        return {"screen": plat.screen_size(),
                "gamescope": shutil.which("gamescope") is not None}
    except Exception as exc:                           # noqa: BLE001
        return {"facts_error": "Could not read the screen size or look for "
                               f"gamescope: {exc}"}


def classify(game_dir, wine_probe=None) -> View:
    """`wine_probe`: the window's `WineProbe`, so Wine is looked up once per
    window; without one, `launch.check` probes for itself (Windows) or a
    probe local to this call shares the lookup (Linux)."""
    facts = _linux_facts()
    try:
        if "screen" in facts:
            view = _classify(game_dir, wine_probe or WineProbe(),
                             facts["screen"])
        else:
            view = _classify(game_dir, wine_probe)
    except Exception as exc:
        view = _refused(f"Could not check this folder: {exc}")
        view.facts.update(facts)
        return view
    view.facts.update(facts)
    view.can_restore = _can_restore(game_dir, view)
    return view


# --- before a run: refused, nothing changed, why, and what to press -------------

UNWRITABLE = "This folder cannot be written to."
NOT_REMASTERED = "This game is not remastered yet; install it first."
NOTHING_TO_UNDO = "No backup of the original game here; nothing to undo."
# The runs that need a remaster to work on.
ON_A_REMASTER = ("repair", "update", "apply", "apply-reinstall")


@dataclass
class Refusal:
    """A run refused before it changed anything: what the home dock says
    (`title`, `detail`; an empty detail keeps the folder's) and what its
    button offers (`action`: "restart-elevated", or "none" for the state's
    own button). `code`: "running", "busy", "unwritable", "not-remastered"
    or "refused"."""
    code: str
    title: str
    detail: str = ""
    action: str = "none"


def _refusal(code, reason=""):
    """The player-facing Refusal for `code` (`reason` for "refused" and
    "busy")."""
    if code == "running":
        return Refusal("running", runner.RUNNING)
    if code == "busy":
        # the runner's own words: a folder's, or the Wine download's
        return Refusal("busy", reason or runner.BUSY)
    if code == "unwritable":
        plat = platforms.current()
        return Refusal("unwritable", UNWRITABLE, plat.unwritable_advice(),
                       "restart-elevated" if plat.can_elevate() else "none")
    return Refusal(code, reason)


def explain(refused: "runner.Refused") -> Refusal:
    """The runner's own refusal (a run it stopped before any change), in
    the dock's words; the runner's detail (after the 1.1 update: the update
    stays) on the detail line, where the refusal has none of its own."""
    detail = getattr(refused, "detail", "")
    try:
        r = _refusal(refused.code, refused.reason)
    except Exception:                                  # noqa: BLE001
        r = Refusal("refused", refused.reason)
    if detail and not r.detail:
        r.detail = detail
    return r


def check_run(kind, game_dir, target=None) -> Refusal | None:
    """Before a run that writes (the window's RUNS), on the worker: the
    game running, the run's subject missing (a remaster to repair, update
    or apply; a backup to uninstall), a folder this process cannot write.
    "install-disc" checks its `target`, which may not exist yet. None when
    the run may start; the runner still has the last word (the game can
    start in between). Never raises: a check that cannot run lets the run
    decide."""
    try:
        folder = Path(target if kind == "install-disc" else game_dir)
        plat = platforms.current()
        if lock.held(runner.disc_lock_path(folder) if kind == "install-disc"
                     else runner.lock_path(folder)):
            return _refusal("busy")
        if plat.game_running(folder):
            return _refusal("running")
        if kind in ON_A_REMASTER:
            try:
                if manifest.read(folder) is None:
                    return Refusal("not-remastered", NOT_REMASTERED)
            except manifest.ManifestError:
                return Refusal("refused", DAMAGED, WAY_OUT)
        if kind == "uninstall" and not backup.exists(folder):
            return Refusal("refused", NOTHING_TO_UNDO)
        if not preflight.writable(folder):
            return _refusal("unwritable")
    except Exception:                                  # noqa: BLE001
        return None
    return None


DISC_DETAIL = ("The game is unpacked from your disc image and checked file "
               "by file, then remastered.")
# A v1.0 disc and a protected one, before INSTALL, on the dock's one line
# beside it: the constraint sentences (preflight.V10_NOTICE, 892 px, and
# PROTECTED_ADVISORY, 471 px) do not fit there together (about 800 px), so
# these keep their facts: version 1.0, Eidos' official 1.1 patch, internet
# needed; copy-protected, SecuROM, asks for its disc. The whole sentences are
# in Details.
DISC_V10 = ("Version 1.0: updated to 1.1 with Eidos' official patch "
            "(internet needed).")
DISC_PROTECTED = "Copy-protected (SecuROM): the game asks for its disc."


def _disc_detail(report) -> str:
    """The dock's line for a disc the launcher can install: what a v1.0 or
    protected disc means for the player, else how the install goes."""
    if report.version == "1.0":
        return DISC_V10 + (f" {DISC_PROTECTED}" if report.protected else "")
    if report.protected:
        return preflight.PROTECTED_ADVISORY
    return DISC_DETAIL


def check_disc(disc_path, target_dir, payload_dir) -> View:
    """DISC_READY when the disc can be installed (the English v1.1 disc the
    payload knows, or a UK or European disc taken by its header), else
    REFUSED."""
    facts = _linux_facts()
    try:
        manifest_file = disc.manifest_path(payload_dir)
        if not Path(manifest_file).is_file():
            raise disc.DiscError("payload is missing disc/english.json")
        known = disc.load_manifest(manifest_file)
        with disc.open_source(disc_path) as source:
            report = disc.recognise(source, known)
        if not report.ok:
            # the tile shows the first line; the rest goes to Details
            return _refused(report.messages[0] if report.messages
                            else "This is not the Beach Life disc.",
                            log=list(report.messages[1:]))
        # The language installed when the player chooses none, and the space
        # that one needs (the languages differ by a few hundred bytes).
        language = disc.choose_language(report)
        gb = round(disc.space_needed(report.files[language]) / 1e9, 1)
    except disc.DiscError as exc:
        return _refused(str(exc))
    except Exception as exc:
        return _refused(f"Could not check this disc: {exc}")
    # the title on the tile; the languages and the whole v1.0 and protection
    # notices to Details, their short forms on the dock's line
    return View(Kind.DISC_READY, "Ready to install",
                _disc_detail(report), "install",
                facts={**facts, "disc": report.title or DISC_NAME,
                       "needs_gb": gb, "target": str(target_dir),
                       "languages": list(report.languages),
                       "language": language, "version": report.version,
                       "protected": report.protected},
                log=list(report.messages[1:]))
