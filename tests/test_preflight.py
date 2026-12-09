"""Preflight must recognise every state without writing anything.

The installer patches a 2002 binary by absolute file offset. Those offsets
are valid for exactly one image, so applying them to anything else produces a
corrupt exe that *looks* installed. Preflight is what stops that, and it has
to reach its verdict before a single byte is written -- a player is told their
build is unsupported instead of discovering it when the game will not start.
"""
import hashlib
import shutil
from pathlib import Path

import pytest

from installer import preflight

from paths import GAME_ROOT   # noqa: E402

REAL_PRISTINE = GAME_ROOT / "BeachLife-backup.exe"

pytestmark = pytest.mark.skipif(
    not REAL_PRISTINE.is_file(),
    reason=f"no {REAL_PRISTINE.name} to build fixtures from")


def make_game_dir(tmp_path, exe_bytes, exe_name="BeachLife.exe", name="game"):
    """A folder shaped like a Beach Life install, with the given exe."""
    game = tmp_path / name
    for sub in ("Screens", "Fonts", "Sprites", "Script/GUI"):
        (game / "Data" / sub).mkdir(parents=True, exist_ok=True)
    (game / "Data" / "text_uk.ble").write_bytes(b"\x00")
    (game / "Data" / "Sprites" / "BLSprite.hdr").write_bytes(b"\x00" * 64)
    (game / "Data" / "Sprites" / "BLSprite.dat").write_bytes(b"\x00" * 4096)
    (game / exe_name).write_bytes(exe_bytes)
    return game


@pytest.fixture(scope="module")
def pristine_bytes():
    return REAL_PRISTINE.read_bytes()


# --- not a game folder -----------------------------------------------------

def test_missing_folder_is_not_a_game_folder(tmp_path):
    r = preflight.check(tmp_path / "nope")
    assert r.state is preflight.State.NOT_A_GAME_FOLDER
    assert not r.ok


def test_folder_without_the_exe_is_not_a_game_folder(tmp_path, pristine_bytes):
    game = make_game_dir(tmp_path, pristine_bytes)
    (game / "BeachLife.exe").unlink()
    r = preflight.check(game)
    assert r.state is preflight.State.NOT_A_GAME_FOLDER
    assert "BeachLife.exe" in r.messages[0]


def test_incomplete_install_is_reported_with_what_is_missing(tmp_path, pristine_bytes):
    game = make_game_dir(tmp_path, pristine_bytes)
    shutil.rmtree(game / "Data" / "Screens")
    (game / "Data" / "Sprites" / "BLSprite.dat").unlink()
    r = preflight.check(game)
    assert r.state is preflight.State.NOT_A_GAME_FOLDER
    joined = " ".join(r.messages)
    assert "Screens" in joined and "BLSprite.dat" in joined


# --- the good states -------------------------------------------------------

def test_pristine_exe_is_a_fresh_install(tmp_path, pristine_bytes):
    game = make_game_dir(tmp_path, pristine_bytes)
    r = preflight.check(game)
    assert r.state is preflight.State.FRESH
    assert r.ok
    assert r.md5 == preflight.PRISTINE_EXE_MD5
    assert r.size == preflight.PRISTINE_EXE_SIZE
    assert Path(r.source_exe).name == "BeachLife.exe"


def test_existing_backup_is_a_reinstall(tmp_path, pristine_bytes):
    game = make_game_dir(tmp_path, b"already patched, not pristine")
    shutil.copy2(REAL_PRISTINE, game / "BeachLife-backup.exe")
    r = preflight.check(game)
    assert r.state is preflight.State.REINSTALL
    assert r.ok
    assert Path(r.source_exe).name == "BeachLife-backup.exe"


def test_the_legacy_backup_name_still_works(tmp_path):
    """Folders that predate the BeachLife-old.exe rename must still install."""
    game = make_game_dir(tmp_path, b"already patched, not pristine")
    shutil.copy2(REAL_PRISTINE, game / "BeachLife-old.exe")
    r = preflight.check(game)
    assert r.state is preflight.State.REINSTALL
    assert r.ok
    assert Path(r.source_exe).name == "BeachLife-old.exe"


def test_reinstall_is_preferred_over_a_pristine_live_exe(tmp_path, pristine_bytes):
    """A backup is the source of truth even when the live exe is also pristine."""
    game = make_game_dir(tmp_path, pristine_bytes)
    shutil.copy2(REAL_PRISTINE, game / "BeachLife-backup.exe")
    r = preflight.check(game)
    assert r.state is preflight.State.REINSTALL
    assert Path(r.source_exe).name == "BeachLife-backup.exe"


# --- the refusals ----------------------------------------------------------

def test_patched_without_backup_refuses(tmp_path):
    game = make_game_dir(tmp_path, b"patched already" * 100)
    (game / ".remaster").mkdir()
    r = preflight.check(game)
    assert r.state is preflight.State.PATCHED_NO_BACKUP
    assert not r.ok
    assert any("reinstall" in m.lower() for m in r.messages)


def test_unknown_build_reports_md5_and_size(tmp_path):
    payload = b"x" * 1000
    game = make_game_dir(tmp_path, payload)
    r = preflight.check(game)
    assert r.state is preflight.State.UNKNOWN_BUILD
    assert not r.ok
    assert r.md5 == hashlib.md5(payload).hexdigest()
    assert r.size == len(payload)
    assert any(r.md5 in m for m in r.messages)


