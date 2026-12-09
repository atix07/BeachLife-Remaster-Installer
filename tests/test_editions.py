"""The French, Italian, German, Spanish and Polish editions.

The remaster's script patches are built against the ENGLISH scripts. A
localised edition loads its own `MainMenu_xxx.ble` (Polish also its own
`gamewon_pol.ble`). The real localised menus, read from the owner's European
copy at v1.1, are the English menu plus a three-line `/// <LANGUAGE>` banner,
a wider `SANDBOX_TITLE` box and a few whitespace differences inside lines the
remaster replaces, so each has its own forward-only patch
(`installer/data/ble/localised/`). Every other localised script (Polish's
`gamewon_pol.ble`) has no patch of its own: `editions.apply_patch` maps its
language-specific names onto the English ones, patches, and maps them back.

The mapping tests below use scripts SYNTHESISED from the English ones by the
name differences; the tests on the real localised scripts read them from the
`localised_v11_files` fixture (the owner's European copy, brought to v1.1 by
the official patch) and skip without it.
"""
import struct

import pytest

from installer import ble_diff, editions, manifest, preflight, steps
from installer.editions import EDITIONS, ENGLISH, by_name

from paths import GAME_BACKUP, PRISTINE_EXE, ROOT, have_game   # noqa: E402

LOCALISED = EDITIONS[1:]
POLISH = by_name("Polish")
GERMAN = by_name("German")
PATCHES = ROOT / "installer" / "data" / "ble"
GUI = "Data/Script/GUI"
# The remaster's box for the localised sandbox labels (263-265 x 57-60): the
# English box's centre and top, at the localised scripts' 265x60.
LOCALISED_SANDBOX = "    VariableImage(1310, 63, 1575, 123, SANDBOX_TITLE)"

needs_game = pytest.mark.skipif(
    not have_game(), reason="no development Beach Life install")


def localise(english_text: str, edition, polish_fonts=True) -> str:
    """What the edition's copy of an English script is assumed to be."""
    pairs = [(f"{b}_{edition.suffix}", f"{b}_e")
             for b in editions.BUTTON_BASES]
    if edition is POLISH and polish_fonts:
        pairs += [(polish, english) for english, polish in editions.POLISH_FONTS]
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


def test_the_mapping_names_the_polish_generated_fonts():
    """Polish's generated menu fonts are its own files (FeFontPol16/16b,
    from the CP1250 atlases), so a patch that adds `Font(FeFont16)` gives a
    Polish script `Font(FeFontPol16)`."""
    english = crlf("Font(GuiFont8)", "// x")
    out = crlf("Font(GuiFont8)", "Font(Photo16)", "Font(FeFont16)",
               "Font(FeFont16b)", "// x")
    diff = ble_diff.make_diff(english, out, "gamewon.ble")
    src = as_edition(english, POLISH)
    assert ble_diff.decode(src).startswith("Font(GuiFontPol8)\r\n")
    result, exact = editions.apply_patch(src, diff, POLISH)
    assert exact
    text = ble_diff.decode(result)
    assert "Font(PhotoPol16)\r\nFont(FeFontPol16)\r\nFont(FeFontPol16b)" in text
    assert POLISH.font("Photo16") == "PhotoPol16"
    assert GERMAN.font("Photo16") == "Photo16"
    assert POLISH.own_fonts == ("GuiFontPol7", "GuiFontPol8", "GuiFontPol8b",
                                "GuiFontPol12b", "GuiFontPol14b", "PhotoPol16")
    assert POLISH.hud == "GUI_Polish.ble" and GERMAN.hud == "GUI.ble"
    assert not editions._token("FeFont16").search(text)
    assert not editions._token("FeFont16b").search(text)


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


def real_menu(files, edition) -> bytes:
    return (files / GUI / edition.main_menu).read_bytes()


def english_result(name) -> list[str]:
    """The remaster's English script, as lines: the shipped patch applied to
    the pristine one."""
    text = ble_diff.decode(ble_diff.apply_diff(
        pristine_script(name),
        (PATCHES / f"{name}.diff").read_text(encoding="latin-1")))
    return text[:-2].split("\r\n")


