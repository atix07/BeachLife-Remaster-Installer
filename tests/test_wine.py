import hashlib
import io
import os
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from installer import wine
from installer.wine import Pinned, Wine, WineError

FAKE = str(Path(__file__).with_name("fakewine.py"))
FOLDER = "wine-11.0-amd64-wow64"


def _pin(**kw):
    base = dict(version="11.0", url="", size=0, sha256="", folder=FOLDER)
    base.update(kw)
    return Pinned(**base)


def _own(data, folder=FOLDER):
    exe = Path(data) / "wine" / folder / "bin" / "wine"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    return exe


def _find(data, **kw):
    kw.setdefault("which", lambda name: None)
    return wine.find_wine(data, pinned=_pin(), **kw)


@pytest.mark.parametrize("text,want", [
    ("wine-11.0", (11, 0)),
    ("wine-10.0 (Ubuntu 10.0~repack-6ubuntu1)", (10, 0)),
    ("wine-9.0 (Staging)", (9, 0)),
    ("wine-10.5\n", (10, 5)),
    ("garbage", None),
])
def test_parse_version(text, want):
    assert wine.parse_version(text) == want


def test_the_pinned_build_matches_the_plan():
    p = wine.load_pinned()
    assert p == Pinned(
        version="11.0",
        url="https://github.com/Kron4ek/Wine-Builds/releases/download/11.0/"
            "wine-11.0-amd64-wow64.tar.xz",
        size=73144724,
        sha256="39574efa1132c3ca0d5c77dd2eddbe4a49cca0d6cc2c290ff4924493a1c40314",
        folder="wine-11.0-amd64-wow64")


def test_find_prefers_the_downloaded_wine(tmp_path):
    exe = _own(tmp_path)
    found, why = _find(tmp_path, which=lambda n: "/usr/bin/wine")
    assert found == Wine(command=(str(exe),), version=(11, 0), source="downloaded")


def test_find_ignores_a_partial_download(tmp_path):
    (tmp_path / "wine" / ".partial" / FOLDER / "bin").mkdir(parents=True)
    (tmp_path / "wine" / ".partial" / FOLDER / "bin" / "wine").write_bytes(b"x")
    found, why = _find(tmp_path)
    assert found is None and "no Wine" in why


def test_find_takes_a_new_enough_system_wine(tmp_path):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "wine-10.0 (Ubuntu)\n", "")
    found, why = _find(tmp_path, which=lambda n: "/usr/bin/wine", run=run)
    assert found == Wine(command=("/usr/bin/wine",), version=(10, 0), source="system")
    assert calls == [["/usr/bin/wine", "--version"]]


def test_find_refuses_an_old_system_wine_and_says_why(tmp_path):
    run = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "wine-9.0\n", "")
    found, why = _find(tmp_path, which=lambda n: "/usr/bin/wine", run=run)
    assert found is None
    assert "Wine 9.0 is too old; 10.0 or newer is needed" in why


def test_find_with_nothing_says_no_wine(tmp_path):
    assert _find(tmp_path) == (None, "no Wine found")


def _archive(tmp_path, extra=None):
    src = tmp_path / "src"
    (src / FOLDER / "bin").mkdir(parents=True)
    (src / FOLDER / "bin" / "wine").write_bytes(b"#!/bin/sh\n")
    path = tmp_path / "pack" / f"{FOLDER}.tar.xz"
    path.parent.mkdir()
    with tarfile.open(path, "w:xz") as tar:
        tar.add(src / FOLDER, arcname=FOLDER)
        if extra:
            info = tarfile.TarInfo(extra)
            info.size = 4
            tar.addfile(info, io.BytesIO(b"evil"))
    return path


def _pin_for(path, **kw):
    raw = path.read_bytes()
    base = dict(url=path.as_uri(), size=len(raw),
                sha256=hashlib.sha256(raw).hexdigest())
    base.update(kw)
    return _pin(**base)


def _leftovers(data):
    root = Path(data) / "wine"
    return [p for p in root.rglob("*")
            if p.name == ".partial" or p.suffix == ".partial"
            or p.suffix == ".xz"] if root.exists() else []


