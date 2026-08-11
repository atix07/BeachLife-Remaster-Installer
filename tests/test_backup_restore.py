"""Backup captures everything we touch; restore puts it all back.

Two things make this harder than copying a folder aside.

**The 467 MB archive is not copied.** `blsprite.py --import` appends new
blocks and rewrites offsets in the 1.3 MB `.hdr`; the original blocks are
never overwritten, so the header alone points everything back at the original
data. Proven in `tests/test_hdr_restore.py`.

**Some files the installer adds do not exist in a stock game** -- `ddraw.dll`,
`DDrawCompat-BeachLife.ini`, `Data/Cursors/`. Copying-back only what was
backed up leaves those in place, and `ddraw.dll` is the one that actually
changes how the game runs. Restore has to remove what it added, while still
restoring a file the player happened to have already.
"""
import json
from pathlib import Path

import pytest

from installer import backup, manifest


def make_game(tmp_path, with_wrapper=False):
    game = tmp_path / "game"
    for sub in ("Screens", "Fonts", "Sprites", "Script/GUI"):
        (game / "Data" / sub).mkdir(parents=True)
    (game / "BeachLife.exe").write_bytes(b"exe")
    (game / "BeachLife.ini").write_bytes(b"ini")
    (game / "Data" / "text_uk.ble").write_bytes(b"text")
    (game / "Data" / "Screens" / "mainmenu.tga").write_bytes(b"tga")
    (game / "Data" / "Fonts" / "GuiFont8.tiff").write_bytes(b"font")
    (game / "Data" / "Sprites" / "BLSprite.hdr").write_bytes(b"hdr")
    (game / "Data" / "Sprites" / "BLSprite.dat").write_bytes(b"dat" * 100)
    for n in ("GUI.ble", "MainMenu.ble", "Intro.ble", "gamewon.ble"):
        (game / "Data" / "Script" / "GUI" / n).write_bytes(n.encode())
    if with_wrapper:
        (game / "ddraw.dll").write_bytes(b"the player's own wrapper")
    return game


def snapshot(root: Path):
    return {str(p.relative_to(root)).replace("\\", "/"): p.read_bytes()
            for p in sorted(root.rglob("*"))
            if p.is_file() and ".remaster" not in p.parts}


def quiet(_msg):
    pass


def install_like_changes(game):
    """Roughly what a real install does to the files backup covers."""
    (game / "Data" / "Screens" / "mainmenu.tga").write_bytes(b"REMASTERED")
    (game / "Data" / "Screens" / "loading_3.tga").write_bytes(b"NEW SCREEN")
    (game / "Data" / "text_uk.ble").write_bytes(b"CHANGED")
    (game / "Data" / "Sprites" / "BLSprite.hdr").write_bytes(b"NEWHDR")
    (game / "Data" / "Fonts" / "FeFont16.tiff").write_bytes(b"NEW FONT")
    (game / "Data" / "Script" / "GUI" / "MainMenu.ble").write_bytes(b"PATCHED")
    (game / "BeachLife.ini").write_bytes(b"ResWidth=1920")
    (game / "ddraw.dll").write_bytes(b"DDrawCompat")
    (game / "DDrawCompat-BeachLife.ini").write_bytes(b"wrapper config")
    (game / "Data" / "Cursors").mkdir(exist_ok=True)
    (game / "Data" / "Cursors" / "arrow.cur").write_bytes(b"cur")


# --- the round trip --------------------------------------------------------

def test_backup_then_restore_is_byte_identical(tmp_path):
    game = make_game(tmp_path)
    before = snapshot(game)

    backup.create(game, log=quiet)
    assert backup.exists(game)
    install_like_changes(game)
    backup.restore(game, log=quiet)

    assert snapshot(game) == before


def test_restore_removes_files_the_install_added(tmp_path):
    """ddraw.dll left behind means the game still runs through the wrapper."""
    game = make_game(tmp_path)
    backup.create(game, log=quiet)
    install_like_changes(game)
    backup.restore(game, log=quiet)

    assert not (game / "ddraw.dll").exists()
    assert not (game / "DDrawCompat-BeachLife.ini").exists()
    assert not (game / "Data" / "Cursors").exists()