def _text_ble(game, text):
    (game / "Data" / "text_uk.ble").write_bytes(
        bytes(b ^ 0xFF for b in text.encode("utf-16-le")))


def _snapshot(game):
    return {p.relative_to(game).as_posix(): p.read_bytes()
            for p in game.rglob("*") if p.is_file()}


V10_TEXT = '"MAINMENU_PLAY"\r\n"Play"\r\n'
V10_EXE = b"a v1.0 exe" * 100


def make_v10(tmp_path, exe_bytes=V10_EXE, language=5, name="game"):
    """A v1.0 folder: no v1.1 version key in its text. Polish (the
    European pressing) by default; `language=None` leaves it English."""
    game = make_game_dir(tmp_path, exe_bytes, name=name)
    if language is None:
        _text_ble(game, V10_TEXT)
        return game
    from installer import editions
    edition = editions.EDITIONS[language]
    (game / "Data" / "text_uk.ble").unlink()
    (game / "Data" / edition.text).write_bytes(
        bytes(b ^ 0xFF for b in V10_TEXT.encode("utf-16-le")))
    (game / "BeachLife.ini").write_bytes(
        f"[Language]\r\nLanguage={language}\r\n".encode())
    return game


def test_v10_is_named_before_the_script_check(tmp_path, monkeypatch):
    """A v1.0 copy whose exe the official patch the launcher uses updates is
    installable: the install updates it to 1.1 first. Its v1.0 scripts are
    not dry-run here: preflight runs again after the update."""
    from conftest import accept_v10_exe
    accept_v10_exe(monkeypatch, V10_EXE)
    game = make_v10(tmp_path)
    before = _snapshot(game)
    r = preflight.check(game)
    assert r.state is preflight.State.FRESH and r.ok, r.messages
    assert r.needs_update and not r.protected
    assert r.messages[0] == preflight.V10_STATE
    assert r.advisories == [preflight.V10_NOTICE]
    assert preflight.V10_NOTICE in r.messages
    assert r.languages == []
    assert _snapshot(game) == before


@pytest.mark.parametrize("language", [None, 1, 5], ids=["English", "French", "Polish"])
@pytest.mark.parametrize("exe", [V10_EXE, "wrapped"], ids=["plain", "wrapped"])
def test_a_v10_copy_the_patch_does_not_update_is_refused_before_install(
        tmp_path, language, exe):
    """C1: only the pinned old exe of the official patch the launcher uses is
    a v1.0 copy it updates (its checksum and size). Any other v1.0 copy,
    English or European, wrapped or not, is refused by preflight, before
    INSTALL is offered: nothing is fetched and nothing changes."""
    exe = WRAPPED if exe == "wrapped" else exe
    game = make_v10(tmp_path, exe, language)
    before = _snapshot(game)
    r = preflight.check(game)
    assert r.state is preflight.State.UNKNOWN_BUILD and not r.ok
    assert not r.needs_update
    assert r.messages == [preflight.V10_NOT_COVERED, preflight.V10_OTHER_BUILDS,
                          preflight.OPENBEACH]
    assert r.reason == preflight.V10_NOT_COVERED
    assert preflight.V10_NOTICE not in r.messages
    assert (r.md5, r.size) == (hashlib.md5(exe).hexdigest(), len(exe))
    assert _snapshot(game) == before


def test_an_english_v10_copy_is_refused_even_with_the_patch_s_exe(
        tmp_path, monkeypatch):
    """No official patch the launcher uses is a candidate for English: the
    first English disc's patch makes another build."""
    from conftest import accept_v10_exe
    accept_v10_exe(monkeypatch, V10_EXE)
    r = preflight.check(make_v10(tmp_path, language=None))
    assert r.state is preflight.State.UNKNOWN_BUILD
    assert r.reason == preflight.V10_NOT_COVERED


def test_the_v10_refusal_says_what_is_covered():
    """I1: plain and technical; no English-only, no CD advice, no claim
    about the copy protection."""
    assert preflight.V10_NOT_COVERED == (
        "This copy is version 1.0, but its BeachLife.exe is not the original "
        "v1.0 exe the official 1.1 update accepts: another pressing, or a "
        "changed exe. Nothing has been changed.")
    joined = preflight.V10_NOT_COVERED + " " + preflight.V10_OTHER_BUILDS
    assert "Polish 1.1 patch" in joined and "first English disc" in joined
    for gone in ("English only", "English CD", "unprotected", "SecuROM"):
        assert gone not in joined, gone


def test_patch_for_and_v10_patch(monkeypatch):
    from conftest import accept_v10_exe
    from installer import editions
    for e in editions.EDITIONS:
        assert preflight.patch_for(e) == ([] if e.is_english
                                          else ["blife11pl.zip"]), e.name
    assert preflight.patch_for(editions.ENGLISH, "euro") == ["blife11pl.zip"]
    assert preflight.patch_for(editions.by_name("Polish"), "uk") == []
    with pytest.raises(ValueError):
        preflight.patch_for(editions.ENGLISH, "us")
    polish = editions.by_name("Polish")
    assert preflight.v10_patch(V10_EXE, polish) is None
    accept_v10_exe(monkeypatch, V10_EXE)
    assert preflight.v10_patch(V10_EXE, polish) == "blife11pl.zip"
    assert preflight.v10_patch(V10_EXE + b"x", polish) is None
    assert preflight.v10_patch(V10_EXE, editions.ENGLISH) is None


