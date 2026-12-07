"""One holder per lock file, held by the operating system.

The holder keeps the lock file open and holds an OS lock on it for as long as
it runs: `fcntl.flock` on POSIX, `msvcrt.locking` on Windows. The system
drops that lock when the process ends, however it ends, so a killed launcher
never leaves a lock behind that blocks (and no pid is ever compared). The
JSON record in the file (pid, what, started) is only information for the
message "what is the other launcher doing".

On Windows a byte-range lock is mandatory, so the byte locked is far past the
record (`_LOCK_OFFSET`): other processes can still read the record.
"""
import contextlib
import datetime
import errno
import json
import os
from pathlib import Path

_LOCK_OFFSET = 0x7FFFFFF0
_ATTEMPTS = 20
# What a lock call that finds the lock taken fails with: flock's EWOULDBLOCK
# (EAGAIN), msvcrt.locking's EACCES. Any other error is not "held".
_HELD = frozenset({errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES})


class Busy(Exception):
    """The lock is held by a live process; `str(exc)` is what it is doing."""


def _try_lock(fd) -> bool:
    """Take the OS lock on `fd` without waiting; False when another holds
    it. Any other failure of the lock call is raised (OSError)."""
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno in _HELD:
                return False
            raise
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
        return True
    import fcntl
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in _HELD:
            return False
        raise
    return True


def _unlock(fd) -> None:
    with contextlib.suppress(OSError):
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)


def _what_of(path) -> str:
    """What the holder says it is doing; "" when the record is unreadable."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    what = data.get("what") if isinstance(data, dict) else None
    return what if isinstance(what, str) else ""


def held(path) -> bool:
    """Whether another holder has the lock. Takes nothing, changes nothing."""
    try:
        fd = os.open(str(path), os.O_RDWR | getattr(os, "O_BINARY", 0))
    except OSError:
        return False
    try:
        if _try_lock(fd):
            _unlock(fd)
            return False
        return True
    except OSError:              # the lock cannot be asked: not held
        return False
    finally:
        os.close(fd)


def _same_file(fd, path) -> bool:
    try:
        a, b = os.fstat(fd), os.stat(str(path))
    except OSError:
        return False
    return (a.st_ino, a.st_dev) == (b.st_ino, b.st_dev)


def _acquire(path) -> int:
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0)
    for _ in range(_ATTEMPTS):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(path), flags)
        except FileNotFoundError:        # the folder went away: try again
            continue
        try:
            locked = _try_lock(fd)
        except OSError:
            os.close(fd)
            raise
        if not locked:
            os.close(fd)
            raise Busy(_what_of(path))
        if not _same_file(fd, path):     # the holder before us unlinked it
            _unlock(fd)
            os.close(fd)
            continue
        return fd
    raise Busy("")


def _missing_folders(folder) -> list:
    """`folder` and its ancestors that do not exist, deepest first."""
    missing = []
    for f in (folder, *folder.parents):
        if f.exists():
            break
        missing.append(f)
    return missing


def _remove_empty(folders) -> None:
    """rmdir each of `folders` (deepest first) that is still empty."""
    for f in folders:
        with contextlib.suppress(OSError):
            f.rmdir()


@contextlib.contextmanager
def hold(path, what):
    """Hold the lock at `path` while the block runs; its parent folder is
    made if missing, and the folders made for it go again on release when
    still empty (a refused run leaves none behind; one the run filled
    stays). Raises Busy(what the holder is doing) when another process (or
    this one, through another `hold`) has it. OSError (a folder that cannot
    be written) is not caught."""
    path = Path(path)
    made = _missing_folders(path.parent)
    try:
        fd = _acquire(path)
    except Busy:
        _remove_empty(made)
        raise
    except BaseException:
        if made:     # its folder is new, so the lock file is this call's own
            with contextlib.suppress(OSError):
                path.unlink()
        _remove_empty(made)
        raise
    try:
        record = json.dumps({
            "pid": os.getpid(), "what": what,
            "started": datetime.datetime.now().isoformat(timespec="seconds")})
        with contextlib.suppress(OSError):
            os.ftruncate(fd, 0)
            os.write(fd, record.encode("utf-8"))
        yield
    finally:
        if os.name != "nt":
            # unlink while still locked: a waiter that locked the old file
            # sees it is no longer the file at the path, and starts over
            with contextlib.suppress(OSError):
                path.unlink()
            _unlock(fd)
            os.close(fd)
        else:
            _unlock(fd)
            os.close(fd)
            # fails (and is left) if another process has already opened it
            with contextlib.suppress(OSError):
                path.unlink()
        _remove_empty(made)
