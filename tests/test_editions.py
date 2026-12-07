"""The French, Italian, German, Spanish and Polish editions.

The remaster's script patches are built against the ENGLISH scripts. A
localised edition loads its own `MainMenu_xxx.ble` (Polish also its own
`gamewon_pol.ble`), and `editions.apply_patch` maps its language-specific
names onto the English ones, patches, and maps them back.

No localised copy of the game was available when this was written, so the
localised scripts here are SYNTHESISED from the real English ones by the two
differences the English install itself proves exist -- the button sprites'
language letter, and Polish's GuiFontPol* fonts. What a real localised
script adds beyond that is exactly what preflight's dry run is for.
"""
import struct

import pytest

from installer import ble_diff, editions, preflight, steps
from installer.editions import EDITIONS, ENGLISH, by_name

from paths import GAME_BACKUP, PRISTINE_EXE, ROOT, have_game   # noqa: E402

LOCALISED = EDITIONS[1:]
POLISH = by_name("Polish")
GERMAN = by_name("German")
PATCHES = ROOT / "installer" / "data" / "ble"

needs_game = pytest.mark.skipif(
    not have_game(), reason="no development Beach Life install")


def localise(english_text: str, edition, polish_fonts=True) -> str:
    """What the edition's copy of an English script is assumed to be."""
    pairs = [(f"{b}_{edition.suffix}", f"{b}_e")
             for b in editions.BUTTON_BASES]
    if edition is POLISH and polish_fonts:
        pairs += [("GuiFontPol" + f[len("GuiFont"):], f)
                  for f in editions.POLISH_FONTS]
    return editions._swap(english_text, pairs, forward=False)


def crlf(*lines) -> bytes:
    return ble_diff.encode("".join(line + "\r\n" for line in lines))


ENGLISH_SRC = crlf(
    "Font(GuiFont8)",
    "Font(GuiFont8b)",
    "// the main menu",
    "DialogItem MainMenu(0, 0, 800, 600, NONE, 0, 0)",
    "{",
    "    Button(310, 314, 0, 0, UI3_fe_mm_start_e, None, ShowScenSel)",
    "    // a comment the patch keeps",
    "    Button(20, 534, 0, 0, UI3_fe_ss_back_e, None, ShowMainMenu)",
    "}",
)
ENGLISH_OUT = crlf(
    "Font(GuiFont8)",
    "Font(GuiFont8b)",
    "Font(GuiFont7)",
    "// the main menu",
    "DialogItem MainMenu(0, 0, 1920, 1080, NONE, 0, 0)",
    "{",
    "    Button(862, 564, 0, 0, UI3_fe_mm_start_e, None, ShowScenSel)",
    "    // a comment the patch keeps",
    "    Button(20, 1000, 0, 0, UI3_fe_ss_back_e, None, ShowMainMenu)",
    "}",
)
DIFF = ble_diff.make_diff(ENGLISH_SRC, ENGLISH_OUT, "MainMenu.ble")


def as_edition(data: bytes, edition, **kw) -> bytes:
    return ble_diff.encode(localise(ble_diff.decode(data), edition, **kw))


# --- the table -------------------------------------------------------------

def test_the_table_matches_the_exe_switches():
    assert [e.index for e in EDITIONS] == list(range(6))
    assert ENGLISH.main_menu == "MainMenu.ble"
    assert POLISH.gamewon == "gamewon_pol.ble"
    assert all(e.gamewon == "gamewon.ble" for e in EDITIONS[:5])
    assert POLISH.script_for("Intro.ble") == "Intro.ble"
    assert GERMAN.script_for("MainMenu.ble") == "MainMenu_ger.ble"
    assert POLISH.sprite("ui3_fe_ss_back_e") == "ui3_fe_ss_back_p"


def test_button_bases_cover_every_language_sprite_the_patch_names():
    """A button the list missed would stay `_e` -- English on a French menu."""
    import re
    added = [line[1:] for line in
             (PATCHES / "MainMenu.ble.diff").read_text("latin-1").splitlines()
             if line.startswith("+")]
    named = set(re.findall(r"\b(UI3_\w+)_e\b", "\n".join(added)))
    assert named, "the patch names no language sprites at all?"
    assert named <= set(editions.BUTTON_BASES)


# --- the mapping -----------------------------------------------------------

@pytest.mark.parametrize("edition", LOCALISED, ids=lambda e: e.name)
def test_a_localised_script_gets_the_english_changes_in_its_own_names(edition):
    result, exact = editions.apply_patch(
        as_edition(ENGLISH_SRC, edition), DIFF, edition)
    assert exact
    assert result == as_edition(ENGLISH_OUT, edition)
    assert b"_e," not in ble_diff.decode(result).encode("latin-1")


def test_english_is_exactly_apply_diff():
    result, exact = editions.apply_patch(ENGLISH_SRC, DIFF, ENGLISH)
    assert exact and result == ENGLISH_OUT