def test_an_unknown_v11_style_exe_keeps_the_old_message(tmp_path):
    game = make_game_dir(tmp_path, b"x" * 1000)
    _text_ble(game, '"MAINMENU_VERSION"\r\n"V %.1f"\r\n')
    r = preflight.check(game)
    assert r.state is preflight.State.UNKNOWN_BUILD
    assert not r.needs_update and preflight.V10_NOTICE not in r.messages
    assert "not the build this remaster supports" in r.messages[0]


def test_a_pristine_exe_is_never_v10(tmp_path, pristine_bytes):
    game = make_game_dir(tmp_path, pristine_bytes)
    _text_ble(game, '"MAINMENU_PLAY"\r\n')
    assert not preflight.looks_like_v10(game, preflight.ENGLISH)


@pytest.mark.parametrize("backup_name", ["BeachLife-backup.exe", "BeachLife-old.exe"])
def test_a_pristine_backup_beside_a_changed_exe_is_never_v10(tmp_path, backup_name):
    # a decodable text without the key: only the backup keeps this from v1.0
    game = make_game_dir(tmp_path, b"already patched, not pristine")
    _text_ble(game, '"MAINMENU_PLAY"\r\n"Play"\r\n')
    shutil.copy2(REAL_PRISTINE, game / backup_name)
    assert not preflight.looks_like_v10(game, preflight.ENGLISH)


PRISTINE_TEXT = GAME_ROOT / "modding" / "backup" / "text_uk.ble"


@pytest.mark.skipif(not PRISTINE_TEXT.is_file(), reason="no pristine text_uk.ble")
def test_the_real_v11_text_with_a_changed_exe_is_not_v10(tmp_path):
    # decodes the real format, so this does not pass through the fallback
    game = make_game_dir(tmp_path, b"a changed v1.1 exe" * 100)
    shutil.copy2(PRISTINE_TEXT, game / "Data" / "text_uk.ble")
    assert not preflight.looks_like_v10(game, preflight.ENGLISH)
    raw = PRISTINE_TEXT.read_bytes()
    text = preflight.ble_diff.decode(raw).encode("latin-1").decode("utf-16-le")
    assert preflight.VERSION_KEY in text


def make_localised(game, text_name, language=None):
    """Turn a fixture into a localised edition: its text file, its INI."""
    (game / "Data" / "text_uk.ble").unlink()
    (game / "Data" / text_name).write_bytes(b"\x00")
    if language is not None:
        (game / "BeachLife.ini").write_bytes(
            f"[Video]\r\nResWidth=800\r\n[Language]\r\nLanguage={language}\r\n"
            .encode("latin-1"))
    return game


def test_the_polish_edition_is_named_not_called_incomplete(tmp_path, pristine_bytes):
    """GitHub issue #2: the Polish v1.1 release was told it was incomplete.

    It has no text_uk.ble because it loads data/text_polish -- the exe picks
    the text file, MainMenu script and GUI script from [Language] Language=N.
    "Missing: Data\\text_uk.ble" sent the player looking for a broken install.

    This fixture has no MainMenu_pol.ble, so it is still refused -- but by
    name, and for the right reason. A Polish game whose scripts DO match is
    accepted; see tests/test_editions.py.
    """
    game = make_localised(make_game_dir(tmp_path, pristine_bytes),
                          "text_polish.ble", language=5)
    r = preflight.check(game)
    assert r.state is preflight.State.UNSUPPORTED_EDITION
    assert not r.ok
    assert r.edition == "Polish"
    joined = " ".join(r.messages)
    assert "text_uk" not in joined
    assert "Polish" in r.messages[0], "the GUI's status line is messages[0]"
    assert "MainMenu_pol.ble" in joined, "say WHY it is not supported"


def test_a_localised_edition_reports_whether_its_exe_is_the_supported_one(
        tmp_path, pristine_bytes):
    """The fact that decides whether supporting it is a script job or not."""
    game = make_localised(make_game_dir(tmp_path, pristine_bytes),
                          "text_polish.ble", language=5)
    r = preflight.check(game)
    assert r.md5 == preflight.PRISTINE_EXE_MD5
    assert preflight.LOCALISED_SCRIPTS in r.messages

    other = make_localised(make_game_dir(tmp_path, b"y" * 1000, name="other"),
                           "text_german.ble", language=3)
    r = preflight.check(other)
    assert r.state is preflight.State.UNSUPPORTED_EDITION
    assert r.edition == "German"
    assert r.md5 == hashlib.md5(b"y" * 1000).hexdigest()
    assert any(r.md5 in m for m in r.messages)


def test_the_edition_is_inferred_from_the_text_file_without_an_ini(
        tmp_path, pristine_bytes):
    game = make_localised(make_game_dir(tmp_path, pristine_bytes),
                          "text_french.ble")
    r = preflight.check(game)
    assert r.state is preflight.State.UNSUPPORTED_EDITION
    assert r.edition == "French"


@pytest.mark.parametrize("value", ["0", "9", "-1", "garbage", ""])
def test_english_is_what_the_exe_falls_back_to(tmp_path, pristine_bytes, value):
    """The exe's three language switches all send anything but 1..5 to English.

    Text at 0x004E261F (`ja` -> text_uk), MainMenu at 0x004E8F4E (`ja` ->
    MainMenu.PIS) and GUI at 0x004E9CE8 (`== 5` or GUI.PIS). `ja` is
    unsigned, so a negative value is huge and lands on English too.
    """
    game = make_game_dir(tmp_path, pristine_bytes)
    (game / "BeachLife.ini").write_bytes(
        f"[Language]\r\nLanguage={value}\r\n".encode("latin-1"))
    r = preflight.check(game)
    assert r.state is preflight.State.FRESH
    assert r.edition == "English"