def test_download_installs_from_a_file_url(tmp_path):
    data = tmp_path / "data"
    pin = _pin_for(_archive(tmp_path))
    seen = []
    got = wine.download(data, pin, lambda m: None,
                        progress=lambda d, t: seen.append((d, t)),
                        opener=lambda url, timeout=None: open(url[len("file:///"):] if
                               sys.platform == "win32" else url[len("file://"):], "rb"))
    assert got.source == "downloaded" and got.version == (11, 0)
    assert seen and seen[-1][0] == pin.size
    found, _ = wine.find_wine(data, pinned=pin, which=lambda n: None)
    assert found == got
    assert _leftovers(data) == []


def _opener_for(path):
    return lambda url, timeout=None: open(path, "rb")


def test_download_refuses_a_wrong_checksum(tmp_path):
    data = tmp_path / "data"
    arc = _archive(tmp_path)
    pin = _pin_for(arc, sha256="0" * 64)
    with pytest.raises(WineError):
        wine.download(data, pin, lambda m: None, opener=_opener_for(arc))
    assert wine.find_wine(data, pinned=pin, which=lambda n: None)[0] is None
    assert _leftovers(data) == []


def test_download_refuses_a_truncated_archive(tmp_path):
    data = tmp_path / "data"
    arc = _archive(tmp_path)
    pin = _pin_for(arc, size=arc.stat().st_size + 100)
    with pytest.raises(WineError):
        wine.download(data, pin, lambda m: None, opener=_opener_for(arc))
    assert wine.find_wine(data, pinned=pin, which=lambda n: None)[0] is None
    assert _leftovers(data) == []


def test_download_refuses_a_path_outside_the_folder(tmp_path):
    data = tmp_path / "data"
    arc = _archive(tmp_path, extra="../evil")
    pin = _pin_for(arc)
    with pytest.raises(WineError):
        wine.download(data, pin, lambda m: None, opener=_opener_for(arc))
    assert not (data / "wine" / "evil").exists()
    assert not (data / "evil").exists()
    assert wine.find_wine(data, pinned=pin, which=lambda n: None)[0] is None
    assert _leftovers(data) == []


def test_wine_env_overrides_the_players_prefix(tmp_path):
    w = Wine(command=("/x/bin/wine",), version=(11, 0), source="downloaded")
    env = wine.wine_env(w, tmp_path, base={
        "WINEPREFIX": "/home/x/.wine", "WINEDLLOVERRIDES": "foo",
        "WINDIR": "C:\\x", "PATH": "/usr/bin", "WINEDEBUG": "+all"})
    assert env["WINEPREFIX"] == str(tmp_path / "prefix")
    assert env["WINEDLLOVERRIDES"] == "mscoree=;mshtml=;winemenubuilder.exe=d"
    assert env["WINEDEBUG"] == "+all"            # the player's own is kept
    assert "WINDIR" not in env
    assert env["PATH"].startswith(str(Path("/x/bin")) + os.pathsep + "/usr/bin")


def test_wine_env_logs_wines_errors_by_default(tmp_path):
    w = Wine(command=("/usr/bin/wine",), version=(11, 0), source="system")
    assert wine.wine_env(w, tmp_path, base={})["WINEDEBUG"] == "fixme-all"


def test_wine_env_leaves_path_for_a_system_wine(tmp_path):
    w = Wine(command=("/usr/bin/wine",), version=(11, 0), source="system")
    assert wine.wine_env(w, tmp_path, base={"PATH": "/usr/bin"})["PATH"] == "/usr/bin"


def _fake(monkeypatch, tmp_path):
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKEWINE_LOG", str(log))
    return Wine(command=(sys.executable, FAKE), version=(11, 0), source="system"), log


def _calls(log):
    return [json.loads(l)["argv"] for l in log.read_text().splitlines()]