def test_polish_without_polish_fonts_maps_only_the_buttons():
    src = as_edition(ENGLISH_SRC, POLISH, polish_fonts=False)
    result, exact = editions.apply_patch(src, DIFF, POLISH)
    assert exact
    assert result == as_edition(ENGLISH_OUT, POLISH, polish_fonts=False)


def test_polish_fonts_are_mapped_back_including_ones_the_patch_adds():
    result, _ = editions.apply_patch(as_edition(ENGLISH_SRC, POLISH), DIFF,
                                     POLISH)
    text = ble_diff.decode(result)
    assert "Font(GuiFontPol7)" in text          # added by the patch
    assert "Font(GuiFont8)" not in text


def test_an_untouched_line_may_differ_and_is_kept():
    """A translated comment is not a reason to refuse."""
    src = ble_diff.decode(as_edition(ENGLISH_SRC, GERMAN)).replace(
        "// a comment the patch keeps", "// ein Kommentar")
    result, exact = editions.apply_patch(ble_diff.encode(src), DIFF, GERMAN)
    assert not exact
    assert "// ein Kommentar" in ble_diff.decode(result)
    assert "Button(862, 564, 0, 0, UI3_fe_mm_start_g" in ble_diff.decode(result)


def test_english_stays_strict_about_untouched_lines():
    src = ble_diff.decode(ENGLISH_SRC).replace("keeps", "kept")
    with pytest.raises(ble_diff.DiffError):
        editions.apply_patch(ble_diff.encode(src), DIFF, ENGLISH)


def test_a_replaced_line_that_differs_is_refused():
    """Every line we replace must be exactly what the patch was built on."""
    src = ble_diff.decode(as_edition(ENGLISH_SRC, GERMAN)).replace(
        "Button(310, 314", "Button(300, 314")
    with pytest.raises(ble_diff.DiffError):
        editions.apply_patch(ble_diff.encode(src), DIFF, GERMAN)


def test_an_extra_line_is_refused_rather_than_patched_near_the_spot():
    src = ble_diff.decode(as_edition(ENGLISH_SRC, GERMAN)).replace(
        "{\r\n", "{\r\n    // extra\r\n", 1)
    with pytest.raises(ble_diff.DiffError):
        editions.apply_patch(ble_diff.encode(src), DIFF, GERMAN)


def test_a_mapping_that_would_not_reverse_is_refused():
    src = ble_diff.decode(as_edition(ENGLISH_SRC, GERMAN)).replace(
        "// a comment the patch keeps", "// UI3_fe_ss_back_e")
    with pytest.raises(ble_diff.DiffError, match="mapped"):
        editions.apply_patch(ble_diff.encode(src), DIFF, GERMAN)


# --- the plan --------------------------------------------------------------

def tool_calls(tmp_path, monkeypatch, edition):
    """(script, argv) for every tool step, without running a tool."""
    import installer.runner as runner
    calls = []
    monkeypatch.setattr(runner, "run_tool",
                        lambda script, argv, *a, **k: calls.append((script, argv)))
    payload = tmp_path / "payload"
    (payload / "ble").mkdir(parents=True)
    for name in ("Intro.ble", "MainMenu.ble", "gamewon.ble"):
        (payload / "ble" / (name + ".diff")).write_text("")
    plan = steps.build(tmp_path, payload, steps.Options(), edition=edition)
    for step in plan:
        if step.tool:
            step.run()
    return plan, calls


def test_the_english_plan_is_unchanged(tmp_path, monkeypatch):
    _, calls = tool_calls(tmp_path, monkeypatch, ENGLISH)
    argv = dict(calls)
    assert ["--only", "GuiFont8", "--scale", steps.FONT_SCALE, "--as",
            "FeFont16"] in [a for s, a in calls if s == "gen_fonts.py"]
    assert argv["make_fe_buttons.py"] == ["--lang", "e"]
    imported = [a[1] for s, a in calls if s == "blsprite.py" and "--import" in a]
    assert set(steps.BUTTON_SPRITES) <= set(imported)


def test_the_polish_plan_uses_polish_files_fonts_and_buttons(tmp_path,
                                                              monkeypatch):
    plan, calls = tool_calls(tmp_path, monkeypatch, POLISH)
    labels = [s.label for s in plan]
    assert "Updating MainMenu_pol.ble" in labels
    assert "Updating gamewon_pol.ble" in labels
    assert "Updating Intro.ble" in labels
    flat = [" ".join(map(str, a)) for s, a in calls]
    assert any("--only GuiFontPol8 " in f for f in flat)
    assert any("--only GuiFontPol8b " in f for f in flat)
    assert any("--text Data/text_polish.ble" in f for f in flat)
    assert any("--menu Data/Script/GUI/MainMenu_pol.ble" in f for f in flat)
    assert ("make_fe_buttons.py", ["--lang", "p"]) in calls
    imported = [a[1] for s, a in calls if s == "blsprite.py" and "--import" in a]
    for name in steps.BUTTON_SPRITES:
        assert POLISH.sprite(name) in imported
        assert name not in imported
    assert not any("text_uk" in f for f in flat)


