"""Recognise a game folder before touching a single byte of it.

Every check here is read-only. The installer must be able to tell a player
their build is unsupported BEFORE they click Install, and must never patch a
binary it does not recognise: `patch_beachlife.py` works by absolute file
offset, and those offsets are valid for exactly one image. Applied to anything
else they produce a corrupt exe that looks installed.

The five states, and what each means for the player:

    FRESH               original, unmodified game -- install normally (a
                        v1.0 copy whose exe the supported official patch
                        updates too, with `needs_update`: the install
                        updates it to 1.1 with that patch first)
    REINSTALL          a previous install: a pristine BeachLife-backup.exe
                        from a 1.2 to 1.4 run, or (the loader's installs,
                        which never write the exe) a pristine BeachLife.exe
                        with the remaster's manifest. Everything is rebuilt
                        from the originals. Safe to repeat any number of times.
    PATCHED_NO_BACKUP   modified, and the original is gone. Nothing here can
                        recover it; the game has to be reinstalled.
    UNKNOWN_BUILD       not the build this remaster supports (or a v1.0
                        copy the supported official patch does not update)
    UNSUPPORTED_EDITION the localised edition the game is set to has menu
                        scripts that do not match the layout the remaster
                        patches (another language that does not match is
                        only left out: Report.left_out). See editions.py.
    NOT_A_GAME_FOLDER   wrong folder, or an incomplete install

Only FRESH and REINSTALL are installable.
"""
import ctypes
import hashlib
import os
import shutil
import struct
import sys
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from installer import ble_diff, editions, exebuild, manifest, platforms, protection
# The language table lives in editions.py; re-exported for callers here.
from installer.editions import EDITIONS, ENGLISH, Edition  # noqa: F401

PRISTINE_EXE_MD5 = "e1ba27d63a379b83093abc1c67a31bea"
PRISTINE_EXE_SIZE = 1_617_920

EXE_NAME = "BeachLife.exe"
BACKUP_NAME = "BeachLife-backup.exe"
LEGACY_BACKUP_NAME = "BeachLife-old.exe"
MARKER_DIR = ".remaster"
REINSTALL_LOADER = ("Found a previous install. Re-installing rebuilds "
                    "everything from the original files, so this is safe "
                    "to repeat.")

REQUIRED_DIRS = [
    os.path.join("Data", "Screens"),
    os.path.join("Data", "Fonts"),
    os.path.join("Data", "Sprites"),
    os.path.join("Data", "Script", "GUI"),
]
REQUIRED_FILES = [
    os.path.join("Data", "Sprites", "BLSprite.hdr"),
    os.path.join("Data", "Sprites", "BLSprite.dat"),
]
# The text file is required too, but WHICH one depends on the edition.

# Added when a v1.1 copy's exe is SecuROM-wrapped: allowed, not refused.
PROTECTED_ADVISORY = (
    "This copy is copy-protected (SecuROM): the game asks for its disc when it "
    "starts.")

ISSUES_URL = "https://github.com/atix07/BeachLife-Remaster/issues"

def default_patch_dir() -> Path:
    """Where the `.ble` patches are: the frozen payload, or the source tree."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "payload" / "ble"   # noqa: SLF001
    return Path(__file__).resolve().parent / "data" / "ble"


SPRITE_DAT = os.path.join("Data", "Sprites", "BLSprite.dat")

# The game version is a float in .rdata; VA == file offset + 0x400000. Only
# known-valid on the build we support, so on anything else this is a HINT and
# is worded as one.
GAME_VERSION_OFF = 0x0F4D44
SUPPORTED_VERSION = 1.1

# Headroom on top of the measured archive cost: backups of the screens, fonts
# and scripts, the rebuilt exe, and the blocks --import appends.
SPACE_MARGIN = 150 * 1024 * 1024


class State(Enum):
    FRESH = "fresh"
    REINSTALL = "reinstall"
    PATCHED_NO_BACKUP = "patched-no-backup"
    UNKNOWN_BUILD = "unknown-build"
    UNSUPPORTED_EDITION = "unsupported-edition"
    NOT_A_GAME_FOLDER = "not-a-game-folder"
    NOT_WRITABLE = "not-writable"


@dataclass
class Report:
    state: State
    game_dir: str
    source_exe: str = ""
    md5: str = ""
    size: int = 0
    version_hint: float | None = None
    edition: str | None = None
    messages: list[str] = field(default_factory=list)
    # The sentence that refused a recognised game (the unwritable folder's),
    # which is NOT messages[0]: that is still the state's own line ("Beach
    # Life v1.1, original and unmodified.").
    refusal: str = ""
    # The warnings that do not refuse (low disk space, Program Files, a
    # localised edition's note), most important first; also in `messages`.
    advisories: list[str] = field(default_factory=list)
    # The exe (or a backup) is SecuROM-wrapped; the copy is still accepted.
    protected: bool = False
    # A v1.0 copy (FRESH): the install updates it to 1.1 with the official
    # patch first (runner.update_to_v11), then runs preflight again.
    needs_update: bool = False
    # The languages this folder offers: every edition it holds whose scripts
    # pass the dry run, in `EDITIONS` order (names).
    languages: list[str] = field(default_factory=list)
    # The editions it holds that the dry run left out: name -> first problem.
    left_out: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """Whether installing is allowed. Warnings do not clear this flag."""
        return self.state in (State.FRESH, State.REINSTALL)

    @property
    def reason(self) -> str:
        """The one line that says what this folder is, or why it is refused:
        chosen by the state, never by the messages' order."""
        if self.refusal:
            return self.refusal
        return self.messages[0] if self.messages else ""


