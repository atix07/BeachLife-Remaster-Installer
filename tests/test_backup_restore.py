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


def test_restore_says_nothing_of_an_exe_that_is_already_the_original(
        tmp_path, monkeypatch):
    """A loader install never changes BeachLife.exe and keeps no pristine
    copy: Uninstall must not report one missing when the exe is the
    original. A changed exe with no copy is still reported."""
    import hashlib
    from installer import preflight
    game = make_game(tmp_path)
    monkeypatch.setattr(preflight, "PRISTINE_EXE_MD5",
                        hashlib.md5(b"exe").hexdigest())
    backup.create(game, log=quiet)
    logged = []
    backup.restore(game, log=logged.append)
    assert not any("pristine exe" in m for m in logged), logged
    (game / "BeachLife.exe").write_bytes(b"PATCHED EXE")
    logged.clear()
    backup.restore(game, log=logged.append)
    assert any("no pristine exe found" in m for m in logged), logged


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


# --- the loader's files ------------------------------------------------------

LOADER_NAMES = ("ijl15.dll", "ijl15_game.dll", "BeachLifeRemaster.blp",
                "BeachLifeRemaster.log")


def _index(game):
    return json.loads((backup.backup_root(game) / backup.INDEX_NAME)
                      .read_text(encoding="utf-8"))


def _old_index(game):
    """A backup made by 1.2 to 1.4: its index lists none of the loader's four
    names, and it holds no copy of ijl15.dll."""
    index = _index(game)
    for key in ("present", "absent"):
        index[key] = [r for r in index[key] if r not in LOADER_NAMES]
    (backup.backup_root(game) / backup.INDEX_NAME).write_text(
        json.dumps(index, indent=2), encoding="utf-8")
    (backup.backup_root(game) / "ijl15.dll").unlink(missing_ok=True)


def test_the_loader_names_are_backed_up():
    for name in LOADER_NAMES:
        assert name in backup.BACKED_UP
    # the game's library is in every stock folder: never "absent in stock"
    assert "ijl15.dll" not in backup.ABSENT_IN_STOCK
    for name in LOADER_NAMES[1:]:
        assert name in backup.ABSENT_IN_STOCK


def test_a_new_backup_keeps_the_library_and_uninstall_puts_it_back(tmp_path):
    game = make_game(tmp_path)
    (game / "ijl15.dll").write_bytes(b"library")
    before = snapshot(game)
    backup.create(game, log=quiet)
    assert "ijl15.dll" in _index(game)["present"]
    # what the loader step does
    (game / "ijl15.dll").rename(game / "ijl15_game.dll")
    (game / "ijl15.dll").write_bytes(b"loader")
    (game / "BeachLifeRemaster.blp").write_bytes(b"patch file")
    (game / "BeachLifeRemaster.log").write_bytes(b"log")
    backup.restore(game, log=quiet)
    assert snapshot(game) == before


def test_extend_records_what_an_old_index_does_not_list(tmp_path):
    game = make_game(tmp_path)
    (game / "ijl15.dll").write_bytes(b"library")
    backup.create(game, log=quiet)
    _old_index(game)
    listed = _index(game)
    logged = []
    backup.extend(game, logged.append)
    index = _index(game)
    assert "ijl15.dll" in index["present"]
    assert (backup.backup_root(game) / "ijl15.dll").read_bytes() == b"library"
    for name in LOADER_NAMES[1:]:
        assert name in index["absent"]
    # what was listed stays as it was
    for key in ("present", "absent"):
        assert index[key][:len(listed[key])] == listed[key]
    assert any("ijl15.dll" in m for m in logged)


def test_extend_leaves_listed_paths_alone(tmp_path):
    game = make_game(tmp_path)
    (game / "ijl15.dll").write_bytes(b"library")
    backup.create(game, log=quiet)
    index_file = backup.backup_root(game) / backup.INDEX_NAME
    first = index_file.read_bytes()
    (game / "ijl15.dll").write_bytes(b"loader")   # listed: never re-captured
    backup.extend(game, quiet)
    assert index_file.read_bytes() == first
    assert (backup.backup_root(game) / "ijl15.dll").read_bytes() == b"library"


def test_extend_without_a_backup_raises(tmp_path):
    game = make_game(tmp_path)
    with pytest.raises(FileNotFoundError):
        backup.extend(game, quiet)


