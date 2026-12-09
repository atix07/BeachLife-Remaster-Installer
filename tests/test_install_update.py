"""A v1.0 copy is updated to 1.1 with Eidos' official patch, then remastered.

The update is one step of the install, before anything is backed up: the
patch is fetched (the launcher's cache, else the download, else the file the
player picks), prescanned (any file of an unknown version refuses the copy,
nothing changed), applied all or nothing, and preflight runs again and must
see v1.1. The update stays (the spec's decision 5): Uninstall, or a rollback
of a remaster that fails later, returns the v1.1 game.

Only Eidos' Polish patch is a candidate: the European and UK patches write
another 1.1 build (tests/test_exebuild.py shows it from the zips), so a v1.0
copy whose exe the Polish patch does not update is refused by preflight,
before anything is fetched, and the update checks the exe it would leave
before any swap.

No test here touches the network: the fetcher's cache is seeded from the
owner's zips (`PATCH_ZIPS`) and every opener fails. The owner's v1.0 install
(`V10_DIR`) is only read; each test works on a copy of what it needs, on the
pytest basetemp.
"""
import hashlib
import json
import re
import shutil
import types

import pytest

from installer import (backup, ble_diff, editions, manifest, net, patch_fetch,
                       platforms, preflight, runner, steps, v11patch)
from installer.editions import by_name

from paths import (PATCH_ZIPS, PAYLOAD, V10_AFTER_JSON, V10_DIR, have_patch,
                   have_v10)

PL, EU, UK = "blife11pl.zip", "eubeachlifep1.zip", "ukbeachlifep1.zip"
WRAPPED_V11_MD5 = "0a79e6487d1a564fc40b60bc5161b049"
EUROPEAN = ["French", "Italian", "German", "Spanish", "Polish"]
GUI = ("Data", "Script", "GUI")

needs_v10 = pytest.mark.skipif(
    not have_v10() or not have_patch(PL),
    reason=f"needs the European v1.0 install ({V10_DIR}, BEACHLIFE_V10_DIR) "
           f"and {PL} ({PATCH_ZIPS}, BEACHLIFE_PATCH_ZIPS)")
needs_payload = pytest.mark.skipif(
    not PAYLOAD.is_dir(), reason="no payload/ -- run tools/build_payload.py")


def quiet(_msg):
    pass


def md5(path):
    return hashlib.md5(path.read_bytes()).hexdigest()


def snapshot(folder):
    return {p.relative_to(folder).as_posix(): md5(p)
            for p in folder.rglob("*") if p.is_file()}


def no_network(*_a, **_k):
    raise OSError("no network in the tests")


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """The launcher's data folder in tmp, an opener that always fails, and
    the game never running. Returns the data folder."""
    data = tmp_path / "launcher-data"
    monkeypatch.setattr(platforms.current(), "data_dir",
                        lambda *a, **k: data, raising=False)
    monkeypatch.setattr(net, "default_opener", lambda: no_network)
    monkeypatch.setattr(platforms.current(), "game_running",
                        lambda game_dir: False, raising=False)
    return data


def seed(data, names=(PL,)):
    """The fetcher's cache, as `patch_fetch.get` keeps it."""
    folder = data / "patches"
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        if have_patch(name):
            shutil.copy2(PATCH_ZIPS / name, folder / name)


def patch_files():
    """The Polish patch's entries, as relative paths."""
    patch = v11patch.read_zip(PATCH_ZIPS / PL)
    return [e.name.replace("\\", "/") for e in patch.entries]


def small_v10(game):
    """What the update and preflight read of the European v1.0 install: the
    Polish patch's 60 files, the scripts and fonts, the INI and the JPEG
    library. The sprite archive is a stand-in (preflight only asks that it
    is there; no step that reads it runs in these tests)."""
    (game / "Data").mkdir(parents=True)
    shutil.copytree(V10_DIR / "Data" / "Script", game / "Data" / "Script")
    shutil.copytree(V10_DIR / "Data" / "Fonts", game / "Data" / "Fonts")
    (game / "Data" / "Screens").mkdir()
    (game / "Data" / "Sprites").mkdir()
    (game / "Data" / "Sprites" / "BLSprite.hdr").write_bytes(b"hdr")
    (game / "Data" / "Sprites" / "BLSprite.dat").write_bytes(b"dat")
    for rel in patch_files() + ["BeachLife.ini", "ijl15.dll"]:
        dst = game / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(V10_DIR / rel, dst)
    return game


