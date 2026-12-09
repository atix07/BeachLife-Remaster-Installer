"""The launcher installs the runtime loader, and takes it out again.

Step 1 of the install no longer patches `BeachLife.exe`. It makes sure the
exe is the player's original (an older install's patched exe is replaced by
its pristine `BeachLife-backup.exe`), renames the game's JPEG library
`ijl15.dll` to `ijl15_game.dll`, and puts in the loader (`ijl15.dll`) and the
patch file for the chosen options (`BeachLifeRemaster.blp`) with the sea
table of the folder's own maps written into it.

The model is the oracle: the installed patch file must `blp.load`, carry the
options' flags, and hold exactly what `sea_fill` computes for the fixture's
maps; and the installed folder, started in the loader's report mode
(`loader_lib.run`, which ends before WinMain and opens no window), must
report the patch applied.

Most tests here run the real plan cut down to its loader steps (the rest of
the install is the fidelity tests' business), through `runner.install`, so
the backup, the restore before a reinstall, the rollback and the manifest
are the real ones.
"""
import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from installer import backup, blp, manifest, preflight, runner, steps

from paths import ROOT
from test_runner import add_fonts

EXE_STEP = "Putting the original game executable back"
LOADER_STEP = "Installing the remaster loader"
LOADER_STEPS = (EXE_STEP, LOADER_STEP)
PRISTINE_MD5 = "e1ba27d63a379b83093abc1c67a31bea"
LOADER_ASSETS = ROOT / "assets" / "loader"
REINSTALL_MESSAGE = ("Found a previous install. Re-installing rebuilds "
                     "everything from the original files, so this is safe "
                     "to repeat.")
NEW_NAMES = ("ijl15.dll", "ijl15_game.dll", "BeachLifeRemaster.blp",
             "BeachLifeRemaster.log")


def quiet(_msg):
    pass


def md5(path) -> str:
    return hashlib.md5(Path(path).read_bytes()).hexdigest()


def snapshot(root: Path) -> dict:
    """Every file outside .remaster, by relative path: its md5."""
    return {str(p.relative_to(root)).replace("\\", "/"): md5(p)
            for p in sorted(root.rglob("*"))
            if p.is_file() and ".remaster" not in p.relative_to(root).parts}


