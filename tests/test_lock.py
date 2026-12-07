"""lock: one holder per lock file; a dead holder's lock is taken over."""
import errno
import json
import os
import subprocess
import sys

import pytest

from installer import lock


def test_a_second_holder_is_refused(tmp_path):
    path = tmp_path / "x" / "lock"
    with lock.hold(path, "install"):
        with pytest.raises(lock.Busy) as caught:
            with lock.hold(path, "restore"):
                pytest.fail("the second holder got in")
        assert str(caught.value) == "install"
        assert lock.held(path)
    assert not lock.held(path)


def test_the_lock_is_removed_on_exit_and_on_an_exception(tmp_path):
    path = tmp_path / "lock"
    with lock.hold(path, "a"):
        assert path.is_file()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["what"] == "a" and isinstance(data["pid"], int)
        assert data["started"]
    assert not path.exists()
    with pytest.raises(RuntimeError):
        with lock.hold(path, "b"):
            raise RuntimeError("boom")
    assert not path.exists()
    with lock.hold(path, "c"):          # and it can be taken again
        pass


def test_a_lock_from_another_process_blocks(tmp_path):
    path = tmp_path / "lock"
    code = ("import sys; from installer import lock\n"
            "with lock.hold(sys.argv[1], 'other'):\n"
            "    print('ready', flush=True); sys.stdin.readline()\n")
    import os
    env = dict(os.environ)
    root = str(__import__("pathlib").Path(lock.__file__).resolve().parents[1])
    env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.Popen([sys.executable, "-c", code, str(path)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True, env=env)
    try:
        assert proc.stdout.readline().strip() == "ready"
        assert lock.held(path)
        with pytest.raises(lock.Busy) as caught:
            with lock.hold(path, "mine"):
                pytest.fail("got in")
        assert str(caught.value) == "other"
    finally:
        proc.communicate("\n", timeout=30)
    assert not lock.held(path)
    with lock.hold(path, "mine"):
        pass


@pytest.mark.parametrize("junk", ["", "not json", "[1, 2]", '{"pid": "x"}'])
def test_an_unlocked_file_with_any_content_is_simply_taken(tmp_path, junk):
    path = tmp_path / "lock"
    path.write_text(junk, encoding="utf-8")
    assert not lock.held(path)
    with lock.hold(path, "new"):
        assert lock.held(path)


def _child(path):
    import os
    import pathlib
    env = dict(os.environ)
    root = str(pathlib.Path(lock.__file__).resolve().parents[1])
    env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
    code = ("import sys; from installer import lock\n"
            "with lock.hold(sys.argv[1], 'other'):\n"
            "    print('ready', flush=True); sys.stdin.readline()\n")
    proc = subprocess.Popen([sys.executable, "-c", code, str(path)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True, env=env)
    assert proc.stdout.readline().strip() == "ready"
    return proc


def test_a_killed_holder_frees_the_lock_at_once(tmp_path):
    path = tmp_path / "lock"
    proc = _child(path)
    try:
        assert lock.held(path)
    finally:
        proc.kill()
        proc.wait()
    assert not lock.held(path)
    with lock.hold(path, "mine"):
        pass


def test_the_record_is_readable_while_locked(tmp_path):
    path = tmp_path / "lock"
    with lock.hold(path, "installing"):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["what"] == "installing" and data["pid"]
        with pytest.raises(lock.Busy) as caught:
            with lock.hold(path, "x"):
                pass
        assert str(caught.value) == "installing"


def test_a_release_does_not_remove_a_later_holders_lock(tmp_path):
    path = tmp_path / "lock"
    with lock.hold(path, "a"):
        pass
    with lock.hold(path, "b"):
        assert path.is_file() and lock.held(path)


def test_a_folder_removed_under_the_waiter_is_made_again(tmp_path):
    path = tmp_path / "x" / "lock"
    with lock.hold(path, "a"):
        pass
    assert not path.parent.exists()      # made for the lock, gone with it
    with lock.hold(path, "b"):
        assert lock.held(path)


def test_the_folders_made_for_the_lock_go_with_it_when_empty(tmp_path):
    """I6: the ancestors that did not exist before `hold` are removed on
    release, deepest first, when still empty; nothing that was there."""
    (tmp_path / "kept").mkdir()
    with lock.hold(tmp_path / "kept" / "a" / "b" / "lock", "x"):
        assert (tmp_path / "kept" / "a" / "b").is_dir()
    assert not (tmp_path / "kept" / "a").exists()
    assert (tmp_path / "kept").is_dir()          # it was there before
    with pytest.raises(RuntimeError):
        with lock.hold(tmp_path / "kept" / "c" / "lock", "x"):
            raise RuntimeError("boom")
    assert not (tmp_path / "kept" / "c").exists()


def test_a_folder_filled_while_held_stays(tmp_path):
    with lock.hold(tmp_path / "a" / "b" / "lock", "x"):
        (tmp_path / "a" / "game.txt").write_text("x")
    assert not (tmp_path / "a" / "b").exists()   # empty: it goes
    assert (tmp_path / "a" / "game.txt").is_file()


def test_a_refused_holder_removes_nothing(tmp_path):
    path = tmp_path / "a" / "lock"
    with lock.hold(path, "x"):
        with pytest.raises(lock.Busy):
            with lock.hold(path, "y"):
                pass
        assert path.is_file()


def _locking_fails(monkeypatch, err):
    """The OS lock call fails with `err` (msvcrt on Windows, flock else)."""
    def fail(*a, **k):
        raise OSError(err, os.strerror(err))
    if os.name == "nt":
        import msvcrt
        monkeypatch.setattr(msvcrt, "locking", fail)
    else:
        import fcntl
        monkeypatch.setattr(fcntl, "flock", fail)


@pytest.mark.parametrize("err", sorted({errno.EWOULDBLOCK, errno.EAGAIN,
                                        errno.EACCES}))
def test_a_lock_violation_is_busy(tmp_path, monkeypatch, err):
    _locking_fails(monkeypatch, err)
    with pytest.raises(lock.Busy):
        with lock.hold(tmp_path / "a" / "lock", "x"):
            pass
    assert lock.held(tmp_path / "a" / "lock")


def test_any_other_lock_error_is_raised_not_busy(tmp_path, monkeypatch):
    """M6: every OSError was taken for "held"."""
    _locking_fails(monkeypatch, errno.EIO)
    with pytest.raises(OSError) as caught:
        with lock.hold(tmp_path / "a" / "lock", "x"):
            pass
    assert not isinstance(caught.value, lock.Busy)
    assert caught.value.errno == errno.EIO
    assert not (tmp_path / "a").exists()
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "lock").write_text("")
    assert lock.held(tmp_path / "b" / "lock") is False   # cannot tell: not held


def test_the_runner_runs_without_a_lock_it_cannot_take(tmp_path, monkeypatch):
    from installer import runner
    _locking_fails(monkeypatch, errno.EIO)
    ran, refused = [], []
    assert runner._locked(tmp_path / "lock", "x", refused.append,
                          lambda m: None, lambda: ran.append(1) or True)
    assert ran == [1] and refused == []