def after_list():
    return {k.replace("\\", "/").lower(): v for k, v in
            json.loads(V10_AFTER_JSON.read_text(encoding="utf-8")).items()}


# --- the patch's choice ------------------------------------------------------

def test_patch_for_offers_only_the_polish_patch():
    """C1: the European and UK patches write another 1.1 build, so the Polish
    patch is the one candidate, for every European language; English has
    none (an English v1.0 copy is refused before INSTALL)."""
    for name in EUROPEAN:
        assert runner.patch_for(by_name(name), None) == [PL], name
    assert runner.patch_for(by_name("English"), None) == []
    # The disc's layout decides over a folder's language.
    assert runner.patch_for(by_name("English"), "uk") == []
    assert runner.patch_for(by_name("Polish"), "uk") == []
    assert runner.patch_for(by_name("Polish"), "euro") == [PL]
    assert EU not in patch_fetch.load_pinned() and UK not in patch_fetch.load_pinned()


def test_patch_for_lists_only_known_patches(monkeypatch):
    monkeypatch.setattr(patch_fetch, "load_pinned", lambda path=None: {})
    assert runner.patch_for(by_name("German"), None) == []
    assert runner.patch_for(by_name("English"), None) == []


# --- preflight: a v1.0 copy is installable, with the update ----------------

@needs_v10
def test_a_v10_copy_needs_the_update(tmp_path):
    game = small_v10(tmp_path / "game")
    before = snapshot(game)
    r = preflight.check(game)
    assert r.ok and r.state is preflight.State.FRESH, r.messages
    assert r.needs_update
    assert r.edition == "Polish"
    assert preflight.V10_NOTICE == (
        "This copy is version 1.0. The launcher updates it to 1.1 with Eidos' "
        "official patch, downloaded from patches-scrolls.de (internet "
        "needed), then remasters it.")
    assert r.advisories[0] == preflight.V10_NOTICE
    assert preflight.V10_NOTICE in r.messages
    # The owner's copy is wrapped, so it is protected too: said, not refused.
    assert r.protected and preflight.PROTECTED_ADVISORY in r.advisories
    assert snapshot(game) == before


# --- refusals before anything is written ------------------------------------

@needs_v10
def test_an_unknown_v10_file_changes_nothing(tmp_path, offline):
    """Review Focus 1, at the runner: one file the patch does not know (a fan
    fix, a mod) refuses the copy with the patch's own reason, before a byte
    is written."""
    seed(offline)
    game = small_v10(tmp_path / "game")
    text = game / "Data" / "text_polish.ble"
    data = bytearray(text.read_bytes())
    data[100] ^= 0x01
    text.write_bytes(bytes(data))
    before = snapshot(game)
    refused, logged = [], []
    assert runner.install(game, PAYLOAD, steps.Options(), logged.append,
                          lambda *a: None, on_refused=refused.append) is False
    want = ("Data/text_polish.ble is not the version the official patch "
            "updates, so nothing was changed.")
    assert [r.reason for r in refused] == [want]
    assert refused[0].code == "refused"
    assert want in logged
    assert snapshot(game) == before
    assert not backup.exists(game)


@needs_v10
def test_no_patch_obtained_refuses_with_the_download_text(tmp_path, offline):
    game = small_v10(tmp_path / "game")
    before = snapshot(game)
    asked, refused = [], []

    def pick(pinned):
        asked.append(pinned.name)
        return None
    assert runner.install(game, PAYLOAD, steps.Options(), quiet,
                          lambda *a: None, on_refused=refused.append,
                          pick_patch=pick) is False
    pin = patch_fetch.load_pinned()[PL]
    want = (f"The official 1.1 patch could not be downloaded. Choose the file "
            f"{PL} ({pin.size} bytes) if you have it.")
    assert asked == [PL], "one candidate: the player is asked once"
    assert [r.reason for r in refused] == [want]
    assert snapshot(game) == before
    assert not (offline / "patches" / PL).exists()


