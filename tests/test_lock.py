"""lock: one holder per lock file; a dead holder's lock is taken over."""
import json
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
    path.parent.rmdir()
    with lock.hold(path, "b"):
        assert lock.held(path)
