"""tools/build_release.py: the archive's name and layout for each system."""
import importlib.util
import os
import tarfile
import zipfile
from pathlib import Path

import pytest

from installer import steps

TOOL = Path(__file__).resolve().parents[1] / "tools" / "build_release.py"
SPEC = Path(__file__).resolve().parents[1] / "BeachLifeRemaster.spec"


@pytest.fixture(scope="module")
def br():
    spec = importlib.util.spec_from_file_location("build_release_under_test", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tree(root, exe_name):
    """A fake checkout: the files the release script copies, and a build."""
    files = {
        "README.md": "readme",
        "LICENSE": "licence",
        "NOTICE.txt": "notices",
        "installer/data/wrapper/LICENSE.txt": "ddrawcompat",
        "payload/fonts/LICENSE-Liberation.txt": "liberation",
        "payload/fonts/COPYING.LIB-Wine.txt": "wine",
        f"dist/BeachLifeRemaster/{exe_name}": "exe",
        "dist/BeachLifeRemaster/_internal/base_library.zip": "lib",
    }
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root / "dist"


def test_the_version_is_read_from_steps(br):
    assert br.VERSION == steps.REMASTER_VERSION


def test_windows_zip_name_and_layout(br, tmp_path):
    dist = _tree(tmp_path, "BeachLifeRemaster.exe")
    out = br.build("win32", tmp_path, "9.9")
    assert Path(out) == dist / "Beach-Life-Remaster-Windows.zip"
    with zipfile.ZipFile(out) as z:
        names = sorted(z.namelist())
    assert names == sorted([
        "BeachLifeRemaster-9.9/BeachLifeRemaster.exe",
        "BeachLifeRemaster-9.9/_internal/base_library.zip",
        "README.md", "LICENSE.txt", "NOTICE.txt", "DDrawCompat-LICENSE.txt",
    ])


def test_linux_tarball_name_layout_and_mode(br, tmp_path):
    dist = _tree(tmp_path, "BeachLifeRemaster")
    out = br.build("linux", tmp_path, "9.9")
    assert Path(out) == dist / "Beach-Life-Remaster-Linux.tar.gz"
    with tarfile.open(out) as t:
        members = {m.name: m for m in t.getmembers() if m.isfile()}
    assert sorted(members) == sorted([
        "BeachLifeRemaster-9.9/BeachLifeRemaster",
        "BeachLifeRemaster-9.9/_internal/base_library.zip",
        "README.md", "LICENSE.txt", "NOTICE.txt",
        "LICENSE-Liberation.txt", "COPYING.LIB-Wine.txt",
    ])
    assert members["BeachLifeRemaster-9.9/BeachLifeRemaster"].mode == 0o755
    assert members["README.md"].mode & 0o111 == 0


def test_a_missing_build_is_refused(br, tmp_path):
    with pytest.raises(SystemExit):
        br.build("linux", tmp_path, "9.9")


@pytest.mark.parametrize("platform,expected", [
    ("linux", True), ("win32", False)])
def test_the_new_hiddenimports_are_linux_only(monkeypatch, platform, expected):
    """Run the spec's own preamble, up to the Analysis call, on each system."""
    import sys
    monkeypatch.setattr(sys, "platform", platform)
    src = SPEC.read_text(encoding="utf-8")
    ns = {}
    exec(src[:src.index("a = Analysis(")], ns)
    assert all(n in ns["hidden"] for n in ("_lzma", "lzma", "ssl")) is expected
    assert ("uac_admin" in ns["windows_only"]) is (not expected)


def test_the_tar_filter_sets_every_mode_outright(br):
    """I5: built on drvfs every file is 0777, and the filter kept that for
    all but the binary and the top-level files (wine.json world-writable)."""
    def info(name, mode=0o777, kind=tarfile.REGTYPE):
        i = tarfile.TarInfo(name)
        i.mode, i.type, i.uid, i.gid = mode, kind, 1000, 1000
        i.uname = i.gname = "player"
        return i
    main = "BeachLifeRemaster-9.9/BeachLifeRemaster"
    cases = {
        main: 0o755,
        "BeachLifeRemaster-9.9/_internal/payload/wine.json": 0o644,
        "BeachLifeRemaster-9.9/_internal/libz.so.1": 0o644,
        "README.md": 0o644,
    }
    for name, want in cases.items():
        got = br.tidy(info(name), main)
        assert (got.mode, got.uid, got.gid, got.uname, got.gname) == (
            want, 0, 0, "", "")
    assert br.tidy(info("BeachLifeRemaster-9.9/_internal", kind=tarfile.DIRTYPE),
                   main).mode == 0o755


def test_the_linux_tarball_has_no_world_writable_member(br, tmp_path):
    _tree(tmp_path, "BeachLifeRemaster")
    for p in tmp_path.rglob("*"):
        os.chmod(p, 0o777)          # as on drvfs (on Windows: what it allows)
    out = br.build("linux", tmp_path, "9.9")
    with tarfile.open(out) as t:
        modes = {m.name: m.mode for m in t.getmembers()}
    main = "BeachLifeRemaster-9.9/BeachLifeRemaster"
    assert modes.pop(main) == 0o755
    assert set(modes.values()) == {0o644}


@pytest.mark.parametrize("platform,name", [
    ("linux", "BeachLifeRemaster"), ("win32", "BeachLifeRemaster.exe")])
def test_the_exe_name_is_decided_once(br, platform, name):
    assert br.exe_name(platform) == name