def md5_of(path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def version_hint(path) -> float | None:
    """Read the version float. A GUESS on any build but the supported one."""
    try:
        with open(path, "rb") as f:
            f.seek(GAME_VERSION_OFF)
            raw = f.read(4)
    except OSError:
        return None
    if len(raw) != 4:
        return None
    value = round(struct.unpack("<f", raw)[0], 4)
    return value if 0.5 <= value <= 9.0 else None


def _atoi(text: str) -> int:
    """C `atoi`, which is what the INI loader at 0x004E7C40 calls."""
    text = text.lstrip()
    sign, i = 1, 0
    if text[:1] in ("+", "-"):
        sign, i = (-1 if text[0] == "-" else 1), 1
    digits = ""
    while i < len(text) and "0" <= text[i] <= "9":   # not isdigit(): "²"
        digits += text[i]
        i += 1
    return sign * int(digits) if digits else 0


def ini_language_text(ini_path) -> str | None:
    """The text after `[Language] Language=` in the INI file at `ini_path`
    (stripped), or None if the file or the key is not there.

    Read the way GetPrivateProfileString reads it: section and key names are
    case-insensitive, whitespace around them is ignored.
    """
    try:
        raw = Path(ini_path).read_bytes()
    except OSError:
        return None
    section = None
    for line in raw.decode("latin-1").splitlines():
        line = line.strip()
        if line.startswith("[") and "]" in line:
            section = line[1:line.index("]")].strip().lower()
        elif section == "language" and "=" in line:
            key, value = line.split("=", 1)
            if key.strip().lower() == "language":
                return value.strip()
    return None


def ini_language(game_dir) -> int | None:
    """`[Language] Language=` from BeachLife.ini, or None if it is not set."""
    value = ini_language_text(Path(game_dir) / "BeachLife.ini")
    return None if value is None else _atoi(value)


def detect_edition(game_dir) -> tuple[Edition, str]:
    """Which language the game will load, and how we know.

    The INI is what the exe reads, so it decides when it is set. Without
    it, the text file on disk is the only evidence: English if text_uk.ble
    is there, otherwise whichever localised text file is.
    """
    value = ini_language(game_dir)
    if value is not None:
        edition = EDITIONS[value] if 0 <= value < len(EDITIONS) else ENGLISH
        return edition, f"BeachLife.ini sets Language={value}"
    data = Path(game_dir) / "Data"
    if (data / ENGLISH.text).is_file():
        return ENGLISH, f"Data\\{ENGLISH.text} is present"
    for edition in EDITIONS[1:]:
        if (data / edition.text).is_file():
            return edition, f"Data\\{edition.text} is present"
    return ENGLISH, "no language is set"


VERSION_KEY = "MAINMENU_VERSION"   # in v1.1's text file; v1.0 has no version badge

# What every refusal of a copy the remaster cannot take ends up saying: the
# one build of the game it fits. The patch file is made for one v1.1 build
# (exebuild): the English exe of the later English CD, and the same build
# SecuROM-wrapped, which Eidos' Polish 1.1 patch makes on the European
# pressing. Eidos' European and UK patches make another build.
SUPPORTED_BUILD = (
    f"The remaster fits one build of the game: the version 1.1 {EXE_NAME} of "
    f"the later English CD (md5 {PRISTINE_EXE_MD5}, {PRISTINE_EXE_SIZE:,} "
    f"bytes), and the same build copy-protected, as Eidos' Polish 1.1 patch "
    f"makes it on the European pressing.")
NOTHING_CHANGED = "Nothing has been changed."
# The end of a refusal's first line, which is all the window shows of it (the
# folder tile wraps it in at most 4 lines: tests/test_refusal_fit.py).
NOT_THE_BUILD = "is a build of the game the remaster does not fit."
# A localised folder whose exe is the build: it says what is missing instead.
LOCALISED_SCRIPTS = (f"Its {EXE_NAME} is the build the remaster fits; only "
                     f"the menu scripts of this language are not.")
# The US release (per OpenBeach's sources) has its own exe and text.
US_EXE_NAME = "SpringBreak.exe"
# Where a copy the remaster cannot take can still be played (owner,
# 2026-12-08). OpenBeach is an engine remake that reads every retail edition's
# data from the player's own disc and never runs the protected exe.
OPENBEACH = ("Another way to play it: OpenBeach (https://openbeach.app), a free, "
             "open-source remake of Beach Life with built-in mod support, plays "
             "every retail edition from your own disc or .iso.")

# A v1.0 copy whose exe the supported official patch takes is installable:
# the install updates it to 1.1 with that patch first
# (runner.update_to_v11), then preflight runs again.
V10_STATE = "Beach Life v1.0, the original release."
V10_NOTICE = ("This copy is version 1.0. The launcher updates it to 1.1 with "
              "Eidos' official patch, downloaded from patches-scrolls.de "
              "(internet needed), then remasters it.")
# Any other v1.0 copy is refused before anything is fetched or written.
V10_NOT_COVERED = (f"This copy is version 1.0, but its {EXE_NAME} is not the "
                   f"original v1.0 exe the official 1.1 update accepts: "
                   f"another pressing, or a changed exe. {NOTHING_CHANGED}")
V10_OTHER_BUILDS = ("The launcher updates only the European pressing that "
                    "Eidos' Polish 1.1 patch takes, in any of its five "
                    "languages. The first English disc, and the European "
                    "pressings Eidos' European 1.1 patch takes, become "
                    "another build of the game at version 1.1, which the "
                    "remaster does not fit.")

# Eidos' official 1.1 patch that takes a v1.0 copy to the build the remaster
# fits: the Polish one, which covers every language of the European pressing
# it updates. The European and UK patches write another build, so they are
# not candidates (data/patches.json lists only this one).
PATCH_PL = "blife11pl.zip"
LAYOUTS = (None, "uk", "euro")
# A language the copy holds whose files the remaster does not fit: an
# advisory (the folder tile shows it in at most 4 lines); its first problem
# is the message after it, for Details.
LEFT_OUT = ("{name} is left out: its menu scripts do not fit the remaster. "
            "The install remasters the other languages.")


def text_has_v11_key(game_dir, edition) -> bool | None:
    """Does the edition's text file (every byte XOR 0xFF, UTF-16LE) hold the
    v1.1 version-badge key? None when it cannot be read or decoded."""
    try:
        raw = (Path(game_dir) / "Data" / edition.text).read_bytes()
        text = ble_diff.decode(raw).encode("latin-1").decode("utf-16-le")
    except (OSError, UnicodeError):
        return None
    return VERSION_KEY in text


def is_v11_build(exe, digest=None) -> bool:
    """The supported v1.1 build: the English original by its md5, or the same
    build wrapped (the exe Eidos' Polish patch makes) by its build hash."""
    return (digest or md5_of(exe)) == PRISTINE_EXE_MD5 or exebuild.is_v11(exe)


def looks_like_v10(game_dir, edition) -> bool:
    """True when neither exe is the supported one and the edition's text file
    lacks the v1.1 version-badge key. False when the text cannot be read or
    decoded."""
    game_dir = Path(game_dir)
    for name in (EXE_NAME, BACKUP_NAME, LEGACY_BACKUP_NAME):
        exe = game_dir / name
        try:
            if exe.is_file() and is_v11_build(exe):
                return False
        except OSError:
            return False
    return text_has_v11_key(game_dir, edition) is False


def patch_for(edition, layout=None) -> list[str]:
    """The official patches that may update a v1.0 copy of this edition (a
    disc's `layout` decides over the language), in the order they are
    tried: Eidos' Polish patch for every European language, none for
    English (the first English disc's patch makes another build). Only
    names the pinned list (`patches.json`) knows."""
    from installer import patch_fetch
    if layout not in LAYOUTS:
        raise ValueError(f"unknown layout {layout!r}; expected one of {LAYOUTS}")
    if layout == "uk" or (layout is None and edition.is_english):
        return []
    try:
        known = patch_fetch.load_pinned()
    except patch_fetch.FetchError:
        return []
    return [name for name in (PATCH_PL,) if name in known]


def v10_patch(data: bytes, edition, layout=None) -> str | None:
    """The candidate patch (`patch_for`) that updates this v1.0 exe, known
    by its pinned old exe (the patch's own checksum and the size), or None.
    Reads nothing but `data`."""
    from installer import patch_fetch, v11patch
    names = patch_for(edition, layout)
    if not names:
        return None
    try:
        known = patch_fetch.load_pinned()
    except patch_fetch.FetchError:
        return None
    exe = (v11patch.checksum(data), len(data))
    return next((n for n in names if known[n].old_exe == exe), None)


def protected_exe(game_dir) -> Path | None:
    """The first of the live exe and the backups that is SecuROM-wrapped
    and is not the v1.1 build (which is accepted)."""
    for name in (EXE_NAME, BACKUP_NAME, LEGACY_BACKUP_NAME):
        exe = Path(game_dir) / name
        if (exe.is_file() and protection.file_is_securom(exe)
                and not exebuild.is_v11(exe)):
            return exe
    return None


def any_wrapped(game_dir) -> bool:
    """Whether the live exe or a backup is SecuROM-wrapped."""
    return any((Path(game_dir) / n).is_file()
               and protection.file_is_securom(Path(game_dir) / n)
               for n in (EXE_NAME, BACKUP_NAME, LEGACY_BACKUP_NAME))


def _protected(game_dir, edition, exe: Path) -> Report:
    """A copy whose exe (or backup) is copy-protected and is not the build
    the remaster fits (a wrapped exe of the build is accepted): for one, a
    copy Eidos' European or UK 1.1 patch updated. Never patchable."""
    r = Report(State.UNKNOWN_BUILD, str(game_dir), str(exe), md5_of(exe),
               exe.stat().st_size, edition=edition.name)
    version = {True: ", version 1.1", False: ", version 1.0", None: ""}[
        text_has_v11_key(game_dir, edition)]
    r.messages = [
        f"This is the {edition.name} edition of Beach Life{version}, and its "
        f"{exe.name} {NOT_THE_BUILD}",
        f"This {exe.name} is copy-protected (SecuROM), which the remaster "
        f"allows, but it is not the version 1.1 build the remaster's patch "
        f"file is made for (md5 {r.md5}, {r.size:,} bytes).",
        SUPPORTED_BUILD, OPENBEACH, NOTHING_CHANGED]
    return r


def _v10_not_covered(game_dir, edition, exe: Path, data: bytes) -> Report:
    """A v1.0 copy whose exe the supported official patch does not update:
    refused before anything is fetched or written."""
    r = Report(State.UNKNOWN_BUILD, str(game_dir), str(exe),
               hashlib.md5(data).hexdigest(), len(data), edition=edition.name)
    r.messages = [V10_NOT_COVERED, V10_OTHER_BUILDS, OPENBEACH]
    return r


def _v10(game_dir, edition) -> Report:
    """A v1.0 copy, wrapped or not: installable, with the update first, when
    its exe is the one the supported official patch updates (`v10_patch`);
    any other v1.0 copy is refused here, before INSTALL.

    Its scripts are v1.0 ones, so they are not dry-run here (they would not
    fit the remaster's patches): the install runs preflight again after the
    update, and that run decides the languages. Whether the official patch
    knows every other file is its prescan's call, made before anything is
    written. Only the folder's writability (and the disk space) is judged
    now, as for any copy."""
    exe = Path(game_dir) / EXE_NAME
    data = exe.read_bytes()
    if v10_patch(data, edition) is None:
        return _v10_not_covered(game_dir, edition, exe, data)
    r = Report(State.FRESH, str(game_dir), str(exe),
               hashlib.md5(data).hexdigest(), len(data), edition=edition.name,
               needs_update=True, protected=any_wrapped(game_dir))
    r.messages = [V10_STATE, V10_NOTICE]
    r.advisories = [V10_NOTICE]
    if r.protected:
        r.messages.append(PROTECTED_ADVISORY)
        r.advisories.append(PROTECTED_ADVISORY)
    _advisories(Path(game_dir), r)
    return r


def _unsupported_edition(game_dir, edition, evidence, problems) -> Report:
    """A localised edition whose scripts the remaster cannot patch safely."""
    exe = Path(game_dir) / EXE_NAME
    digest, size = md5_of(exe), exe.stat().st_size
    r = Report(State.UNSUPPORTED_EDITION, str(game_dir), str(exe), digest,
               size, version_hint(exe), edition.name)
    r.messages.append(
        f"This is the {edition.name} edition of Beach Life ({evidence}), and "
        f"its menu scripts are not laid out the way the remaster expects.")
    r.messages.append(
        f"The remaster rebuilds the menus by patching them line by line, and "
        f"would rather stop than guess: installing anyway could leave the "
        f"menus laid out for 800x600 and crash at the first loading screen. "
        f"Nothing has been changed.")
    r.messages.extend("  " + p for p in problems)
    if is_v11_build(exe, digest):
        r.messages.append(LOCALISED_SCRIPTS)
    else:
        r.messages += [
            f"Its {EXE_NAME} is not the build the remaster fits either "
            f"(md5 {digest}, {size:,} bytes).",
            SUPPORTED_BUILD]
    r.messages.append(OPENBEACH)
    return r


def scripts_to_patch(game_dir) -> Path:
    """The menu scripts the install will patch. When an installer backup
    exists the install restores it first, so its copies count, not the live
    ones (which are the remaster's own after an install)."""
    from installer import backup
    saved = backup.backup_root(game_dir) / editions.GUI_DIR
    if backup.exists(game_dir) and saved.is_dir():
        return saved
    return Path(game_dir) / editions.GUI_DIR


def _scripts_modified(game_dir, edition, problems) -> Report:
    """Menu scripts already changed, with no stock copy to start from."""
    exe = Path(game_dir) / EXE_NAME
    r = Report(State.PATCHED_NO_BACKUP, str(game_dir), str(exe),
               md5_of(exe), exe.stat().st_size, version_hint(exe),
               edition.name)
    r.messages.append(
        "This folder's menu scripts have already been changed, and the "
        "installer has no backup of the original ones, so it cannot patch "
        "them safely. Nothing has been changed.")
    r.messages.extend("  " + p for p in problems)
    r.messages.append(
        "Put back the game's original files in Data\\Script\\GUI (or "
        "reinstall the game), then run the installer again.")
    return r


def default_scripts_dir(patch_dir=None) -> Path:
    """Where the toolchain is: beside the `.ble` patches in a payload (the
    frozen installer's, or one runner.install passes), else the source tree's
    installer/scripts."""
    if patch_dir is not None and (Path(patch_dir).parent / "scripts").is_dir():
        return Path(patch_dir).parent / "scripts"
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "payload" / "scripts"   # noqa: SLF001
    return Path(__file__).resolve().parents[1] / "scripts"


def check_hud_scripts(game_dir, scripts_dir=None) -> list[str]:
    """Dry-run the HUD tier generator on the folder's own stock HUD scripts
    (GUI.ble, GUI_Polish.ble), in memory, at every tier: exactly what
    make_hud_tier will build at the end of the install, with the same parser
    checks. Returns the generator's refusals; [] when it accepts them."""
    return [p for ps in hud_problems(game_dir, scripts_dir).values()
            for p in ps]


def hud_problems(game_dir, scripts_dir=None) -> dict[str, list[str]]:
    """`check_hud_scripts`, by script: {"GUI_Polish.ble": [...]} for each
    stock HUD script the generator refuses.

    Only the scripts are judged. If the toolchain or the sprite archive's
    header cannot be read, that is for the rest of the install to report, so
    this returns []. The pristine header gives the same tier scripts as the
    installed one: the remaster's sprite imports are front-end art that no
    HUD script names."""
    gui = Path(game_dir) / editions.GUI_DIR
    try:
        d = str(scripts_dir or default_scripts_dir())
        if d not in sys.path:
            sys.path.insert(0, d)
        import make_hud_tier as M
        stock = [n for n in M.STOCK_SCRIPTS if (gui / n).is_file()]
        if not stock:
            return {}
        p = M.paths(str(game_dir))
        dims = M.sprite_dims(M.B.Archive(p["hdr"], p["dat"]))
    except Exception:                                  # noqa: BLE001
        return {}
    # Only the generator's designed refusals (ValueError) refuse the folder.
    # Anything else -- a script that cannot be read, an error inside the
    # generator -- is not this dry run's to judge: the install's own
    # make_hud_tier step meets it, reports it and rolls back. Nothing may
    # escape from here: the GUI runs preflight on the Tk thread.
    problems = {}
    for name in stock:
        try:
            data = (gui / name).read_bytes()
        except Exception:                              # noqa: BLE001
            continue
        for tier in sorted(M.T.TIERS):
            try:
                M.scale_hud.make_tier_script(data, tier, dims)
            except ValueError as exc:
                problems.setdefault(name, []).append(
                    f"{name}, the {M.T.TIERS[tier]}x HUD: {exc}")
            except Exception:                          # noqa: BLE001
                pass
    return problems


def _unfit_hud(game_dir, edition, problems) -> Report:
    """A folder whose in-game HUD script the tier generator refuses."""
    exe = Path(game_dir) / EXE_NAME
    r = Report(State.UNSUPPORTED_EDITION, str(game_dir), str(exe),
               md5_of(exe), exe.stat().st_size, version_hint(exe), edition.name)
    # Four lines at most in the folder tile (tests/test_refusal_fit.py).
    r.messages.append(
        "This folder's in-game HUD script differs from the stock one, so the "
        "remaster's 1.25x / 1.75x HUD cannot be built: the install would "
        "stop and roll back. Nothing has been changed.")
    r.messages.extend("  " + p for p in problems)
    r.messages.append(
        f"Please open an issue at {ISSUES_URL} and include the lines above.")
    return r


def _missing_fonts(game_dir, edition, evidence, problems) -> Report:
    """The edition the game is set to lacks fonts its scripts name."""
    exe = Path(game_dir) / EXE_NAME
    r = Report(State.UNSUPPORTED_EDITION, str(game_dir), str(exe),
               md5_of(exe), exe.stat().st_size, version_hint(exe), edition.name)
    # Four lines at most in the folder tile (tests/test_refusal_fit.py).
    r.messages.append(
        f"The {edition.name} edition ({evidence}) lacks fonts in Data\\Fonts "
        f"that its menus and HUD use, so the HUD cannot be built. "
        f"{NOTHING_CHANGED}")
    r.messages.extend("  " + p for p in problems)
    r.messages.append(
        f"Copy the missing font files from the {edition.name} game's own "
        f"Data\\Fonts folder, then run the installer again.")
    return r


def space_needed(game_dir) -> int:
    """Free bytes the install needs, measured rather than guessed.

    The dominant cost is not ours: `blsprite.py --import` copies the whole
    sprite archive to `modding/backup/Sprites/` the first time it runs, and
    that archive is 467 MB in the shipped game. Everything else together is
    a rounding error beside it.
    """
    dat = Path(game_dir) / SPRITE_DAT
    archive = dat.stat().st_size if dat.is_file() else 0
    return archive + SPACE_MARGIN


def free_space(path) -> int:
    try:
        return shutil.disk_usage(str(path)).free
    except OSError:
        return 0


def _under_program_files(game_dir: Path) -> bool:
    if platforms.current().NAME != "windows":
        return False
    low = str(game_dir).replace("/", "\\").lower()
    return "\\program files" in low or low.startswith("program files")


def writable(folder) -> bool:
    """Whether this process can write in `folder`, by trying: os.access()
    lies on Windows. A folder that does not exist yet (a disc install's
    target) counts when it could be made: a folder is made and removed in
    its nearest existing parent (a player may make folders in C:\\, not
    files). The probe is unique and removed on every path -- the folder is
    left as it was found. The one write probe: preflight, the launcher's
    pre-run check and the window all ask this."""
    folder = Path(folder)
    name = f".remaster-write-test-{os.getpid()}"
    try:
        if folder.is_dir():
            probe = folder / name
            probe.write_bytes(b"")
            try:
                probe.unlink()
            except OSError:
                pass
            return True
        if folder.exists():
            return False                 # a file where the folder would go
        parent = folder.parent
        while not parent.is_dir():
            if parent.parent == parent:
                return False
            parent = parent.parent
        probe = parent / name
        probe.mkdir()
        try:
            probe.rmdir()
        except OSError:
            pass
        return True
    except (OSError, ValueError):
        return False


def _advisories(game_dir: Path, r: Report) -> None:
    """Warnings, and the one condition that turns a good state into a refusal.

    An unwritable folder is NOT an advisory. It used to be one, and the result
    was an install that started, failed inside `backup.create()` with a raw
    `[WinError 5] Access is denied`, and left the player with a generic
    "Unexpected error" after preflight had already printed the reason. If we
    know it cannot work, the install must not be offered.
    """
    needed = space_needed(game_dir)
    free = free_space(game_dir)
    if free < needed:
        r.messages.append(
            f"Only {free / 1e9:.1f} GB free on this drive; about "
            f"{needed / 1e9:.1f} GB is needed, mostly for a one-time backup "
            f"of the sprite archive.")
        r.advisories.append(r.messages[-1])

    if not writable(game_dir):
        r.state = State.NOT_WRITABLE
        r.refusal = (
            "This folder cannot be written to, so the install would fail "
            "part way through. Close the game if it is running. "
            + platforms.current().unwritable_advice())
        r.messages.append(r.refusal)

    if _under_program_files(game_dir):
        r.messages.append(
            "The game is under Program Files. Windows may silently redirect "
            "changes to VirtualStore, which makes an install look like it "
            "worked when it did not. Moving the game elsewhere avoids this.")
        r.advisories.append(r.messages[-1])


def check(game_dir, patch_dir=None) -> Report:
    """Classify a folder. Reads only; writes nothing that survives the call.

    `patch_dir` holds the `.ble` patches; a localised edition is only
    installable if every one of them applies to its own scripts, and the only
    way to know is to try (in memory). Defaults to the bundled payload.
    """
    game_dir = Path(game_dir)
    exe = game_dir / EXE_NAME

    if not game_dir.is_dir() or not exe.is_file():
        r = Report(State.NOT_A_GAME_FOLDER, str(game_dir))
        if (game_dir / US_EXE_NAME).is_file():
            r.messages = [
                f"This is the US Virtual Resort: Spring Break release "
                f"({US_EXE_NAME}), a different program the remaster does not "
                f"fit.",
                SUPPORTED_BUILD, OPENBEACH, NOTHING_CHANGED]
            return r
        r.messages.append(
            f"No {EXE_NAME} in this folder. Choose the folder Beach Life is "
            f"installed in.")
        return r

    edition, evidence = detect_edition(game_dir)
    text = os.path.join("Data", edition.text)

    missing = [d for d in REQUIRED_DIRS if not (game_dir / d).is_dir()]
    missing += [f for f in REQUIRED_FILES + [text]
                if not (game_dir / f).is_file()]
    if missing:
        r = Report(State.NOT_A_GAME_FOLDER, str(game_dir), edition=edition.name)
        r.messages.append(
            "This does not look like a complete Beach Life install. Missing: "
            + ", ".join(missing))
        if text in missing and not edition.is_english:
            r.messages.append(
                f"{evidence}, which selects the {edition.name} text.")
        return r

    # A v1.0 copy, wrapped or not, is updated to 1.1 by the install when the
    # supported patch takes its exe, else refused (`_v10`). A wrapped exe
    # that is neither the v1.1 build nor v1.0 is named protected.
    if looks_like_v10(game_dir, edition):
        return _v10(game_dir, edition)
    exe_wrapped = protected_exe(game_dir)
    if exe_wrapped is not None:
        return _protected(game_dir, edition, exe_wrapped)

    # Every language the folder holds is dry-run, against the scripts the
    # install will really patch. English included: a folder whose scripts are
    # already patched, with no installer backup of the stock ones, used to
    # pass here and fail at step 7, after the exe was rebuilt. A language
    # that fails is left out; the one the game is set to must pass, or the
    # game would start in menus the remaster did not fit and crash at the
    # first loading screen. Each language's dry run is its menu scripts, its
    # own fonts (Polish's PhotoPol16 is not in an English folder) and its
    # HUD script's tiers (GUI_Polish.ble for Polish, GUI.ble otherwise).
    patches = patch_dir if patch_dir is not None else default_patch_dir()
    gui_dir = scripts_to_patch(game_dir)
    hud = hud_problems(game_dir, default_scripts_dir(patch_dir))
    held = editions.present(game_dir)
    if edition not in held:
        held.insert(0, edition)
    languages, left_out, notes = [], {}, []
    for e in held:
        # A missing script refuses a localised edition. English, the game's
        # language, leaves it for the install to report, as it always has;
        # English as another language is left out without it.
        problems, e_notes = editions.check_scripts(
            game_dir, e, patches, gui_dir=gui_dir,
            require=not e.is_english or e is not edition)
        if problems and e is edition:
            if edition.is_english:
                return _scripts_modified(game_dir, edition, problems)
            return _unsupported_edition(game_dir, edition, evidence, problems)
        fonts = [] if problems else editions.missing_fonts(game_dir, e)
        if fonts and e is edition:
            return _missing_fonts(game_dir, edition, evidence, fonts)
        unfit = [] if problems or fonts else hud.get(e.hud, [])
        if unfit and e is edition:
            return _unfit_hud(game_dir, edition, unfit)
        problems = problems or fonts or unfit
        if problems:
            left_out[e.name] = problems[0]
        else:
            languages.append(e.name)
            notes += [n for n in e_notes if n not in notes]
    # A HUD script no language here loads is still built by the install's
    # make_hud_tier, so it refuses the folder as before.
    stray = [p for name, ps in hud.items()
             if name not in {e.hud for e in held} for p in ps]
    if stray:
        return _unfit_hud(game_dir, edition, stray)

    r = _classify_exe(game_dir)
    r.edition = edition.name
    r.languages, r.left_out = languages, left_out
    r.protected = any_wrapped(game_dir)
    if r.protected and r.ok:
        r.messages.insert(1, PROTECTED_ADVISORY)
        r.advisories.insert(0, PROTECTED_ADVISORY)
    if not r.ok:
        return r
    said = []
    if not edition.is_english:
        said.append(
            f"{edition.name} edition ({evidence}): its menu scripts match, so "
            f"the remastered menus keep the {edition.name} buttons and text.")
    # The left-out line is an advisory in the folder tile; its problem (any
    # length) only in Details, under it.
    told = list(said)
    for name, problem in left_out.items():
        said.append(LEFT_OUT.format(name=name))
        told += [said[-1], f"  {problem}"]
    said += notes
    told += notes
    r.messages[1:1] = told
    r.advisories += said
    return r


def _classify_exe(game_dir) -> Report:
    """FRESH, REINSTALL, or one of the exe refusals, for a supported edition."""
    exe = game_dir / EXE_NAME
    backup = game_dir / BACKUP_NAME
    if not backup.is_file() and (game_dir / LEGACY_BACKUP_NAME).is_file():
        backup = game_dir / LEGACY_BACKUP_NAME

    # A backup outranks the live exe even when the live exe is also pristine:
    # it is the file every rebuild reads from, so it is the one that must be
    # right.
    if backup.is_file():
        digest, size = md5_of(backup), backup.stat().st_size
        if is_v11_build(backup, digest):
            r = Report(State.REINSTALL, str(game_dir), str(backup), digest,
                       size, version_hint(backup))
            r.messages.append(
                f"Found {backup.name} from a previous install. Re-installing "
                f"rebuilds everything from it, so this is safe to repeat.")
            _advisories(game_dir, r)
            return r
        r = Report(State.UNKNOWN_BUILD, str(game_dir), str(backup), digest, size)
        r.messages.append(
            f"{backup.name} is present but is not the original game exe "
            f"(md5 {digest}). Every patch is built from that file, so this "
            f"has to be sorted out first: delete it if you know the live "
            f"{EXE_NAME} is the original, otherwise reinstall the game.")
        return r

    digest, size = md5_of(exe), exe.stat().st_size
    if is_v11_build(exe, digest):
        # The loader's installs never write the exe, so the only sign of one
        # is the manifest. A folder with only a lock or a backup is not one.
        if manifest.path_for(game_dir).is_file():
            r = Report(State.REINSTALL, str(game_dir), str(exe), digest, size,
                       version_hint(exe))
            r.messages.append(REINSTALL_LOADER)
            _advisories(game_dir, r)
            return r
        r = Report(State.FRESH, str(game_dir), str(exe), digest, size,
                   version_hint(exe))
        r.messages.append("Beach Life v1.1, original and unmodified.")
        _advisories(game_dir, r)
        return r

    hint = version_hint(exe)
    # The folder the remaster owns; a lone run lock in it (made before this
    # check) says nothing about a patch.
    marker = game_dir / MARKER_DIR
    try:
        names = [p.name for p in marker.iterdir()] if marker.is_dir() else None
        patched = names is not None and (not names or names != ["lock"])
    except OSError:
        patched = marker.is_dir()
    state = State.PATCHED_NO_BACKUP if patched else State.UNKNOWN_BUILD
    r = Report(state, str(game_dir), str(exe), digest, size, hint)

    if patched:
        r.messages.append(
            "This game has been modified but its original exe is missing, so "
            "there is nothing to rebuild from. Reinstall Beach Life, then run "
            "this installer again.")
        return r

    r.messages.append(
        f"This {EXE_NAME} is not the build this remaster supports "
        f"(md5 {digest}, {size:,} bytes).")
    if hint is not None and abs(hint - SUPPORTED_VERSION) > 0.001:
        r.messages.append(
            f"It reads as version {hint:.1f} at the offset where v1.1 keeps "
            f"its version number, which suggests a different release -- but "
            f"that offset is only known to be valid on the supported build, "
            f"so treat it as a guess.")
    r.messages.append(SUPPORTED_BUILD)
    return r