def test_restore_keeps_a_wrapper_the_player_already_had(tmp_path):
    """Their dgVoodoo or DDrawCompat is theirs; put it back, do not delete it."""
    game = make_game(tmp_path, with_wrapper=True)
    original = (game / "ddraw.dll").read_bytes()

    backup.create(game, log=quiet)
    (game / "ddraw.dll").write_bytes(b"ours")
    backup.restore(game, log=quiet)

    assert (game / "ddraw.dll").read_bytes() == original


def test_restore_removes_new_files_from_backed_up_directories(tmp_path):
    """The extra loading screens must go, not just the modified ones."""
    game = make_game(tmp_path)
    backup.create(game, log=quiet)
    install_like_changes(game)
    backup.restore(game, log=quiet)

    assert not (game / "Data" / "Screens" / "loading_3.tga").exists()
    assert not (game / "Data" / "Fonts" / "FeFont16.tiff").exists()


def test_restore_puts_the_exe_back_from_the_pristine_copy(tmp_path):
    game = make_game(tmp_path)
    (game / "BeachLife-backup.exe").write_bytes(b"exe")
    backup.create(game, log=quiet)
    (game / "BeachLife.exe").write_bytes(b"PATCHED EXE")
    backup.restore(game, log=quiet)
    assert (game / "BeachLife.exe").read_bytes() == b"exe"


def test_restore_accepts_the_legacy_backup_name(tmp_path):
    game = make_game(tmp_path)
    (game / "BeachLife-old.exe").write_bytes(b"exe")
    backup.create(game, log=quiet)
    (game / "BeachLife.exe").write_bytes(b"PATCHED EXE")
    backup.restore(game, log=quiet)
    assert (game / "BeachLife.exe").read_bytes() == b"exe"


# --- the archive -----------------------------------------------------------

def test_backup_does_not_copy_the_467mb_dat(tmp_path):
    game = make_game(tmp_path)
    backup.create(game, log=quiet)
    assert list(backup.backup_root(game).rglob("BLSprite.dat")) == [], (
        "the .dat must never be backed up; the .hdr is enough")
    assert (backup.backup_root(game) / "Data" / "Sprites" /
            "BLSprite.hdr").is_file()


def test_the_grown_dat_is_left_alone_by_restore(tmp_path):
    """Restore points the header back; the appended blocks stay as dead space."""
    game = make_game(tmp_path)
    backup.create(game, log=quiet)
    dat = game / "Data" / "Sprites" / "BLSprite.dat"
    grown = dat.read_bytes() + b"appended blocks"
    dat.write_bytes(grown)
    backup.restore(game, log=quiet)
    assert dat.read_bytes() == grown


# --- idempotence and failure -----------------------------------------------

def test_a_second_backup_keeps_the_first(tmp_path):
    """Backing up an already-installed game would capture our own files."""
    game = make_game(tmp_path)
    backup.create(game, log=quiet)
    install_like_changes(game)
    backup.create(game, log=quiet)
    assert (backup.backup_root(game) / "Data" / "text_uk.ble"
            ).read_bytes() == b"text"


def test_restore_twice_is_harmless(tmp_path):
    game = make_game(tmp_path)
    before = snapshot(game)
    backup.create(game, log=quiet)
    install_like_changes(game)
    backup.restore(game, log=quiet)
    backup.restore(game, log=quiet)
    assert snapshot(game) == before


def test_restore_without_a_backup_raises(tmp_path):
    game = make_game(tmp_path)
    with pytest.raises(FileNotFoundError):
        backup.restore(game, log=quiet)


def test_backup_records_what_was_absent(tmp_path):
    game = make_game(tmp_path)
    backup.create(game, log=quiet)
    index = json.loads((backup.backup_root(game) / backup.INDEX_NAME
                        ).read_text(encoding="utf-8"))
    assert "ddraw.dll" in index["absent"]
    assert "Data/text_uk.ble" in index["present"]


# --- the manifest ----------------------------------------------------------

