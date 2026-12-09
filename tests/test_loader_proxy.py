"""The loader DLL, part one (native/loader): the proxy and the trigger.

The loader takes the place of the game's `ijl15.dll`. Its six exports pass
straight on to the same ordinals of the player's own library, renamed
`ijl15_game.dll`; its DllMain hooks `msvcrt!__set_app_type`, which the game's
startup calls first (return address 0x004EE959). The hook logs its callers
to `BeachLifeRemaster.log` beside the exe; a caller other than the game's
startup whose checks fail is passed through and the hook stays armed (the
checks and the apply are tests/test_loader_apply.py's).

The native tests build the loader (observe and plain) and the 32-bit
`passcheck.exe` helper into pytest's temporary folder and run them in
scratch folders there; they skip without MSVC. The game-exe test runs the
PRISTINE exe in a scratch folder in report mode (BLR_LOADER_REPORT), where
the loader ends the process at the trigger, before WinMain: no window opens.
"""
import ctypes
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager

import pefile
import pytest

from paths import GAME_ROOT, PRISTINE_EXE, ROOT

TOOL = ROOT / "tools" / "build_render_dll.py"
ASSET_DLL = ROOT / "assets" / "loader" / "ijl15.dll"
LOADER_JSON = ROOT / "assets" / "loader" / "LOADER.json"
LOG = "BeachLifeRemaster.log"
TRIGGER = 0x004EE959
NAMES = ["ijlGetLibVersion", "ijlInit", "ijlFree", "ijlRead", "ijlWrite",
         "ijlErrorStr"]

pytestmark = pytest.mark.skipif(sys.platform != "win32",
                                reason="the loader is a Windows DLL")