@pytest.fixture(scope="module")
def payload(tmp_path_factory):
    """A payload with what the loader steps read: the .ble patches (the plan
    is built from them, and preflight dry-runs them), the toolchain
    (`sea_fill.py`, loaded through runner.load_tool) and payload/loader as
    tools/build_payload.py lays it out."""
    root = tmp_path_factory.mktemp("loader-payload") / "payload"
    shutil.copytree(ROOT / "installer" / "data" / "ble", root / "ble")
    shutil.copytree(ROOT / "scripts", root / "scripts",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(LOADER_ASSETS, root / "loader")
    add_fonts(root)
    return root


@pytest.fixture
def loader_only(monkeypatch):
    """The real plan, cut down to its loader steps; `extra` steps are
    appended (a test's failing step)."""
    real = steps.build
    extra = []

    def build(*args, **kwargs):
        return [s for s in real(*args, **kwargs) if s.label in LOADER_STEPS] + extra
    monkeypatch.setattr(steps, "build", build)
    return extra


def install(game, payload, options=None, log=quiet):
    return runner.install(game, payload, options or steps.Options(), log,
                          lambda *a: None)


def sea_of(game) -> bytes:
    """What sea_fill computes for the folder's maps: the slot's contents."""
    import sea_fill
    return sea_fill.build_table(str(game)) + sea_fill.key_bytes(str(game))


def slot(data: bytes) -> bytes:
    pf = blp.load(data)
    off, n = pf.sea
    return pf.block[off:off + n]


def assert_loader_installed(game, library: bytes, options=None):
    options = options or steps.Options()
    assert md5(game / "BeachLife.exe") == PRISTINE_MD5
    assert (game / "ijl15.dll").read_bytes() == \
        (LOADER_ASSETS / "ijl15.dll").read_bytes()
    assert (game / "ijl15_game.dll").read_bytes() == library
    data = (game / "BeachLifeRemaster.blp").read_bytes()
    pf = blp.load(data)
    assert pf.flags == int(options.cursors) | int(options.controls) << 1
    assert slot(data) == sea_of(game)
    shipped = (LOADER_ASSETS / blp.variant_name(options.cursors,
                                                options.controls)).read_bytes()
    assert data == blp.with_sea(shipped, slot(data)[:blp.SEA_TABLE],
                                slot(data)[blp.SEA_TABLE:])
    leftovers = [p.name for p in game.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == [], "the atomic write left its temporary file"


def report_mode(game) -> dict:
    """The loader's report on the installed folder, then the files the run
    leaves (the report, the log) removed again."""
    import loader_lib
    try:
        return loader_lib.run(game)
    finally:
        for name in (loader_lib.REPORT, loader_lib.LOG):
            (game / name).unlink(missing_ok=True)


# --- an install ---------------------------------------------------------------

@pytest.mark.parametrize("cursors, controls", [(True, True), (False, False)])
def test_an_install_puts_the_loader_in_and_keeps_the_exe(
        pristine_game, payload, loader_only, cursors, controls):
    game = pristine_game
    library = (game / "ijl15.dll").read_bytes()
    options = steps.Options(cursors=cursors, controls=controls)
    assert install(game, payload, options) is True

    assert_loader_installed(game, library, options)
    assert not (game / "BeachLife-backup.exe").exists()
    got = manifest.read(game)
    assert got.loader == hashlib.sha256(
        (LOADER_ASSETS / "ijl15.dll").read_bytes()).hexdigest()

    r = report_mode(game)
    assert r.get("status") == "1", r


def test_the_plan_starts_with_the_two_loader_steps(tmp_path, payload):
    game = tmp_path / "game"
    game.mkdir()
    plan = steps.build(game, payload, steps.Options())
    assert [s.label for s in plan[:2]] == list(LOADER_STEPS)
    assert not [s for s in plan if s.tool == "patch_beachlife.py"]
    assert not [s for s in plan if "Patching the game executable" in s.label]


def test_a_second_install_changes_nothing(pristine_game, payload, loader_only):
    """And never renames the loader to ijl15_game.dll (Review Focus 1)."""
    game = pristine_game
    library = (game / "ijl15.dll").read_bytes()
    assert install(game, payload) is True
    first = snapshot(game)
    assert install(game, payload) is True
    assert snapshot(game) == first
    assert (game / "ijl15_game.dll").read_bytes() == library


def test_uninstall_gives_back_the_pristine_folder(pristine_game, payload,
                                                  loader_only):
    game = pristine_game
    before = snapshot(game)
    assert install(game, payload) is True
    assert runner.restore(game, quiet) is True
    assert snapshot(game) == before


def test_the_backup_records_the_library_and_the_new_names(pristine_game,
                                                          payload, loader_only):
    game = pristine_game
    library = (game / "ijl15.dll").read_bytes()
    assert install(game, payload) is True
    index = json.loads((backup.backup_root(game) / backup.INDEX_NAME)
                       .read_text(encoding="utf-8"))
    assert "ijl15.dll" in index["present"]
    assert (backup.backup_root(game) / "ijl15.dll").read_bytes() == library
    for name in NEW_NAMES[1:]:
        assert name in index["absent"]


# --- a 1.2 to 1.4 install is moved over (Review Focus 2) ------------------------

def as_14_install(game):
    """The folder as remaster 1.4 left it: a patched exe (a stand-in: any
    exe that is not the original), the pristine BeachLife-backup.exe beside
    it, the game's own ijl15.dll untouched, a backup index written before the
    four loader names were in BACKED_UP, and a 1.4 manifest."""
    pristine = (game / "BeachLife.exe").read_bytes()
    (game / "BeachLife-backup.exe").write_bytes(pristine)
    backup.create(game, log=quiet)
    index_file = backup.backup_root(game) / backup.INDEX_NAME
    index = json.loads(index_file.read_text(encoding="utf-8"))
    for key in ("present", "absent"):
        index[key] = [r for r in index[key] if r not in NEW_NAMES]
    index_file.write_text(json.dumps(index, indent=2), encoding="utf-8")
    (backup.backup_root(game) / "ijl15.dll").unlink(missing_ok=True)
    patched = bytearray(pristine)
    patched[0x1000] ^= 0xFF
    (game / "BeachLife.exe").write_bytes(bytes(patched) + b"\0" * 0x1000)
    (game / "Data" / "text_uk.ble").write_bytes(b"remastered by 1.4")
    manifest.write(game, manifest.Manifest(
        version="1.4", installed_at="2026-12-08T12:00:00",
        source_md5=PRISTINE_MD5, options={}, dat_appended=True,
        files=[r for r in backup.BACKED_UP if r not in NEW_NAMES]))


def test_a_14_install_is_migrated_and_uninstalls_cleanly(pristine_game, payload,
                                                         loader_only):
    game = pristine_game
    library = (game / "ijl15.dll").read_bytes()
    text = (game / "Data" / "text_uk.ble").read_bytes()
    as_14_install(game)
    assert preflight.check(game, steps.ble_dir(payload)).state \
        is preflight.State.REINSTALL

    assert install(game, payload) is True
    assert_loader_installed(game, library)
    assert (game / "Data" / "text_uk.ble").read_bytes() == text   # restored first
    index = json.loads((backup.backup_root(game) / backup.INDEX_NAME)
                       .read_text(encoding="utf-8"))
    assert "ijl15.dll" in index["present"]
    assert (backup.backup_root(game) / "ijl15.dll").read_bytes() == library
    r = report_mode(game)
    assert r.get("status") == "1", r

    assert runner.restore(game, quiet) is True
    assert (game / "ijl15.dll").read_bytes() == library
    for name in NEW_NAMES[1:]:
        assert not (game / name).exists(), name
    assert md5(game / "BeachLife.exe") == PRISTINE_MD5


def test_a_14_backup_extended_twice_is_unchanged(pristine_game, payload,
                                                 loader_only):
    game = pristine_game
    as_14_install(game)
    assert install(game, payload) is True
    index_file = backup.backup_root(game) / backup.INDEX_NAME
    first = index_file.read_bytes()
    assert install(game, payload) is True
    assert index_file.read_bytes() == first


# --- a folder that already has the loader but no backup ---------------------------

def loader_without_backup(game, keep_library=True):
    """The loader in place with no .remaster: the player deleted it, or a
    tool (Task 7's --dev-install) put the loader in, beside the pristine
    exe and its BeachLife-backup.exe."""
    pristine = (game / "BeachLife.exe").read_bytes()
    (game / "BeachLife-backup.exe").write_bytes(pristine)
    if keep_library:
        (game / "ijl15.dll").rename(game / "ijl15_game.dll")
    else:
        (game / "ijl15.dll").unlink()
    (game / "ijl15.dll").write_bytes((LOADER_ASSETS / "ijl15.dll").read_bytes())
    (game / "BeachLifeRemaster.blp").write_bytes(
        (LOADER_ASSETS / blp.variant_name(True, True)).read_bytes())


def test_an_install_over_a_loader_without_a_backup_uninstalls_cleanly(
        pristine_game, payload, loader_only):
    """The backup saves the game's library, not the loader, and records the
    loader's files absent: Uninstall takes the remaster out."""
    game = pristine_game
    library = (game / "ijl15.dll").read_bytes()
    loader_without_backup(game)
    assert install(game, payload) is True
    assert_loader_installed(game, library)
    assert (backup.backup_root(game) / "ijl15.dll").read_bytes() == library
    assert runner.restore(game, quiet) is True
    assert (game / "ijl15.dll").read_bytes() == library
    for name in NEW_NAMES[1:]:
        assert not (game / name).exists(), name
    assert md5(game / "BeachLife.exe") == PRISTINE_MD5


def test_an_install_over_a_loader_whose_library_is_gone_is_refused(
        pristine_game, payload, loader_only):
    game = pristine_game
    loader_without_backup(game, keep_library=False)
    before = snapshot(game)
    logged, refused = [], []
    assert runner.install(game, payload, steps.Options(), logged.append,
                          lambda *a: None, on_refused=refused.append) is False
    assert [r.code for r in refused] == ["refused"]
    assert "ijl15_game.dll" in refused[0].reason
    assert any("Nothing has been changed" in m for m in logged)
    assert snapshot(game) == before
    assert not backup.exists(game)


# --- the sea, failures ----------------------------------------------------------

def test_maps_that_cannot_be_read_leave_a_zero_sea(pristine_game, payload,
                                                   loader_only):
    game = pristine_game
    shutil.rmtree(game / "Data" / "Scenario", ignore_errors=True)
    logged = []
    assert install(game, payload, log=logged.append) is True
    data = (game / "BeachLifeRemaster.blp").read_bytes()
    assert slot(data) == bytes(blp.SEA_TABLE + blp.SEA_KEYS)
    assert any("WARNING: cannot read the maps" in m for m in logged)
    assert any("edge fallback" in m for m in logged)


def test_a_failure_in_a_later_step_rolls_back(pristine_game, payload,
                                              loader_only):
    game = pristine_game
    before = snapshot(game)
    library = (game / "ijl15.dll").read_bytes()

    def boom():
        assert (game / "ijl15_game.dll").is_file()     # the loader was in
        raise RuntimeError("step exploded")
    loader_only.append(steps.Step("a later step", boom))
    assert install(game, payload) is False
    assert snapshot(game) == before
    assert (game / "ijl15.dll").read_bytes() == library
    assert manifest.read(game) is None


# --- the step on its own ----------------------------------------------------------

def loader_step(game, payload, options=None, log=quiet):
    return steps._loader_installer(game, payload, options or steps.Options(), log)


def small_game(tmp_path, library=b"the game's JPEG library"):
    game = tmp_path / "game"
    game.mkdir()
    (game / "ijl15.dll").write_bytes(library)
    return game


def test_the_step_never_renames_the_loader(tmp_path, payload):
    """With ijl15_game.dll present, ijl15.dll is the loader (or the library
    put back by hand): it is replaced, never renamed (Review Focus 1)."""
    game = small_game(tmp_path)
    loader_step(game, payload)()
    assert (game / "ijl15_game.dll").read_bytes() == b"the game's JPEG library"
    loader_step(game, payload)()
    assert (game / "ijl15_game.dll").read_bytes() == b"the game's JPEG library"
    assert (game / "ijl15.dll").read_bytes() == \
        (LOADER_ASSETS / "ijl15.dll").read_bytes()


def test_the_step_refuses_a_loader_whose_library_is_gone(tmp_path, payload):
    """ijl15.dll is a loader and ijl15_game.dll is missing: renaming it would
    leave the game with no JPEG library. Nothing is changed."""
    game = small_game(tmp_path, (LOADER_ASSETS / "ijl15.dll").read_bytes())
    before = snapshot(game)
    with pytest.raises(Exception, match="ijl15_game.dll"):
        loader_step(game, payload)()
    assert snapshot(game) == before


def test_the_step_needs_the_game_library(tmp_path, payload):
    game = tmp_path / "game"
    game.mkdir()
    with pytest.raises(FileNotFoundError, match="ijl15.dll"):
        loader_step(game, payload)()
    assert list(game.iterdir()) == []


def test_the_step_refuses_a_damaged_shipped_patch_file(tmp_path, payload):
    game = small_game(tmp_path)
    bad = tmp_path / "bad-payload"
    shutil.copytree(payload, bad)
    p = bad / "loader" / blp.variant_name(True, True)
    p.write_bytes(p.read_bytes()[:-1])
    before = snapshot(game)
    with pytest.raises(blp.BlpError):
        loader_step(game, bad)()
    assert snapshot(game) == before


def test_the_patch_file_is_written_atomically(tmp_path, payload, monkeypatch):
    """Through a temporary file in the game folder and os.replace (Review
    Focus 5): a failed write leaves the old file whole and no temporary. It
    is written first, so the library is not renamed yet either."""
    game = small_game(tmp_path)
    (game / "BeachLifeRemaster.blp").write_bytes(b"the old file")
    real = os.replace
    seen = []

    def replace(src, dst):
        seen.append((Path(src), Path(dst)))
        if Path(dst).name == "BeachLifeRemaster.blp":
            raise OSError("disk full")
        return real(src, dst)
    monkeypatch.setattr(steps.os, "replace", replace)
    with pytest.raises(OSError, match="disk full"):
        loader_step(game, payload)()
    src, dst = seen[-1]
    assert dst == game / "BeachLifeRemaster.blp" and src.parent == game
    assert (game / "BeachLifeRemaster.blp").read_bytes() == b"the old file"
    assert sorted(p.name for p in game.iterdir()) == \
        ["BeachLifeRemaster.blp", "ijl15.dll"]
    assert (game / "ijl15.dll").read_bytes() == b"the game's JPEG library"


def _held(winerror):
    err = PermissionError(13, "held by a scanner")
    err.winerror = winerror
    return err


@pytest.mark.parametrize("winerror", [5, 32])
def test_a_replace_held_by_a_scanner_is_tried_again(tmp_path, payload, monkeypatch,
                                                    winerror):
    """An on-access scanner holding a file just written refuses the rename
    for a moment (access denied, sharing violation): each of the step's
    renames is tried again, as scripts/fs_retry.py does."""
    game = small_game(tmp_path)
    real = os.replace
    refused = {}

    def replace(src, dst):
        name = Path(dst).name
        if refused.get(name, 0) < 2:
            refused[name] = refused.get(name, 0) + 1
            raise _held(winerror)
        return real(src, dst)
    monkeypatch.setattr(steps.os, "replace", replace)
    monkeypatch.setattr(steps, "REPLACE_DELAY", 0)
    loader_step(game, payload)()
    assert refused == {"BeachLifeRemaster.blp": 2, "ijl15_game.dll": 2, "ijl15.dll": 2}
    assert (game / "ijl15_game.dll").read_bytes() == b"the game's JPEG library"
    assert (game / "ijl15.dll").read_bytes() == \
        (LOADER_ASSETS / "ijl15.dll").read_bytes()
    assert [p.name for p in game.iterdir() if p.name.endswith(".tmp")] == []


def test_a_replace_held_for_good_fails_after_the_last_try(tmp_path, payload,
                                                          monkeypatch):
    game = small_game(tmp_path)
    tries = []

    def replace(src, dst):
        tries.append(dst)
        raise _held(32)
    monkeypatch.setattr(steps.os, "replace", replace)
    monkeypatch.setattr(steps, "REPLACE_DELAY", 0)
    with pytest.raises(PermissionError):
        loader_step(game, payload)()
    assert len(tries) == steps.REPLACE_TRIES
    assert sorted(p.name for p in game.iterdir()) == ["ijl15.dll"]


def test_the_step_removes_temporary_files_a_killed_run_left(tmp_path, payload):
    """A run killed between writing a temporary file and renaming it leaves
    `.ijl15-*.tmp` or `.BeachLifeRemaster-*.tmp`; the next run removes them,
    and nothing else."""
    game = small_game(tmp_path)
    for name in (".ijl15-k2j3.tmp", ".BeachLifeRemaster-x9q1.tmp", "other.tmp",
                 ".ijl15-k2j3.txt"):
        (game / name).write_bytes(b"left over")
    loader_step(game, payload)()
    assert sorted(p.name for p in game.iterdir()) == [
        ".ijl15-k2j3.txt", "BeachLifeRemaster.blp", "ijl15.dll", "ijl15_game.dll",
        "other.tmp"]


def test_a_sea_tool_that_will_not_load_leaves_a_zero_sea(tmp_path, payload,
                                                         monkeypatch):
    game = small_game(tmp_path)

    def broken(name, scripts_dir):
        raise ImportError("no numpy")
    monkeypatch.setattr(runner, "load_tool", broken)
    logged = []
    loader_step(game, payload, log=logged.append)()
    assert slot((game / "BeachLifeRemaster.blp").read_bytes()) == \
        bytes(blp.SEA_TABLE + blp.SEA_KEYS)
    assert any("ImportError: no numpy" in m for m in logged)


# --- the exe step ------------------------------------------------------------------

@pytest.fixture
def pristine_bytes():
    from paths import PRISTINE_EXE
    if not PRISTINE_EXE.is_file():
        pytest.skip("no pristine exe")
    return PRISTINE_EXE.read_bytes()


@pytest.mark.parametrize("name", ["BeachLife-backup.exe", "BeachLife-old.exe"])
def test_the_exe_step_puts_the_original_back(tmp_path, pristine_bytes, name):
    game = tmp_path / "game"
    game.mkdir()
    (game / "BeachLife.exe").write_bytes(b"a patched exe")
    (game / name).write_bytes(pristine_bytes)
    steps._exe_restorer(game)()
    assert (game / "BeachLife.exe").read_bytes() == pristine_bytes
    assert (game / name).read_bytes() == pristine_bytes


def test_the_exe_step_leaves_an_original_exe_alone(tmp_path, pristine_bytes):
    game = tmp_path / "game"
    game.mkdir()
    (game / "BeachLife.exe").write_bytes(pristine_bytes)
    (game / "BeachLife-backup.exe").write_bytes(b"not the original")
    steps._exe_restorer(game)()
    assert (game / "BeachLife.exe").read_bytes() == pristine_bytes


def test_the_exe_step_never_copies_a_backup_that_is_not_the_original(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    (game / "BeachLife.exe").write_bytes(b"a patched exe")
    (game / "BeachLife-backup.exe").write_bytes(b"something else")
    steps._exe_restorer(game)()
    assert (game / "BeachLife.exe").read_bytes() == b"a patched exe"


# --- preflight ---------------------------------------------------------------------

def test_preflight_calls_a_loader_install_a_reinstall(pristine_game, payload,
                                                      loader_only):
    game = pristine_game
    assert preflight.check(game, steps.ble_dir(payload)).state \
        is preflight.State.FRESH
    assert install(game, payload) is True
    r = preflight.check(game, steps.ble_dir(payload))
    assert r.state is preflight.State.REINSTALL and r.ok
    assert r.messages[0] == REINSTALL_MESSAGE
    assert Path(r.source_exe).name == "BeachLife.exe"
    assert r.md5 == PRISTINE_MD5


def test_a_pristine_exe_without_a_manifest_is_still_fresh(pristine_game, payload):
    game = pristine_game
    (game / ".remaster" / "backup").mkdir(parents=True)
    assert preflight.check(game, steps.ble_dir(payload)).state \
        is preflight.State.FRESH


# --- the manifest, the payload ---------------------------------------------------------

def test_the_manifest_has_a_loader_field_that_older_ones_lack(tmp_path):
    path = manifest.path_for(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": "1.4", "installed_at": "x",
                                "source_md5": "y"}), encoding="utf-8")
    assert manifest.read(tmp_path).loader == ""
    m = manifest.Manifest(version="1.5", installed_at="x", source_md5="y",
                          loader="ab" * 32)
    manifest.write(tmp_path, m)
    assert manifest.read(tmp_path) == m


def test_one_set_of_names_for_the_loaders_files():
    """backup's names mean the same everywhere: GAME_LIBRARY the game's own
    ijl15.dll, RENAMED_LIBRARY ijl15_game.dll, PATCH_FILE the patch file;
    launch.py spells none of them out."""
    import inspect
    from installer import launch
    assert (backup.GAME_LIBRARY, backup.RENAMED_LIBRARY, backup.PATCH_FILE) == (
        "ijl15.dll", "ijl15_game.dll", "BeachLifeRemaster.blp")
    assert (steps.GAME_LIBRARY, steps.RENAMED_LIBRARY, steps.PATCH_FILE) == (
        backup.GAME_LIBRARY, backup.RENAMED_LIBRARY, backup.PATCH_FILE)
    source = inspect.getsource(launch)
    for literal in ("ijl15.dll", "ijl15_game.dll", "BeachLifeRemaster.blp"):
        assert f'"{literal}"' not in source, literal


def test_the_payload_carries_the_loader_and_its_record():
    import sys
    sys.path.insert(0, str(ROOT / "tools"))
    import build_payload
    assert "ijl15.dll" in build_payload.LOADER_FILES
    assert "LOADER.json" in build_payload.LOADER_FILES
    assert "PATCH.json" in build_payload.LOADER_FILES
    for c in (False, True):
        for k in (False, True):
            assert blp.variant_name(c, k) in build_payload.LOADER_FILES


# --- the development folder: build_patch_file.py --dev-install -----------------------

DEV_BACKUP = Path("modding") / "render_ab" / "BeachLife-abi8-disk.exe"
INSTALL_FOUR = ("BeachLife.exe", "ijl15.dll", "ijl15_game.dll", "BeachLifeRemaster.blp")


def build_patch_file():
    import sys
    sys.path.insert(0, str(ROOT / "tools"))
    import build_patch_file as bpf
    return bpf


def small_game_with_maps(folder: Path, exe: bytes) -> Path:
    """A folder with what the loader's install reads and the report-mode run
    needs: the exe, Mss32.dll, the game's JPEG library and the twelve maps."""
    import loader_lib
    from paths import GAME_ROOT
    loader_lib.need_game()
    folder.mkdir(parents=True)
    (folder / "BeachLife.exe").write_bytes(exe)
    (folder / "Mss32.dll").write_bytes((GAME_ROOT / "Mss32.dll").read_bytes())
    (folder / "ijl15.dll").write_bytes(loader_lib.game_library().read_bytes())
    for biz in sorted((GAME_ROOT / "Data" / "Scenario").glob("Scenario*/scenario*.biz")):
        dst = folder / "Data" / "Scenario" / biz.parent.name / biz.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(biz, dst)
    return folder


def dev_folder(tmp_path) -> Path:
    """The development folder as it was before the loader: the on-disk build
    (a stand-in: any exe that is not the original) and the pristine
    BeachLife-backup.exe beside it."""
    from paths import PRISTINE_EXE
    pristine = PRISTINE_EXE.read_bytes() if PRISTINE_EXE.is_file() else b""
    game = small_game_with_maps(tmp_path / "dev", pristine + b"the on-disk build")
    (game / "BeachLife-backup.exe").write_bytes(pristine)
    return game


def test_dev_install_equals_an_install(tmp_path, payload):
    """The four files equal what the launcher's own steps install with the
    default options (cursors and controls on); the exe it replaced is kept
    in modding/render_ab; and the folder starts in report mode, applied."""
    bpf = build_patch_file()
    game = dev_folder(tmp_path)
    disk_build = (game / "BeachLife.exe").read_bytes()
    assert bpf.dev_install(game, log=quiet) == 0

    from paths import PRISTINE_EXE
    other = small_game_with_maps(tmp_path / "installed", PRISTINE_EXE.read_bytes())
    steps._exe_restorer(other)()
    steps._loader_installer(other, payload, steps.Options(), quiet)()
    for name in INSTALL_FOUR:
        assert (game / name).read_bytes() == (other / name).read_bytes(), name
    assert (game / DEV_BACKUP).read_bytes() == disk_build
    assert md5(game / "BeachLife-backup.exe") == PRISTINE_MD5
    assert [p.name for p in game.iterdir() if p.name.endswith(".tmp")] == []

    r = report_mode(game)
    assert r.get("status") == "1", r


def test_dev_install_twice_changes_nothing(tmp_path, payload):
    """A second run (Gate B puts the loader back with it) never renames the
    loader and keeps the first backup of the on-disk build."""
    bpf = build_patch_file()
    game = dev_folder(tmp_path)
    library = (game / "ijl15.dll").read_bytes()
    assert bpf.dev_install(game, log=quiet) == 0
    first = snapshot(game)
    (game / "ijl15.dll").unlink()                     # Gate B's "loader deleted"
    assert bpf.dev_install(game, log=quiet) == 0
    assert snapshot(game) == first
    assert (game / "ijl15_game.dll").read_bytes() == library


@pytest.mark.parametrize("why", ["running", "backup-taken", "no-pristine",
                                 "library-gone"])
def test_dev_install_refuses_and_changes_nothing(tmp_path, payload, monkeypatch, why):
    bpf = build_patch_file()
    game = dev_folder(tmp_path)
    if why == "running":
        from installer import platforms
        monkeypatch.setattr(platforms.current(), "game_running", lambda g: True)
    elif why == "backup-taken":
        (game / DEV_BACKUP).parent.mkdir(parents=True)
        (game / DEV_BACKUP).write_bytes(b"another build")
    elif why == "no-pristine":
        (game / "BeachLife-backup.exe").write_bytes(b"not the original")
    else:
        (game / "ijl15.dll").write_bytes((LOADER_ASSETS / "ijl15.dll").read_bytes())
    before = snapshot(game)
    logged = []
    assert bpf.dev_install(game, log=logged.append) == 1
    assert snapshot(game) == before
    assert any("nothing was changed" in m.lower() for m in logged), logged


def test_dev_install_refuses_a_running_game_named_by_a_relative_path(
        tmp_path, payload, monkeypatch):
    """The documented command is `--dev-install ..`: the real path check,
    given a process list that runs the folder's exe by its absolute path,
    must still see the game. Nothing changes."""
    import sys
    from installer import platforms
    bpf = build_patch_file()
    game = dev_folder(tmp_path)
    exe = str(game.resolve() / "BeachLife.exe")
    if sys.platform == "win32":
        fake = [exe]
    else:
        fake = [(str(game.resolve()), f"wine\0{exe}\0")]
    plat = platforms.current()
    real = plat.game_running
    monkeypatch.setattr(plat, "game_running",
                        lambda g, processes=None: real(g, processes=lambda: fake))
    (game / "sub").mkdir()
    monkeypatch.chdir(game / "sub")
    before = snapshot(game)
    logged = []
    assert bpf.dev_install("..", log=logged.append) == 1
    assert snapshot(game) == before
    assert any("running" in m and "nothing was changed" in m for m in logged), logged
    assert bpf.main(["--dev-install", ".."]) == 1
    assert snapshot(game) == before


def test_dev_install_refuses_a_stale_loader_dll(tmp_path, payload, monkeypatch):
    """LOADER.json as build_payload.require_fresh_loader reads it: a loader
    DLL that does not match its record is not installed."""
    import sys
    sys.path.insert(0, str(ROOT / "tools"))
    import build_render_dll as brd
    bpf = build_patch_file()
    stale = tmp_path / "loader"
    shutil.copytree(LOADER_ASSETS, stale)
    rec = json.loads((stale / "LOADER.json").read_text())
    rec["dll_sha256"] = "0" * 64
    (stale / "LOADER.json").write_text(json.dumps(rec))
    monkeypatch.setattr(brd, "LOADER_ASSETS", stale)
    monkeypatch.setattr(brd, "LOADER_JSON", stale / "LOADER.json")
    game = dev_folder(tmp_path)
    before = snapshot(game)
    logged = []
    assert bpf.dev_install(game, log=logged.append) == 1
    assert snapshot(game) == before
    assert any(m.startswith("refused:") and "ijl15.dll" in m and
               "nothing was changed" in m for m in logged), logged


@pytest.mark.parametrize("fails", ["BeachLife-abi8-disk.exe", "BeachLife.exe"])
def test_dev_install_write_failure_is_refused_and_leaves_whole_files(
        tmp_path, payload, monkeypatch, fails):
    """A write that fails in the write phase (here the rename of the kept
    copy or of the exe) is a `refused:` line, not a traceback; each file is
    either the old one or the new one, whole, and no temporary is left. A
    second run then finishes the switch."""
    bpf = build_patch_file()
    game = dev_folder(tmp_path)
    disk_build = (game / "BeachLife.exe").read_bytes()
    real = os.replace

    def replace(src, dst):
        if Path(dst).name == fails:
            raise OSError("disk full")
        return real(src, dst)
    monkeypatch.setattr(steps.os, "replace", replace)
    logged = []
    assert bpf.dev_install(game, log=logged.append) == 1
    assert any(m.startswith("refused:") and "disk full" in m for m in logged), logged
    assert (game / "BeachLife.exe").read_bytes() == disk_build
    kept = game / DEV_BACKUP
    assert not kept.exists() or kept.read_bytes() == disk_build
    assert [p for p in game.rglob("*.tmp")] == []

    monkeypatch.setattr(steps.os, "replace", real)
    assert bpf.dev_install(game, log=quiet) == 0
    assert md5(game / "BeachLife.exe") == PRISTINE_MD5
    assert (game / DEV_BACKUP).read_bytes() == disk_build


def test_dev_install_from_the_command_line(tmp_path, payload):
    bpf = build_patch_file()
    game = dev_folder(tmp_path)
    assert bpf.main(["--dev-install", str(game)]) == 0
    assert md5(game / "BeachLife.exe") == PRISTINE_MD5
    assert backup.is_a_loader((game / "ijl15.dll").read_bytes())


def test_the_payload_build_refuses_a_stale_loader_dll(tmp_path, monkeypatch):
    """require_fresh_loader covers both records: PATCH.json and LOADER.json."""
    import sys
    sys.path.insert(0, str(ROOT / "tools"))
    import build_payload
    import build_render_dll as brd
    stale = tmp_path / "loader"
    shutil.copytree(LOADER_ASSETS, stale)
    rec = json.loads((stale / "LOADER.json").read_text())
    rec["dll_sha256"] = "0" * 64
    (stale / "LOADER.json").write_text(json.dumps(rec))
    monkeypatch.setattr(brd, "LOADER_ASSETS", stale)
    monkeypatch.setattr(brd, "LOADER_JSON", stale / "LOADER.json")
    with pytest.raises(SystemExit) as exc:
        build_payload.require_fresh_loader()
    assert exc.value.code not in (0, None)