def test_a_multi_language_folder_set_to_english_installs(tmp_path, pristine_bytes):
    """Having other languages' files present is fine; the INI decides."""
    game = make_game_dir(tmp_path, pristine_bytes)
    (game / "Data" / "text_polish.ble").write_bytes(b"\x00")
    (game / "BeachLife.ini").write_bytes(b"[Language]\r\nLanguage=0\r\n")
    assert preflight.check(game).state is preflight.State.FRESH


def test_english_selected_but_its_text_missing_is_incomplete(tmp_path, pristine_bytes):
    game = make_game_dir(tmp_path, pristine_bytes)
    (game / "Data" / "text_uk.ble").unlink()
    r = preflight.check(game)
    assert r.state is preflight.State.NOT_A_GAME_FOLDER
    assert any("text_uk.ble" in m for m in r.messages)


def test_a_selected_language_whose_text_is_missing_is_incomplete(
        tmp_path, pristine_bytes):
    """Language=5 with no text_polish.ble: the game itself would fail."""
    game = make_game_dir(tmp_path, pristine_bytes)
    (game / "BeachLife.ini").write_bytes(b"[Language]\r\nLanguage=5\r\n")
    r = preflight.check(game)
    assert r.state is preflight.State.NOT_A_GAME_FOLDER
    assert any("text_polish.ble" in m for m in r.messages)


def test_a_corrupt_backup_is_refused_rather_than_used(tmp_path, pristine_bytes):
    """Rebuilding from a non-pristine 'backup' would patch the wrong bytes."""
    game = make_game_dir(tmp_path, pristine_bytes)
    (game / "BeachLife-backup.exe").write_bytes(b"not the original")
    r = preflight.check(game)
    assert r.state is preflight.State.UNKNOWN_BUILD
    assert not r.ok
    assert any("BeachLife-backup.exe" in m for m in r.messages)


def test_a_truncated_exe_does_not_raise(tmp_path):
    """version_hint reads a fixed offset; a short file must not crash it."""
    game = make_game_dir(tmp_path, b"tiny")
    r = preflight.check(game)
    assert not r.ok
    assert r.version_hint is None


# --- read-only -------------------------------------------------------------

def test_preflight_writes_nothing(tmp_path, pristine_bytes):
    game = make_game_dir(tmp_path, pristine_bytes)
    before = {p: (p.stat().st_mtime_ns, p.stat().st_size)
              for p in game.rglob("*") if p.is_file()}
    preflight.check(game)
    after = {p: (p.stat().st_mtime_ns, p.stat().st_size)
             for p in game.rglob("*") if p.is_file()}
    assert before == after
    assert not (game / ".remaster").exists()


def test_the_write_probe_leaves_nothing_behind(tmp_path, pristine_bytes):
    game = make_game_dir(tmp_path, pristine_bytes)
    listing_before = sorted(p.name for p in game.iterdir())
    preflight.check(game)
    assert sorted(p.name for p in game.iterdir()) == listing_before


# --- advisories ------------------------------------------------------------

def test_disk_space_requirement_scales_with_the_archive(tmp_path, pristine_bytes):
    """The dominant cost is blsprite.py's own 467 MB backup of BLSprite.dat."""
    game = make_game_dir(tmp_path, pristine_bytes)
    small = preflight.space_needed(game)
    (game / "Data" / "Sprites" / "BLSprite.dat").write_bytes(b"\x00" * (50 << 20))
    big = preflight.space_needed(game)
    assert big > small
    assert big >= 50 << 20


def test_program_files_is_flagged(tmp_path, pristine_bytes, as_windows):
    game = make_game_dir(tmp_path, pristine_bytes, name="Program Files")
    r = preflight.check(game)
    assert r.ok, "it is a warning, not a refusal"
    assert any("VirtualStore" in m for m in r.messages)


def test_a_read_only_folder_is_reported(tmp_path, pristine_bytes, monkeypatch,
                                        as_windows):
    game = make_game_dir(tmp_path, pristine_bytes)

    def deny(*args, **kwargs):
        raise PermissionError("access is denied")

    monkeypatch.setattr(preflight.Path, "write_bytes", deny)
    r = preflight.check(game)
    assert any("administrator" in m.lower() for m in r.messages)


def test_a_recognised_build_reports_its_version(tmp_path, pristine_bytes):
    """The GUI shows this, so it must be populated on the good paths too."""
    game = make_game_dir(tmp_path, pristine_bytes)
    assert preflight.check(game).version_hint == pytest.approx(1.1, abs=1e-4)

    shutil.copy2(REAL_PRISTINE, game / "BeachLife-backup.exe")
    assert preflight.check(game).version_hint == pytest.approx(1.1, abs=1e-4)


def test_an_unwritable_folder_blocks_the_install(tmp_path, pristine_bytes,
                                                 monkeypatch, as_windows):
    """It used to be a warning, and the install started anyway.

    The real report: preflight printed "This folder is not writable", the
    install began, and backup.create() died with [WinError 5] Access denied
    as a bare "Unexpected error". If we know it cannot work, do not offer it.
    """
    game = make_game_dir(tmp_path, pristine_bytes)

    def deny(*args, **kwargs):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(preflight.Path, "write_bytes", deny)
    r = preflight.check(game)
    assert r.state is preflight.State.NOT_WRITABLE
    assert not r.ok, "an unwritable folder must not be installable"
    assert any("administrator" in m.lower() for m in r.messages)
    assert any("v1.1" in m for m in r.messages), (
        "it should still say the build was recognised")


