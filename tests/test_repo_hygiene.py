"""This repository must never contain the game.

It is meant to be published. During development it also sits *inside* a Beach
Life installation, one directory below the game folder, so a careless
`git add` reaches real game data. Anything committed is public and permanent,
which makes this the one test whose failure is not recoverable by fixing the
code afterwards.

Two kinds of check, and the second is the one with teeth:

  * what is tracked RIGHT NOW  -- catches a mistake already made
  * what WOULD be ignored      -- catches a relaxation of the rules before
                                  anything is actually committed

What we DO ship, deliberately, is our own work: the remastered screens in
`assets/screens`, the two source charts in `assets/islands`, and DDrawCompat
(ISC licensed) in `assets/`. None of that is the game's.
"""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import ROOT                                          # noqa: E402

# Game content, by path prefix, relative to this repo. Matched
# case-insensitively because Windows is.
FORBIDDEN_PREFIXES = [
    "data/",                    # the game's own data directory
    "miles/",
    "music/",
    "savegames/",
    "photos/",
    "modding/",                 # working art and the 467 MB pristine archive
]

# Filenames that must never appear anywhere in this repo.
FORBIDDEN_NAMES = [
    "beachlife.exe",
    "beachlife-backup.exe",
    "beachlife-old.exe",
    "blsprite.dat",
    "blsprite.hdr",
    "mss32.dll",
    "ijl15.dll",
    "autorun.exe",
    "sp.bin",
    "text_uk.ble",
]

# Extensions with no business here. `.tga` is absent on purpose: the 21
# screens in assets/ are our remasters. `.dll` likewise: ddraw.dll is
# DDrawCompat, ISC licensed and shipped with its text.
FORBIDDEN_SUFFIXES = [".exe", ".dat", ".hdr", ".tiff", ".sav", ".bin",
                      ".ble", ".pis", ".uni"]

# `.ble` is denied above, but the patches are `.diff` and the crash fixture
# is not here at all -- so nothing legitimate needs an exception.

MUST_BE_IGNORED = [
    "payload/anything",
    "dist/BeachLifeRemaster.exe",
    "build/whatever",
    "__pycache__/x.pyc",
    ".pytest_cache/x",
]

MUST_NOT_BE_IGNORED = [
    ".gitignore",
    "LICENSE",
    "NOTICE.txt",
    "README.md",
    "pytest.ini",
    "BeachLifeRemaster.spec",
    "installer/cli.py",
    "installer/data/ble/MainMenu.ble.diff",
    "installer/data/wrapper/LICENSE.txt",
    "scripts/patch_beachlife.py",
    "tools/build_payload.py",
    "tests/test_repo_hygiene.py",
    "assets/screens/mainmenu.tga",
    "assets/islands/scenarioscreen_lit.png",
    "assets/config/BeachLife.ini",
    "assets/ddraw.dll",
]


def _git(*args):
    return subprocess.run(["git", *args], cwd=ROOT,
                          capture_output=True, text=True)


def tracked_files():
    # Run with cwd=ROOT: git ls-files already reports paths relative to the
    # current directory, so they are repo-relative whether this folder is its
    # own repository or a subdirectory of the private one.
    out = _git("ls-files")
    assert out.returncode == 0, f"git ls-files failed: {out.stderr}"
    return out.stdout.splitlines()


def violations(paths):
    bad = []
    for path in paths:
        low = path.lower()
        name = low.rsplit("/", 1)[-1]
        if any(low.startswith(p) for p in FORBIDDEN_PREFIXES):
            bad.append(path)
        elif name in FORBIDDEN_NAMES:
            bad.append(path)
        elif any(name.endswith(s) for s in FORBIDDEN_SUFFIXES):
            bad.append(path)
    return bad


def test_violations_detects_known_bad_paths():
    """The guard itself works -- otherwise a clean result proves nothing."""
    samples = [
        "BeachLife.exe",
        "Data/Screens/mainmenu.tga",
        "modding/backup/Sprites/BLSprite.dat",
        "assets/BLSprite.hdr",
        "installer/data/ble/MainMenu.ble",
        "some/nested/text_uk.ble",
    ]
    assert violations(samples) == samples


def test_violations_passes_what_we_do_ship():
    ours = [
        "installer/cli.py",
        "installer/data/ble/MainMenu.ble.diff",
        "scripts/patch_beachlife.py",
        "assets/screens/mainmenu.tga",
        "assets/islands/scenarioscreen_lit.png",
        "assets/config/DDrawCompat-BeachLife.ini",
        "assets/ddraw.dll",
        "README.md",
    ]
    assert violations(ours) == []


def test_no_game_content_tracked():
    bad = violations(tracked_files())
    assert not bad, "these must never be tracked:\n  " + "\n  ".join(bad)


def test_gitignore_exists():
    assert (ROOT / ".gitignore").is_file()


@pytest.mark.parametrize("path", MUST_BE_IGNORED)
def test_path_is_ignored(path):
    """`--no-index` so the answer is the rules, not the current index."""
    out = _git("check-ignore", "--no-index", "-q", "--", str(ROOT / path))
    assert out.returncode == 0, f"the ignore rules no longer exclude {path}"


@pytest.mark.parametrize("path", MUST_NOT_BE_IGNORED)
def test_path_is_not_ignored(path):
    out = _git("check-ignore", "--no-index", "-q", "--", str(ROOT / path))
    assert out.returncode == 1, f"the ignore rules wrongly exclude {path}"


def test_the_payload_carries_no_game_content():
    """The payload is what ships. Same rule, applied to the build output."""
    payload = ROOT / "payload"
    if not payload.is_dir():
        pytest.skip("no payload/ -- run tools/build_payload.py")
    names = [str(p.relative_to(payload)).replace("\\", "/")
             for p in payload.rglob("*") if p.is_file()]
    assert names, "the payload is empty"
    assert not violations(names), (
        "the payload contains game content:\n  "
        + "\n  ".join(violations(names)))


def test_building_the_payload_leaves_nothing_behind():
    """It used to create empty Data/ and modding/ trees in this repo.

    build_payload.py needs the list of tools the sequence depends on. It got
    that by RUNNING every step with exceptions swallowed -- which is harmless
    for a tool call, but the steps that copy files create their destination
    before they fail. Step.tool now records the name, so nothing runs.
    """
    import subprocess
    import sys

    before = {p.name for p in ROOT.iterdir()}
    res = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "build_payload.py"), "--check"],
        cwd=ROOT, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr

    added = {p.name for p in ROOT.iterdir()} - before
    assert not added, f"build_payload.py created {sorted(added)}"


def test_every_tool_step_names_its_tool():
    """Step.tool is what replaced running the steps to find out."""
    sys.path.insert(0, str(ROOT))
    from installer import steps

    plan = steps.build(ROOT, ROOT / "payload", steps.Options())
    named = [s for s in plan if s.tool]
    assert len(named) >= 30, "most steps invoke a tool and should say which"
    assert all(s.tool.endswith(".py") for s in named)


def test_the_build_does_not_demand_administrator():
    """The launcher starts without a UAC prompt and elevates on demand
    ("Restart as administrator"); the payload, launcher art included, ships
    whole as data."""
    import re
    spec = (ROOT / "BeachLifeRemaster.spec").read_text(encoding="utf-8")
    assert re.findall(r"^\s*uac_admin\s*=\s*(\w+)", spec, re.M) == ["False"]
    assert 'datas=[("payload", "payload")]' in spec