@needs_v10
def test_a_wrong_picked_file_is_named(tmp_path, offline):
    game = small_v10(tmp_path / "game")
    before = snapshot(game)
    wrong = tmp_path / "not-the-patch.zip"
    wrong.write_bytes(b"PK\x03\x04" + b"x" * 1000)
    refused = []
    assert runner.install(game, PAYLOAD, steps.Options(), quiet,
                          lambda *a: None, on_refused=refused.append,
                          pick_patch=lambda pinned: wrong) is False
    assert [r.reason for r in refused] == [
        f"not-the-patch.zip is not the official patch {PL}: its checksum "
        f"does not match."]
    assert snapshot(game) == before


@needs_v10
def test_a_v10_folder_without_its_exe_refuses_before_any_write(tmp_path,
                                                               offline):
    """The patch's prescan skips a missing file of its directory; the exe
    must not be one of them."""
    seed(offline)
    game = small_v10(tmp_path / "game")
    (game / "BeachLife.exe").unlink()
    before = snapshot(game)
    with pytest.raises(runner.UpdateRefused) as exc:
        runner.update_to_v11(game, by_name("Polish"), quiet)
    assert "BeachLife.exe" in str(exc.value)
    assert "Nothing has been changed" in str(exc.value)
    assert snapshot(game) == before


# --- the patch search: the cache first, then the download, then the player ------
# The owner's copy is the European pressing the Polish patch updates; its
# French, Italian, German and Spanish copies are updated by the same patch.

def french(game):
    """The copy set to French."""
    (game / "BeachLife.ini").write_bytes(b"[Language]\r\nLanguage=1\r\n")
    return game


def no_pick(pinned):
    raise AssertionError(f"the player was asked for {pinned.name}")


@needs_v10
def test_a_cached_patch_is_used_without_asking(tmp_path, offline):
    seed(offline, [PL])
    game = french(small_v10(tmp_path / "game"))
    assert runner.patch_for(by_name("French"), None) == [PL]
    assert runner.update_to_v11(game, by_name("French"), quiet,
                                pick_patch=no_pick) == PL
    assert md5(game / "BeachLife.exe") == WRAPPED_V11_MD5


@needs_v10
def test_the_player_is_asked_once_for_the_one_patch(tmp_path, offline):
    """The second file dialog (a European patch asked for first, with no
    reason given) is gone: one candidate, one question."""
    game = french(small_v10(tmp_path / "game"))
    asked = []

    def pick(pinned):
        asked.append(pinned.name)
        return PATCH_ZIPS / PL
    assert runner.update_to_v11(game, by_name("French"), quiet,
                                pick_patch=pick) == PL
    assert asked == [PL]
    assert md5(game / "BeachLife.exe") == WRAPPED_V11_MD5


@needs_v10
def test_nothing_obtainable_names_the_polish_patch(tmp_path, offline):
    game = french(small_v10(tmp_path / "game"))
    before = snapshot(game)
    with pytest.raises(runner.UpdateRefused) as exc:
        runner.update_to_v11(game, by_name("French"), quiet,
                             pick_patch=lambda pinned: None)
    pin = patch_fetch.load_pinned()[PL]
    assert str(exc.value) == (
        f"The official 1.1 patch could not be downloaded. Choose the file "
        f"{PL} ({pin.size} bytes) if you have it.")
    assert snapshot(game) == before


@needs_v10
def test_a_changed_french_file_gives_the_unknown_file(tmp_path, offline):
    seed(offline, [PL])
    game = french(small_v10(tmp_path / "game"))
    text = game / "Data" / "text_french.ble"
    data = bytearray(text.read_bytes())
    data[100] ^= 0x01
    text.write_bytes(bytes(data))
    before = snapshot(game)
    with pytest.raises(runner.UpdateRefused) as exc:
        runner.update_to_v11(game, by_name("French"), quiet,
                             pick_patch=no_pick)
    assert str(exc.value) == ("Data/text_french.ble is not the version the "
                              "official patch updates, so nothing was changed.")
    assert snapshot(game) == before


# --- C1: a v1.0 copy the patch does not update is refused before anything -------