def test_manifest_round_trip(tmp_path):
    game = make_game(tmp_path)
    m = manifest.Manifest(
        version="1.0", installed_at="2026-08-10T12:00:00",
        source_md5="e1ba27d63a379b83093abc1c67a31bea",
        options={"resolution": "1920x1080", "controls": True},
        dat_appended=True, files=["BeachLife.exe"])
    manifest.write(game, m)
    assert manifest.read(game) == m


def test_manifest_read_returns_none_when_absent(tmp_path):
    assert manifest.read(tmp_path) is None


def test_manifest_tolerates_fields_from_a_newer_version(tmp_path):
    """An older installer must not crash on a newer manifest."""
    game = make_game(tmp_path)
    path = manifest.path_for(game)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": "9.9", "installed_at": "later", "source_md5": "abc",
        "options": {}, "dat_appended": False, "files": [],
        "something_we_have_never_heard_of": [1, 2, 3],
    }), encoding="utf-8")
    got = manifest.read(game)
    assert got is not None and got.version == "9.9"


def test_manifest_refuses_junk(tmp_path):
    game = make_game(tmp_path)
    path = manifest.path_for(game)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(manifest.ManifestError):
        manifest.read(game)


def test_manifest_write_is_atomic(tmp_path):
    """A half-written manifest would make the next run unreadable."""
    game = make_game(tmp_path)
    m = manifest.Manifest(version="1.0", installed_at="now", source_md5="x")
    manifest.write(game, m)
    leftovers = [p.name for p in manifest.path_for(game).parent.iterdir()
                 if p.name != manifest.MANIFEST_NAME]
    assert leftovers == []


def test_backup_notices_an_already_patched_script(tmp_path):
    """Capturing our own files as "the original" would poison the backup."""
    import hashlib

    game = make_game(tmp_path)
    script = game / "Data" / "Script" / "GUI" / "MainMenu.ble"
    remastered = b"the remastered script"
    script.write_bytes(remastered)

    index = tmp_path / "index.json"
    index.write_text(json.dumps({"MainMenu.ble": {
        "pristine_md5": "0" * 32,
        "result_md5": hashlib.md5(remastered).hexdigest(),
    }}), encoding="utf-8")

    messages = []
    backup._warn_if_already_modified(game, messages.append, index)
    assert any("already the remastered version" in m for m in messages)


def test_backup_notices_a_script_edited_by_something_else(tmp_path):
    import hashlib

    game = make_game(tmp_path)
    script = game / "Data" / "Script" / "GUI" / "MainMenu.ble"
    script.write_bytes(b"someone else edited this")

    index = tmp_path / "index.json"
    index.write_text(json.dumps({"MainMenu.ble": {
        "pristine_md5": hashlib.md5(b"original").hexdigest(),
        "result_md5": hashlib.md5(b"ours").hexdigest(),
    }}), encoding="utf-8")

    messages = []
    backup._warn_if_already_modified(game, messages.append, index)
    assert any("edited by something else" in m for m in messages)


def test_backup_is_quiet_on_a_pristine_folder(tmp_path):
    import hashlib

    game = make_game(tmp_path)
    script = game / "Data" / "Script" / "GUI" / "MainMenu.ble"
    original = script.read_bytes()

    index = tmp_path / "index.json"
    index.write_text(json.dumps({"MainMenu.ble": {
        "pristine_md5": hashlib.md5(original).hexdigest(),
        "result_md5": hashlib.md5(b"ours").hexdigest(),
    }}), encoding="utf-8")

    messages = []
    backup._warn_if_already_modified(game, messages.append, index)
    assert messages == []


def test_restore_removes_the_toolchain_working_folder(tmp_path):
    """blsprite.py --import puts 467 MB in modding/backup/Sprites/.

    It does not exist in a stock game, so leaving it behind means an
    uninstall that frees almost nothing. This test used to be impossible to
    fail, because the fidelity test excluded `modding` from its comparison.
    """
    game = make_game(tmp_path)
    backup.create(game, log=quiet)

    working = game / "modding" / "backup" / "Sprites"
    working.mkdir(parents=True)
    (working / "BLSprite.dat").write_bytes(b"a large archive copy")

    backup.restore(game, log=quiet)
    assert not (game / "modding").exists(), (
        "the working folder must go with the uninstall")
