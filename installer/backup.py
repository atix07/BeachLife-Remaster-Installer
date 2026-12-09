"""Back up everything the install touches, and put it all back on demand.

TWO THINGS THAT ARE NOT OBVIOUS
-------------------------------

**`BLSprite.dat` is deliberately not backed up.** `blsprite.py --import`
appends new blocks and rewrites offsets in the 1.3 MB `.hdr`; the original
blocks are never overwritten, so restoring the header alone points everything
back at the original data. That turns a 467 MB copy into a 1.3 MB one. Proven
byte-for-byte in `tests/test_hdr_restore.py`: after restoring only the header,
all 584,564 frames decode identically. The `.dat` is left grown with dead
space, which costs a few MB of disk and nothing else.

**Restore has to delete, not just copy back.** Three of the things the
installer puts in place do not exist in a stock game:

    ddraw.dll                     the DDrawCompat wrapper
    DDrawCompat-BeachLife.ini     its config
    Data/Cursors/                 the seven generated pointers

Copying back only what was backed up would leave all three, and `ddraw.dll`
is the one that actually changes how the game runs -- an "uninstalled" game
would still be going through the wrapper. So `create()` records which paths
were ABSENT beforehand, and `restore()` removes exactly those. A player who
already had their own `ddraw.dll` gets theirs back instead, because for them
it was present and therefore backed up.

**A language added after the install is adopted, not deleted.** The install
modifies a language's files (its text, menu, Polish's HUD script and fonts)
but never creates them, so one the backup lacks was added by the player (a
language from their own European copy). `restore()` first takes each such
file into the backup as found (`adopt()`), so the reinstall patches it and an
Uninstall gives it back unchanged. What the install creates (the HUD tiers,
the generated fonts, the loader's files) is removed as before.
"""
import hashlib
import json
import os
import shutil
from pathlib import Path

REMASTER_DIR = ".remaster"
BACKUP_DIR = "backup"
INDEX_NAME = "_index.json"

EXE_NAME = "BeachLife.exe"
PRISTINE_EXE_NAMES = ("BeachLife-backup.exe", "BeachLife-old.exe")

# Relative paths, forward slashes. Directories are captured whole, so restore
# also removes files the install ADDED inside them -- the extra loading
# screens, the generated front-end fonts.
BACKED_UP = [
    "BeachLife.ini",
    "DDrawCompat-BeachLife.ini",
    "DDrawCompat-LICENSE.txt",
    "ddraw.dll",
    # The multi-core renderer and its settings; absent in a stock game.
    "BeachLifeRender.dll",
    "BeachLifeRender.ini",
    # The runtime loader. ijl15.dll is the game's JPEG library in a stock
    # folder (the install renames it to ijl15_game.dll and puts the loader
    # in its place), so Uninstall puts the player's own library back under
    # its own name. The other three do not exist in a stock game.
    "ijl15.dll",
    "ijl15_game.dll",
    "BeachLifeRemaster.blp",
    "BeachLifeRemaster.log",
    # Every edition's text file: each language the install remasters is
    # written, and one that is absent just lands in the "absent" list.
    # Every other file the install writes per language is inside the three
    # folders below: the menu scripts and HUD tiers (Data/Script/GUI) and
    # both families' generated menu fonts, FeFont16/16b and FeFontPol16/16b
    # (Data/Fonts). The update to 1.1 of a v1.0 copy runs before the backup
    # and is kept (Uninstall returns the v1.1 game), so its files are not here.
    "Data/text_uk.ble",
    "Data/text_french.ble",
    "Data/text_italian.ble",
    "Data/text_german.ble",
    "Data/text_spanish.ble",
    "Data/text_polish.ble",
    "Data/Screens",
    "Data/Fonts",
    "Data/Script/GUI",
    "Data/Sprites/BLSprite.hdr",
    "Data/Cursors",
    # The toolchain's working folder. It does not exist in a stock game, so
    # it lands in the "absent" list and restore removes it -- which matters
    # more than it looks: blsprite.py --import copies the whole 467 MB sprite
    # archive into modding/backup/Sprites/ the first time it runs. Without
    # this, uninstalling left half a gigabyte behind.
    "modding",
]