def test_restore_after_extend_puts_the_library_back(tmp_path):
    """The migration of a 1.4 install (Review Focus 2): restore, extend, the
    loader step, then Uninstall."""
    game = make_game(tmp_path)
    (game / "ijl15.dll").write_bytes(b"library")
    backup.create(game, log=quiet)
    _old_index(game)
    backup.restore(game, log=quiet)
    backup.extend(game, quiet)
    (game / "ijl15.dll").rename(game / "ijl15_game.dll")
    (game / "ijl15.dll").write_bytes(b"loader")
    (game / "BeachLifeRemaster.blp").write_bytes(b"patch file")
    (game / "BeachLifeRemaster.log").write_bytes(b"log")
    backup.restore(game, log=quiet)
    assert (game / "ijl15.dll").read_bytes() == b"library"
    for name in LOADER_NAMES[1:]:
        assert not (game / name).exists(), name


def test_an_old_index_never_deletes_the_renamed_library(tmp_path):
    """A loader put in beside a 1.4 backup without extending its index (by
    hand, or a tool): ijl15_game.dll is then the only copy of the game's
    library, so restore moves it back to ijl15.dll instead of removing it."""
    game = make_game(tmp_path)
    (game / "ijl15.dll").write_bytes(b"library")
    backup.create(game, log=quiet)
    _old_index(game)
    (game / "ijl15.dll").rename(game / "ijl15_game.dll")
    (game / "ijl15.dll").write_bytes(b"loader")
    (game / "BeachLifeRemaster.blp").write_bytes(b"patch file")
    logged = []
    backup.restore(game, log=logged.append)
    assert (game / "ijl15.dll").read_bytes() == b"library"
    assert not (game / "ijl15_game.dll").exists()
    assert not (game / "BeachLifeRemaster.blp").exists()


# A stand-in loader: any build of it imports the renamed library by name.
LOADER = b"MZ a loader importing IJL15_GAME.DLL"


def _loader_in_place(game, library: bytes | None = b"library"):
    """A folder that already runs the loader, with no backup index (its
    .remaster deleted, or the loader put in by a tool)."""
    if library is not None:
        (game / "ijl15_game.dll").write_bytes(library)
    (game / "ijl15.dll").write_bytes(LOADER)
    (game / "BeachLifeRemaster.blp").write_bytes(b"patch file")
    (game / "BeachLifeRemaster.log").write_bytes(b"log")


def test_a_loader_is_recognised_by_the_library_it_imports():
    assert backup.is_a_loader(LOADER)
    assert not backup.is_a_loader(b"MZ the game's own ijl15.dll")


def test_create_over_a_loader_backs_up_the_library_not_the_loader(tmp_path):
    """Uninstall must take the remaster out, not put the loader back."""
    game = make_game(tmp_path)
    _loader_in_place(game)
    backup.create(game, log=quiet)
    index = _index(game)
    assert "ijl15.dll" in index["present"]
    assert (backup.backup_root(game) / "ijl15.dll").read_bytes() == b"library"
    for name in LOADER_NAMES[1:]:
        assert name in index["absent"] and name not in index["present"]
        assert not (backup.backup_root(game) / name).exists()
    backup.restore(game, log=quiet)
    assert (game / "ijl15.dll").read_bytes() == b"library"
    for name in LOADER_NAMES[1:]:
        assert not (game / name).exists(), name


def test_create_refuses_a_loader_whose_library_is_gone(tmp_path):
    """Nothing to back up as the original: FileNotFoundError, as the module
    raises for a missing backup, and nothing written."""
    game = make_game(tmp_path)
    _loader_in_place(game, library=None)
    before = snapshot(game)
    with pytest.raises(FileNotFoundError, match="ijl15_game.dll"):
        backup.create(game, log=quiet)
    assert not (game / ".remaster").exists()
    assert snapshot(game) == before


def test_create_never_captures_the_loaders_own_files(tmp_path):
    """Left over beside the game's own library, they are still not stock."""
    game = make_game(tmp_path)
    (game / "ijl15.dll").write_bytes(b"library")
    (game / "BeachLifeRemaster.blp").write_bytes(b"left over")
    backup.create(game, log=quiet)
    assert "BeachLifeRemaster.blp" in _index(game)["absent"]
    backup.restore(game, log=quiet)
    assert not (game / "BeachLifeRemaster.blp").exists()
    assert (game / "ijl15.dll").read_bytes() == b"library"


