"""The install remasters every language the copy holds, and only those.

`steps.build(edition=, languages=, left_out=)`: the current language, every
language the dry run passed, and those it left out. Each remastered language
gets its own text (resolution labels and version badge), its own menu
scripts (a shared script once), its own buttons, and the menu fonts of its
font family; a left-out language gets none of that, and its HUD tiers are
not built. Options -> Language switches `Language=` with a quick apply.
"""
import shutil
from pathlib import Path

import pytest

from installer import backup, ble_diff, manifest, preflight, runner, steps
from installer.editions import ENGLISH, EDITIONS, by_name

from paths import PAYLOAD, ROOT

GUI = ("Data", "Script", "GUI")
FRENCH, ITALIAN, GERMAN, POLISH = (by_name(n) for n in
                                   ("French", "Italian", "German", "Polish"))


def quiet(_msg):
    pass


def tool_calls(tmp_path, monkeypatch, edition, languages=None, left_out=()):
    """(plan, [(script, argv)]) for every tool step, without running one."""
    calls = []
    monkeypatch.setattr(runner, "run_tool",
                        lambda script, argv, *a, **k: calls.append((script, argv)))
    payload = tmp_path / "payload"
    (payload / "ble").mkdir(parents=True)
    for name in ("Intro.ble", "MainMenu.ble", "gamewon.ble"):
        (payload / "ble" / (name + ".diff")).write_text("")
    plan = steps.build(tmp_path, payload, steps.Options(), edition=edition,
                       languages=languages, left_out=left_out)
    for step in plan:
        if step.tool:
            step.run()
    return plan, calls


def flat(calls, script=None):
    return [" ".join(map(str, a)) for s, a in calls
            if script is None or s == script]


# --- the plan -----------------------------------------------------------------

def test_one_language_is_the_plan_it_always_was(tmp_path, monkeypatch):
    """`languages` defaults to the current one; naming it changes nothing."""
    alone, calls = tool_calls(tmp_path / "a", monkeypatch, ENGLISH)
    named, again = tool_calls(tmp_path / "b", monkeypatch, ENGLISH, [ENGLISH])
    assert [s.label for s in alone] == [s.label for s in named]
    assert again == calls
    assert not any("(English)" in s.label for s in alone)
    assert not any("--skip" in f for f in flat(calls))


def test_every_language_gets_its_own_steps(tmp_path, monkeypatch):
    langs = [FRENCH, GERMAN, POLISH]
    plan, calls = tool_calls(tmp_path, monkeypatch, POLISH, langs)
    labels = [s.label for s in plan]
    for e in langs:
        text = f"--text Data/{e.text}"
        assert any(text in f for f in flat(calls, "relabel_resolutions.py")), e
        assert any(text in f and f"--menu Data/Script/GUI/{e.main_menu}" in f
                   for f in flat(calls, "set_version_text.py")), e
        assert f"Updating {e.main_menu}" in labels
        assert ("make_fe_buttons.py", ["--lang", e.suffix]) in calls
        imported = [a[1] for s, a in calls if s == "blsprite.py" and "--import" in a]
        for name in steps.BUTTON_SPRITES:
            assert e.sprite(name) in imported, e.sprite(name)
    # Shared scripts once; Polish's own win screen besides gamewon.ble.
    for name in ("Intro.ble", "gamewon.ble", "gamewon_pol.ble"):
        assert labels.count(f"Updating {name}") == 1, name
    assert "Updating MainMenu.ble" not in labels, "English is not held"
    # Both font families: GuiFont for French and German, GuiFontPol for Polish.
    fonts = flat(calls, "gen_fonts.py")
    for src, dst in (("GuiFont8", "FeFont16"), ("GuiFont8b", "FeFont16b"),
                     ("GuiFontPol8", "FeFontPol16"),
                     ("GuiFontPol8b", "FeFontPol16b")):
        assert sum(f"--only {src} " in f and f.endswith(f"--as {dst}")
                   for f in fonts) == 1, dst
    assert not any("text_uk" in f for f in flat(calls))
    # Labels stay unique, so the log says which language a step was for.
    assert len(labels) == len(set(labels))


def test_one_family_makes_one_pair_of_fonts(tmp_path, monkeypatch):
    _, calls = tool_calls(tmp_path, monkeypatch, GERMAN, [FRENCH, GERMAN])
    fonts = flat(calls, "gen_fonts.py")
    assert len(fonts) == 2 and not any("Pol" in f for f in fonts)