def test_ensure_prefix_boots_once_then_only_sets_the_key(tmp_path, monkeypatch):
    w, log = _fake(monkeypatch, tmp_path)
    data = tmp_path / "data"
    key = ["reg", "add", "HKCU\\Software\\Wine\\X11 Driver", "/v", "EmulateModeset",
           "/t", "REG_SZ", "/d", "Y", "/f"]
    wine.ensure_prefix(w, data, lambda m: None)
    assert _calls(log) == [["wineboot", "--init"], key]
    assert (data / "prefix" / "system.reg").exists()
    log.unlink()
    wine.ensure_prefix(w, data, lambda m: None)
    assert _calls(log) == [key]


def test_ensure_prefix_reports_a_failure(tmp_path, monkeypatch):
    w, log = _fake(monkeypatch, tmp_path)
    monkeypatch.setenv("FAKEWINE_FAIL", "1")
    with pytest.raises(WineError, match="boom from reg"):
        wine.ensure_prefix(w, tmp_path / "data", lambda m: None)


class _Popen:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        self.closed_at_call = kw["stdout"].closed
        self.proc = object()
        return self.proc


def test_start_is_detached_and_logged(tmp_path):
    w = Wine(command=("/usr/bin/wine",), version=(11, 0), source="system")
    game = tmp_path / "game"
    popen = _Popen()
    proc = wine.start(w, game, tmp_path / "data", popen=popen)
    assert proc is popen.proc
    argv, kw = popen.calls[0]
    assert argv == ["/usr/bin/wine", "BeachLife.exe"]
    assert kw["start_new_session"] is True
    assert kw["cwd"] == str(game)
    assert kw["stdin"] == subprocess.DEVNULL
    assert kw["stdout"] is kw["stderr"]
    assert Path(kw["stdout"].name) == tmp_path / "data" / "logs" / "wine.log"
    assert kw["stdout"].closed          # the parent's copy is closed afterwards
    assert "WINDIR" not in kw["env"]
    assert kw["env"]["WINEPREFIX"] == str(tmp_path / "data" / "prefix")


def test_start_writes_a_header_line_to_the_log(tmp_path):
    w = Wine(command=("/usr/bin/wine",), version=(11, 0), source="system")
    for _ in range(2):
        wine.start(w, tmp_path / "game", tmp_path / "data", popen=_Popen())
    lines = (tmp_path / "data" / "logs" / "wine.log").read_text().splitlines()
    assert len(lines) == 2
    assert all(l.startswith("--- 20") and "['/usr/bin/wine', 'BeachLife.exe']" in l
               for l in lines)


def test_start_through_gamescope(tmp_path):
    w = Wine(command=("/usr/bin/wine",), version=(11, 0), source="system")
    popen = _Popen()
    wine.start(w, tmp_path, tmp_path / "d", gamescope=(1280, 800), popen=popen)
    assert popen.calls[0][0] == ["gamescope", "-w", "1920", "-h", "1080", "-W", "1280",
                                 "-H", "800", "-f", "--", "/usr/bin/wine", "BeachLife.exe"]


def test_start_in_a_folder_with_spaces_and_non_ascii(tmp_path):
    w = Wine(command=("/opt/my wine/bin/wine",), version=(11, 0), source="system")
    game = tmp_path / "Beach Life é"
    popen = _Popen()
    wine.start(w, game, tmp_path / "d", popen=popen)
    argv, kw = popen.calls[0]
    assert argv == ["/opt/my wine/bin/wine", "BeachLife.exe"]
    assert kw["cwd"] == str(game)
    assert not kw.get("shell")


def test_find_frozen_reads_the_payload_copy(monkeypatch, tmp_path):
    (tmp_path / "payload").mkdir()
    (tmp_path / "payload" / "wine.json").write_bytes(
        (Path(wine.__file__).with_name("data") / "wine.json").read_bytes())
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert wine.load_pinned().version == "11.0"


def test_find_with_no_pinned_file_returns_a_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    found, why = wine.find_wine(tmp_path, which=lambda n: None)
    assert found is None and "wine.json" in why