@pytest.mark.parametrize("language", [None, 1], ids=["English", "French"])
def test_a_v10_copy_of_another_pressing_is_refused_with_nothing_fetched(
        tmp_path, offline, language):
    """A v1.0 folder whose exe is not the one the Polish patch updates (the
    first English disc's, another European pressing's, a changed one) is
    refused by preflight: no download, no question, no file changed."""
    game = tmp_path / "game"
    for sub in ("Screens", "Fonts", "Sprites", "Script/GUI"):
        (game / "Data" / sub).mkdir(parents=True)
    (game / "Data" / "Sprites" / "BLSprite.hdr").write_bytes(b"hdr")
    (game / "Data" / "Sprites" / "BLSprite.dat").write_bytes(b"dat")
    text = by_name("English" if language is None else "French").text
    (game / "Data" / text).write_bytes(
        bytes(b ^ 0xFF for b in '"MAINMENU_PLAY"\r\n"Play"\r\n'.encode("utf-16-le")))
    if language is not None:
        (game / "BeachLife.ini").write_bytes(
            f"[Language]\r\nLanguage={language}\r\n".encode())
    (game / "BeachLife.exe").write_bytes(b"MZ" + b"another pressing's v1.0" * 1000)
    before = snapshot(game)
    refused, log = [], []
    assert runner.install(game, PAYLOAD, steps.Options(), log.append,
                          lambda *a: None, on_refused=refused.append,
                          pick_patch=no_pick) is False
    assert [r.reason for r in refused] == [preflight.V10_NOT_COVERED]
    assert not any(runner.UPDATE_LABEL in m for m in log)
    assert snapshot(game) == before
    assert not (offline / "patches").exists(), "nothing was fetched"


# --- C1: the update checks the exe it would leave, before any swap --------------

def test_the_guard_refuses_an_update_that_makes_another_build(tmp_path,
                                                              monkeypatch):
    """No game needed: the patch, its prescan and its rebuild are stand-ins.
    The rebuilt exe is not the build, so nothing is applied or written."""
    game = tmp_path / "game"
    game.mkdir()
    (game / "BeachLife.exe").write_bytes(b"MZ the v1.0 exe")
    (game / "Data").mkdir()
    (game / "Data" / "text_polish.ble").write_bytes(b"v1.0 text")
    entry = v11patch.Entry("BeachLife.exe", 9, 1, ((0, 15, 0, 0),), False,
                           False, 0, 0)
    text = v11patch.Entry("Data\\text_polish.ble", 9, 1, ((0, 9, 0, 0),), False,
                          False, 0, 0)
    patch = v11patch.Patch("stand-in", (entry, text))
    plan = v11patch.Plan([entry, text], [], [],
                         {"BeachLife.exe": game / "BeachLife.exe",
                          "Data\\text_polish.ble": game / "Data" / "text_polish.ble"})
    rebuilt = []

    def rebuild(p, e, old):
        rebuilt.append((e.name, old))
        return b"MZ another 1.1 build"
    monkeypatch.setattr(patch_fetch, "cached", lambda name, data: tmp_path / name)
    monkeypatch.setattr(v11patch, "read_zip", lambda path: patch)
    monkeypatch.setattr(v11patch, "prescan", lambda p, g: plan)
    monkeypatch.setattr(v11patch, "rebuild", rebuild)
    monkeypatch.setattr(v11patch, "apply", lambda *a, **k: pytest.fail(
        "an update that makes another build was applied"))
    before = snapshot(game)
    log = []
    with pytest.raises(runner.UpdateRefused) as exc:
        runner.update_to_v11(game, by_name("Polish"), log.append,
                             pick_patch=no_pick)
    assert str(exc.value) == ("BeachLife.exe, updated by the official patch, "
                              "would be a version 1.1 the remaster does not "
                              "fit, so nothing was changed.")
    assert exc.value.code == "refused"
    assert rebuilt == [("BeachLife.exe", b"MZ the v1.0 exe")]
    assert snapshot(game) == before
    assert not list(game.rglob("*.$$A")) and not list(game.rglob("*.$$B"))


