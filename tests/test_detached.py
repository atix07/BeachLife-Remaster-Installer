"""The processes the launcher starts on Linux really are detached (M16).

`wine.start` (the game) and `platforms.linux.open_folder` (the file manager)
start their program with `start_new_session=True`: it must keep running when
the launcher that started it is closed, and must not share its session (a
terminal closing, or a Ctrl-C there, then does not reach it). The other
tests hold the call's arguments; these start the real thing, from a parent
process that exits straight away, and look at what is left.
"""
import os
import signal
import subprocess
import sys
import textwrap
import time

import pytest

from paths import ROOT

pytestmark = pytest.mark.linux_only


def _wait_for(path, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.is_file() and path.read_text().strip():
            return path.read_text().strip()
        time.sleep(0.05)
    pytest.fail(f"{path.name} was never written: the program did not start")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _launch_and_exit(code, tmp_path):
    """Run `code` in a parent Python process, which starts the program and
    exits; the parent's own session id comes back."""
    parent = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)], cwd=ROOT,
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "BLR_TEST_DIR": str(tmp_path)})
    assert parent.returncode == 0, parent.stdout + parent.stderr
    return int(parent.stdout.split()[0])


def _check_detached(tmp_path, parent_sid):
    pid = int(_wait_for(tmp_path / "pid"))
    try:
        assert _alive(pid), "the program died with its parent"
        assert os.getsid(pid) == pid, "it is not the leader of its own session"
        assert os.getsid(pid) != parent_sid
        assert (tmp_path / "pid").read_text().strip() == str(pid)
    finally:
        try:
            os.killpg(pid, signal.SIGKILL)       # its session is its own group
        except ProcessLookupError:
            pass


def test_the_game_outlives_the_launcher_that_started_it(tmp_path):
    """`wine.start` with a stand-in Wine: a script that notes its pid and
    waits. The launcher (a Python process) is gone by then."""
    fake = tmp_path / "fakewine.py"
    fake.write_text(textwrap.dedent("""\
        import os, pathlib, time
        d = pathlib.Path(os.environ["BLR_TEST_DIR"])
        (d / "pid").write_text(str(os.getpid()))
        time.sleep(60)
        """))
    sid = _launch_and_exit(f"""
        import os, sys, tempfile
        from pathlib import Path
        from installer import wine
        w = wine.Wine(({sys.executable!r}, {str(fake)!r}), (11, 0), "system")
        d = Path(os.environ["BLR_TEST_DIR"])
        (d / "game").mkdir()
        wine.start(w, d / "game", d / "data")
        print(os.getsid(0))
        """, tmp_path)
    _check_detached(tmp_path, sid)
    assert (tmp_path / "data" / "logs" / "wine.log").is_file()


def test_the_file_manager_outlives_the_launcher_that_opened_it(tmp_path):
    """`open_folder` runs `xdg-open`: a stand-in one, first on PATH, notes its
    pid and waits."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    xdg = bin_dir / "xdg-open"
    xdg.write_text('#!/bin/sh\necho $$ > "$BLR_TEST_DIR/pid"\nexec sleep 60\n')
    xdg.chmod(0o755)
    folder = tmp_path / "Beach Life é"
    folder.mkdir()
    sid = _launch_and_exit(f"""
        import os
        from installer.platforms import linux
        os.environ["PATH"] = {str(bin_dir)!r} + os.pathsep + os.environ["PATH"]
        linux.open_folder({str(folder)!r})
        print(os.getsid(0))
        """, tmp_path)
    _check_detached(tmp_path, sid)