def banner(edition) -> list[str]:
    return ["///", f"/// {edition.name.upper()}", "///"]


@needs_game
@pytest.mark.parametrize("edition", LOCALISED, ids=lambda e: e.name)
def test_the_real_v11_menus_patch(localised_v11_files, edition):
    """Each real localised menu (v1.1) gets the remaster: its own banner
    kept where it was, after the font lines, its sandbox label in a 1080p box
    sized for the localised sprites, and otherwise the English remaster line
    for line, in its own names."""
    original = real_menu(localised_v11_files, edition)
    src = ble_diff.decode(original)[:-2].split("\r\n")
    assert src[4:7] == banner(edition)
    assert "    VariableImage(511, 10, 776, 70, SANDBOX_TITLE)" in src

    result, exact = editions.apply_patch(
        original, editions.diff_for(PATCHES, "MainMenu.ble", edition), edition)
    assert exact, "the shipped patch was built on this very file"
    text = ble_diff.decode(result)
    lines = text[:-2].split("\r\n")

    # The banner follows the blank line after the (now seven) font lines.
    at = lines.index(banner(edition)[1]) - 1
    assert lines[at:at + 3] == banner(edition)
    assert lines[at - 1] == ""
    assert [ln for ln in lines[:at] if ln.startswith("Font(")] == \
        [ln for ln in lines if ln.startswith("Font(")]
    assert len([ln for ln in lines if ln.startswith("Font(")]) == 7

    # The sandbox label: one box, the localised one, at 1080p.
    assert [ln for ln in lines if "SANDBOX_TITLE" in ln] == [LOCALISED_SANDBOX]
    assert "DialogItem ScenarioScreen(0, 0, 1920, 1080, NONE, 0, 0)" in lines

    # Every button is the edition's own.
    assert not any(editions._token(f"{b}_e").search(text)
                   for b in editions.BUTTON_BASES)
    for b in editions.BUTTON_BASES:
        assert editions._token(f"{b}_{edition.suffix}").search(text), b

    # The rest is the English remaster, line for line, in English names:
    # only the sandbox label (and its comment) differs, plus whitespace the
    # player's file had in lines the remaster keeps.
    del lines[at:at + 3]
    pairs = editions._pairs(edition, ble_diff.decode(original))
    mapped = editions._swap("\r\n".join(lines), pairs, forward=True)
    mapped = mapped.split("\r\n")
    english = english_result("MainMenu.ble")
    assert len(mapped) == len(english)
    differ = [i for i, (a, b) in enumerate(zip(mapped, english)) if a != b]
    sandbox = mapped.index(LOCALISED_SANDBOX)
    assert {i for i in differ
            if mapped[i].strip() != english[i].strip()} == {sandbox - 1, sandbox}
    assert len(differ) <= 4


@needs_game
def test_the_patched_localised_menus_pass_the_gui_checker(tmp_path,
                                                         localised_v11_files):
    """check_gui.py, as for the English patches: every widget inside its
    parent at 1920x1080, every dialog on screen, CRLF intact."""
    import subprocess
    import sys
    gui = tmp_path / "Data" / "Script" / "GUI"
    gui.mkdir(parents=True)
    for edition in LOCALISED:
        result, _ = editions.apply_patch(
            real_menu(localised_v11_files, edition),
            editions.diff_for(PATCHES, "MainMenu.ble", edition), edition)
        (gui / edition.main_menu).write_bytes(result)
    res = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_gui.py")],
                         cwd=tmp_path, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "OK" in res.stdout, res.stdout


@needs_game
def test_polish_maps_the_generated_fonts(localised_v11_files):
    """Polish's generated menu fonts are FeFontPol16/16b (from the CP1250
    GuiFontPol8/8b), so the real MainMenu_pol.ble names those."""
    result, _ = editions.apply_patch(
        real_menu(localised_v11_files, POLISH),
        editions.diff_for(PATCHES, "MainMenu.ble", POLISH), POLISH)
    text = ble_diff.decode(result)
    assert "Font(FeFontPol16)\r\nFont(FeFontPol16b)\r\n" in text
    # Slots 3 and 4 pad the table to match the HUD script's: GUI_Polish.ble
    # declares GuiFontPol7 and PhotoPol16 there.
    fonts = [ln for ln in text.split("\r\n") if ln.startswith("Font(")]
    assert fonts == ["Font(GuiFontPol8)", "Font(GuiFontPol8b)",
                     "Font(GuiFontPol12b)", "Font(GuiFontPol7)",
                     "Font(PhotoPol16)", "Font(FeFontPol16)",
                     "Font(FeFontPol16b)"]
    for english, _polish in editions.POLISH_FONTS:
        assert not editions._token(english).search(text), english