def test_a_left_out_language_gets_no_steps(tmp_path, monkeypatch):
    """Carried finding: make_hud_tier builds every HUD script present, so a
    left-out Polish would fail at "Building the 1.25x HUD"; its tiers are
    skipped, and so are its menus, text, buttons and fonts."""
    plan, calls = tool_calls(tmp_path, monkeypatch, GERMAN,
                             [FRENCH, GERMAN], left_out=[ITALIAN, POLISH])
    labels = " ".join(s.label for s in plan)
    joined = " ".join(flat(calls))
    for e in (ITALIAN, POLISH):
        assert e.text not in joined and e.main_menu not in labels, e
        assert ("make_fe_buttons.py", ["--lang", e.suffix]) not in calls
        assert e.sprite("ui3_fe_ss_back_e") not in joined
    assert "gamewon_pol.ble" not in labels
    assert "GuiFontPol" not in joined
    hud = [a for s, a in calls if s == "make_hud_tier.py"]
    assert hud == [["--tier", "15", "--skip", "GUI_Polish.ble"],
                   ["--tier", "20", "--skip", "GUI_Polish.ble"],
                   ["--check", "--skip", "GUI_Polish.ble"]]
    # The GUI check leaves the left-out languages' own scripts alone too.
    assert [a for s, a in calls if s == "check_gui.py"] == [[
        "--skip", "GUI_Polish.ble", "--skip", "MainMenu_ita.ble",
        "--skip", "MainMenu_pol.ble", "--skip", "gamewon_pol.ble"]]


def test_a_hud_script_a_remastered_language_loads_is_never_skipped(
        tmp_path, monkeypatch):
    """GUI.ble is Italian's HUD and also German's: Italian left out keeps it."""
    _, calls = tool_calls(tmp_path, monkeypatch, GERMAN, [GERMAN],
                          left_out=[ITALIAN])
    assert [a for s, a in calls if s == "make_hud_tier.py"] == [
        ["--tier", "15"], ["--tier", "20"], ["--check"]]


def test_the_current_language_must_be_remastered(tmp_path):
    with pytest.raises(ValueError):
        steps.build(tmp_path, tmp_path, steps.Options(), edition=POLISH,
                    languages=[GERMAN])


# --- the tools' --skip ----------------------------------------------------------

def source_tool(name):
    """A tool from this tree's scripts/ (not a payload's older copy, which
    another test may have put first on sys.path), under a private name."""
    import importlib.util
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_t5_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_make_hud_tier_skips_a_script(tmp_path):
    M = source_tool("make_hud_tier")
    gui = tmp_path / "Data" / "Script" / "GUI"
    gui.mkdir(parents=True)
    for name in M.STOCK_SCRIPTS:
        (gui / name).write_bytes(b"")
    p = M.paths(str(tmp_path))
    assert M.stock_scripts(p) == list(M.STOCK_SCRIPTS)
    assert M.stock_scripts(p, skip=["GUI_Polish.ble"]) == ["GUI.ble"]
    assert M.stock_scripts(p, skip=["gui_polish.BLE"]) == ["GUI.ble"]


def test_the_text_tools_read_a_value_after_blank_lines():
    """The French text has blank lines between two keys and their values
    ("800_600", "1024_768"); the relabel failed there at install."""
    relabel = source_tool("relabel_resolutions")
    badge = source_tool("set_version_text")
    text = ('"640_480"\r\n"640x480"\r\n\r\n"800_600"\r\n\r\n"800x600"\r\n'
            '"MAINMENU_VERSION"\r\n\r\n"V %.1f"\r\n')
    out, old = relabel.relabel(text, "800_600", "1366x768")
    assert old == "800x600"
    assert out == text.replace('"800x600"', '"1366x768"')
    start, end = badge.value_span(text, "MAINMENU_VERSION")
    assert text[start:end] == "V %.1f"


def test_every_localised_text_takes_the_labels_and_badge(localised_v11_files):
    relabel = source_tool("relabel_resolutions")
    badge = source_tool("set_version_text")
    for e in EDITIONS[1:]:
        raw = (localised_v11_files / "Data" / e.text).read_bytes()
        text = bytes(b ^ 0xFF for b in raw).decode("utf-16-le")
        for key in relabel.KEYS.values():
            text, old = relabel.relabel(text, key, "1920x1080")
            assert old == key.replace("_", "x"), (e.name, key, old)
        start, end = badge.value_span(text, badge.KEY)
        assert "%" in text[start:end], e.name


def test_check_gui_skips_a_script(tmp_path, monkeypatch, capsys):
    check_gui = source_tool("check_gui")
    gui = tmp_path / "Data" / "Script" / "GUI"
    gui.mkdir(parents=True)
    (gui / "Bad.ble").write_bytes(ble_diff.encode("Dialog(\n"))   # bare LF
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["check_gui.py"])
    assert check_gui.main() == 1
    monkeypatch.setattr("sys.argv", ["check_gui.py", "--skip", "Bad.ble"])
    assert check_gui.main() == 0


# --- the exe of a protected v1.1 copy is the original, too --------------------

