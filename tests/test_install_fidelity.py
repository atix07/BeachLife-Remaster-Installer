"""A headless install must reproduce the live, in-game-confirmed build.

This is the test the whole installer exists to pass. Everything else checks
that a part behaves; this checks that running the installer on a clean copy
of the game produces the same files as the build that has actually been
played -- the exe, the screens, the generated fonts and cursors, the patched
scripts, and the sprite art.

Two kinds of comparison, because two kinds are needed:

*   **byte-for-byte** for everything with a deterministic output
*   **decoded pixels** for the sprite archive, whose header cannot match:
    `--import` appends, so a block's offset depends on how many imports came
    before it. The live archive carries dead space from rounds of
    development the fresh one never had. What must match is the art.

Marked `slow` because the fixture copies the 467 MB sprite archive. Run it
before shipping a build:

    python -m pytest -m slow
"""
import hashlib
import os
import sys
from pathlib import Path

import pytest

from installer import cli

from paths import GAME_ROOT, PAYLOAD, ROOT, have_game   # noqa: E402

# The build to compare against is the DEVELOPMENT game folder -- the one that
# has actually been played. It is not part of this repo, so these skip on a
# clone that has no game.

# Deterministic outputs that must match the live build exactly.
EXACT = [
    "Data/text_uk.ble",
    "Data/Script/GUI/MainMenu.ble",
    "Data/Script/GUI/Intro.ble",
    "Data/Script/GUI/gamewon.ble",
    "Data/Fonts/FeFont16.tiff",
    "Data/Fonts/FeFont16TexCoord.dat",
    "Data/Fonts/FeFont16.dat",
    "Data/Fonts/FeFont16b.tiff",
    "Data/Fonts/FeFont16bTexCoord.dat",
    "Data/Cursors/arrow.cur",
    "Data/Cursors/hand.cur",
    "Data/Cursors/bulldozer.cur",
    "Data/Cursors/move.cur",
    "Data/Cursors/walk.cur",
    "Data/Cursors/noentry.cur",
    "Data/Cursors/grab.cur",
    "DDrawCompat-BeachLife.ini",
    "ddraw.dll",
    # the HUD tiers
    "Data/Script/GUI/GUI15.ble",
    "Data/Script/GUI/GUI20.ble",
] + [f"Data/Fonts/{font}x{tier}{ext}"
     for font in ("GuiFont8", "GuiFont8b", "GuiFont14b", "GuiFont7")
     for tier in ("15", "20")
     for ext in (".tiff", ".dat", "TexCoord.dat")]

# The exe (the original: it is never written now) and the loader's three
# files, compared with the development folder in their own test (that folder
# is switched to the loader by `tools/build_patch_file.py --dev-install`).
LOADER_FILES = ["BeachLife.exe", "ijl15.dll", "ijl15_game.dll",
                "BeachLifeRemaster.blp"]
PRISTINE_MD5 = "e1ba27d63a379b83093abc1c67a31bea"

SPRITES = (
    [f"ui3_fe_ss_island{i}" for i in range(1, 13)]
    + ["ui3_fe_is_pics_large"]
    + ["ui3_cam_c_top", "ui3_cam_c_bottom", "ui3_cam_c_left",
       "ui3_cam_c_right", "ui3_cam_c_filmstrip"]
    + ["ui3_fe_ss_back_e", "ui3_fe_ss_letsgo_e", "ui3_fe_ex_back_e"]
)

pytestmark = [
    pytest.mark.skipif(not PAYLOAD.is_dir(),
                       reason="no payload/ -- run tools/build_payload.py"),
    pytest.mark.skipif(not have_game(),
                       reason="no development Beach Life install to compare "
                              "against (set BEACHLIFE_DIR)"),
]


def md5(path) -> str:
    return hashlib.md5(Path(path).read_bytes()).hexdigest()


def screens():
    return [f"Data/Screens/{p.name}"
            for p in sorted((GAME_ROOT / "Data" / "Screens").glob("*.tga"))]


def do_install(game, *extra):
    return cli.main(["--game-dir", str(game), "--payload-dir", str(PAYLOAD),
                     "--quiet", *extra])


@pytest.mark.slow
def test_headless_install_matches_the_live_build(pristine_game):
    assert do_install(pristine_game) == 0

    compared, mismatches = 0, []
    for rel in EXACT + screens():
        got, want = pristine_game / rel, GAME_ROOT / rel
        assert got.is_file(), f"the installer did not produce {rel}"
        if not want.is_file():
            continue                      # not part of this dev install
        compared += 1
        if md5(got) != md5(want):
            mismatches.append(rel)

    assert compared >= 35, f"only {compared} files were actually compared"
    assert not mismatches, (
        "these differ from the build confirmed in-game:\n  "
        + "\n  ".join(mismatches))
    for rel in LOADER_FILES:
        assert (pristine_game / rel).is_file(), f"the installer did not produce {rel}"
    assert md5(pristine_game / "BeachLife.exe") == PRISTINE_MD5
    assert not (pristine_game / "BeachLife-backup.exe").exists()


