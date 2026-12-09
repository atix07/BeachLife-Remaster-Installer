"""A folder holding every language, as the European copy does.

The game is the real pristine English one with the European copy's language
files brought to v1.1 by the official patch (`localised_v11_game` in
conftest.py): all six languages, `Language=5`. Preflight dry-runs each one; a
language whose scripts do not fit is left out, unless it is the one the game
is set to, which refuses the copy.

The end-to-end install is slow for the same reason as
test_install_fidelity.py: the install rebuilds the sprite archive.
"""
import struct

import pytest

from installer import ble_diff, cli, editions, preflight, steps
from installer.editions import EDITIONS, by_name

from paths import GAME_ROOT, PAYLOAD   # noqa: E402
from test_editions import localise   # noqa: E402

LIVE_GUI = GAME_ROOT / "Data" / "Script" / "GUI"
GUI = ("Data", "Script", "GUI")


def corrupt(path, old, new):
    """Change a line the remaster replaces, so its patch no longer fits."""
    text = ble_diff.decode(path.read_bytes())
    assert old in text
    path.write_bytes(ble_diff.encode(text.replace(old, new)))


def test_a_european_copy_offers_every_language(localised_v11_game):
    r = preflight.check(localised_v11_game)
    assert r.state is preflight.State.FRESH, r.messages
    assert r.edition == "Polish"
    assert r.languages == [e.name for e in EDITIONS]
    assert r.left_out == {}


def test_one_bad_language_is_left_out(localised_v11_game):
    corrupt(localised_v11_game.joinpath(*GUI, "MainMenu_ita.ble"),
            "UI3_fe_mm_start_i", "UI3_fe_mm_begin_i")
    r = preflight.check(localised_v11_game)
    assert r.ok, r.messages
    assert r.state is preflight.State.FRESH
    assert "Italian" not in r.languages
    assert r.languages == [e.name for e in EDITIONS if e.name != "Italian"]
    assert set(r.left_out) == {"Italian"}
    assert "MainMenu_ita.ble" in r.left_out["Italian"]
    # Details says why (the problem on the line after the left-out one), and
    # the window shows the left-out line beside the state (Task 7: without
    # the problem, which made it too long for the folder tile).
    line = preflight.LEFT_OUT.format(name="Italian")
    i = r.messages.index(line)
    assert "MainMenu_ita.ble" in r.messages[i + 1]
    assert r.messages[i + 1].startswith("  ")
    assert line in r.advisories
    assert not any("MainMenu_ita.ble" in a for a in r.advisories)


def test_english_without_its_menu_is_left_out(localised_v11_game):
    """English as another language needs its own menu like any other."""
    localised_v11_game.joinpath(*GUI, "MainMenu.ble").unlink()
    r = preflight.check(localised_v11_game)
    assert r.ok, r.messages
    assert "English" not in r.languages and "Polish" in r.languages
    assert "MainMenu.ble is missing" in r.left_out["English"]


def set_language(game, value):
    steps.set_language(game / "BeachLife.ini", value)


def test_a_polish_hud_that_does_not_fit_leaves_polish_out(localised_v11_game):
    """GUI_Polish.ble is Polish's part of the HUD dry run: German stays
    installable without Polish; set to Polish, the copy is refused."""
    game = localised_v11_game
    # TowerInfo's lifeguard group too short for its buttons (test_preflight).
    corrupt(game.joinpath(*GUI, "GUI_Polish.ble"),
            "RadioGroup(341, 121, 419, 172, STAFF_BEACH_OPEN",
            "RadioGroup(341, 121, 419, 150, STAFF_BEACH_OPEN")
    set_language(game, 3)
    r = preflight.check(game)
    assert r.ok and r.edition == "German", r.messages
    assert r.languages == [e.name for e in EDITIONS if e.name != "Polish"]
    assert set(r.left_out) == {"Polish"}
    assert r.left_out["Polish"].startswith("GUI_Polish.ble, the 1.25x HUD")

    set_language(game, 5)
    r = preflight.check(game)
    assert r.state is preflight.State.UNSUPPORTED_EDITION
    assert any("GUI_Polish.ble" in m and "HUD" in m for m in r.messages)