def test_a_missing_ini_gets_the_editions_language(tmp_path):
    ini = tmp_path / "BeachLife.ini"
    ini.write_bytes(b"[Language]\r\nLanguage=0\r\n[Video]\r\nResWidth=800\r\n")
    steps.set_language(ini, 5)
    assert b"Language=5\r\n" in ini.read_bytes()
    assert b"ResWidth=800\r\n" in ini.read_bytes()
    assert preflight.ini_language(tmp_path) == 5


# --- against the real English data ------------------------------------------

def pristine_script(name) -> bytes:
    return (GAME_BACKUP / "Script" / "GUI" / name).read_bytes()


@needs_game
@pytest.mark.parametrize("edition", LOCALISED, ids=lambda e: e.name)
def test_every_real_patch_applies_to_a_localised_copy(tmp_path, edition):
    """The shipped patches, the real scripts, every edition."""
    gui = tmp_path / "Data" / "Script" / "GUI"
    gui.mkdir(parents=True)
    for name in editions.patch_names(PATCHES):
        (gui / edition.script_for(name)).write_bytes(
            as_edition(pristine_script(name), edition))
    problems, notes = editions.check_scripts(tmp_path, edition, PATCHES)
    assert problems == [] and notes == []


@needs_game
def test_preflight_accepts_a_localised_game_whose_scripts_match(tmp_path):
    game = tmp_path / "game"
    for d in preflight.REQUIRED_DIRS:
        (game / d).mkdir(parents=True)
    for f in preflight.REQUIRED_FILES:
        (game / f).write_bytes(b"\x00")
    (game / "BeachLife.exe").write_bytes(PRISTINE_EXE.read_bytes())
    (game / "Data" / GERMAN.text).write_bytes(b"\x00")
    (game / "BeachLife.ini").write_bytes(b"[Language]\r\nLanguage=3\r\n")
    gui = game / "Data" / "Script" / "GUI"
    for name in editions.patch_names(PATCHES):
        (gui / GERMAN.script_for(name)).write_bytes(
            as_edition(pristine_script(name), GERMAN))

    r = preflight.check(game, PATCHES)
    assert r.state is preflight.State.FRESH, r.messages
    assert r.edition == "German"
    assert any("German edition" in m for m in r.messages)
    # the window shows it beside the state (M5), not only in Details
    assert any("German edition" in a for a in r.advisories)
    assert r.reason == "Beach Life v1.1, original and unmodified."

    # ...and one whose layout differs is refused, naming the file.
    menu = gui / "MainMenu_ger.ble"
    text = ble_diff.decode(menu.read_bytes()).replace(
        "UI3_fe_mm_start_g", "UI3_fe_mm_begin_g")
    menu.write_bytes(ble_diff.encode(text))
    r = preflight.check(game, PATCHES)
    assert r.state is preflight.State.UNSUPPORTED_EDITION
    assert any("MainMenu_ger.ble" in m for m in r.messages)


@needs_game
def test_every_language_button_exists_at_the_english_size():
    """The reason one layout serves all six languages."""
    import blsprite
    _, _, sprites, *_ = blsprite.parse(str(GAME_BACKUP / "Sprites" /
                                           "BLSprite.hdr"))
    by = {s.name.lower(): s for s in sprites}
    for base in editions.BUTTON_BASES:
        english = by[f"{base}_e".lower()]
        for edition in LOCALISED:
            other = by[f"{base}_{edition.suffix}".lower()]
            assert [(s.width, s.height, s.chunks, s.frames)
                    for s in other.streams] == \
                   [(s.width, s.height, s.chunks, s.frames)
                    for s in english.streams], other.name


@needs_game
def test_polish_fonts_are_cp1250():
    """Slot 0xB3 is `ł` in GuiFontPol8 and `³` in GuiFont8 -- told apart by
    height: the superscript three sits high and short, `ł` is a full
    ascender-height letter."""
    def height(name, cp):
        raw = (GAME_BACKUP / "Fonts" / f"{name}TexCoord.dat").read_bytes()
        from PIL import Image
        l, t, r, b = struct.unpack_from("<4H", raw, 8 + cp * 8)
        im = Image.open(GAME_BACKUP / "Fonts" / f"{name}.tiff")
        rows = [y for y in range(t, b)
                if any(im.getpixel((x, y)) == 1 for x in range(l, r))]
        return max(rows) - min(rows) + 1
    assert height("GuiFontPol8", 0xB3) > height("GuiFont8", 0xB3) + 2