def test_an_unwritable_original_names_the_refusal_not_the_state(
        tmp_path, pristine_bytes, monkeypatch):
    """I1: the recognition line comes first in `messages`; the refusal is
    its own field, and `reason` picks it by the state."""
    game = make_game_dir(tmp_path, pristine_bytes)
    monkeypatch.setattr(preflight, "writable", lambda folder: False)
    r = preflight.check(game)
    assert r.state is preflight.State.NOT_WRITABLE
    assert r.messages[0] == "Beach Life v1.1, original and unmodified."
    assert r.refusal.startswith("This folder cannot be written to")
    assert r.reason == r.refusal
    assert r.refusal in r.messages              # the CLI still prints it


def test_the_reason_of_a_good_folder_is_its_first_line(tmp_path,
                                                      pristine_bytes):
    r = preflight.check(make_game_dir(tmp_path, pristine_bytes))
    assert r.ok and r.refusal == ""
    assert r.reason == "Beach Life v1.1, original and unmodified."
    assert preflight.Report(preflight.State.FRESH, "x").reason == ""


def test_the_advisories_are_kept_apart(tmp_path, pristine_bytes, monkeypatch,
                                       as_windows):
    """M5: the warnings the window shows beside the state, not only in
    Details: low disk space first, then the Program Files note."""
    game = make_game_dir(tmp_path, pristine_bytes, name="Program Files")
    monkeypatch.setattr(preflight, "free_space", lambda path: 10 ** 8)
    r = preflight.check(game)
    assert r.ok
    assert len(r.advisories) == 2
    assert r.advisories[0].startswith("Only 0.1 GB free on this drive")
    assert "VirtualStore" in r.advisories[1]
    assert all(a in r.messages for a in r.advisories)
    assert r.reason == "Beach Life v1.1, original and unmodified."


def test_a_plain_folder_has_no_advisories(tmp_path, pristine_bytes):
    assert preflight.check(make_game_dir(tmp_path, pristine_bytes)).advisories == []


def test_writable_probes_the_folder(tmp_path):
    folder = tmp_path / "game"
    folder.mkdir()
    assert preflight.writable(folder)
    assert list(folder.iterdir()) == []         # the probe is gone again


def test_writable_for_a_folder_still_to_make(tmp_path):
    """A disc install's target: it counts when it could be made (a folder
    probe in the nearest existing parent), and nothing is left."""
    assert preflight.writable(tmp_path / "Games" / "Beach Life")
    assert list(tmp_path.iterdir()) == []
    (tmp_path / "a-file").write_bytes(b"")
    assert not preflight.writable(tmp_path / "a-file")


def test_writable_says_no_when_the_probe_is_refused(tmp_path, monkeypatch):
    def deny(*a, **k):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(preflight.Path, "write_bytes", deny)
    monkeypatch.setattr(preflight.Path, "mkdir", deny)
    assert not preflight.writable(tmp_path)
    assert not preflight.writable(tmp_path / "missing")


def test_linux_unwritable_advice_and_no_virtualstore(tmp_path, pristine_bytes,
                                                     monkeypatch):
    from installer import platforms
    from installer.platforms import linux
    monkeypatch.setattr(platforms, "current", lambda: linux)
    game = make_game_dir(tmp_path, pristine_bytes)

    def deny(*args, **kwargs):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(preflight.Path, "write_bytes", deny)
    r = preflight.check(game)
    assert r.state is preflight.State.NOT_WRITABLE
    msg = [m for m in r.messages if "cannot be written" in m][0]
    assert msg.endswith(linux.unwritable_advice())
    assert "administrator" not in " ".join(r.messages).lower()
    assert not preflight._under_program_files(Path("/mnt/c/Program Files (x86)/x"))


# --- the in-game HUD script (m2) --------------------------------------------
# make_hud_tier rebuilds GUI15 / GUI20 (and GUI_Polish15 / 20) from the
# folder's own stock HUD scripts at step 41 of 44. A script the generator or
# the parser model rejects used to be found only there, and the whole install
# rolled back. Preflight now runs the same generator in memory first.

def _hud_game(tmp_path, pristine_bytes, name="GUI.ble", edit=None):
    from paths import GAME_BACKUP
    game = make_game_dir(tmp_path, pristine_bytes)
    shutil.copy2(GAME_BACKUP / "Sprites" / "BLSprite.hdr",
                 game / "Data" / "Sprites" / "BLSprite.hdr")
    raw = (GAME_BACKUP / "Script" / "GUI" / "GUI.ble").read_bytes()
    if edit:
        text = bytes(b ^ 0xFF for b in raw).decode("latin-1")
        assert edit[0] in text
        raw = bytes(b ^ 0xFF for b in text.replace(*edit).encode("latin-1"))
    (game / "Data" / "Script" / "GUI" / name).write_bytes(raw)
    return game


needs_backup = pytest.mark.skipif(
    not (GAME_ROOT / "modding" / "backup" / "Script" / "GUI" / "GUI.ble").is_file(),
    reason="no development backup of the stock scripts")