def test_missing_polish_fonts_leave_polish_out(localised_v11_game):
    """PhotoPol16 (GUI_Polish.ble's, and the Polish menu's slot 4) is not in
    an English folder. Without it Polish is left out; set to Polish, the
    copy is refused."""
    game = localised_v11_game
    fonts = game / "Data" / "Fonts"
    gone = sorted(fonts.glob("PhotoPol16*"))
    assert len(gone) == 3
    for path in gone:
        path.unlink()
    set_language(game, 3)
    r = preflight.check(game)
    assert r.ok, r.messages
    assert "Polish" not in r.languages
    assert "PhotoPol16" in r.left_out["Polish"]

    set_language(game, 5)
    r = preflight.check(game)
    assert r.state is preflight.State.UNSUPPORTED_EDITION
    assert any("PhotoPol16" in m for m in r.messages)


def test_the_current_language_failing_refuses(localised_v11_game):
    corrupt(localised_v11_game.joinpath(*GUI, "MainMenu_pol.ble"),
            "UI3_fe_mm_start_p", "UI3_fe_mm_begin_p")
    r = preflight.check(localised_v11_game)
    assert r.state is preflight.State.UNSUPPORTED_EDITION
    assert not r.ok
    assert r.edition == "Polish"
    assert any("MainMenu_pol.ble" in m for m in r.messages)


def button_sizes(archive_dir, names):
    import blsprite
    _, _, sprites, *_ = blsprite.parse(str(archive_dir / "BLSprite.hdr"))
    by = {s.name.lower(): s for s in sprites}
    return {n: (by[n].streams[0].width, by[n].streams[0].height)
            for n in names}


def glyph_height(fonts, name, cp):
    from PIL import Image
    raw = (fonts / f"{name}TexCoord.dat").read_bytes()
    l, t, r, b = struct.unpack_from("<4H", raw, 8 + cp * 8)
    im = Image.open(fonts / f"{name}.tiff")
    rows = [y for y in range(t, b)
            if any(im.getpixel((x, y)) == 1 for x in range(l, r))]
    return max(rows) - min(rows) + 1


@pytest.mark.slow
@pytest.mark.skipif(not PAYLOAD.is_dir(),
                    reason="no payload/ -- run tools/build_payload.py")
@pytest.mark.parametrize("name", ["Polish", "German"])
def test_a_localised_edition_installs_as_the_remaster_in_its_language(
        localised_v11_game, localised_v11_files, name):
    edition = by_name(name)
    game = localised_v11_game
    steps.set_language(game / "BeachLife.ini", edition.index)

    report = preflight.check(game, PAYLOAD / "ble")
    assert report.ok and report.edition == name, report.messages

    assert cli.main(["--game-dir", str(game), "--payload-dir", str(PAYLOAD),
                     "--quiet"]) == 0

    gui = game.joinpath(*GUI)
    staged = localised_v11_files.joinpath(*GUI)
    menu = edition.main_menu
    assert (gui / menu).read_bytes() == ble_diff.apply_diff(
        (staged / menu).read_bytes(),
        editions.diff_for(PAYLOAD / "ble", "MainMenu.ble", edition)), menu
    gamewon = edition.script_for("gamewon.ble")
    want = (LIVE_GUI / "gamewon.ble").read_bytes()
    if gamewon != "gamewon.ble":
        want = ble_diff.encode(localise(ble_diff.decode(want), edition))
    assert (gui / gamewon).read_bytes() == want, gamewon
    assert (gui / "Intro.ble").read_bytes() == \
        (LIVE_GUI / "Intro.ble").read_bytes()
    text = game / "Data" / edition.text
    assert text.read_bytes() != (localised_v11_files / "Data" /
                                 edition.text).read_bytes(), \
        "the resolution labels and version badge, in its own text"

    # The HUD tiers are derived from whichever stock HUD script the edition
    # has: GUI_Polish.ble for Polish, GUI.ble otherwise.
    hud = "GUI_Polish" if name == "Polish" else "GUI"
    for tier in ("15", "20"):
        assert (gui / f"{hud}{tier}.ble").is_file(), f"{hud}{tier}.ble"

    ini = (game / "BeachLife.ini").read_bytes()
    assert f"Language={edition.index}\r\n".encode() in ini

    # The edition's buttons are scaled exactly like the English ones were.
    english = ["ui3_fe_ss_back_e", "ui3_fe_ss_letsgo_e", "ui3_fe_ex_back_e"]
    live = button_sizes(GAME_ROOT / "Data" / "Sprites", english)
    ours = button_sizes(game / "Data" / "Sprites",
                        [edition.sprite(n) for n in english])
    assert list(ours.values()) == list(live.values())

    # Polish needs its fonts from the CP1250 atlases: `ł` at 0xB3, not `³`.
    fonts = game / "Data" / "Fonts"
    font = edition.font("FeFont16")
    tall = glyph_height(fonts, font, 0xB3) > \
        glyph_height(GAME_ROOT / "Data" / "Fonts", "FeFont16", 0xB3) + 2
    assert tall == (name == "Polish")