def test_the_exe_step_keeps_a_wrapped_v11_exe(tmp_path, wrapped_v11_exe):
    """Carried finding: the step and restore knew only the English md5."""
    game = tmp_path / "game"
    game.mkdir()
    shutil.copy2(wrapped_v11_exe, game / "BeachLife.exe")
    (game / "BeachLife-backup.exe").write_bytes(b"an older exe")
    steps._exe_restorer(game)()
    assert (game / "BeachLife.exe").read_bytes() == wrapped_v11_exe.read_bytes()


def test_the_exe_step_puts_a_wrapped_v11_backup_back(tmp_path, wrapped_v11_exe):
    game = tmp_path / "game"
    game.mkdir()
    (game / "BeachLife.exe").write_bytes(b"a patched exe")
    shutil.copy2(wrapped_v11_exe, game / "BeachLife-backup.exe")
    steps._exe_restorer(game)()
    assert (game / "BeachLife.exe").read_bytes() == wrapped_v11_exe.read_bytes()


def test_restore_knows_a_wrapped_v11_exe_is_the_original(tmp_path,
                                                         wrapped_v11_exe):
    game = tmp_path / "game"
    (game / "Data").mkdir(parents=True)
    shutil.copy2(wrapped_v11_exe, game / "BeachLife.exe")
    backup.create(game, quiet)
    logged = []
    backup.restore(game, logged.append)
    assert not any("no pristine exe" in m for m in logged), logged
    assert backup._is_pristine_exe(game / "BeachLife.exe")
    (game / "BeachLife.exe").write_bytes(b"something else")
    assert not backup._is_pristine_exe(game / "BeachLife.exe")


# --- Options -> Language ---------------------------------------------------------

def make_installed(game, languages=("French", "German", "Polish"),
                   edition="Polish"):
    game.mkdir(parents=True)
    shutil.copy2(PAYLOAD / "config" / "BeachLife.ini", game / "BeachLife.ini")
    steps.set_language(game / "BeachLife.ini", by_name(edition).index)
    manifest.write(game, manifest.Manifest(
        version="2.0", installed_at="2026-12-09T00:00:00", source_md5="x",
        options={"resolution": "1920x1080", "controls": True,
                 "cursors": True, "wrapper": True, "multicore": True,
                 "hud_scale": None, "display_filter": "smooth",
                 "target": "windows", "language": edition},
        edition=edition, languages=list(languages)))
    return game


@pytest.fixture
def not_running(monkeypatch):
    monkeypatch.setattr(runner.platforms.current(), "game_running",
                        lambda game_dir: False, raising=False)
    monkeypatch.setattr(runner.platforms.current(), "live_ini",
                        lambda game_dir: (Path(game_dir) / "BeachLife.ini",
                                          None), raising=False)


TOUCHED = ("BeachLife.ini", "DDrawCompat-BeachLife.ini", "ddraw.dll",
           "BeachLifeRender.dll", "BeachLifeRender.ini")


@pytest.mark.skipif(not (PAYLOAD / "render").is_dir(),
                    reason="payload not built")
def test_reconfigure_switches_the_language_and_nothing_else(tmp_path,
                                                            not_running):
    game = make_installed(tmp_path / "g")
    # A first apply with the install's options writes every file it owns.
    assert runner.reconfigure(game, PAYLOAD, steps.Options(), quiet,
                              lambda *a: None)
    before = {n: (game / n).read_bytes() for n in TOUCHED if (game / n).exists()}
    assert preflight.ini_language(game) == 5
    assert runner.reconfigure(game, PAYLOAD, steps.Options(language="German"),
                              quiet, lambda *a: None)
    after = {n: (game / n).read_bytes() for n in TOUCHED if (game / n).exists()}
    assert preflight.ini_language(game) == 3
    assert before.keys() == after.keys()
    for name in before:
        if name != "BeachLife.ini":
            assert after[name] == before[name], name
    old, new = (x["BeachLife.ini"].split(b"\r\n") for x in (before, after))
    assert [l for l in old if l != b"Language=5"] == \
        [l for l in new if l != b"Language=3"]
    m = manifest.read(game)
    assert m.edition == "German" and m.options["language"] == "German"
    assert m.languages == ["French", "German", "Polish"]


@pytest.mark.skipif(not (PAYLOAD / "render").is_dir(),
                    reason="payload not built")
def test_reconfigure_refuses_a_language_not_remastered(tmp_path, not_running):
    game = make_installed(tmp_path / "g")
    ini = (game / "BeachLife.ini").read_bytes()
    refused = []
    assert not runner.reconfigure(game, PAYLOAD,
                                  steps.Options(language="Italian"), quiet,
                                  lambda *a: None, on_refused=refused.append)
    assert refused and "Italian" in refused[0].reason
    assert (game / "BeachLife.ini").read_bytes() == ini
    assert manifest.read(game).edition == "Polish"