@pytest.mark.slow
def test_headless_install_matches_the_live_loader_files(pristine_game):
    assert do_install(pristine_game) == 0
    mismatches = [rel for rel in LOADER_FILES
                  if not (GAME_ROOT / rel).is_file()
                  or md5(pristine_game / rel) != md5(GAME_ROOT / rel)]
    assert not mismatches, (
        "these differ from the build confirmed in-game:\n  "
        + "\n  ".join(mismatches))


@pytest.mark.slow
def test_installed_game_has_the_hud_tiers_and_the_ini_key(pristine_game):
    assert do_install(pristine_game) == 0
    gui = pristine_game / "Data" / "Script" / "GUI"
    assert (gui / "GUI15.ble").is_file() and (gui / "GUI20.ble").is_file()
    ini = (pristine_game / "BeachLife.ini").read_bytes()
    assert ini.count(b"HudScale=auto\r\n") == 1


@pytest.mark.slow
def test_installed_sprite_art_matches_the_live_build(pristine_game):
    """Pixels, not bytes: the header's offsets depend on import history."""
    import blsprite

    assert do_install(pristine_game) == 0

    live = blsprite.Archive(
        str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.hdr"),
        str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.dat"))
    fresh = blsprite.Archive(
        str(pristine_game / "Data" / "Sprites" / "BLSprite.hdr"),
        str(pristine_game / "Data" / "Sprites" / "BLSprite.dat"))

    # The HUD tier copies too (m1): every u15_ / u20_ sprite of the live
    # build, the 24 map-rendered radar pictures (u15_/u20_scannerN) among
    # them. radar_art.render() falls back to the stretched picture without a
    # word when a map cannot be read, and --check agrees with whatever it
    # rendered, so only this comparison sees an installer-path difference.
    tiers = sorted(s.name.lower() for s in live.sprites
                   if s.name.lower().startswith(("u15_", "u20_")))
    scanners = {f"u{t}_scanner{n}" for t in ("15", "20") for n in range(1, 13)}
    assert scanners <= set(tiers) and len(tiers) >= 400, len(tiers)

    mismatches = []
    for name in SPRITES + tiers:
        if fresh.find(name) is None:
            mismatches.append(f"{name}: not in the fresh install")
            continue
        if len(live.find(name).streams) != len(fresh.find(name).streams):
            mismatches.append(f"{name}: stream count differs")
            continue
        for a, b in zip(live.find(name).streams, fresh.find(name).streams):
            if (a.width, a.height) != (b.width, b.height):
                mismatches.append(
                    f"{name}/{a.name}: {a.width}x{a.height} vs "
                    f"{b.width}x{b.height}")
                continue
            ha = hashlib.md5(b"".join(px for _, _, px in live.frames(a)))
            hb = hashlib.md5(b"".join(px for _, _, px in fresh.frames(b)))
            if ha.digest() != hb.digest():
                mismatches.append(f"{name}/{a.name}: pixels differ")
    assert not mismatches, "\n  ".join(mismatches)


@pytest.mark.slow
def test_install_then_restore_returns_to_pristine(pristine_game):
    before = {}
    for path in sorted(pristine_game.rglob("*")):
        if path.is_file():
            before[str(path.relative_to(pristine_game))] = md5(path)

    assert do_install(pristine_game) == 0
    assert cli.main(["--game-dir", str(pristine_game), "--restore",
                     "--quiet"]) == 0

    after = {}
    for path in sorted(pristine_game.rglob("*")):
        rel = str(path.relative_to(pristine_game))
        # Only .remaster is excluded -- it is the backup itself, and is meant
        # to survive. `modding` used to be excluded too, which quietly hid
        # the fact that the install left its 467 MB working folder behind.
        if not path.is_file() or rel.startswith(".remaster"):
            continue
        after[rel] = md5(path)

    # BLSprite.dat keeps its appended blocks as dead space -- the header
    # points past them, which tests/test_hdr_restore.py proves is exact.
    dat = str(Path("Data") / "Sprites" / "BLSprite.dat")
    added = set(after) - set(before)
    assert not added, f"restore left files behind: {sorted(added)}"
    for rel, digest in before.items():
        if rel == dat:
            continue
        assert after.get(rel) == digest, f"{rel} was not restored"


@pytest.mark.slow
def test_a_second_install_is_identical_to_the_first(pristine_game):
    """Re-running must not compound its own work on the sprite art."""
    assert do_install(pristine_game) == 0
    first = {rel: md5(pristine_game / rel)
             for rel in EXACT + LOADER_FILES if (pristine_game / rel).is_file()}

    assert do_install(pristine_game) == 0
    for rel, digest in first.items():
        assert md5(pristine_game / rel) == digest, f"{rel} changed on re-install"


def test_preflight_only_writes_nothing(pristine_game):
    assert cli.main(["--game-dir", str(pristine_game), "--check",
                     "--quiet"]) == 0
    assert not (pristine_game / ".remaster").exists()
    assert not (pristine_game / "BeachLife-backup.exe").exists()


def test_cli_reports_an_unusable_folder(tmp_path, capsys):
    assert cli.main(["--game-dir", str(tmp_path), "--check"]) == 1
    assert "BeachLife.exe" in capsys.readouterr().out