def test_download_wraps_a_truncated_response(tmp_path):
    import http.client

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): raise http.client.IncompleteRead(b"ab", 5)

    data = tmp_path / "data"
    pin = _pin(size=10, sha256="0" * 64)
    seen = {}

    def opener(url, timeout=None):
        seen["timeout"] = timeout
        return Resp()
    with pytest.raises(WineError):
        wine.download(data, pin, lambda m: None, opener=opener)
    assert seen["timeout"] == 60
    assert wine.find_wine(data, pinned=pin, which=lambda n: None)[0] is None
    assert _leftovers(data) == []


def test_ensure_prefix_reports_a_timeout(tmp_path):
    w = Wine(command=("wine",), version=(11, 0), source="system")
    seen = {}

    def run(argv, **kw):
        seen.update(kw)
        raise subprocess.TimeoutExpired(argv, 300)
    with pytest.raises(WineError, match="15 minutes") as exc:
        wine.ensure_prefix(w, tmp_path, lambda m: None, run=run)
    assert str(tmp_path / "prefix") in str(exc.value)
    assert seen["timeout"] == wine.PREFIX_TIMEOUT == 900
    assert seen["errors"] == "replace"


def test_ensure_prefix_says_the_first_time_takes_a_while(tmp_path, monkeypatch):
    w, _ = _fake(monkeypatch, tmp_path)
    lines = []
    wine.ensure_prefix(w, tmp_path / "data", lines.append)
    assert any("a few minutes" in l for l in lines)


def _build(tmp_path, folder=FOLDER):
    exe = _own(tmp_path, folder)
    exe.write_bytes(b"working build")
    return exe


def test_a_failed_download_keeps_a_working_build(tmp_path):
    exe = _build(tmp_path)
    pin = _pin(url="https://example.invalid/w.tar.xz", size=10, sha256="0" * 64)

    def opener(url, timeout=None):
        raise OSError("no network")
    with pytest.raises(WineError):
        wine.download(tmp_path, pin, lambda m: None, opener=opener)
    assert exe.read_bytes() == b"working build"
    assert _leftovers(tmp_path) == []


def test_a_successful_download_replaces_a_build_and_drops_the_old_one(tmp_path):
    exe = _build(tmp_path / "data")
    arc = _archive(tmp_path)
    wine.download(tmp_path / "data", _pin_for(arc), lambda m: None,
                  opener=_opener_for(arc))
    assert exe.read_bytes() == b"#!/bin/sh\n"
    assert not list((tmp_path / "data" / "wine").glob("*.old"))


def test_a_failed_rename_puts_the_old_build_back(tmp_path, monkeypatch):
    data = tmp_path / "data"
    exe = _build(data)
    arc = _archive(tmp_path)
    real = Path.rename

    def rename(self, target):
        if self.name == FOLDER and self.parent.name == ".partial":
            raise OSError("disk full")
        return real(self, target)
    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(WineError, match="could not install Wine"):
        wine.download(data, _pin_for(arc), lambda m: None, opener=_opener_for(arc))
    assert exe.read_bytes() == b"working build"
    assert _leftovers(data) == []
    assert not list((data / "wine").glob("*.old"))


@pytest.mark.parametrize("exc", [KeyboardInterrupt, RuntimeError])
def test_an_interrupted_download_cleans_up_and_reraises(tmp_path, exc):
    data = tmp_path / "data"
    arc = _archive(tmp_path)

    def progress(done, total):
        raise exc("stop")
    with pytest.raises(exc):
        wine.download(data, _pin_for(arc), lambda m: None, progress=progress,
                      opener=_opener_for(arc))
    assert _leftovers(data) == []


def test_download_stops_at_the_pinned_size(tmp_path):
    class Endless:
        reads = 0

        def __enter__(self): return self
        def __exit__(self, *a): return False

        def read(self, n):
            Endless.reads += 1
            assert Endless.reads < 5, "kept reading past the pinned size"
            return b"x" * 100

    data = tmp_path / "data"
    pin = _pin(size=150, sha256="0" * 64)
    with pytest.raises(WineError, match="larger than expected"):
        wine.download(data, pin, lambda m: None, opener=lambda u, timeout=None: Endless())
    assert _leftovers(data) == []