def test_switching_language_is_a_reconfigure():
    old = {"resolution": "1920x1080", "controls": True, "cursors": True,
           "wrapper": True, "multicore": True, "hud_scale": None,
           "display_filter": "smooth", "target": "windows",
           "language": "Polish"}
    assert "language" in runner._RECONFIGURE_KEYS
    assert runner.apply_kind(old, steps.Options()) == "none", \
        "no language chosen keeps the current one"
    assert runner.apply_kind(old, steps.Options(language="Polish")) == "none"
    assert runner.apply_kind(old, steps.Options(language="German")) == \
        "reconfigure"
    older = {k: v for k, v in old.items() if k != "language"}
    assert runner.apply_kind(older, steps.Options()) == "none"


def test_the_install_refuses_a_language_the_copy_does_not_offer(
        tmp_path, monkeypatch, not_running):
    game = tmp_path / "g"
    game.mkdir()
    (game / "BeachLife.exe").write_bytes(b"MZ")
    report = preflight.Report(preflight.State.FRESH, str(game),
                              edition="German", languages=["French", "German"],
                              messages=["Beach Life v1.1"])
    monkeypatch.setattr(preflight, "check", lambda *a, **k: report)
    refused = []
    assert not runner.install(game, PAYLOAD, steps.Options(language="Polish"),
                              quiet, lambda *a: None, on_refused=refused.append)
    assert refused and "Polish" in refused[0].reason
    assert sorted(p.name for p in game.iterdir()) == ["BeachLife.exe"]


# --- the left-out message, and an install that leaves languages out -----------

def corrupt(path, old, new):
    text = ble_diff.decode(path.read_bytes())
    assert old in text
    path.write_bytes(ble_diff.encode(text.replace(old, new)))


def test_the_left_out_message_says_the_others_are_remastered(
        localised_v11_game):
    corrupt(localised_v11_game.joinpath(*GUI, "MainMenu_ita.ble"),
            "UI3_fe_mm_start_i", "UI3_fe_mm_begin_i")
    r = preflight.check(localised_v11_game)
    line = [m for m in r.messages if m.startswith("Italian is left out")]
    assert line and line[0].endswith("The install remasters the other "
                                     "languages."), r.messages


@pytest.mark.slow
@pytest.mark.skipif(not PAYLOAD.is_dir(),
                    reason="no payload/ -- run tools/build_payload.py")
def test_an_install_skips_the_left_out_languages(localised_v11_game,
                                                 localised_v11_files):
    """Polish without its PhotoPol16 font and Italian with a menu the
    remaster does not fit are left out; German, the current language, and
    the other three are remastered, and the install succeeds."""
    game = localised_v11_game
    for path in (game / "Data" / "Fonts").glob("PhotoPol16*"):
        path.unlink()
    corrupt(game.joinpath(*GUI, "MainMenu_ita.ble"),
            "UI3_fe_mm_start_i", "UI3_fe_mm_begin_i")
    steps.set_language(game / "BeachLife.ini", 3)
    as_found = {rel: (game / rel).read_bytes() for rel in (
        "Data/text_polish.ble", "Data/text_italian.ble",
        "Data/Script/GUI/MainMenu_pol.ble", "Data/Script/GUI/MainMenu_ita.ble",
        "Data/Script/GUI/gamewon_pol.ble")}
    report = preflight.check(game, PAYLOAD / "ble")
    assert set(report.left_out) == {"Italian", "Polish"}, report.messages

    log = []
    assert runner.install(game, PAYLOAD, steps.Options(), log.append,
                          lambda *a: None), "\n".join(log[-30:])
    assert any(m.startswith("Italian is left out") and
               m.endswith("The install remasters the other languages.")
               for m in log)
    for rel, data in as_found.items():
        assert (game / rel).read_bytes() == data, f"{rel} was touched"
    gui = game.joinpath(*GUI)
    for tier in ("15", "20"):
        assert not (gui / f"GUI_Polish{tier}.ble").exists()
        assert (gui / f"GUI{tier}.ble").is_file()
    assert not (game / "Data" / "Fonts" / "FeFontPol16.tiff").exists()
    held = [e for e in EDITIONS if e.name not in ("Italian", "Polish")]
    m = manifest.read(game)
    assert m.edition == "German"
    assert m.languages == [e.name for e in held]
    saved = backup.backup_root(game).joinpath(*GUI)
    for e in held:
        assert (gui / e.main_menu).read_bytes() != \
            (saved / e.main_menu).read_bytes(), e.name
        text = bytes(b ^ 0xFF for b in (game / "Data" / e.text).read_bytes())
        assert f"Remaster v{steps.REMASTER_VERSION}" in text.decode("utf-16-le")
