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
    base = dict(version="11.0", urls=("",), size=0, sha256="", folder=FOLDER)
    if "url" in kw:
        kw["urls"] = (kw.pop("url"),)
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
        urls=("https://github.com/Kron4ek/Wine-Builds/releases/download/11.0/"
              "wine-11.0-amd64-wow64.tar.xz",),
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
    assert found is None and why == "none"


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
    assert why == "too-old:9.0"
    assert wine.explain(why) == "Wine 9.0 is too old; 10.0 or newer is needed"


def test_find_with_nothing_says_no_wine(tmp_path):
    assert _find(tmp_path) == (None, "none")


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
    base = dict(urls=(path.as_uri(),), size=len(raw),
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
                        progress=lambda ph, d, t: seen.append((d, t)) if ph == "download" else None,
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
    assert found is None and why.startswith("pinned-unreadable:")
    assert "wine.json" in wine.explain(why)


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
        if argv[-1] != "-k":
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

    def progress(phase, done, total):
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


def _w(source="system", command=("wine",)):
    return Wine(command=command, version=(11, 0), source=source)


def test_wine_env_drops_wine_variables_from_the_shell(tmp_path):
    base = {"WINEARCH": "win32", "WINESERVER": "/x/ws", "WINELOADER": "/x/l",
            "WINEDLLPATH": "/x/d", "WINEPREFIX": "/home/x/.wine"}
    env = wine.wine_env(_w(), tmp_path, base=base)
    for k in ("WINEARCH", "WINESERVER", "WINELOADER", "WINEDLLPATH"):
        assert k not in env
    assert env["WINEPREFIX"] == str(tmp_path / "prefix")


def test_wine_env_restores_the_library_path_when_frozen(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    env = wine.wine_env(_w(), tmp_path, base={
        "LD_LIBRARY_PATH": "/bundle", "LD_LIBRARY_PATH_ORIG": "/usr/lib/x"})
    assert env["LD_LIBRARY_PATH"] == "/usr/lib/x"
    env = wine.wine_env(_w(), tmp_path, base={"LD_LIBRARY_PATH": "/bundle"})
    assert "LD_LIBRARY_PATH" not in env
    monkeypatch.delattr(sys, "frozen")
    env = wine.wine_env(_w(), tmp_path, base={"LD_LIBRARY_PATH": "/bundle"})
    assert env["LD_LIBRARY_PATH"] == "/bundle"


def test_ensure_prefix_skips_reg_add_when_user_reg_has_it(tmp_path):
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    (prefix / "system.reg").write_text("WINE REGISTRY Version 2\n")
    (prefix / "user.reg").write_text(
        "WINE REGISTRY Version 2\n\n[Software\\\\Wine\\\\X11 Driver] 1700000000\n"
        "#time=1\n\"EmulateModeset\"=\"Y\"\n\n[Software\\\\Other] 1\n")

    def run(argv, **kw):
        raise AssertionError(f"run called: {argv}")
    wine.ensure_prefix(_w(), tmp_path, lambda m: None, run=run)


def test_ensure_prefix_does_not_take_the_key_from_another_section(tmp_path):
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    (prefix / "system.reg").write_text("x\n")
    (prefix / "user.reg").write_text(
        "[Software\\\\Other] 1\n\"EmulateModeset\"=\"Y\"\n")
    calls = []
    run = lambda argv, **kw: calls.append(argv) or subprocess.CompletedProcess(argv, 0, "", "")
    wine.ensure_prefix(_w(), tmp_path, lambda m: None, run=run)
    assert len(calls) == 1 and calls[0][2] == "add"


def test_a_timed_out_wineboot_stops_the_wineserver(tmp_path):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw["env"]))
        if "wineboot" in argv:
            raise subprocess.TimeoutExpired(argv, 900)
        return subprocess.CompletedProcess(argv, 0, "", "")
    w = _w("downloaded", ("/x/bin/wine",))
    with pytest.raises(WineError):
        wine.ensure_prefix(w, tmp_path, lambda m: None, run=run)
    assert calls[1][0] == [str(Path("/x/bin/wineserver")), "-k"]
    assert calls[1][1] == calls[0][1]
    assert len(calls) == 2


