"""A reinstall keeps the player's settings, a failed one is honest, and
nothing runs while the game does.

Everything is faked (preflight, the platform, the plan), so these run
without the game and on Linux.
"""
import types

import pytest

from installer import backup, manifest, preflight, runner, steps

ORIGINAL = b"[Sound]\r\nMusic=10\r\n[Video]\r\nResWidth=800\r\nResHeight=600\r\n"
PLAYERS = (b"[Sound]\r\nMusic=3\r\n[Video]\r\nResWidth=1920\r\n"
           b"ResHeight=1080\r\n")


def quiet(_msg):
    pass


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A game folder, a fake platform and a fake preflight."""
    game = tmp_path / "game"
    game.mkdir()
    (game / "BeachLife.exe").write_bytes(b"exe")
    (game / "BeachLife.ini").write_bytes(ORIGINAL)
    w = types.SimpleNamespace(game=game, running=False, vs=None,
                              payload=tmp_path / "payload", seen=[])
    w.payload.mkdir()

    def live_ini(game_dir):
        ini = game / "BeachLife.ini"
        return (w.vs, w.vs) if w.vs is not None else (ini, None)

    plat = types.SimpleNamespace(
        tool_fonts_dir=lambda payload: None,
        unwritable_advice=lambda: "",
        game_running=lambda game_dir: w.running,
        live_ini=live_ini)
    monkeypatch.setattr(runner.platforms, "current", lambda: plat)
    monkeypatch.setattr(runner.preflight, "check", lambda g, b: preflight.Report(
        state=preflight.State.FRESH, game_dir=str(g), md5="m", edition="English"))
    monkeypatch.setattr(runner, "_clear_radar_cache", lambda *a: None)
    monkeypatch.setattr(runner.steps, "ble_dir", lambda p: p)

    def build(game_dir, payload, options, **kw):
        def config():
            w.seen.append((game / "BeachLife.ini").read_bytes())
            steps.set_resolution(game / "BeachLife.ini", options.resolution)
        return [steps.Step("config", config)]
    monkeypatch.setattr(steps, "build", build)
    return w


def go(w, **opts):
    return runner.install(w.game, w.payload, steps.Options(**opts), quiet,
                          lambda *a: None)


def first_install(w):
    assert go(w, resolution="1920x1080")
    (w.game / "BeachLife.ini").write_bytes(PLAYERS)


def test_reinstall_carries_the_players_ini(world):
    first_install(world)
    (world.game / "BeachLifeRender.ini").write_bytes(b"[Render]\r\nThreads=3\r\n")

    assert go(world, resolution="2560x1440")

    ini = (world.game / "BeachLife.ini").read_bytes()
    assert b"Music=3" in ini and b"ResWidth=2560" in ini
    assert (world.game / "BeachLifeRender.ini").read_bytes() == \
        b"[Render]\r\nThreads=3\r\n"
    assert not (world.game / runner.CARRY_DIR).exists()
    assert manifest.read(world.game).options["multicore"] is True


def _hold_the_carry(monkeypatch, failures):
    """`shutil.rmtree` of the carry folder fails `failures` times (a file
    in it held open, as a virus scanner does on Windows); the attempts."""
    real = runner.shutil.rmtree
    tries = []

    def rmtree(path, *a, **k):
        if str(path).replace("\\", "/").endswith(runner.CARRY_DIR):
            tries.append(path)
            if len(tries) <= failures:
                raise PermissionError(13, "held open by another program",
                                      str(path))
        return real(path, *a, **k)
    monkeypatch.setattr(runner.shutil, "rmtree", rmtree)
    monkeypatch.setattr(runner, "_CARRY_DELAY", 0)
    return tries


def test_a_carry_held_open_for_a_moment_is_still_removed(world, monkeypatch):
    """The flaky `test_reinstall_carries_the_players_ini`: the carry's removal
    used `ignore_errors`, so a file held open for a moment left it behind.
    It is retried now."""
    first_install(world)
    tries = _hold_the_carry(monkeypatch, failures=3)
    assert go(world, resolution="2560x1440")
    assert len(tries) == 4
    assert not (world.game / runner.CARRY_DIR).exists()


def test_a_carry_that_stays_held_is_logged_and_harmless(world, monkeypatch):
    first_install(world)
    tries = _hold_the_carry(monkeypatch, failures=10 ** 6)
    log = []
    assert runner.install(world.game, world.payload,
                          steps.Options(resolution="2560x1440"), log.append,
                          lambda *a: None)
    assert len(tries) == runner._CARRY_TRIES
    assert any(m.startswith("Could not remove") and "harmless" in m for m in log)
    assert log[-1] == "Done."
    assert manifest.read(world.game) is not None


def test_carry_reads_the_virtualstore_copy(world, tmp_path):
    first_install(world)
    vs = tmp_path / "vs.ini"
    vs.write_bytes(PLAYERS.replace(b"Music=3", b"Music=7"))
    world.vs = vs

    assert go(world, resolution="2560x1440")

    assert b"Music=7" in (world.game / "BeachLife.ini").read_bytes()
    assert b"ResWidth=2560" in vs.read_bytes()
    assert b"Music=7" in vs.read_bytes()


def test_failed_reinstall_removes_the_manifest_and_keeps_the_carry(
        world, monkeypatch):
    first_install(world)
    good = steps.build

    def boom(*a, **k):
        def bad():
            raise RuntimeError("step exploded")
        return [steps.Step("bad", bad)]
    monkeypatch.setattr(steps, "build", boom)

    assert go(world) is False
    assert manifest.read(world.game) is None
    # backup.create saw ORIGINAL on the first install
    assert (world.game / "BeachLife.ini").read_bytes() == ORIGINAL
    carried = world.game / runner.CARRY_DIR / "BeachLife.ini"
    assert carried.read_bytes() == PLAYERS

    monkeypatch.setattr(steps, "build", good)
    assert go(world, resolution="2560x1440")
    assert b"Music=3" in (world.game / "BeachLife.ini").read_bytes()
    assert not (world.game / runner.CARRY_DIR).exists()
    assert manifest.read(world.game) is not None


def test_fresh_install_carries_nothing(world):
    assert go(world)
    assert world.seen == [ORIGINAL]
    assert not (world.game / runner.CARRY_DIR).exists()


def listing(root):
    return sorted((str(p.relative_to(root)), p.stat().st_size)
                  for p in root.rglob("*") if p.is_file())


def test_install_and_restore_refuse_while_running(world):
    first_install(world)
    world.running = True
    before = listing(world.game)
    logged = []

    assert runner.install(world.game, world.payload, steps.Options(),
                          logged.append, lambda *a: None) is False
    assert runner.RUNNING in logged
    assert runner.restore(world.game, logged.append) is False
    assert logged.count(runner.RUNNING) == 2
    assert listing(world.game) == before


# --- refused (nothing changed) against failed (rolled back) ---------------------

def test_a_run_while_the_game_runs_is_refused_not_failed(world):
    first_install(world)
    world.running = True
    before = listing(world.game)
    got = []
    assert runner.install(world.game, world.payload, steps.Options(), quiet,
                          lambda *a: None, on_refused=got.append) is False
    assert runner.restore(world.game, quiet, on_refused=got.append) is False
    assert runner.reconfigure(world.game, world.payload, steps.Options(),
                              quiet, lambda *a: None,
                              on_refused=got.append) is False
    assert got == [runner.Refused("running", runner.RUNNING)] * 3
    assert listing(world.game) == before


@pytest.mark.parametrize("state, code", [
    (preflight.State.NOT_WRITABLE, "unwritable"),
    (preflight.State.UNKNOWN_BUILD, "refused")])
def test_a_preflight_refusal_is_refused(world, monkeypatch, state, code):
    monkeypatch.setattr(runner.preflight, "check", lambda g, b: preflight.Report(
        state=state, game_dir=str(g),
        messages=["Beach Life v1.1, original and unmodified.", "Why not."],
        refusal="Why not."))
    before = listing(world.game)
    got = []
    assert go_refused(world, got) is False
    assert got == [runner.Refused(code, "Why not.")]
    assert listing(world.game) == before


def go_refused(w, got, **opts):
    return runner.install(w.game, w.payload, steps.Options(**opts), quiet,
                          lambda *a: None, on_refused=got.append)


def test_an_unwritable_folder_found_by_the_backup_is_refused(world,
                                                             monkeypatch):
    """Preflight passed, but the first write (backup.create) is denied:
    nothing was changed, so it is a refusal."""
    def deny(game_dir, log):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(runner.backup, "create", deny)
    got = []
    assert go_refused(world, got) is False
    assert [r.code for r in got] == ["unwritable"]


def test_a_failed_step_is_a_failure_not_a_refusal(world, monkeypatch):
    first_install(world)

    def boom(*a, **k):
        def bad():
            raise RuntimeError("step exploded")
        return [steps.Step("bad", bad)]
    monkeypatch.setattr(steps, "build", boom)
    got = []
    assert go_refused(world, got) is False
    assert got == []


def test_a_half_restore_is_a_failure_not_a_refusal(world, monkeypatch):
    first_install(world)

    def half(game_dir, log):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(runner.backup, "restore", half)
    got = []
    assert runner.restore(world.game, quiet, on_refused=got.append) is False
    assert got == []


def test_nothing_to_restore_or_reconfigure_is_refused(world):
    got = []
    assert runner.restore(world.game, quiet, on_refused=got.append) is False
    assert runner.reconfigure(world.game, world.payload, steps.Options(),
                              quiet, lambda *a: None,
                              on_refused=got.append) is False
    assert [r.code for r in got] == ["refused", "refused"]


def test_manifest_remove(tmp_path):
    manifest.remove(tmp_path)                      # nothing there: fine
    manifest.write(tmp_path, manifest.Manifest("v", "t", "m"))
    manifest.remove(tmp_path)
    assert manifest.read(tmp_path) is None


# --- fix round 1 ------------------------------------------------------------

def test_a_partial_carry_with_a_manifest_is_refreshed(world):
    first_install(world)
    (world.game / "BeachLifeRender.ini").write_bytes(b"[Render]\r\nThreads=5\r\n")
    carry = world.game / runner.CARRY_DIR
    carry.mkdir(parents=True)
    (carry / "BeachLife.ini").write_bytes(b"stale")

    assert go(world, resolution="2560x1440")

    assert b"Music=3" in (world.game / "BeachLife.ini").read_bytes()
    assert (world.game / "BeachLifeRender.ini").read_bytes() == \
        b"[Render]\r\nThreads=5\r\n"


def test_a_leftover_carry_never_beats_later_edits(world, monkeypatch):
    first_install(world)
    monkeypatch.setattr(runner.shutil, "rmtree", lambda *a, **k: None)
    assert go(world)                       # the carry folder is left behind
    assert (world.game / runner.CARRY_DIR / "BeachLife.ini").is_file()
    (world.game / "BeachLife.ini").write_bytes(
        PLAYERS.replace(b"Music=3", b"Music=9"))

    assert go(world)                       # Repair

    assert b"Music=9" in (world.game / "BeachLife.ini").read_bytes()


def test_a_carry_file_whose_live_source_is_gone_is_dropped(world):
    first_install(world)
    carry = world.game / runner.CARRY_DIR
    carry.mkdir(parents=True)
    (carry / "BeachLifeRender.ini").write_bytes(b"old")
    assert go(world)
    assert not (world.game / "BeachLifeRender.ini").exists()


def test_rollback_whose_restore_raises_leaves_no_manifest(world, monkeypatch):
    first_install(world)

    def bad():
        raise RuntimeError("step exploded")
    monkeypatch.setattr(steps, "build", lambda *a, **k: [steps.Step("b", bad)])
    real = backup.restore
    calls = []

    def restore(game_dir, log):
        calls.append(1)
        if len(calls) > 1:                 # the rollback's, not the first's
            raise OSError("locked")
        real(game_dir, log)
    monkeypatch.setattr(runner.backup, "restore", restore)
    logged = []

    assert runner.install(world.game, world.payload, steps.Options(),
                          logged.append, lambda *a: None) is False
    assert manifest.read(world.game) is None
    assert any("ROLLBACK FAILED" in m for m in logged)


def test_build_raising_after_the_carry_back_rolls_back(world, monkeypatch):
    first_install(world)

    def boom(*a, **k):
        raise RuntimeError("no plan")
    monkeypatch.setattr(steps, "build", boom)

    assert go(world) is False
    assert manifest.read(world.game) is None
    assert (world.game / "BeachLife.ini").read_bytes() == ORIGINAL
    assert (world.game / runner.CARRY_DIR / "BeachLife.ini").read_bytes() == PLAYERS


def test_multicore_off_reinstall_deletes_a_carried_render_ini(world, monkeypatch):
    """Off means no renderer files beside the exe: the real remover step is
    in the plan and deletes the carried BeachLifeRender.ini."""
    first_install(world)
    (world.game / "BeachLifeRender.ini").write_bytes(b"[Render]\r\nThreads=2\r\n")
    monkeypatch.setattr(steps, "build", lambda *a, **k: [
        steps.Step("remove", steps._renderer_remover(world.game))])

    assert go(world, multicore=False)

    assert not (world.game / "BeachLifeRender.ini").exists()
    assert not (world.game / runner.CARRY_DIR).exists()
    assert manifest.read(world.game).options["multicore"] is False