# --- languages added after an English install (Gate C's route) --------------
# Install English, copy the European language files in, reinstall. The
# reinstall must see the added languages (preflight reads a script the
# backup lacks from the folder), keep them, and an Uninstall must give them
# back as they were found.

@pytest.fixture(scope="module")
def added_after_install(tmp_path_factory, localised_v11_files):
    import hashlib
    import types
    from conftest import add_localised_files, build_pristine_game
    if not PAYLOAD.is_dir():
        pytest.skip("no payload/ -- run tools/build_payload.py")
    game = build_pristine_game(tmp_path_factory.mktemp("added") / "game")
    run = ["--game-dir", str(game), "--payload-dir", str(PAYLOAD), "--quiet"]
    assert cli.main(run) == 0, "the English install"

    add_localised_files(game, localised_v11_files)
    steps.set_language(game / "BeachLife.ini", 5)
    added = sorted(p.relative_to(localised_v11_files).as_posix()
                   for p in localised_v11_files.rglob("*") if p.is_file())
    as_found = {rel: hashlib.md5((game / rel).read_bytes()).hexdigest()
                for rel in added}
    report = preflight.check(game, PAYLOAD / "ble")
    reinstalled = cli.main(run) == 0
    return types.SimpleNamespace(game=game, as_found=as_found, report=report,
                                 reinstalled=reinstalled)


def md5(path):
    import hashlib
    return hashlib.md5(path.read_bytes()).hexdigest()


@pytest.mark.slow
def test_a_language_added_after_install_is_seen_on_reinstall(
        added_after_install):
    r = added_after_install.report
    assert r.state is preflight.State.REINSTALL, r.messages
    assert r.edition == "Polish"
    assert "Polish" in r.languages and "German" in r.languages
    assert r.languages == [e.name for e in EDITIONS]
    assert r.left_out == {}


@pytest.mark.slow
def test_reinstall_keeps_added_language_files(added_after_install):
    from installer import backup
    s = added_after_install
    assert s.reinstalled
    for name in ("text_polish.ble", "text_german.ble"):
        assert (s.game / "Data" / name).is_file(), name
    root = backup.backup_root(s.game)
    for rel, digest in s.as_found.items():
        assert md5(root / rel) == digest, rel
    # The reinstall remastered the language it is set to.
    assert (s.game.joinpath(*GUI, "MainMenu_pol.ble").read_bytes()
            != (root / "Data/Script/GUI/MainMenu_pol.ble").read_bytes())


@pytest.mark.slow
def test_uninstall_returns_the_added_files_as_found(added_after_install):
    from installer import runner
    s = added_after_install
    assert runner.restore(s.game, lambda line: None)
    for rel, digest in s.as_found.items():
        assert md5(s.game / rel) == digest, rel
