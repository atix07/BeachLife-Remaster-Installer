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


def _dead_pid():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_a_lock_whose_pid_is_gone_is_taken_over(tmp_path):
    path = tmp_path / "lock"
    path.write_text(json.dumps({"pid": _dead_pid(), "what": "old",
                                "started": "x"}), encoding="utf-8")
    assert not lock.held(path)
    with lock.hold(path, "new"):
        assert json.loads(path.read_text(encoding="utf-8"))["what"] == "new"
    assert not path.exists()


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


@pytest.mark.parametrize("junk", ["", "not json", "[1, 2]", '{"pid": "x"}',
                                  '{"pid": -4}', '{"what": "no pid"}'])
def test_a_lock_file_with_garbage_is_taken_over(tmp_path, junk):
    path = tmp_path / "lock"
    path.write_text(junk, encoding="utf-8")
    assert not lock.held(path)
    with lock.hold(path, "new"):
        assert lock.held(path)


def test_pid_alive_knows_itself_and_a_finished_process():
    import os
    assert lock.pid_alive(os.getpid())
    assert not lock.pid_alive(_dead_pid())
    assert not lock.pid_alive(0)
