"""The seam the final review found faked on both sides (I1-I3): what the
window shows comes from `launcher_state.classify` and `check_run` over the
REAL `preflight`, on real fixture folders, and a run the runner refuses is
shown as refused, not failed.

Only the lowest-level probes are replaced: `preflight.writable` (the one
write probe; a folder cannot be made unwritable the same way on every test
runner) and the platform's `game_running` (the process list). Everything
between them and the dock is the product's own code.
"""
import hashlib
import types

import pytest

from installer import launcher_state as ls
from installer import manifest, platforms, preflight, runner, steps

from test_preflight import REAL_PRISTINE, make_game_dir
from test_runner import make_installable, make_payload, quiet

pytestmark = pytest.mark.skipif(
    not REAL_PRISTINE.is_file(),
    reason=f"no {REAL_PRISTINE.name} to build fixtures from")

UNWRITABLE = "This folder cannot be written to"
ORIGINAL_LINE = "Beach Life v1.1, original and unmodified."
# The runs that write the game folder.
WRITES = ("install", "repair", "update", "uninstall", "apply",
          "apply-reinstall")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The real platform, with its process list and data folder replaced;
    `deny()` makes every folder unwritable to the write probe."""
    plat = platforms.current()
    w = types.SimpleNamespace(running=False, plat=plat, tmp=tmp_path)
    monkeypatch.setattr(plat, "game_running",
                        lambda g, processes=None: w.running)
    monkeypatch.setattr(plat, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(plat, "find_game", lambda: None)
    w.deny = lambda: monkeypatch.setattr(preflight, "writable",
                                         lambda folder: False)
    w.monkeypatch = monkeypatch
    return w


def elevate_action(refused_action):
    """What an unwritable folder offers on this system."""
    return ("restart-elevated" if platforms.current().can_elevate()
            else refused_action)


def remastered(w, version=None):
    """A real install (the plan emptied) into a fixture folder: backup,
    pristine copy, manifest."""
    w.monkeypatch.setattr(steps, "build", lambda *a, **k: [])
    game = make_installable(w.tmp)
    w.payload = make_payload(w.tmp)
    assert runner.install(game, w.payload, steps.Options(), quiet,
                          lambda *a: None)
    # the emptied plan puts no loader in: stand in the files the record names
    (game / "ijl15.dll").write_bytes(b"loader")
    (game / "ijl15_game.dll").write_bytes(b"jpeg")
    (game / "BeachLifeRemaster.blp").write_bytes(b"patch")
    made = manifest.read(game)
    made.loader = hashlib.sha256(b"loader").hexdigest()
    if version is not None:
        made.version = version
    manifest.write(game, made)
    return game


# --- classify over the real preflight --------------------------------------------

def test_a_fresh_folder_is_original(world, tmp_path):
    game = make_game_dir(tmp_path, REAL_PRISTINE.read_bytes())
    v = ls.classify(game)
    assert (v.kind, v.title, v.action) == (ls.Kind.ORIGINAL,
                                           "Not remastered yet",
                                           "install-remaster")
    assert v.report.reason == ORIGINAL_LINE


def test_an_unwritable_original_says_why(world, tmp_path):
    """I1: the dock's title is the refusal, not "original and unmodified"
    (which preflight puts first)."""
    game = make_game_dir(tmp_path, REAL_PRISTINE.read_bytes())
    world.deny()
    v = ls.classify(game)
    assert v.kind is ls.Kind.REFUSED
    assert v.report.messages[0] == ORIGINAL_LINE     # the real order
    assert v.title.startswith(UNWRITABLE)
    assert ORIGINAL_LINE not in v.title
    assert v.action == elevate_action("choose-folder")


def test_an_unwritable_folder_after_an_uninstall_says_why(world, tmp_path):
    """The other first line preflight puts ahead of the refusal: "Found
    BeachLife-backup.exe from a previous install. ..."."""
    game = make_game_dir(tmp_path, REAL_PRISTINE.read_bytes())
    (game / "BeachLife-backup.exe").write_bytes(REAL_PRISTINE.read_bytes())
    world.deny()
    v = ls.classify(game)
    assert v.report.messages[0].startswith("Found BeachLife-backup.exe")
    assert v.title.startswith(UNWRITABLE)


def test_a_remastered_unwritable_folder_still_plays(world):
    game = remastered(world)
    world.deny()
    v = ls.classify(game)
    assert v.kind in (ls.Kind.READY, ls.Kind.BLOCKED)   # Linux: no display
    if platforms.current().NAME == "windows":
        assert (v.kind, v.action) == (ls.Kind.READY, "play")


@pytest.mark.parametrize("kind", WRITES)
def test_every_run_on_an_unwritable_remaster_is_refused_first(world, kind):
    """I2: Repair, Update, Uninstall (and Apply) find the folder unwritable
    before they start, and offer the restart where there is one."""
    game = remastered(world)
    world.deny()
    r = ls.check_run(kind, game)
    assert (r.code, r.title) == ("unwritable",
                                 "This folder cannot be written to.")
    assert r.action == elevate_action("none")


def test_a_failed_update_leaves_an_installable_original(world, monkeypatch):
    game = remastered(world, version="1.1")
    assert ls.classify(game).kind is ls.Kind.OUTDATED

    def boom():
        raise RuntimeError("step exploded")
    monkeypatch.setattr(steps, "build",
                        lambda *a, **k: [steps.Step("bad", boom)])
    assert runner.install(game, world.payload, steps.Options(),
                          quiet, lambda *a: None) is False
    v = ls.classify(game)
    assert (v.kind, v.title) == (ls.Kind.ORIGINAL, "Not remastered yet")
    # The rollback leaves the original exe and no manifest (and an install
    # made with the loader keeps no BeachLife-backup.exe), so preflight sees
    # an original game; the backup is still there and the next install
    # restores from it first.
    assert v.report.state is preflight.State.FRESH and v.report.ok
    assert ls.check_run("install", game) is None


def test_a_running_game_refuses_before_and_in_the_runner(world):
    """I3: the pre-check says "Close the game first"; when the game starts
    after it, the runner's own refusal says the same, nothing changed."""
    game = remastered(world)
    world.running = True
    assert ls.check_run("repair", game).title == "Close the game first"
    got = []
    assert runner.install(game, world.payload, steps.Options(),
                          quiet, lambda *a: None,
                          on_refused=got.append) is False
    note = ls.explain(got[0])
    assert (note.code, note.title, note.action) == (
        "running", "Close the game first", "none")
    assert manifest.read(game) is not None             # still the remaster