# Added to BACKED_UP after v1.2 shipped, so an older backup's index does not
# list them; restore() treats them as absent there. See restore(). The
# renderer's two since 1.3, the loader's three since the loader. ijl15.dll
# is not among them: it is in every stock folder, and an older index that
# does not list it is completed by extend() instead.
ABSENT_IN_STOCK = ("BeachLifeRender.dll", "BeachLifeRender.ini",
                   "ijl15_game.dll", "BeachLifeRemaster.blp",
                   "BeachLifeRemaster.log")

# The game's JPEG library, and the name the install gives it so the loader
# can take its place.
GAME_LIBRARY = "ijl15.dll"
RENAMED_LIBRARY = "ijl15_game.dll"
# The patch file the loader reads, and its log (fixed names: the loader DLL
# looks for them beside the exe).
PATCH_FILE = "BeachLifeRemaster.blp"
LOADER_LOG = "BeachLifeRemaster.log"
# The loader's own files beside it: never part of a stock game, so a backup
# never captures them as originals (create() and extend() record them absent).
LOADER_ONLY = (RENAMED_LIBRARY, PATCH_FILE, LOADER_LOG)


def is_a_loader(data: bytes) -> bool:
    """Whether a DLL is (any build of) the remaster's loader: it imports the
    renamed library, which the game's own never names."""
    return RENAMED_LIBRARY.encode("ascii") in data.lower()


def _library_source(game_dir: Path) -> Path | None:
    """The file holding the game's own JPEG library, to be backed up as
    ijl15.dll: ijl15.dll itself, unless it is the remaster's loader (a folder
    that has the loader but no backup index: `.remaster` deleted, or the
    loader put in by a tool) -- then ijl15_game.dll. None when the folder has
    neither. FileNotFoundError when ijl15.dll is a loader and ijl15_game.dll
    is gone: the library is lost, and backing up the loader as "the
    original" would make Uninstall put the remaster back."""
    library, renamed = game_dir / GAME_LIBRARY, game_dir / RENAMED_LIBRARY
    if library.is_file() and not is_a_loader(library.read_bytes()):
        return library
    if renamed.is_file():
        return renamed
    if library.is_file():
        raise FileNotFoundError(
            f"{GAME_LIBRARY} in {game_dir} is the remaster's loader, and the "
            f"game's own JPEG library ({RENAMED_LIBRARY}) is missing, so there "
            f"is no original to back up. Put the game's {GAME_LIBRARY} back "
            f"(reinstall Beach Life), then install again.")
    return None


def backup_root(game_dir) -> Path:
    return Path(game_dir) / REMASTER_DIR / BACKUP_DIR


def exists(game_dir) -> bool:
    return (backup_root(game_dir) / INDEX_NAME).is_file()


def _index_path(game_dir) -> Path:
    return backup_root(game_dir) / INDEX_NAME


BLE_INDEX = Path(__file__).parent / "data" / "ble" / "index.json"