# TowerInfo's lifeguard RadioGroup made too short for its buttons: the tier
# generator's parser check refuses it (as in test_scale_hud_tiers).
SHORT_GROUP = ("RadioGroup(341, 121, 419, 172, STAFF_BEACH_OPEN",
               "RadioGroup(341, 121, 419, 150, STAFF_BEACH_OPEN")


@needs_backup
@pytest.mark.parametrize("name", ["GUI.ble", "GUI_Polish.ble"])
def test_a_hud_script_the_tier_generator_rejects_is_refused(tmp_path, pristine_bytes, name):
    game = _hud_game(tmp_path, pristine_bytes, name, SHORT_GROUP)
    r = preflight.check(game)
    assert r.state is preflight.State.UNSUPPORTED_EDITION and not r.ok
    joined = " ".join(r.messages)
    assert name in joined and "HUD" in joined and "Nothing has been changed" in joined


@needs_backup
def test_the_stock_hud_script_passes_the_dry_run(tmp_path, pristine_bytes):
    game = _hud_game(tmp_path, pristine_bytes)
    assert preflight.check_hud_scripts(game) == []
    assert preflight.check(game).state is preflight.State.FRESH


@needs_backup
def test_an_unreadable_archive_is_not_the_hud_checks_call(tmp_path, pristine_bytes):
    """The dry run only judges the scripts; a folder whose archive header it
    cannot read is left to the rest of the install."""
    game = _hud_game(tmp_path, pristine_bytes, edit=SHORT_GROUP)
    (game / "Data" / "Sprites" / "BLSprite.hdr").write_bytes(b"hdr")
    assert preflight.check_hud_scripts(game) == []


@needs_backup
def test_a_garbage_hud_script_is_refused(tmp_path, pristine_bytes):
    game = _hud_game(tmp_path, pristine_bytes)
    (game / "Data" / "Script" / "GUI" / "GUI.ble").write_bytes(b"\x00" * 10)
    assert preflight.check(game).state is preflight.State.UNSUPPORTED_EDITION


# The dry run is advisory beyond its designed refusals (ValueError): any other
# error -- a script it cannot read, a generator that trips over itself -- is
# left for the install's own make_hud_tier step to report (and roll back on),
# never raised out of preflight, which the GUI calls on the Tk thread.

@needs_backup
def test_an_unexpected_generator_error_does_not_escape_preflight(
        tmp_path, pristine_bytes, monkeypatch):
    game = _hud_game(tmp_path, pristine_bytes)
    preflight.check_hud_scripts(game)            # imports make_hud_tier
    import make_hud_tier as M

    def boom(*_a, **_k):
        raise RuntimeError("generator bug")
    monkeypatch.setattr(M.scale_hud, "make_tier_script", boom)
    assert preflight.check_hud_scripts(game) == []
    assert preflight.check(game).state is preflight.State.FRESH


@needs_backup
def test_an_unreadable_hud_script_does_not_escape_preflight(
        tmp_path, pristine_bytes, monkeypatch):
    import pathlib
    game = _hud_game(tmp_path, pristine_bytes)
    real = pathlib.Path.read_bytes

    def locked(self):
        if self.name == "GUI.ble":
            raise PermissionError(13, "locked", str(self))
        return real(self)
    monkeypatch.setattr(pathlib.Path, "read_bytes", locked)
    assert preflight.check_hud_scripts(game) == []


# --- menu scripts that are already patched ----------------------------------
# A folder built by the toolchain by hand (or one whose .remaster backup was
# deleted) has the remaster's menu scripts but no installer backup of the
# stock ones. The forward-only .ble patches refuse them -- at step 7, after
# the exe was already rebuilt. Preflight dry-runs the patches first, against
# the scripts the install will really patch: the backup's copies when an
# installer backup exists (the install restores them first), else the live
# ones. Found when the v1.2 installer was run on the development folder.

def _scripts_game(tmp_path, pristine_bytes):
    from paths import GAME_BACKUP
    game = make_game_dir(tmp_path, pristine_bytes)
    for name in ("Intro.ble", "MainMenu.ble", "gamewon.ble"):
        shutil.copy2(GAME_BACKUP / "Script" / "GUI" / name,
                     game / "Data" / "Script" / "GUI" / name)
    return game


def _patch_live(game, name="Intro"):
    from installer import editions
    path = game / "Data" / "Script" / "GUI" / f"{name}.ble"
    diff = (preflight.default_patch_dir() / f"{name}.ble.diff").read_text(
        encoding="latin-1")
    path.write_bytes(editions.apply_patch(path.read_bytes(), diff,
                                          editions.ENGLISH)[0])


@needs_backup
def test_stock_english_scripts_pass(tmp_path, pristine_bytes):
    game = _scripts_game(tmp_path, pristine_bytes)
    assert preflight.check(game).state is preflight.State.FRESH


@needs_backup
def test_already_patched_english_scripts_are_refused(tmp_path, pristine_bytes):
    game = _scripts_game(tmp_path, pristine_bytes)
    _patch_live(game)
    r = preflight.check(game)
    assert not r.ok
    assert r.state is preflight.State.PATCHED_NO_BACKUP
    joined = " ".join(r.messages)
    assert "Intro.ble" in joined and "Nothing has been changed" in joined