def test_download_tries_the_next_url_after_a_network_error(tmp_path):
    data = tmp_path / "data"
    arc = _archive(tmp_path)
    pin = _pin_for(arc, urls=("file:///missing/a.tar.xz", arc.as_uri()))
    opened = []

    def opener(url, timeout=None):
        opened.append(url)
        if "missing" in url:
            raise OSError("no route")
        return open(arc, "rb")
    got = wine.download(data, pin, lambda m: None, opener=opener)
    assert got.source == "downloaded" and len(opened) == 2
    assert _leftovers(data) == []


def test_download_does_not_retry_a_checksum_mismatch(tmp_path):
    data = tmp_path / "data"
    arc = _archive(tmp_path)
    pin = _pin_for(arc, urls=("file:///a.tar.xz", "file:///b.tar.xz"),
                   sha256="0" * 64)
    opened = []

    def opener(url, timeout=None):
        opened.append(url)
        return open(arc, "rb")
    with pytest.raises(WineError, match="checksum"):
        wine.download(data, pin, lambda m: None, opener=opener)
    assert opened == ["file:///a.tar.xz"]


def test_download_reports_the_unpack_phase(tmp_path):
    data = tmp_path / "data"
    arc = _archive(tmp_path)
    calls = []
    wine.download(data, _pin_for(arc), lambda m: None,
                  progress=lambda *a: calls.append(a), opener=_opener_for(arc))
    unpack = [c for c in calls if c[0] == "unpack"]
    assert unpack and unpack[-1][1] == unpack[-1][2] > 0
    assert calls.index(unpack[0]) > max(i for i, c in enumerate(calls) if c[0] == "download")


def test_download_removes_older_pinned_folders(tmp_path):
    data = tmp_path / "data"
    _own(data, "wine-10.0-amd64-wow64")
    (data / "wine" / "keepme").mkdir()
    arc = _archive(tmp_path)
    wine.download(data, _pin_for(arc), lambda m: None, opener=_opener_for(arc))
    assert not (data / "wine" / "wine-10.0-amd64-wow64").exists()
    assert (data / "wine" / "keepme").is_dir()
    assert (data / "wine" / FOLDER / "bin" / "wine").is_file()


def test_find_wine_restores_an_interrupted_swap(tmp_path):
    exe = _own(tmp_path)
    old = exe.parents[1].with_name(FOLDER + ".old")
    exe.parents[1].rename(old)
    found, why = _find(tmp_path)
    assert found is not None and found.source == "downloaded"
    assert (tmp_path / "wine" / FOLDER / "bin" / "wine").is_file() and not old.exists()


def test_find_wine_leaves_a_swap_alone_while_a_download_holds_the_lock(tmp_path):
    from installer import lock
    exe = _own(tmp_path)
    old = exe.parents[1].with_name(FOLDER + ".old")
    exe.parents[1].rename(old)
    with lock.hold(tmp_path / "wine" / "lock", "downloading"):
        found, why = _find(tmp_path)
        assert found is None and why == "none"
        assert old.is_dir() and not (tmp_path / "wine" / FOLDER).exists()
    found, why = _find(tmp_path)               # the lock is gone: restored
    assert found is not None and not old.exists()


def test_find_wine_returns_codes(tmp_path):
    assert _find(tmp_path) == (None, "none")
    old = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "wine-9.0\n", "")
    assert _find(tmp_path, which=lambda n: "/w", run=old) == (None, "too-old:9.0")
    bad = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "")
    assert _find(tmp_path, which=lambda n: "/w", run=bad) == (None, "no-version:/w")
    assert wine.explain("none") == "no Wine found"


def test_load_pinned_reads_the_old_url_key(tmp_path):
    f = tmp_path / "w.json"
    f.write_text(json.dumps({"version": "11.0", "url": "https://x/y.tar.xz",
                             "size": 1, "sha256": "ab", "folder": FOLDER}))
    assert wine.load_pinned(f).urls == ("https://x/y.tar.xz",)


def test_explain_keeps_each_cases_own_sentence(tmp_path):
    def boom(argv, **kw):
        raise OSError("nope")
    code = _find(tmp_path, which=lambda n: "/w", run=boom)[1]
    assert code == "unrunnable:/w" and wine.explain(code) == "/w does not run"
    bad = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "junk", "")
    code = _find(tmp_path, which=lambda n: "/w", run=bad)[1]
    assert wine.explain(code) == "/w did not report a Wine version"
    f = tmp_path / "w.json"
    f.write_text("{")
    with pytest.raises(WineError) as exc:
        wine.load_pinned(f)
    code = "pinned-unreadable:" + str(exc.value)
    assert wine.explain(code) == str(exc.value)
    assert wine.explain(code).startswith(f"the pinned Wine description {f} is unreadable: ")