@needs_v10
def test_the_guard_runs_on_the_real_patch_before_any_swap(tmp_path, offline,
                                                          monkeypatch):
    """The real Polish patch on the owner's v1.0 files, with the build hash
    made to say no: refused, every file as it was."""
    from installer import exebuild
    seed(offline, [PL])
    game = small_v10(tmp_path / "game")
    seen = []

    def not_the_build(data):
        seen.append(hashlib.md5(data).hexdigest())
        return False
    monkeypatch.setattr(exebuild, "is_v11_bytes", not_the_build)
    before = snapshot(game)
    refused = []
    assert runner.install(game, PAYLOAD, steps.Options(), quiet,
                          lambda *a: None, on_refused=refused.append,
                          pick_patch=no_pick) is False
    assert seen == [WRAPPED_V11_MD5], "the exe the patch would write was checked"
    assert [r.reason for r in refused] == [runner.NOT_THE_BUILD_AFTER.format(
        file="BeachLife.exe")]
    assert snapshot(game) == before
    assert not backup.exists(game)


@needs_v10
def test_the_guard_passes_the_real_patch(tmp_path, offline):
    """Unpatched, the guard lets the Polish patch's exe through (it is the
    build), so the update proceeds."""
    seed(offline, [PL])
    game = small_v10(tmp_path / "game")
    log = []
    assert runner.update_to_v11(game, by_name("Polish"), log.append,
                                pick_patch=no_pick) == PL
    assert not any("does not fit" in m for m in log)


# --- a refusal after the update says the update stays ---------------------------

def _mod_intro(game):
    """A fan's change to Intro.ble, which the official patch never names."""
    path = game.joinpath(*GUI, "Intro.ble")
    text = ble_diff.decode(path.read_bytes())
    path.write_bytes(ble_diff.encode(text + "// a fan's change\r\n"))


def _no_photopol(game):
    for path in (game / "Data" / "Fonts").glob("PhotoPol16*"):
        path.unlink()


@needs_v10
@pytest.mark.parametrize("change", [_mod_intro, _no_photopol],
                         ids=["modded Intro.ble", "no PhotoPol16"])
def test_a_refusal_after_the_update_says_the_game_was_updated(
        tmp_path, offline, change):
    seed(offline, [PL])
    game = small_v10(tmp_path / "game")
    change(game)
    refused, log = [], []
    assert runner.install(game, PAYLOAD, steps.Options(), log.append,
                          lambda *a: None, on_refused=refused.append) is False
    assert len(refused) == 1
    # The window shows the reason in the folder tile and "updated, and
    # stays so" as the dock's detail (Task 7: the two together do not fit
    # the tile); the log has both in one sentence.
    reason, detail = refused[0].reason, refused[0].detail
    assert detail == runner.UPDATED_ONLY, refused
    assert preflight.NOTHING_CHANGED not in reason
    assert runner.UPDATED_ONLY not in reason, reason
    after = log[next(i for i, m in enumerate(log)
                     if m.startswith("The game is updated to version 1.1")):]
    assert not any(preflight.NOTHING_CHANGED in m for m in after), after
    assert any(runner.UPDATED_ONLY in m for m in after), after
    assert md5(game / "BeachLife.exe") == WRAPPED_V11_MD5
    assert not backup.exists(game)


# --- the update is the first step, and it stays ------------------------------

@needs_v10
def test_the_update_comes_first_and_stays_after_a_rollback(tmp_path, offline,
                                                           monkeypatch):
    """The update is one progress step before the backup; a remaster step
    that fails rolls back to the v1.1 game, not to v1.0."""
    seed(offline)
    game = small_v10(tmp_path / "game")

    def failing(*a, **k):
        def boom():
            raise RuntimeError("a step failed")
        return [steps.Step("A failing step", boom)]
    monkeypatch.setattr(steps, "build", failing)
    logged, seen, refused, updated = [], [], [], []
    assert runner.install(game, PAYLOAD, steps.Options(), logged.append,
                          lambda i, n, label: seen.append((i, n, label)),
                          on_refused=refused.append,
                          on_updated=lambda: updated.append(
                              md5(game / "BeachLife.exe"))) is False
    assert refused == [], "it failed after changing the folder: not a refusal"
    # Fix round 1, I-2: the caller is told once, after the update (the
    # window's failed text says the game stays at 1.1); a v1.1 copy's
    # install never tells it (test_runner's)
    assert updated == [WRAPPED_V11_MD5]
    assert seen[0][:1] == (1,) and seen[0][2] == runner.UPDATE_LABEL
    assert runner.UPDATE_LABEL == "Updating the game to version 1.1"
    assert seen[1][0] == 2 and seen[1][1] == seen[0][1] == 2
    first = [i for i, m in enumerate(logged) if m.endswith(runner.UPDATE_LABEL)]
    backed = [i for i, m in enumerate(logged)
              if m.startswith("Backing up the files")]
    assert first and backed and first[0] < backed[0], logged
    assert any("updated to version 1.1" in m for m in logged), logged
    assert any("stays at version 1.1" in m for m in logged), logged
    # The v1.1 files, and the backup holds them: the update is kept.
    after = after_list()
    assert md5(game / "BeachLife.exe") == WRAPPED_V11_MD5
    for rel in patch_files():
        assert [(game / rel).stat().st_size, md5(game / rel)] == \
            after[rel.lower()], rel
    saved = backup.backup_root(game) / "Data" / "text_polish.ble"
    assert md5(saved) == after["data/text_polish.ble"][1]
    assert not list(game.rglob("*.$$A")) and not list(game.rglob("*.$$B"))