@needs_backup
def test_a_reinstall_dry_runs_the_backed_up_scripts(tmp_path, pristine_bytes):
    """Over an installer-made install the live scripts are ours; the install
    restores the backed-up stock ones first, so those are what is judged."""
    from installer import backup
    game = _scripts_game(tmp_path, pristine_bytes)
    root = backup.backup_root(game)
    shutil.copytree(game / "Data" / "Script" / "GUI", root / "Data" / "Script" / "GUI")
    (root / backup.INDEX_NAME).write_text(
        '{"present": ["Data/Script/GUI"], "absent": []}', encoding="utf-8")
    _patch_live(game)
    assert preflight.check(game).ok


@needs_backup
def test_a_backup_holding_patched_scripts_is_refused(tmp_path, pristine_bytes):
    """The failed dev-folder run left exactly this: a backup that captured
    already-patched scripts as if they were the originals."""
    from installer import backup
    game = _scripts_game(tmp_path, pristine_bytes)
    _patch_live(game)
    root = backup.backup_root(game)
    shutil.copytree(game / "Data" / "Script" / "GUI", root / "Data" / "Script" / "GUI")
    (root / backup.INDEX_NAME).write_text(
        '{"present": ["Data/Script/GUI"], "absent": []}', encoding="utf-8")
    assert not preflight.check(game).ok


# --- copy-protected (SecuROM) exes, and what the player is told -------------

from discfix import fake_pe  # noqa: E402

WRAPPED = fake_pe((".text", ".rdata", ".data", ".cms_t", ".cms_d"), 5000)
V11_TEXT = '"MAINMENU_VERSION"\r\n"V %.1f"\r\n'


def test_a_protected_exe_is_named(tmp_path):
    game = make_game_dir(tmp_path, WRAPPED)
    _text_ble(game, V11_TEXT)
    before = _snapshot(game)
    r = preflight.check(game)
    assert r.state is preflight.State.UNKNOWN_BUILD and not r.ok
    md5 = hashlib.md5(WRAPPED).hexdigest()
    assert r.messages == [
        "This is the English edition of Beach Life, version 1.1, and its "
        "BeachLife.exe is a build of the game the remaster does not fit.",
        "This BeachLife.exe is copy-protected (SecuROM), which the remaster "
        "allows, but it is not the version 1.1 build the remaster's patch "
        f"file is made for (md5 {md5}, {len(WRAPPED):,} bytes).",
        preflight.SUPPORTED_BUILD,
        preflight.OPENBEACH,
        preflight.NOTHING_CHANGED,
    ]
    assert _snapshot(game) == before


def test_the_supported_build_line_names_exactly_what_is_covered():
    """I1: no "English only", no CD to get, and the protection is not the
    reason (a wrapped exe of the build is accepted)."""
    assert preflight.SUPPORTED_BUILD == (
        "The remaster fits one build of the game: the version 1.1 "
        "BeachLife.exe of the later English CD (md5 "
        "e1ba27d63a379b83093abc1c67a31bea, 1,617,920 bytes), and the same "
        "build copy-protected, as Eidos' Polish 1.1 patch makes it on the "
        "European pressing.")
    assert preflight.NOT_THE_BUILD == "is a build of the game the remaster does not fit."
    for gone in ("NEEDED_VERSION", "NEEDS_ENGLISH_EXE", "PATCH_KEEPS_PROTECTION"):
        assert not hasattr(preflight, gone), gone


def test_a_protected_v10_copy_takes_the_v10_path(tmp_path, monkeypatch):
    # Was a "protected" refusal. A wrapped v1.0 the patch updates goes where
    # an unwrapped one does: the update, with both notices as advisories.
    from conftest import accept_v10_exe
    accept_v10_exe(monkeypatch, WRAPPED)
    game = make_v10(tmp_path, WRAPPED)
    before = _snapshot(game)
    r = preflight.check(game)
    assert r.state is preflight.State.FRESH and r.ok
    assert r.needs_update and r.protected and r.languages == []
    assert r.advisories == [preflight.V10_NOTICE, preflight.PROTECTED_ADVISORY]
    assert r.messages[1:3] == r.advisories
    assert _snapshot(game) == before


def test_an_unwritable_v10_copy_is_still_refused(tmp_path, monkeypatch):
    from conftest import accept_v10_exe
    accept_v10_exe(monkeypatch, V10_EXE)
    game = make_v10(tmp_path)
    monkeypatch.setattr(preflight, "writable", lambda folder: False)
    r = preflight.check(game)
    assert r.state is preflight.State.NOT_WRITABLE and not r.ok
    assert r.needs_update


def test_a_protected_v11_copy_is_fresh_with_the_advisory(tmp_path, wrapped_v11_exe,
                                                         pristine_bytes):
    game = make_game_dir(tmp_path, pristine_bytes)
    shutil.copy2(wrapped_v11_exe, game / "BeachLife.exe")
    before = _snapshot(game)
    r = preflight.check(game)
    assert r.state is preflight.State.FRESH and r.ok
    assert r.protected
    assert preflight.PROTECTED_ADVISORY in r.advisories
    assert preflight.PROTECTED_ADVISORY in r.messages
    assert r.advisories[0] == preflight.PROTECTED_ADVISORY
    # The owner's wording: nothing about being untested (the README says it).
    assert preflight.PROTECTED_ADVISORY == (
        "This copy is copy-protected (SecuROM): the game asks for its disc "
        "when it starts.")
    assert not r.needs_update
    assert _snapshot(game) == before