def test_extend_never_captures_a_loader_as_the_library(tmp_path):
    game = make_game(tmp_path)
    (game / "ijl15.dll").write_bytes(b"library")
    backup.create(game, log=quiet)
    _old_index(game)
    _loader_in_place(game)
    backup.extend(game, quiet)
    assert (backup.backup_root(game) / "ijl15.dll").read_bytes() == b"library"
    for name in LOADER_NAMES[1:]:
        assert name in _index(game)["absent"]


def test_extend_refuses_a_loader_whose_library_is_gone(tmp_path):
    game = make_game(tmp_path)
    (game / "ijl15.dll").write_bytes(b"library")
    backup.create(game, log=quiet)
    _old_index(game)
    first = (backup.backup_root(game) / backup.INDEX_NAME).read_bytes()
    _loader_in_place(game, library=None)
    with pytest.raises(FileNotFoundError, match="ijl15_game.dll"):
        backup.extend(game, quiet)
    assert (backup.backup_root(game) / backup.INDEX_NAME).read_bytes() == first
    assert not (backup.backup_root(game) / "ijl15.dll").exists()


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


# --- language files the player adds after an install ------------------------
# The install modifies a language's files (its text, its menu, Polish's HUD
# script, win screen and fonts) but never creates them. One that the backup
# does not hold but the folder does was put there by the player after the
# install: restore adopts it as found instead of deleting it, so a reinstall
# patches it and an uninstall gives it back. Files the install creates (the
# HUD tiers, the generated fonts, the loader's) are still removed.

ADDED = {
    "Data/text_polish.ble": b"polish text",
    "Data/Script/GUI/MainMenu_pol.ble": b"polish menu",
    "Data/Script/GUI/GUI_Polish.ble": b"polish hud",
    "Data/Script/GUI/gamewon_pol.ble": b"polish win",
    "Data/Fonts/PhotoPol16.tiff": b"polish photo font",
    "Data/Fonts/GuiFontPol8TexCoord.dat": b"polish coords",
}


def add_language_files(game):
    for rel, data in ADDED.items():
        (game / rel).parent.mkdir(parents=True, exist_ok=True)
        (game / rel).write_bytes(data)


def test_restore_adopts_language_files_added_after_the_install(tmp_path):
    game = make_game(tmp_path)
    backup.create(game, log=quiet)
    install_like_changes(game)
    add_language_files(game)

    backup.restore(game, log=quiet)
    for rel, data in ADDED.items():
        assert (game / rel).read_bytes() == data, rel
        assert (backup.backup_root(game) / rel).read_bytes() == data, rel
    index = _index(game)
    assert "Data/text_polish.ble" in index["present"]
    assert "Data/text_polish.ble" not in index["absent"]


def test_an_adopted_file_comes_back_as_found_after_the_reinstall_patched_it(
        tmp_path):
    game = make_game(tmp_path)
    backup.create(game, log=quiet)
    add_language_files(game)
    backup.restore(game, log=quiet)            # the reinstall's restore
    for rel in ADDED:                           # ...and its patching
        (game / rel).write_bytes(b"REMASTERED")

    backup.restore(game, log=quiet)            # Uninstall
    for rel, data in ADDED.items():
        assert (game / rel).read_bytes() == data, rel


def test_restore_still_removes_files_the_install_creates(tmp_path):
    game = make_game(tmp_path)
    backup.create(game, log=quiet)
    gui = game / "Data" / "Script" / "GUI"
    created = [gui / "GUI_Polish15.ble", gui / "GUI_Polish20.ble",
               gui / "GUI15.ble", game / "Data" / "Fonts" / "FeFontPol16.tiff",
               game / "Data" / "Fonts" / "PhotoPol16x15.tiff",
               game / "BeachLifeRemaster.blp"]
    for path in created:
        path.write_bytes(b"made by the install")

    backup.restore(game, log=quiet)
    for path in created:
        assert not path.exists(), path.name
    assert not (backup.backup_root(game) / "Data" / "Script" / "GUI"
                / "GUI_Polish15.ble").exists()
