"""fs_retry.remove_tree: folder removal that survives an on-access antivirus."""
import shutil

import pytest

import fs_retry


def _err(winerror):
    """An OSError as Windows raises it. `OSError(None, msg, None, winerror)`
    sets `.winerror` only on Windows; on Linux the attribute is set by hand,
    so the retry's Windows branch is what these tests exercise on both."""
    exc = OSError(None, "x", None, winerror)
    if getattr(exc, "winerror", None) != winerror:
        exc.winerror = winerror
    return exc


def _flaky(monkeypatch, errors):
    calls = []

    def fake(path, *a, **k):
        calls.append(path)
        if errors:
            raise errors.pop(0)

    monkeypatch.setattr(shutil, "rmtree", fake)
    return calls


def test_removes_an_existing_tree(tmp_path):
    d = tmp_path / "t"
    (d / "sub").mkdir(parents=True)
    (d / "sub" / "f").write_bytes(b"x")
    assert fs_retry.remove_tree(str(d)) is True
    assert not d.exists()


def test_a_missing_folder_is_fine(tmp_path):
    assert fs_retry.remove_tree(str(tmp_path / "nope")) is True


def test_retries_a_transient_error(tmp_path, monkeypatch):
    calls = _flaky(monkeypatch, [_err(145), _err(145)])
    sleeps = []
    assert fs_retry.remove_tree(str(tmp_path), sleep=sleeps.append) is True
    assert len(calls) == 3
    assert len(sleeps) == 2


def test_gives_up_without_raising(tmp_path, monkeypatch):
    calls = _flaky(monkeypatch, [_err(145)] * 50)
    sleeps = []
    assert fs_retry.remove_tree(str(tmp_path), attempts=5, sleep=sleeps.append) is False
    assert len(calls) == 5
    assert len(sleeps) <= 5


def test_other_errors_propagate(tmp_path, monkeypatch):
    _flaky(monkeypatch, [NotADirectoryError("x")])
    with pytest.raises(NotADirectoryError):
        fs_retry.remove_tree(str(tmp_path), sleep=lambda s: None)


def test_winerror_123_propagates(tmp_path, monkeypatch):
    # (winerror 2 / 3 map to FileNotFoundError: a missing folder, handled as gone)
    _flaky(monkeypatch, [_err(123)])
    with pytest.raises(OSError):
        fs_retry.remove_tree(str(tmp_path), sleep=lambda s: None)