def test_a_protected_v11_backup_is_a_reinstall(tmp_path, wrapped_v11_exe,
                                               pristine_bytes):
    game = make_game_dir(tmp_path, pristine_bytes)
    shutil.copy2(wrapped_v11_exe, game / "BeachLife.exe")
    shutil.copy2(wrapped_v11_exe, game / "BeachLife-backup.exe")
    r = preflight.check(game)
    assert r.state is preflight.State.REINSTALL and r.ok and r.protected


def test_an_unwrapped_copy_is_not_protected(tmp_path, pristine_bytes):
    r = preflight.check(make_game_dir(tmp_path, pristine_bytes))
    assert r.state is preflight.State.FRESH
    assert not r.protected
    assert preflight.PROTECTED_ADVISORY not in r.messages


def test_a_protected_localised_copy_names_its_edition(tmp_path):
    game = make_localised(make_game_dir(tmp_path, WRAPPED), "text_polish.ble", 5)
    r = preflight.check(game)
    assert r.state is preflight.State.UNKNOWN_BUILD
    assert r.edition == "Polish"
    assert r.messages[0] == ("This is the Polish edition of Beach Life, and "
                             "its BeachLife.exe " + preflight.NOT_THE_BUILD)
    joined = " ".join(r.messages)
    assert "does not help" not in joined and "English" not in joined.replace(
        "English CD", ""), "the official patch is applied; English is not needed"
    assert preflight.SUPPORTED_BUILD in r.messages


def test_a_protected_backup_is_refused_even_beside_a_pristine_exe(
        tmp_path, pristine_bytes):
    game = make_game_dir(tmp_path, pristine_bytes)
    (game / "BeachLife-backup.exe").write_bytes(WRAPPED)
    r = preflight.check(game)
    assert r.state is preflight.State.UNKNOWN_BUILD and not r.ok
    assert "its BeachLife-backup.exe is a build" in r.messages[0]
    assert "BeachLife-backup.exe is copy-protected" in r.messages[1]


def test_the_v10_notice_is_the_constraints_text():
    assert preflight.V10_NOTICE == (
        "This copy is version 1.0. The launcher updates it to 1.1 with Eidos' "
        "official patch, downloaded from patches-scrolls.de (internet "
        "needed), then remasters it.")
    assert not hasattr(preflight, "V10_MESSAGES"), "v1.0 is no longer refused"


def test_a_localised_edition_refusal_names_the_version_not_an_issue(
        tmp_path, pristine_bytes):
    game = make_localised(make_game_dir(tmp_path, pristine_bytes),
                          "text_polish.ble", language=5)
    r = preflight.check(game)
    assert r.state is preflight.State.UNSUPPORTED_EDITION
    assert r.messages[-2:] == [preflight.LOCALISED_SCRIPTS, preflight.OPENBEACH]
    assert preflight.LOCALISED_SCRIPTS == (
        "Its BeachLife.exe is the build the remaster fits; only the menu "
        "scripts of this language are not.")
    assert preflight.SUPPORTED_BUILD not in r.messages,         "it has the right exe: asking for it again reads as a contradiction"
    assert "open an issue" not in " ".join(r.messages)
    assert "English game only" not in " ".join(r.messages)

    other = make_localised(make_game_dir(tmp_path, b"y" * 1000, name="other"),
                           "text_german.ble", language=3)
    r = preflight.check(other)
    assert r.messages[-3:] == [
        "Its BeachLife.exe is not the build the remaster fits either (md5 "
        f"{hashlib.md5(b'y' * 1000).hexdigest()}, 1,000 bytes).",
        preflight.SUPPORTED_BUILD, preflight.OPENBEACH]


def test_a_localised_refusal_with_the_wrapped_build_does_not_blame_the_exe(
        tmp_path, wrapped_v11_exe):
    """I1: a wrapped exe of the build (accepted) is not "an exe that differs
    from the supported one"."""
    game = make_localised(make_game_dir(tmp_path, wrapped_v11_exe.read_bytes()),
                          "text_polish.ble", language=5)
    r = preflight.check(game)
    assert r.state is preflight.State.UNSUPPORTED_EDITION
    assert r.messages[-2:] == [preflight.LOCALISED_SCRIPTS, preflight.OPENBEACH]
    assert "differs" not in " ".join(r.messages)


def test_an_unknown_exe_names_the_supported_build(tmp_path):
    game = make_game_dir(tmp_path, b"x" * 1000)
    r = preflight.check(game)
    assert r.messages[-1] == preflight.SUPPORTED_BUILD


def test_openbeach_is_suggested_with_its_mods():
    assert "https://openbeach.app" in preflight.OPENBEACH
    assert "mod" in preflight.OPENBEACH and "your own disc" in preflight.OPENBEACH
    assert "recomp" not in preflight.OPENBEACH.lower()


def test_a_us_spring_break_folder_is_named(tmp_path):
    game = make_game_dir(tmp_path, b"MZ" + b"u" * 2000, exe_name="SpringBreak.exe")
    r = preflight.check(game)
    assert r.state is preflight.State.NOT_A_GAME_FOLDER and not r.ok
    assert r.messages == [
        "This is the US Virtual Resort: Spring Break release (SpringBreak.exe), "
        "a different program the remaster does not fit.",
        preflight.SUPPORTED_BUILD, preflight.OPENBEACH, preflight.NOTHING_CHANGED]


def test_atoi_reads_only_ascii_digits():
    """Task 8's minor: a superscript digit is not a digit to C's atoi."""
    assert preflight._atoi("5") == 5 and preflight._atoi(" -3x") == -3
    assert preflight._atoi("²") == 0 and preflight._atoi("1²") == 1