@needs_game
@pytest.mark.parametrize("edition", LOCALISED, ids=lambda e: e.name)
def test_every_real_patch_applies_to_a_localised_copy(tmp_path,
                                                      localised_v11_files,
                                                      edition):
    """The shipped patches, the real scripts, every edition: the real
    localised menu, Polish's real gamewon_pol.ble, and the shared English
    scripts the other editions load."""
    gui = tmp_path / "Data" / "Script" / "GUI"
    gui.mkdir(parents=True)
    for name in editions.patch_names(PATCHES):
        target = edition.script_for(name)
        real = localised_v11_files / GUI / target
        (gui / target).write_bytes(real.read_bytes() if real.is_file()
                                   else pristine_script(target))
    problems, notes = editions.check_scripts(tmp_path, edition, PATCHES)
    assert problems == [] and notes == []


def light_game(tmp_path, files, edition):
    """A folder preflight accepts, holding one real localised edition: its
    text, its menu, and the shared English scripts (no HUD script, so the
    HUD dry run has nothing to judge)."""
    game = tmp_path / "game"
    for d in preflight.REQUIRED_DIRS:
        (game / d).mkdir(parents=True)
    for f in preflight.REQUIRED_FILES:
        (game / f).write_bytes(b"\x00")
    (game / "BeachLife.exe").write_bytes(PRISTINE_EXE.read_bytes())
    (game / "Data" / edition.text).write_bytes(
        (files / "Data" / edition.text).read_bytes())
    (game / "BeachLife.ini").write_bytes(
        f"[Language]\r\nLanguage={edition.index}\r\n".encode())
    gui = game / "Data" / "Script" / "GUI"
    for name in editions.patch_names(PATCHES):
        target = edition.script_for(name)
        real = files / GUI / target
        (gui / target).write_bytes(real.read_bytes() if real.is_file()
                                   else pristine_script(target))
    return game


@needs_game
def test_preflight_accepts_a_localised_game_whose_scripts_match(
        tmp_path, localised_v11_files):
    game = light_game(tmp_path, localised_v11_files, GERMAN)
    r = preflight.check(game, PATCHES)
    assert r.state is preflight.State.FRESH, r.messages
    assert r.edition == "German"
    assert r.languages == ["German"] and r.left_out == {}
    assert any("German edition" in m for m in r.messages)
    # the window shows it beside the state (M5), not only in Details
    assert any("German edition" in a for a in r.advisories)
    assert r.reason == "Beach Life v1.1, original and unmodified."

    # ...and one whose layout differs is refused, naming the file.
    menu = game / GUI / "MainMenu_ger.ble"
    text = ble_diff.decode(menu.read_bytes()).replace(
        "UI3_fe_mm_start_g", "UI3_fe_mm_begin_g")
    menu.write_bytes(ble_diff.encode(text))
    r = preflight.check(game, PATCHES)
    assert r.state is preflight.State.UNSUPPORTED_EDITION
    assert any("MainMenu_ger.ble" in m for m in r.messages)


@needs_game
def test_a_menu_added_after_install_is_read_from_the_folder(
        tmp_path, localised_v11_files):
    """On a reinstall preflight reads the scripts from the installer backup.
    A language's menu the player added after the install is not there; the
    folder's own copy is what the reinstall adopts and patches, so that is
    the one the dry run reads."""
    from installer import backup
    game = light_game(tmp_path, localised_v11_files, GERMAN)
    menu = game / GUI / GERMAN.main_menu
    added = menu.read_bytes()
    menu.unlink()
    backup.create(game, log=lambda line: None)
    menu.write_bytes(added)

    r = preflight.check(game, PATCHES)
    assert r.ok, r.messages
    assert r.languages == ["German"] and r.left_out == {}


