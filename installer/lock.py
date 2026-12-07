"""One holder per lock file.

A lock is a file made with O_CREAT|O_EXCL that holds its owner's pid. A file
whose pid is no longer running (a killed launcher), or that says nothing
usable, is stale and is taken over. The file is removed when the holder
leaves, normally or by an exception.
"""
import contextlib
import datetime
import json
import os
from pathlib import Path

_ATTEMPTS = 5


class Busy(Exception):
    """The lock is held by a live process; `str(exc)` is what it is doing."""


def pid_alive(pid) -> bool:
    """Whether a process with this pid is running. Anything that cannot be
    told counts as dead, except "access denied" (it exists, it is not ours)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if os.name == "nt":
        return _pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _pid_alive_windows(pid) -> bool:
    import ctypes
    from ctypes import wintypes
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    ERROR_ACCESS_DENIED = 5
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL,
                                         wintypes.DWORD)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,
                                      False, pid)
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            kernel32.GetExitCodeProcess.argtypes = (
                wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel32.CloseHandle(handle)
    except Exception:                                  # noqa: BLE001
        return False


def _read_holder(path):
    """(pid, what) of a live holder, or None when there is none."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not pid_alive(data.get("pid")):
        return None
    what = data.get("what")
    return data["pid"], what if isinstance(what, str) else ""


def held(path) -> bool:
    """Whether a live process holds the lock. Takes nothing, changes nothing."""
    return _read_holder(path) is not None


@contextlib.contextmanager
def hold(path, what):
    """Hold the lock at `path` while the block runs; its parent folder is
    made if missing. Raises Busy(what the holder is doing) when a live
    process has it. OSError (a folder that cannot be written) is not caught."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = json.dumps({
        "pid": os.getpid(), "what": what,
        "started": datetime.datetime.now().isoformat(timespec="seconds")})
    for _ in range(_ATTEMPTS):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = _read_holder(path)
            if holder is not None:
                raise Busy(holder[1]) from None
            # stale: its process is gone, or it says nothing usable
            with contextlib.suppress(OSError):
                path.unlink()
            continue
        try:
            os.write(fd, record.encode("utf-8"))
        finally:
            os.close(fd)
        break
    else:
        raise Busy("")
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            path.unlink()
