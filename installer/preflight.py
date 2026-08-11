"""Recognise a game folder before touching a single byte of it.

Every check here is read-only. The installer must be able to tell a player
their build is unsupported BEFORE they click Install, and must never patch a
binary it does not recognise: `patch_beachlife.py` works by absolute file
offset, and those offsets are valid for exactly one image. Applied to anything
else they produce a corrupt exe that looks installed.

The five states, and what each means for the player:

    FRESH               original, unmodified game -- install normally
    REINSTALL           a BeachLife-backup.exe from a previous run is present
                        and pristine, so everything is rebuilt from it. Safe
                        to repeat any number of times.
    PATCHED_NO_BACKUP   modified, and the original is gone. Nothing here can
                        recover it; the game has to be reinstalled.
    UNKNOWN_BUILD       not the build this remaster supports
    NOT_A_GAME_FOLDER   wrong folder, or an incomplete install

Only FRESH and REINSTALL are installable.
"""
import ctypes
import hashlib
import os
import shutil
import struct
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

PRISTINE_EXE_MD5 = "e1ba27d63a379b83093abc1c67a31bea"
PRISTINE_EXE_SIZE = 1_617_920

EXE_NAME = "BeachLife.exe"
BACKUP_NAME = "BeachLife-backup.exe"
LEGACY_BACKUP_NAME = "BeachLife-old.exe"
MARKER_DIR = ".remaster"

REQUIRED_DIRS = [
    os.path.join("Data", "Screens"),
    os.path.join("Data", "Fonts"),
    os.path.join("Data", "Sprites"),
    os.path.join("Data", "Script", "GUI"),
]
REQUIRED_FILES = [
    os.path.join("Data", "text_uk.ble"),
    os.path.join("Data", "Sprites", "BLSprite.hdr"),
    os.path.join("Data", "Sprites", "BLSprite.dat"),
]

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
    messages: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Whether installing is allowed. Warnings do not clear this flag."""
        return self.state in (State.FRESH, State.REINSTALL)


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
    low = str(game_dir).replace("/", "\\").lower()
    return "\\program files" in low or low.startswith("program files")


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

    # os.access() lies on Windows, so probe for real. Unique name, and
    # removed on every path -- preflight must leave the folder as it found it.
    probe = game_dir / f".remaster-write-test-{os.getpid()}"
    try:
        probe.write_bytes(b"")
    except OSError:
        r.state = State.NOT_WRITABLE
        r.messages.append(
            "This folder cannot be written to, so the install would fail "
            "part way through. Close the game if it is running, then start "
            "the installer again with 'Run as administrator' -- or move the "
            "game somewhere outside Program Files.")
    else:
        try:
            probe.unlink()
        except OSError:
            pass

    if _under_program_files(game_dir):
        r.messages.append(
            "The game is under Program Files. Windows may silently redirect "
            "changes to VirtualStore, which makes an install look like it "
            "worked when it did not. Moving the game elsewhere avoids this.")


def check(game_dir) -> Report:
    """Classify a folder. Reads only; writes nothing that survives the call."""
    game_dir = Path(game_dir)
    exe = game_dir / EXE_NAME

    if not game_dir.is_dir() or not exe.is_file():
        r = Report(State.NOT_A_GAME_FOLDER, str(game_dir))
        r.messages.append(
            f"No {EXE_NAME} in this folder. Choose the folder Beach Life is "
            f"installed in.")
        return r

    missing = [d for d in REQUIRED_DIRS if not (game_dir / d).is_dir()]
    missing += [f for f in REQUIRED_FILES if not (game_dir / f).is_file()]
    if missing:
        r = Report(State.NOT_A_GAME_FOLDER, str(game_dir))
        r.messages.append(
            "This does not look like a complete Beach Life install. Missing: "
            + ", ".join(missing))
        return r

    backup = game_dir / BACKUP_NAME
    if not backup.is_file() and (game_dir / LEGACY_BACKUP_NAME).is_file():
        backup = game_dir / LEGACY_BACKUP_NAME

    # A backup outranks the live exe even when the live exe is also pristine:
    # it is the file every rebuild reads from, so it is the one that must be
    # right.
    if backup.is_file():
        digest, size = md5_of(backup), backup.stat().st_size
        if digest == PRISTINE_EXE_MD5:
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
    if digest == PRISTINE_EXE_MD5:
        r = Report(State.FRESH, str(game_dir), str(exe), digest, size,
                   version_hint(exe))
        r.messages.append("Beach Life v1.1, original and unmodified.")
        _advisories(game_dir, r)
        return r

    hint = version_hint(exe)
    patched = (game_dir / MARKER_DIR).is_dir()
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
    r.messages.append(
        f"Only Beach Life v1.1 is supported (md5 {PRISTINE_EXE_MD5}, "
        f"{PRISTINE_EXE_SIZE:,} bytes).")
    return r