def _warn_if_already_modified(game_dir: Path, log, index=BLE_INDEX) -> None:
    """A backup of an already-patched folder records the wrong "originals".

    Someone who patched by hand before running the installer would have their
    remastered scripts captured as if they were the game's. The `.ble` patch
    index carries the pristine md5 of every script we touch, so it costs one
    hash to notice. Task 6's `apply_diff` refuses to run in that case anyway;
    this makes the reason visible before it does.
    """
    index = Path(index)
    if not index.is_file():
        return
    try:
        expected = json.loads(index.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return

    for name, meta in sorted(expected.items()):
        script = game_dir / "Data" / "Script" / "GUI" / name
        if not script.is_file():
            continue
        digest = hashlib.md5(script.read_bytes()).hexdigest()
        if digest == meta.get("result_md5"):
            log(f"  NOTE {name} is already the remastered version; the backup "
                f"will record that, not the game's original")
        elif digest != meta.get("pristine_md5"):
            log(f"  NOTE {name} is neither the original nor ours "
                f"(md5 {digest}); it has been edited by something else")


def create(game_dir, log) -> None:
    """Copy aside everything the install will touch. Idempotent.

    The loader's files are never captured as originals: ijl15.dll is backed
    up from the game's own library (ijl15_game.dll when ijl15.dll is
    already the loader), and the loader's own three files are recorded
    absent. FileNotFoundError, with nothing written, when ijl15.dll is a
    loader whose library is gone."""
    game_dir = Path(game_dir)
    root = backup_root(game_dir)

    if exists(game_dir):
        # Backing up an already-installed game would capture OUR files as if
        # they were the originals, and the real originals would be lost.
        log("  backup already exists, keeping the original one")
        return

    # Before anything is written: a folder whose loader has lost its
    # library is refused here, with nothing changed.
    library = _library_source(game_dir)

    if root.exists():
        shutil.rmtree(root)           # a half-finished previous attempt
    root.mkdir(parents=True)
    _warn_if_already_modified(game_dir, log)

    present, absent = [], []
    for rel in BACKED_UP:
        src = library if rel == GAME_LIBRARY else game_dir / rel
        if rel in LOADER_ONLY or src is None or not src.exists():
            absent.append(rel)
            continue
        _copy_in(src, root / rel)
        present.append(rel)
        log(f"  backed up {rel}" + (f" (from {src.name})"
                                    if src != game_dir / rel else ""))

    _index_path(game_dir).write_text(
        json.dumps({"present": present, "absent": absent}, indent=2),
        encoding="utf-8")


def _copy_in(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)


def _write_index(game_dir, index) -> None:
    """Atomically: an index cut short would make the backup unusable."""
    path = _index_path(game_dir)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(index, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def extend(game_dir, log) -> None:
    """Complete an existing backup made before some of BACKED_UP existed.

    For each path the index lists in neither `present` nor `absent`: copy
    it into the backup when it exists and record it present, else record it
    absent. Listed paths are never touched, so a file the install has since
    replaced is never captured as an original. Called by the install right
    after `restore()`, when the folder holds the originals again: that is
    how a 1.2 to 1.4 backup gains the game's own ijl15.dll, which those
    versions never changed and so never listed. As in create(), the
    loader's own files are recorded absent and a loader is never captured
    as the library.
    """
    game_dir = Path(game_dir)
    root = backup_root(game_dir)
    index_file = _index_path(game_dir)
    if not index_file.is_file():
        raise FileNotFoundError(f"no backup index in {root}")
    index = json.loads(index_file.read_text(encoding="utf-8"))
    present = index.setdefault("present", [])
    absent = index.setdefault("absent", [])
    unlisted = [rel for rel in BACKED_UP if rel not in present and rel not in absent]
    library = _library_source(game_dir) if GAME_LIBRARY in unlisted else None
    changed = False
    for rel in unlisted:
        src = library if rel == GAME_LIBRARY else game_dir / rel
        if rel not in LOADER_ONLY and src is not None and src.exists():
            dst = root / rel
            _remove(dst)                # a copy left by an interrupted run
            _copy_in(src, dst)
            present.append(rel)
            log(f"  backed up {rel}")
        else:
            absent.append(rel)
        changed = True
    if changed:
        _write_index(game_dir, index)


def adoptable() -> list[str]:
    """The files a language brings that the install modifies but never
    creates: every edition's text, its menu, win and HUD scripts (and the
    shared Intro.ble), and Polish's own stock fonts. One of these in the
    folder but not in the backup was put there by the player after the
    install (a language from their own European copy)."""
    from installer import editions
    eds = editions.EDITIONS
    gui = sorted({n for e in eds for n in (e.main_menu, e.gamewon, e.hud)}
                 | {"Intro.ble"})
    return ([f"Data/{e.text}" for e in eds]
            + [f"Data/Script/GUI/{n}" for n in gui]
            + [f"Data/Fonts/{font}{ext}" for e in eds for font in e.own_fonts
               for ext in editions.FONT_FILES])


def adopt(game_dir, log) -> None:
    """Take into the backup, as found, each `adoptable()` file the folder
    holds and the backup does not: a file listed absent moves to present,
    and one inside a directory the backup holds whole joins its copy. Then
    a restore puts it back instead of deleting it, the reinstall patches it,
    and an Uninstall returns it as it was. Called by `restore()` first."""
    game_dir = Path(game_dir)
    root = backup_root(game_dir)
    index_file = _index_path(game_dir)
    if not index_file.is_file():
        return
    index = json.loads(index_file.read_text(encoding="utf-8"))
    present = index.setdefault("present", [])
    absent = index.setdefault("absent", [])
    changed = False
    for rel in adoptable():
        live, saved = game_dir / rel, root / rel
        if not live.is_file() or rel in present:
            continue
        if rel in absent:
            absent.remove(rel)
            present.append(rel)
            changed = True
        elif not any(rel.startswith(d + "/") for d in present) or \
                saved.exists():
            continue                  # not ours to keep, or already kept
        saved.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(live, saved)
        log(f"  kept {rel} as found (not in the backup yet; backed up now)")
    if changed:
        _write_index(game_dir, index)


def _remove(path: Path) -> bool:
    if path.is_dir():
        shutil.rmtree(path)
        return True
    if path.exists():
        path.unlink()
        return True
    return False


def restore(game_dir, log) -> None:
    """Put the game back as it was. Safe to run twice."""
    game_dir = Path(game_dir)
    root = backup_root(game_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"no backup in {root}")

    index_file = _index_path(game_dir)
    if not index_file.is_file():
        raise FileNotFoundError(
            f"{root} has no {INDEX_NAME}; the backup is incomplete and "
            f"restoring from it could leave the game in a mixed state")
    # A language the player added after the install is kept, not deleted.
    adopt(game_dir, log)
    index = json.loads(index_file.read_text(encoding="utf-8"))

    def listed(rel):
        return rel in index.get("present", []) or rel in index.get("absent", [])

    # An index that does not list ijl15.dll (made by 1.2 to 1.4) holds no
    # copy of the game's JPEG library. If ijl15_game.dll is in the folder,
    # something put the loader in without completing the index: that file
    # is then the only copy of the library, so it goes back under its own
    # name rather than being removed as "absent in stock" below.
    renamed = game_dir / RENAMED_LIBRARY
    if not listed(GAME_LIBRARY) and renamed.is_file():
        os.replace(renamed, game_dir / GAME_LIBRARY)
        log(f"  restored {GAME_LIBRARY} from {RENAMED_LIBRARY}")

    # A backup made before a file in ABSENT_IN_STOCK existed (the renderer's
    # before 1.3, the loader's before the loader) lists it in neither list.
    # A stock game never has them, so they count as absent -- and the index
    # says so from now on.
    unlisted = [rel for rel in ABSENT_IN_STOCK if not listed(rel)]
    if unlisted:
        index.setdefault("absent", []).extend(unlisted)
        _write_index(game_dir, index)

    for rel in index.get("present", []):
        src, dst = root / rel, game_dir / rel
        if not src.exists():
            continue
        if src.is_dir():
            if dst.is_dir():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        log(f"  restored {rel}")

    # Anything that was not there before the install must not be there after.
    for rel in index.get("absent", []):
        if _remove(game_dir / rel):
            log(f"  removed {rel}")

    for name in PRISTINE_EXE_NAMES:
        pristine = game_dir / name
        if pristine.is_file():
            shutil.copy2(pristine, game_dir / EXE_NAME)
            log(f"  restored {EXE_NAME} from {name}")
            break
    else:
        # A loader install never changes the exe and keeps no copy of it:
        # an exe that is the original needs nothing and is not reported.
        if not _is_pristine_exe(game_dir / EXE_NAME):
            log(f"  no pristine exe found; {EXE_NAME} left as it is")


def _is_pristine_exe(path: Path) -> bool:
    """The supported v1.1 build, as the player has it: the English original
    by its md5, or the SecuROM-wrapped European and Polish exe by its build
    hash (`preflight.is_v11_build`). The loader's installs never write it."""
    from installer import preflight     # the one place the md5 is written
    try:
        return path.is_file() and preflight.is_v11_build(path)
    except OSError:
        return False