def _frozen_linux(monkeypatch, cafile):
    import ssl
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(ssl, "get_default_verify_paths",
                        lambda: ssl.DefaultVerifyPaths(
                            cafile=cafile, capath=None, openssl_cafile_env="X",
                            openssl_cafile=cafile, openssl_capath_env="Y",
                            openssl_capath=None))


def test_the_ca_fallback_picks_the_first_existing_bundle(tmp_path, monkeypatch):
    import ssl
    first, second = tmp_path / "a.crt", tmp_path / "b.crt"
    second.write_text("x")
    first_real = tmp_path / "c.crt"
    first_real.write_text("x")
    monkeypatch.setattr(wine, "CA_BUNDLES",
                        (str(first), str(first_real), str(second)))
    _frozen_linux(monkeypatch, str(tmp_path / "missing.pem"))
    seen = {}
    monkeypatch.setattr(ssl, "create_default_context",
                        lambda cafile=None: seen.setdefault("cafile", cafile) or "ctx")
    wine._default_opener()
    assert seen["cafile"] == str(first_real)


def test_a_working_default_ca_path_is_left_alone(tmp_path, monkeypatch):
    import ssl
    good = tmp_path / "good.pem"
    good.write_text("x")
    monkeypatch.setattr(wine, "CA_BUNDLES", (str(good),))
    _frozen_linux(monkeypatch, str(good))
    monkeypatch.setattr(ssl, "create_default_context",
                        lambda cafile=None: pytest.fail("no context needed"))
    assert wine._default_opener() is wine.urllib.request.urlopen


def test_no_ca_bundle_is_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.setattr(wine, "CA_BUNDLES", (str(tmp_path / "none.crt"),))
    _frozen_linux(monkeypatch, str(tmp_path / "missing.pem"))
    with pytest.raises(WineError, match="No CA certificates found"):
        wine.download(tmp_path / "data", _pin(), lambda m: None)
    assert not (tmp_path / "data").exists()


# --- the download over a real HTTP connection (M16) --------------------------

class _Site:
    """A local web server (127.0.0.1, a free port) for `wine.download`'s own
    `urlopen`: serves `files` (path -> bytes), 404 for anything else."""

    def __init__(self, files):
        import http.server
        import threading
        files = dict(files)
        self.hits = []
        hits = self.hits

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                body = files.get(self.path)
                if body is None:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)

    def url(self, path):
        return f"http://127.0.0.1:{self.server.server_address[1]}{path}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


@pytest.fixture
def no_proxy(monkeypatch):
    """The real `urlopen` must go straight to the local server, whatever the
    machine's proxy settings are."""
    for name in list(os.environ):
        if name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")


def test_download_over_a_real_http_connection(tmp_path, no_proxy):
    """No opener is passed: `wine.download` uses `urllib.request.urlopen` as
    the player's launcher does, here against a server on 127.0.0.1."""
    arc = _archive(tmp_path)
    raw = arc.read_bytes()
    data = tmp_path / "data"
    with _Site({"/wine.tar.xz": raw}) as site:
        pin = _pin(urls=(site.url("/wine.tar.xz"),), size=len(raw),
                   sha256=hashlib.sha256(raw).hexdigest())
        phases, lines = [], []
        got = wine.download(data, pin, lines.append,
                            progress=lambda ph, d, t: phases.append((ph, d, t)))
    assert site.hits == ["/wine.tar.xz"]
    assert got.source == "downloaded" and got.version == (11, 0)
    assert [p for p in phases if p[0] == "download"][-1][1:] == (len(raw), len(raw))
    assert any(p[0] == "unpack" for p in phases)
    found, _ = wine.find_wine(data, pinned=pin, which=lambda n: None)
    assert found == got and Path(found.command[0]).is_file()
    assert _leftovers(data) == []