def _tool():
    spec = importlib.util.spec_from_file_location("build_render_dll", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _game_library():
    """The player's JPEG library: ijl15_game.dll when the game root has been
    switched to the loader, else its ijl15.dll."""
    for name in ("ijl15_game.dll", "ijl15.dll"):
        p = GAME_ROOT / name
        if p.is_file():
            return p
    pytest.skip("no game ijl15.dll (needs the game)")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """The observe and plain loaders and passcheck.exe, built once."""
    tool = _tool()
    try:
        tool.find_vcvars("x86")
    except FileNotFoundError as exc:
        pytest.skip(f"no MSVC to build the loader: {exc}")
    base = tmp_path_factory.mktemp("loader_build")
    return {
        "observe": tool.build_loader(base / "observe", observe=True),
        "plain": tool.build_loader(base / "plain"),
        "passcheck": tool.build_passcheck(base / "passcheck"),
    }


@contextmanager
def _no_error_boxes():
    """No 'DLL not found' or crash box from a child: the error mode is
    inherited."""
    k32 = ctypes.windll.kernel32
    old = k32.SetErrorMode(0)           # read it (and set 0 for a moment)
    k32.SetErrorMode(old | 0x8003)      # FAILCRITICALERRORS, NOGPFAULTERRORBOX,
                                        # NOOPENFILEERRORBOX
    try:
        yield
    finally:
        k32.SetErrorMode(old)


def _run(exe, env_extra=None):
    env = dict(os.environ)
    env.pop("BLR_LOADER_REPORT", None)
    env.update(env_extra or {})
    with _no_error_boxes():
        return subprocess.run([str(exe)], cwd=exe.parent, env=env,
                              capture_output=True, text=True, timeout=60)


def _log_lines(folder):
    p = folder / LOG
    if not p.is_file():
        return None
    return p.read_text(encoding="ascii").splitlines()


def _passcheck_folder(tmp_path, built, which="observe", game_lib=True):
    folder = tmp_path / "run"
    folder.mkdir()
    shutil.copy2(built["passcheck"], folder / "passcheck.exe")
    shutil.copy2(built[which], folder / "ijl15.dll")
    if game_lib:
        shutil.copy2(_game_library(), folder / "ijl15_game.dll")
    return folder


def test_passcheck_calls_pass_through_and_the_hook_stays_armed(tmp_path, built):
    """__set_app_type called twice by something other than the game's startup:
    both calls work, both are logged as calls (the hook was put back after
    the first), and the JPEG call reaches the player's library."""
    folder = _passcheck_folder(tmp_path, built)
    r = _run(folder / "passcheck.exe")
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout.splitlines()
    assert out[:2] == ["set_app_type 1 returned", "set_app_type 2 returned"]
    assert out[2].startswith("version ")
    ptr = int(out[2].split()[1], 16)
    assert ptr != 0
    assert out[2].split()[2] != "0.0.0"          # the library's own numbers
    lines = _log_lines(folder)
    assert lines is not None and len(lines) == 2, lines
    assert all(l.startswith("call from 0x") for l in lines), lines
    assert not any("trigger" in l for l in lines)
    # two different call sites in passcheck
    assert lines[0] != lines[1]


def test_report_mode_does_not_stop_other_callers(tmp_path, built):
    """BLR_LOADER_REPORT ends the process only at the game's trigger."""
    folder = _passcheck_folder(tmp_path, built)
    r = _run(folder / "passcheck.exe", {"BLR_LOADER_REPORT": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(r.stdout.splitlines()) == 3
    assert [l[:12] for l in _log_lines(folder)] == ["call from 0x"] * 2


def test_without_the_game_library_nothing_starts(tmp_path, built):
    """ijl15_game.dll missing: Windows refuses to start the process (the
    static import), so no code of the loader or the program runs."""
    folder = _passcheck_folder(tmp_path, built, game_lib=False)
    r = _run(folder / "passcheck.exe")
    assert r.returncode != 0
    assert r.stdout == ""
    assert _log_lines(folder) is None


def test_the_plain_build_refuses_jpeg_calls(tmp_path, built):
    """The plain build's exports test the loader's own status, which only a
    successful apply sets: in passcheck (no patch file) the first JPEG call
    is refused (reason 7, exit 3). Report mode, so no message box."""
    folder = _passcheck_folder(tmp_path, built, which="plain")
    r = _run(folder / "passcheck.exe", {"BLR_LOADER_REPORT": str(folder / "report.txt")})
    assert r.returncode == 3, r.stdout + r.stderr
    assert r.stdout.splitlines() == ["set_app_type 1 returned",
                                     "set_app_type 2 returned"]
    lines = _log_lines(folder)
    assert [l[:12] for l in lines[:2]] == ["call from 0x"] * 2
    assert len(lines) == 3 and lines[2].startswith("refused: not applied at 0x"), lines


def test_the_pristine_game_triggers_the_hook(tmp_path, built):
    """The pristine exe beside the observe build, in report mode, with no
    patch file: the first and only caller the hook sees is the game's
    startup, at 0x004EE959, which the loader refuses (no patch file), ending
    the process there with code 3 (before WinMain)."""
    mss = GAME_ROOT / "Mss32.dll"
    if not (PRISTINE_EXE.is_file() and mss.is_file()):
        pytest.skip("needs the game (pristine exe and Mss32.dll)")
    folder = tmp_path / "game"
    folder.mkdir()
    shutil.copy2(PRISTINE_EXE, folder / "BeachLife.exe")
    shutil.copy2(mss, folder / "Mss32.dll")
    shutil.copy2(built["observe"], folder / "ijl15.dll")
    shutil.copy2(_game_library(), folder / "ijl15_game.dll")
    r = _run(folder / "BeachLife.exe", {"BLR_LOADER_REPORT": str(folder / "report.txt")})
    assert r.returncode == 3, r.stdout + r.stderr
    assert _log_lines(folder) == [f"trigger from 0x{TRIGGER:08X}",
                                  "refused: no patch file at 0x00000000"]


def _check_shape(path):
    pe = pefile.PE(str(path))
    assert pe.FILE_HEADER.Machine == 0x14C
    assert pe.FILE_HEADER.Characteristics & 0x2000              # a DLL
    imports = {d.dll.decode() for d in pe.DIRECTORY_ENTRY_IMPORT}
    assert {i.lower() for i in imports} == {"kernel32.dll", "user32.dll",
                                            "ijl15_game.dll"}
    exports = {e.ordinal: e.name.decode() for e in pe.DIRECTORY_ENTRY_EXPORT.symbols}
    assert exports == {i + 1: n for i, n in enumerate(NAMES)}
    # the player's library is imported by ordinal, the six the loader forwards
    game = [d for d in pe.DIRECTORY_ENTRY_IMPORT
            if d.dll.decode().lower() == "ijl15_game.dll"][0]
    assert sorted(i.ordinal for i in game.imports) == [1, 2, 3, 4, 5, 6]
    assert all(i.import_by_ordinal for i in game.imports)
    dc = pe.OPTIONAL_HEADER.DllCharacteristics
    assert dc & 0x40 and dc & 0x100                             # ASLR, NX


@pytest.mark.parametrize("which", ["observe", "plain"])
def test_built_dll_shape(built, which):
    _check_shape(built[which])


def test_committed_dll_shape():
    """The plain build in assets/loader (no compiler needed)."""
    _check_shape(ASSET_DLL)


def test_the_plain_build_is_reproducible(built):
    """/Brepro: the plain build made here is the committed one, byte for byte
    (when the toolset is the one LOADER.json records)."""
    rec = json.loads(LOADER_JSON.read_text(encoding="ascii"))
    if rec.get("toolset") != _tool()._cl_version():
        pytest.skip("a different MSVC toolset than LOADER.json's")
    assert hashlib.sha256(built["plain"].read_bytes()).hexdigest() == rec["dll_sha256"]