@needs_game
@pytest.mark.parametrize("edition", LOCALISED, ids=lambda e: e.name)
def test_no_game_logic_travels_with_the_localised_patches(localised_v11_files,
                                                         edition):
    """As for the English patches (test_ble_patches_match_the_install.py):
    the only original lines a localised patch carries are comments."""
    original = ble_diff.decode(real_menu(localised_v11_files, edition))
    originals = set(original[:-2].split(ble_diff.EOL))
    carried = [line[1:] for line in editions.diff_for(
        PATCHES, "MainMenu.ble", edition).split("\n") if line.startswith("+")]
    retained = sorted({line for line in carried
                       if line in originals and len(line.strip()) > 3})
    assert all(line.strip().startswith("//") for line in retained), retained
    assert len(retained) <= 8


# --- the localised patches, without the game --------------------------------

def plus_lines(diff_text):
    return [line[1:] for line in diff_text.split("\n") if line.startswith("+")]


def test_each_localised_menu_has_its_own_patch():
    assert sorted(p.name for p in (PATCHES / editions.LOCALISED_DIR).glob(
        "*.diff")) == sorted(e.main_menu + ".diff" for e in LOCALISED)
    for edition in LOCALISED:
        diff = editions.diff_for(PATCHES, "MainMenu.ble", edition)
        assert f"# file: {edition.main_menu}\n" in diff
        # gamewon_pol.ble has none: the name mapping fits it exactly.
        assert editions.diff_for(PATCHES, "gamewon.ble", edition) == \
            (PATCHES / "gamewon.ble.diff").read_text(encoding="latin-1")


@pytest.mark.parametrize("edition", LOCALISED, ids=lambda e: e.name)
def test_the_localised_patches_follow_the_english_one(edition):
    """A localised patch adds exactly the English patch's lines, in the
    edition's names, apart from the sandbox label's box and comment. So the
    English patch cannot be regenerated without these being regenerated too
    (`tools/make_ble_diffs.py --localised`)."""
    def without_sandbox(lines):
        return [ln for ln in lines
                if "SANDBOX_TITLE" not in ln and "sandbox mode" not in ln]

    ours = plus_lines(editions.diff_for(PATCHES, "MainMenu.ble", edition))
    english = plus_lines((PATCHES / "MainMenu.ble.diff").read_text(
        encoding="latin-1"))
    assert LOCALISED_SANDBOX in ours
    pairs = editions._pairs(edition, "\n".join(ours))
    mapped = editions._swap("\n".join(without_sandbox(ours)), pairs,
                            forward=True).split("\n")
    assert mapped == without_sandbox(english)


def test_a_diff_for_another_language_is_refused():
    french = editions.diff_for(PATCHES, "MainMenu.ble", by_name("French"))
    with pytest.raises(ble_diff.DiffError, match="MainMenu_fre.ble"):
        editions.apply_patch(crlf("x"), french, GERMAN)


# --- which languages a folder holds ------------------------------------------

def test_present_lists_the_copys_languages(tmp_path):
    (tmp_path / "Data").mkdir()
    assert editions.present(tmp_path) == []
    for edition in (POLISH, ENGLISH, GERMAN):
        (tmp_path / "Data" / edition.text).write_bytes(b"\x00")
    assert editions.present(tmp_path) == [ENGLISH, GERMAN, POLISH]


def test_present_lists_the_european_copys_five(localised_v11_files):
    assert editions.present(localised_v11_files) == list(LOCALISED)


def test_a_manifest_without_languages_reads_as_empty(tmp_path):
    path = manifest.path_for(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text('{"version": "2.0", "installed_at": "x", '
                    '"source_md5": "y", "edition": "Polish"}', encoding="utf-8")
    assert manifest.read(tmp_path).languages == []

    manifest.write(tmp_path, manifest.Manifest(
        "2.0", "x", "y", edition="Polish", languages=["English", "Polish"]))
    assert manifest.read(tmp_path).languages == ["English", "Polish"]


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
