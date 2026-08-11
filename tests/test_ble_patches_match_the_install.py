"""The shipped `.ble` patches must reproduce this install exactly.

`tests/test_ble_diff.py` proves the patch format is correct. This proves the
patches actually in `installer/data/ble/` are the right ones -- that they were
regenerated after the last script edit and still apply to the pristine files
they claim.

Skipped without the pristine scripts, which are game content and are not in
the repository. Regenerate with:

    python tools/make_ble_diffs.py
"""
import hashlib
import json
from pathlib import Path

import pytest

from installer import ble_diff

from paths import GAME_ROOT, ROOT

PRISTINE = GAME_ROOT / "modding" / "backup" / "Script" / "GUI"
LIVE = GAME_ROOT / "Data" / "Script" / "GUI"
PATCHES = ROOT / "installer" / "data" / "ble"
INDEX = PATCHES / "index.json"

pytestmark = pytest.mark.skipif(
    not PRISTINE.is_dir() or not INDEX.is_file(),
    reason="needs the pristine scripts and a generated patch set")


def index():
    return json.loads(INDEX.read_text(encoding="utf-8"))


def patch_text(name):
    return (PATCHES / f"{name}.diff").read_text(encoding="latin-1", newline="")


def test_index_lists_a_patch_for_every_changed_script():
    changed = {p.name for p in PRISTINE.glob("*.ble")
               if (LIVE / p.name).read_bytes() != p.read_bytes()}
    assert set(index()) == changed, (
        "the patch set is out of date; run tools/make_ble_diffs.py")


def test_every_patch_has_a_file():
    for name in index():
        assert (PATCHES / f"{name}.diff").is_file()


@pytest.mark.parametrize("name", sorted(index()) if INDEX.is_file() else [])
def test_patch_reproduces_the_live_file(name):
    meta = index()[name]
    original = (PRISTINE / name).read_bytes()
    live = (LIVE / name).read_bytes()

    assert hashlib.md5(original).hexdigest() == meta["pristine_md5"], (
        f"{name}: the pristine file is not the one the patch was built "
        f"against")
    assert ble_diff.apply_diff(original, patch_text(name)) == live
    assert hashlib.md5(live).hexdigest() == meta["result_md5"]


@pytest.mark.parametrize("name", sorted(index()) if INDEX.is_file() else [])
def test_no_game_logic_travels_with_the_patch(name):
    """The whole reason for the format, as a property rather than a ratio.

    A unified diff of these same files carries 82-100% of the original
    script. This format carries only lines that survive into our own file,
    which for these three is five distinct lines -- four comment labels and
    a rule of slashes, all in MainMenu.ble:

        // back drop        // scenario title
        // scenario status  // scenario description
        ////////////////////////////////////////////

    Asserting that every retained line is a COMMENT is stronger and ages
    better than asserting a percentage. A widget definition, a coordinate or
    a font index appearing here would be game content travelling with the
    installer, and would fail this regardless of how small the share was.
    """
    original = ble_diff.decode((PRISTINE / name).read_bytes())
    originals = set(original[:-2].split(ble_diff.EOL))
    carried = [line[1:] for line in patch_text(name).split("\n")
               if line.startswith("+")]

    retained = sorted({line for line in carried
                       if line in originals and len(line.strip()) > 3})
    not_comments = [line for line in retained
                    if not line.strip().startswith("//")]
    assert not not_comments, (
        f"{name}: these original lines travel with the patch and are not "
        f"comments:\n  " + "\n  ".join(repr(line) for line in not_comments))
    assert len(retained) <= 8, (
        f"{name}: {len(retained)} distinct original lines retained; that is "
        f"more than this format should ever need")


@pytest.mark.parametrize("name", sorted(index()) if INDEX.is_file() else [])
def test_patch_refuses_the_already_patched_file(name):
    """Re-running the installer must not apply a patch twice."""
    with pytest.raises(ble_diff.DiffError):
        ble_diff.apply_diff((LIVE / name).read_bytes(), patch_text(name))


def test_patched_scripts_pass_the_gui_checker(tmp_path):
    """check_gui.py is what catches the failure mode that crashed the game.

    A dialog whose TGA() backdrop child no longer matches its size parses
    fine and kills the game at startup, so the patched output is run through
    the same checker every hand edit is.
    """
    import subprocess
    import sys

    gui = tmp_path / "Data" / "Script" / "GUI"
    gui.mkdir(parents=True)
    for src in PRISTINE.glob("*.ble"):
        name = src.name
        data = src.read_bytes()
        if name in index():
            data = ble_diff.apply_diff(data, patch_text(name))
        (gui / name).write_bytes(data)

    res = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_gui.py")],
                         cwd=tmp_path, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "OK" in res.stdout, res.stdout


def test_the_patches_are_protected_from_line_ending_conversion():
    """A CRLF-converted patch does not apply, and git converts by default.

    `core.autocrlf` is on by default on Windows. Without a .gitattributes
    rule marking `*.diff` as `-text`, every clone on Windows would get
    patches that fail to parse -- and the installer would refuse to run for
    everyone who cloned it. Verified by mangling one and watching it fail.
    """
    attrs = ROOT / ".gitattributes"
    assert attrs.is_file(), "the repo needs a .gitattributes"
    rules = attrs.read_text(encoding="utf-8")
    assert "*.diff" in rules and "-text" in rules

    name = sorted(index())[0]
    mangled = patch_text(name).replace("\n", "\r\n")
    with pytest.raises(ble_diff.DiffError):
        ble_diff.apply_diff((PRISTINE / name).read_bytes(), mangled)
