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
"""
import hashlib
import json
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
    # Every edition's text file: only the one the game loads is ever
    # written, and one that is absent just lands in the "absent" list.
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

# Added to BACKED_UP after v1.2 shipped, so a v1.2 backup's index does not
# list them; restore() treats them as absent there. See restore().
ABSENT_IN_STOCK = ("BeachLifeRender.dll", "BeachLifeRender.ini")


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
    """Copy aside everything the install will touch. Idempotent."""
    game_dir = Path(game_dir)
    root = backup_root(game_dir)

    if exists(game_dir):
        # Backing up an already-installed game would capture OUR files as if
        # they were the originals, and the real originals would be lost.
        log("  backup already exists, keeping the original one")
        return

    if root.exists():
        shutil.rmtree(root)           # a half-finished previous attempt
    root.mkdir(parents=True)
    _warn_if_already_modified(game_dir, log)

    present, absent = [], []
    for rel in BACKED_UP:
        src = game_dir / rel
        if not src.exists():
            absent.append(rel)
            continue
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        present.append(rel)
        log(f"  backed up {rel}")

    _index_path(game_dir).write_text(
        json.dumps({"present": present, "absent": absent}, indent=2),
        encoding="utf-8")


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
    index = json.loads(index_file.read_text(encoding="utf-8"))

    # A backup made by v1.2, before the renderer existed, lists its two
    # files in neither list. A stock game never has them, so they count as
    # absent -- and the index says so from now on.
    unlisted = [rel for rel in ABSENT_IN_STOCK
                if rel not in index.get("present", [])
                and rel not in index.get("absent", [])]
    if unlisted:
        index.setdefault("absent", []).extend(unlisted)
        index_file.write_text(json.dumps(index, indent=2), encoding="utf-8")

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
        log(f"  no pristine exe found; {EXE_NAME} left as it is")
