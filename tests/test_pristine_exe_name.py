"""The pristine source exe is `BeachLife-backup.exe` everywhere.

`BeachLife-old.exe` said "an old build". It is the opposite -- it is the
untouched original that every patch is built FROM, and the one file in the
folder that must never be edited. Remaster 1.2 to 1.4 made it on the
player's machine and the development folder keeps it, so the name has to say
what it is. A new install makes none: the remaster's loader patches the game
in memory and `BeachLife.exe` itself stays the original, so the tools that
read the original exe read `BeachLife.exe`.

The legacy name survives in exactly one place: a trailing fallback entry, so
folders that predate the rename still resolve.
"""
import hashlib
import re
from pathlib import Path

import pytest

from paths import GAME_ROOT, ROOT

SCRIPTS = ROOT / "scripts"

BACKUP_NAME = "BeachLife-backup.exe"
LEGACY_NAME = "BeachLife-old.exe"
PRISTINE_MD5 = "e1ba27d63a379b83093abc1c67a31bea"
PRISTINE_SIZE = 1_617_920


def test_no_script_references_the_old_name_except_as_a_legacy_fallback():
    offenders = []
    for py in sorted(SCRIPTS.glob("*.py")):
        text = py.read_text(encoding="utf-8")
        for n, line in enumerate(text.splitlines(), 1):
            if LEGACY_NAME not in line:
                continue
            permitted = "EXE_CANDIDATES" in text and "legacy" in line.lower()
            if not permitted:
                offenders.append(f"{py.name}:{n}: {line.strip()}")
    assert not offenders, "stale references to the old name:\n  " + "\n  ".join(offenders)


def test_make_cursors_reads_the_live_exe():
    """A new install has no BeachLife-backup.exe; BeachLife.exe is the
    original (step 1 puts it back over an older install's patched exe)."""
    text = (SCRIPTS / "make_cursors.py").read_text(encoding="utf-8")
    assert 'EXE = "BeachLife.exe"' in text


def test_make_cursors_runs_in_a_folder_with_only_beachlife_exe(tmp_path):
    """Run it for real: no BeachLife-backup.exe, so it must say it cannot
    find a cursor resource in BeachLife.exe, not that the exe is missing."""
    import subprocess, sys
    (tmp_path / "BeachLife.exe").write_bytes(b"MZ not a real exe")
    r = subprocess.run([sys.executable, str(SCRIPTS / "make_cursors.py")],
                       cwd=tmp_path, capture_output=True, text=True)
    assert "not found" not in r.stderr + r.stdout
    assert "BeachLife-backup.exe" not in r.stderr + r.stdout


def test_patcher_default_src():
    text = (SCRIPTS / "patch_beachlife.py").read_text(encoding="utf-8")
    assert f'default="{BACKUP_NAME}"' in text


def test_version_tool_prefers_backup_and_keeps_legacy_fallback():
    text = (SCRIPTS / "set_version_text.py").read_text(encoding="utf-8")
    m = re.search(r"EXE_CANDIDATES\s*=\s*\(([^)]*)\)", text, re.S)
    assert m, "EXE_CANDIDATES not found"
    names = re.findall(r'"([^"]+)"', m.group(1))
    assert names[0] == BACKUP_NAME, "the pristine backup must be tried first"
    assert "BeachLife.exe" in names
    assert names[-1] == LEGACY_NAME, "keep the legacy name last"


@pytest.mark.parametrize("doc", ["CLAUDE.md", "TODO.md"])
def test_docs_use_the_new_name(doc):
    """The development notes live with the game, not in this repo."""
    path = GAME_ROOT / doc
    if not path.is_file():
        pytest.skip(f"{doc} is not part of this repository")
    text = path.read_text(encoding="utf-8")
    assert LEGACY_NAME not in text, f"{doc} still refers to {LEGACY_NAME}"
    assert BACKUP_NAME in text


@pytest.mark.skipif(not (GAME_ROOT / BACKUP_NAME).is_file(),
                    reason=f"no {BACKUP_NAME} in this working folder")
def test_the_local_pristine_exe_is_actually_pristine():
    """A rename that renamed the wrong file would be silent until a rebuild."""
    data = (GAME_ROOT / BACKUP_NAME).read_bytes()
    assert len(data) == PRISTINE_SIZE
    assert hashlib.md5(data).hexdigest() == PRISTINE_MD5


@pytest.mark.skipif(not (GAME_ROOT / BACKUP_NAME).is_file(),
                    reason=f"no {BACKUP_NAME} in this working folder")
def test_the_legacy_name_is_gone_from_the_working_folder():
    assert not (GAME_ROOT / LEGACY_NAME).exists(), (
        f"both {BACKUP_NAME} and {LEGACY_NAME} exist; the rename left a duplicate")