# --- end to end: the owner's v1.0 copy, updated and remastered --------------

def full_v10(game):
    """The European v1.0 install as far as the install reads or writes it:
    the exe and its DLLs, the INI, every patched file, the data folders the
    remaster touches, the real sprite archive, and the twelve maps the sea
    is chosen from."""
    small = ["BeachLife.exe", "BeachLife.ini", "ijl15.dll", "Mss32.dll"]
    for rel in small + patch_files():
        dst = game / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(V10_DIR / rel, dst)
    for name in ("Screens", "Fonts", "Script", "Sprites"):
        shutil.copytree(V10_DIR / "Data" / name, game / "Data" / name,
                        dirs_exist_ok=True)
    for text in (V10_DIR / "Data").glob("text_*.ble"):
        shutil.copy2(text, game / "Data" / text.name)
    for biz in sorted((V10_DIR / "Data" / "Scenario").glob(
            "Scenario*/scenario*.biz")):
        dst = game / biz.relative_to(V10_DIR)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(biz, dst)
    return game


def decode_text(path):
    return bytes(b ^ 0xFF for b in path.read_bytes()).decode("utf-16-le")


@pytest.fixture(scope="module")
def v10_remastered(tmp_path_factory):
    """Install, reinstall, switch the language, uninstall: each stage's
    evidence recorded once, for the tests below."""
    if not have_v10() or not have_patch(PL):
        pytest.skip(f"needs {V10_DIR} and {PL}")
    if not PAYLOAD.is_dir():
        pytest.skip("no payload/ -- run tools/build_payload.py")
    root = tmp_path_factory.mktemp("v10")
    data = root / "launcher-data"
    game = full_v10(root / "game")
    copied = sorted(snapshot(game))
    s = types.SimpleNamespace(game=game, copied=copied)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(platforms.current(), "data_dir", lambda *a, **k: data,
                   raising=False)
        mp.setattr(net, "default_opener", lambda: no_network)
        seed(data, [PL])
        s.preflight = preflight.check(game, PAYLOAD / "ble")

        s.log, s.seen = [], []
        s.installed = runner.install(
            game, PAYLOAD, steps.Options(), s.log.append,
            lambda i, n, label: s.seen.append((i, n, label)))
        s.manifest = manifest.read(game)
        s.exe = md5(game / "BeachLife.exe")
        s.loader = {name: (game / name).is_file() for name in
                    ("ijl15.dll", "ijl15_game.dll", "BeachLifeRemaster.blp")}
        s.is_loader = backup.is_a_loader((game / "ijl15.dll").read_bytes())
        gui = game.joinpath(*GUI)
        saved = backup.backup_root(game).joinpath(*GUI)
        s.menus = {}
        for e in map(by_name, EUROPEAN):
            want, _ = editions.apply_patch(
                (saved / e.main_menu).read_bytes(),
                editions.diff_for(PAYLOAD / "ble", "MainMenu.ble", e), e)
            s.menus[e.name] = ((gui / e.main_menu).read_bytes(), want)
        s.texts = {e: decode_text(game / "Data" / by_name(e).text)
                   for e in EUROPEAN}
        s.files = sorted(p.relative_to(game).as_posix()
                         for p in game.rglob("*") if p.is_file())

        # A reinstall: v1.1 now, so no patch is needed, and none can be had.
        shutil.rmtree(data / "patches")
        s.asked = []
        s.relog = []
        s.reinstalled = runner.install(
            game, PAYLOAD, steps.Options(), s.relog.append, lambda *a: None,
            pick_patch=lambda pinned: s.asked.append(pinned.name))

        # Options -> Language.
        ini = game / "BeachLife.ini"
        s.ini_before = ini.read_bytes()
        s.switched = runner.reconfigure(
            game, PAYLOAD, steps.Options(language="German"), quiet,
            lambda *a: None)
        s.ini_after = ini.read_bytes()
        s.switched_manifest = manifest.read(game)

        s.restored = runner.restore(game, quiet)
        s.after_restore = snapshot(game)
    return s


