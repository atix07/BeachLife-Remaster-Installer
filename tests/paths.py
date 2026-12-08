"""Where things are, now that this repo is separable from the game.

Two roots, and the distinction matters:

`ROOT`
    this repository. Everything the installer needs to BUILD lives here --
    `installer/`, `scripts/`, `tools/`, `assets/`, `payload/`. Tests that
    only exercise our own code use this.

`GAME_ROOT`
    a development Beach Life install, which is **not** part of this repo.
    During development the repo sits inside one, so it is the parent folder;
    set `BEACHLIFE_DIR` to point somewhere else.

Tests that need the game -- the sprite archive, the pristine exe, the
original scripts, the build to compare against -- skip cleanly when it is
absent, which is what a clone of the public repo will see.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

GAME_ROOT = Path(os.environ.get("BEACHLIFE_DIR", ROOT.parent))

PRISTINE_EXE = GAME_ROOT / "BeachLife-backup.exe"
GAME_BACKUP = GAME_ROOT / "modding" / "backup"
PAYLOAD = ROOT / "payload"


def have_game() -> bool:
    """A development install with the pristine data the tests need."""
    return PRISTINE_EXE.is_file() and GAME_BACKUP.is_dir()


DISC_IMAGE = Path(os.environ.get("BEACHLIFE_ISO", GAME_ROOT / "Beachlife.iso"))


def have_disc() -> bool:
    """The player's own Beach Life disc image, for the disc-install tests."""
    return DISC_IMAGE.is_file()


EURO_DISC_IMAGE = Path(os.environ.get("BEACHLIFE_EURO_ISO",
                                      GAME_ROOT / "Beachlife_PL.iso"))


def have_euro_disc() -> bool:
    """A European (multi-language, SecuROM) v1.0 disc image, for the refusal
    tests. Optional: the remaster never installs from it."""
    return EURO_DISC_IMAGE.is_file()