def test_download_over_http_refuses_a_wrong_checksum(tmp_path, no_proxy):
    raw = _archive(tmp_path).read_bytes()
    data = tmp_path / "data"
    with _Site({"/w.tar.xz": raw}) as site:
        pin = _pin(urls=(site.url("/w.tar.xz"),), size=len(raw), sha256="0" * 64)
        with pytest.raises(WineError, match="checksum"):
            wine.download(data, pin, lambda m: None)
    assert site.hits == ["/w.tar.xz"]
    assert wine.find_wine(data, pinned=pin, which=lambda n: None)[0] is None
    assert _leftovers(data) == []


def test_download_over_http_tries_the_next_mirror_after_a_404(tmp_path, no_proxy):
    raw = _archive(tmp_path).read_bytes()
    data = tmp_path / "data"
    with _Site({"/good.tar.xz": raw}) as site:
        pin = _pin(urls=(site.url("/gone.tar.xz"), site.url("/good.tar.xz")),
                   size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        lines = []
        got = wine.download(data, pin, lines.append)
    assert site.hits == ["/gone.tar.xz", "/good.tar.xz"]
    assert got.source == "downloaded"
    assert any("404" in l for l in lines)
    assert _leftovers(data) == []


def test_download_over_http_says_so_when_every_mirror_is_gone(tmp_path, no_proxy):
    data = tmp_path / "data"
    with _Site({}) as site:
        pin = _pin(urls=(site.url("/a.tar.xz"),), size=10, sha256="0" * 64)
        with pytest.raises(WineError, match="the Wine download failed"):
            wine.download(data, pin, lambda m: None)
    assert _leftovers(data) == []


# --- a `wine --version` that fails (M16) ---------------------------------------

def test_a_wine_whose_version_call_fails_is_not_taken_for_its_output(tmp_path):
    """The exit code decides: a failing `wine --version` that still printed a
    new enough version line is "no version", not a system Wine."""
    run = lambda argv, **kw: subprocess.CompletedProcess(
        argv, 1, "wine-11.0\n", "wine: cannot find the ntdll.so\n")
    found, why = _find(tmp_path, which=lambda n: "/usr/bin/wine", run=run)
    assert found is None and why == "no-version:/usr/bin/wine"
    assert wine.explain(why) == "/usr/bin/wine did not report a Wine version"


# --- the final fix wave (C1, I1) ----------------------------------------------

def test_ensure_prefix_makes_the_data_folder_first(tmp_path):
    """C1: on a fresh setup with a system Wine nothing made <data> before
    wineboot ("wine: chdir to <data>/prefix: No such file or directory")."""
    data = tmp_path / "share" / "beachlife-remaster"
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if not Path(kw["env"]["WINEPREFIX"]).parent.is_dir():
            return subprocess.CompletedProcess(
                argv, 1, "", f"wine: chdir to {kw['env']['WINEPREFIX']} : "
                             "No such file or directory\n")
        return subprocess.CompletedProcess(argv, 0, "", "")
    wine.ensure_prefix(_w(), data, lambda m: None, run=run)
    assert data.is_dir() and len(calls) == 2


def test_ensure_prefix_says_why_it_cannot_make_the_data_folder(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")

    def run(argv, **kw):
        raise AssertionError("nothing runs without the folder")
    with pytest.raises(WineError, match="could not make the folder"):
        wine.ensure_prefix(_w(), blocker / "data", lambda m: None, run=run)


def test_ensure_prefix_words_its_error_apart_from_its_progress(tmp_path):
    """I1: the progress line says the first time takes a while; the error
    names the step alone, then Wine's tail."""
    lines = []
    run = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "x\ny", "")
    with pytest.raises(WineError) as exc:
        wine.ensure_prefix(_w(), tmp_path, lines.append, run=run)
    assert str(exc.value) == "could not create the Wine prefix (exit 1):\nx\ny"
    assert lines == ["Wine: create the Wine prefix (the first time can take "
                     "a few minutes)"]


def test_the_version_call_runs_with_the_clean_environment(tmp_path, monkeypatch):
    """I4: `wine --version` inherited the bundle's LD_LIBRARY_PATH."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/bundle")
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    seen = []

    def run(argv, **kw):
        seen.append(kw)
        return subprocess.CompletedProcess(argv, 0, "wine-11.0\n", "")
    found, _ = _find(tmp_path, which=lambda n: "/usr/bin/wine", run=run)
    assert found is not None
    assert "LD_LIBRARY_PATH" not in seen[0]["env"]
