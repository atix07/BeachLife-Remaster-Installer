"""Folder removal that survives an on-access antivirus.

A scanner opens files that were just written. While it holds one, a delete
can stay pending, so the files are gone but rmdir still finds the folder not
empty (Windows WinError 145). The same hold gives a sharing violation (32) or
access denied (5). A moment later the removal works, so retry it.
"""
import errno
import os
import shutil
import time

_TRANSIENT_WINERRORS = {5, 32, 145}
_TRANSIENT_ERRNOS = {errno.ENOTEMPTY, errno.EACCES, errno.EBUSY}


def _transient(exc):
    winerror = getattr(exc, "winerror", None)
    if winerror is not None:
        return winerror in _TRANSIENT_WINERRORS
    return exc.errno in _TRANSIENT_ERRNOS


def remove_tree(path, attempts=20, delay=0.1, sleep=time.sleep):
    """Remove the folder tree at path, retrying a transient failure.

    True when the folder is gone (or never existed); False when it is still
    there after the last attempt. Other errors propagate."""
    for i in range(attempts):
        try:
            shutil.rmtree(path)
            return True
        except FileNotFoundError:
            return True
        except OSError as exc:
            if not _transient(exc):
                raise
        if i < attempts - 1:
            sleep(delay)
    return not os.path.exists(path)
