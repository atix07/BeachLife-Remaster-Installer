"""A full install on a localised edition, end to end.

The localised game is the real pristine English one, turned into the
edition the way `tests/test_editions.py` explains: its text file renamed,
its menu scripts given that language's button sprites (and, for Polish, the
GuiFontPol* fonts), and no INI, so the edition has to be detected from the
files. The result must be the LIVE English build with the same names
swapped -- the remaster, in that language.

Slow for the same reason as test_install_fidelity.py: the fixture copies the
467 MB sprite archive.
"""
import struct

import pytest

from installer import ble_diff, cli, preflight
from installer.editions import by_name

from paths import GAME_ROOT, PAYLOAD, have_game   # noqa: E402
from test_editions import localise   # noqa: E402

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(not PAYLOAD.is_dir(),
                       reason="no payload/ -- run tools/build_payload.py"),
    pytest.mark.skipif(not have_game(),
                       reason="no development Beach Life install"),
]

LIVE_GUI = GAME_ROOT / "Data" / "Script" / "GUI"


def as_edition(path, edition):
    return ble_diff.encode(localise(ble_diff.decode(path.read_bytes()),
                                    edition))


def make_edition(game, edition):
    data, gui = game / "Data", game / "Data" / "Script" / "GUI"
    (data / "text_uk.ble").rename(data / edition.text)
    for english in ("MainMenu.ble", "gamewon.ble"):
        local = edition.script_for(english)
        if local != english:
            (gui / local).write_bytes(as_edition(gui / english, edition))
            (gui / english).unlink()
    if edition.name == "Polish":
        (gui / "GUI_Polish.ble").write_bytes(as_edition(gui / "GUI.ble",
                                                        edition))
        (gui / "GUI.ble").unlink()
    return game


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


@pytest.mark.parametrize("name", ["Polish", "German"])
def test_a_localised_edition_installs_as_the_remaster_in_its_language(
        pristine_game, name):
    edition = by_name(name)
    game = make_edition(pristine_game, edition)

    report = preflight.check(game, PAYLOAD / "ble")
    assert report.ok and report.edition == name, report.messages

    assert cli.main(["--game-dir", str(game), "--payload-dir", str(PAYLOAD),
                     "--quiet"]) == 0

    gui = game / "Data" / "Script" / "GUI"
    for english in ("MainMenu.ble", "gamewon.ble", "Intro.ble"):
        local = edition.script_for(english)
        assert (gui / local).read_bytes() == \
            as_edition(LIVE_GUI / english, edition), local
    assert not (game / "Data" / "text_uk.ble").exists()
    assert (game / "Data" / edition.text).read_bytes() == \
        (GAME_ROOT / "Data" / "text_uk.ble").read_bytes(), \
        "the same resolution labels and version badge, in its own file"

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
    tall = glyph_height(fonts, "FeFont16", 0xB3) > \
        glyph_height(GAME_ROOT / "Data" / "Fonts", "FeFont16", 0xB3) + 2
    assert tall == (name == "Polish")