@pytest.mark.slow
def test_a_v10_folder_is_updated_then_remastered(v10_remastered):
    s = v10_remastered
    assert s.preflight.ok and s.preflight.needs_update, s.preflight.messages
    assert s.installed, "\n".join(s.log[-30:])
    assert s.exe == WRAPPED_V11_MD5
    assert all(s.loader.values()), s.loader
    assert s.is_loader
    assert s.manifest.languages == EUROPEAN
    assert s.manifest.edition == "Polish"
    # One progress step, first, then the remaster's own.
    assert s.seen[0][0] == 1 and s.seen[0][2] == runner.UPDATE_LABEL
    assert s.seen[1][0] == 2
    assert s.seen[-1][0] == s.seen[-1][1] == s.seen[0][1]
    assert any("updated to version 1.1" in m for m in s.log)


@pytest.mark.slow
def test_every_language_gets_its_menus_badge_and_labels(v10_remastered):
    s = v10_remastered
    labels = {"640_480": "1280x720", "800_600": "1366x768",
              "1024_768": "1920x1080", "1280_960": "2560x1440"}
    for name in EUROPEAN:
        live, want = s.menus[name]
        assert live == want, f"{name}'s menu is not the remastered one"
        text = s.texts[name]
        assert f"Remaster v{steps.REMASTER_VERSION}" in text, name
        for key, label in labels.items():
            # French keeps blank lines between two keys and their values.
            assert re.search(rf'"{key}"[\r\n]+"{label}"', text), (name, key)
    gui = "Data/Script/GUI/"
    for name in ("GUI15.ble", "GUI20.ble", "GUI_Polish15.ble",
                 "GUI_Polish20.ble"):
        assert gui + name in s.files, name
    # The two families of generated menu fonts: FeFont16 for four languages,
    # FeFontPol16 (from the CP1250 atlases) for Polish.
    for font in ("FeFont16", "FeFont16b", "FeFontPol16", "FeFontPol16b"):
        assert f"Data/Fonts/{font}.tiff" in s.files, font


@pytest.mark.slow
def test_a_reinstall_needs_no_download(v10_remastered):
    s = v10_remastered
    assert s.reinstalled, "\n".join(s.relog[-30:])
    assert s.asked == [], "a v1.1 folder asks for no patch"
    assert not any(runner.UPDATE_LABEL in m for m in s.relog)


@pytest.mark.slow
def test_reconfigure_switches_the_language(v10_remastered):
    s = v10_remastered
    assert s.switched
    before = s.ini_before.split(b"\r\n")
    after = s.ini_after.split(b"\r\n")
    assert b"Language=5" in before and b"Language=3" in after
    assert [l for l in before if l != b"Language=5"] == \
        [l for l in after if l != b"Language=3"], "nothing else rewritten"
    assert s.switched_manifest.edition == "German"
    assert s.switched_manifest.languages == EUROPEAN


@pytest.mark.slow
def test_uninstall_returns_the_v11_game(v10_remastered):
    s = v10_remastered
    assert s.restored
    after = after_list()
    files = s.after_restore
    assert files["BeachLife.exe"] == WRAPPED_V11_MD5
    texts = [rel for rel in files if rel.startswith("Data/text_")]
    assert len(texts) == 5
    for rel, digest in files.items():
        if rel.startswith(".remaster/") or rel == "Data/Sprites/BLSprite.dat":
            continue
        assert digest == after[rel.lower()][1], rel
    # Nothing the install made is left, and nothing it found is missing.
    left = sorted(rel for rel in files if not rel.startswith(".remaster/"))
    assert left == s.copied
