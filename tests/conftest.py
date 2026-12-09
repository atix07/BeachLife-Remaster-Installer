"""Shared test fixtures.

`scripts/` is a flat directory of tools, not a package. Putting it on
`sys.path` here is the same thing Python does for the tools themselves --
they cross-import each other (`loading_frame` -> `patch_beachlife`) because
the interpreter puts a script's own directory first.
"""
import dataclasses
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from paths import GAME_BACKUP, GAME_ROOT, PRISTINE_EXE, ROOT, have_game   # noqa: E402

SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


@pytest.fixture
def pristine_game(tmp_path):
    """A minimal, genuinely pristine Beach Life install.

    Only what the installer touches: the exe, the four GUI scripts,
    text_uk.ble, Screens, Fonts and the sprite archive -- plus the twelve
    island maps, which it only READS (--wide-zoom chooses its sea from them). Built from a
    development install's `modding/backup/`, so it is the real original data
    rather than a stub -- which is the only way an install into it can be
    compared against a known-good build.

    And the two DLLs the exe imports from its own folder: the game's JPEG
    library `ijl15.dll` (the install renames it to `ijl15_game.dll` and puts
    the remaster's loader in its place) and `Mss32.dll`, so an installed
    copy can be started in the loader's report mode (`loader_lib.run`). The
    library comes from the development folder: its `ijl15_game.dll` once that
    folder runs the loader, else its `ijl15.dll`.
    """
    return build_pristine_game(tmp_path / "game")


def build_pristine_game(game):
    """`pristine_game`'s folder, built at `game` (for fixtures of a wider
    scope). Skips the test without a development install."""
    if not have_game():
        pytest.skip("no development Beach Life install (set BEACHLIFE_DIR)")
    library = next((GAME_ROOT / n for n in ("ijl15_game.dll", "ijl15.dll")
                    if (GAME_ROOT / n).is_file()), None)
    if library is None or not (GAME_ROOT / "Mss32.dll").is_file():
        pytest.skip("the development install has no ijl15.dll or Mss32.dll")

    (game / "Data" / "Script").mkdir(parents=True)
    shutil.copy2(PRISTINE_EXE, game / "BeachLife.exe")
    shutil.copy2(library, game / "ijl15.dll")
    shutil.copy2(GAME_ROOT / "Mss32.dll", game / "Mss32.dll")
    shutil.copy2(GAME_BACKUP / "text_uk.ble", game / "Data" / "text_uk.ble")
    shutil.copytree(GAME_BACKUP / "Screens", game / "Data" / "Screens")
    shutil.copytree(GAME_BACKUP / "Fonts", game / "Data" / "Fonts")
    shutil.copytree(GAME_BACKUP / "Script" / "GUI",
                    game / "Data" / "Script" / "GUI")
    sprites = game / "Data" / "Sprites"
    sprites.mkdir()
    shutil.copy2(GAME_BACKUP / "Sprites" / "BLSprite.hdr",
                 sprites / "BLSprite.hdr")
    shutil.copy2(GAME_BACKUP / "Sprites" / "BLSprite.dat",
                 sprites / "BLSprite.dat")
    for biz in sorted((GAME_ROOT / "Data" / "Scenario").glob("Scenario*/scenario*.biz")):
        dst = game / "Data" / "Scenario" / biz.parent.name / biz.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(biz, dst)
    return game


@pytest.fixture(scope="session")
def tk_root():
    """ONE Tk interpreter for the whole run. Creating a second one in the
    same process intermittently fails on Windows ("Can't find a usable
    tk.tcl"), which skipped the GUI tests as "no display" now and then."""
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture(scope="session")
def render_lib(tmp_path_factory):
    """The fast-render x64 test library (`render_lib.py`), built ONCE per
    session for every test module, with its worker pool started. Skips
    without MSVC."""
    from render_lib import build_render_lib
    return build_render_lib(tmp_path_factory.mktemp("render_test_lib"))


# --- no test reaches the network or the launcher's real data folder -----------
#
# The launcher keeps its data (the patch cache, Wine, launcher.json) in
# %LOCALAPPDATA%\BeachLifeRemaster on Windows and under the XDG folders on
# Linux. Every test gets its own, empty, on the pytest basetemp: a test that
# forgot to redirect it once downloaded a patch into the owner's real folder
# on C:. And every connection off the loopback is refused, by name lookup or
# by connect, and fails the test that tried, even when the code under test
# swallowed the error: the local test servers on 127.0.0.1 keep working.

_LAUNCHER_HOMES = ("LOCALAPPDATA", "XDG_DATA_HOME", "XDG_CONFIG_HOME")


def _listing(folder):
    try:
        return sorted((str(p.relative_to(folder)), p.stat().st_size,
                       p.stat().st_mtime_ns) for p in folder.rglob("*"))
    except OSError:
        return None


@pytest.fixture(scope="session", autouse=True)
def _real_data_dir_untouched():
    """The launcher's real data folders hold, after the run, what they held
    before it (a folder that appears is a change too)."""
    from installer.platforms import linux, windows
    folders = [windows.data_dir(), linux.data_dir(), linux.config_dir()]
    before = {f: _listing(f) if f.is_dir() else None for f in folders}
    yield
    changed = [str(f) for f in folders
               if (_listing(f) if f.is_dir() else None) != before[f]]
    assert not changed, f"the test run changed the launcher's real data: {changed}"


_LOOPBACK_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost"}


def _is_loopback(host) -> bool:
    import ipaddress
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host is None:
        return True                   # getaddrinfo(None, ...): the local host
    host = str(host).strip("[]").lower()
    if host in _LOOPBACK_NAMES or host == "":
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def _no_outside_world(monkeypatch, tmp_path_factory):
    """The launcher's data folders in a fresh folder on the basetemp, and no
    connection or name lookup off the loopback (see above)."""
    import socket
    home = tmp_path_factory.mktemp("launcher-home")
    for name in _LAUNCHER_HOMES:
        monkeypatch.setenv(name, str(home / name.lower()))

    tried = []
    real_getaddrinfo = socket.getaddrinfo
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def refused(host):
        tried.append(str(host))
        return OSError(f"the tests may not reach the network ({host})")

    def getaddrinfo(host, *args, **kwargs):
        if not _is_loopback(host):
            raise refused(host)
        return real_getaddrinfo(host, *args, **kwargs)

    def check(sock, address):
        family = getattr(socket, "AF_UNIX", None)
        if sock.family != family and isinstance(address, tuple) \
                and not _is_loopback(address[0]):
            raise refused(address[0])

    def connect(sock, address):
        check(sock, address)
        return real_connect(sock, address)

    def connect_ex(sock, address):
        check(sock, address)
        return real_connect_ex(sock, address)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    yield tried
    assert not tried, f"the test tried to reach the network: {tried}"


@pytest.fixture
def network_attempts(_no_outside_world):
    """The hosts this test tried to reach (each refused). A test of the
    guard itself empties it once it has checked the refusals."""
    return _no_outside_world


def accept_v10_exe(monkeypatch, data: bytes):
    """Make the pinned Polish patch's old exe the fake v1.0 exe `data` (its
    patch checksum and size), so preflight takes a synthetic v1.0 folder
    whose exe is `data` as the copy that patch updates."""
    from installer import patch_fetch, preflight, v11patch
    real = patch_fetch.load_pinned

    def load(path=None):
        pinned = dict(real(path))
        pin = pinned[preflight.PATCH_PL]
        pinned[preflight.PATCH_PL] = dataclasses.replace(
            pin, old_exe=(v11patch.checksum(data), len(data)))
        return pinned
    monkeypatch.setattr(patch_fetch, "load_pinned", load)


@pytest.fixture(autouse=True)
def _restore_windir():
    """On Linux `runner.install` points WINDIR at the payload's stand-in
    fonts for the rest of the process, as it must for the tools. In a test
    run that payload is a temp folder: put WINDIR back after each test so no
    later test, or the font tools it starts, reads fonts from it. On Windows
    the runner never sets WINDIR and this changes nothing."""
    before = os.environ.get("WINDIR")
    yield
    if before is None:
        os.environ.pop("WINDIR", None)
    else:
        os.environ["WINDIR"] = before


_DIALOGS = {
    "messagebox": ("showinfo", "showwarning", "showerror", "askquestion",
                   "askokcancel", "askyesno", "askyesnocancel",
                   "askretrycancel"),
    "filedialog": ("askopenfilename", "askopenfilenames", "askopenfile",
                   "askopenfiles", "asksaveasfilename", "asksaveasfile",
                   "askdirectory"),
}


@pytest.fixture(autouse=True)
def _no_real_dialogs(monkeypatch):
    """No test may open a real dialog: on a desktop it blocks the run for
    good (a hang on Linux's Xvfb, an open window on Windows). Every Tk dialog
    function raises instead; a test that expects a dialog replaces the one it
    needs with its own stand-in (monkeypatch, after this)."""
    if "tkinter" not in sys.modules:
        try:
            import tkinter  # noqa: F401
        except ImportError:
            yield
            return
    import tkinter.filedialog
    import tkinter.messagebox

    def refuse(module, name):
        def dialog(*args, **kwargs):
            raise AssertionError(
                f"the test opened a real dialog: tkinter.{module}.{name}")
        return dialog

    for module, names in _DIALOGS.items():
        target = getattr(tkinter, module)
        for name in names:
            monkeypatch.setattr(target, name, refuse(module, name))
    yield


@pytest.fixture
def as_windows(monkeypatch):
    """The platform layer as Windows has it, for a test of Windows behaviour
    that must also run on Linux (on Windows it is the real one, unchanged).
    Only what the platform decides by name is Windows's here: `NAME`, and the
    advice for an unwritable folder; the rest is the running system's, so a
    test never reaches the Windows API from Linux."""
    from installer import platforms
    real = platforms.current()
    if sys.platform == "win32":
        return real
    import types
    from installer.platforms import windows
    fake = types.SimpleNamespace(**{n: getattr(real, n) for n in real.INTERFACE})
    fake.NAME = "windows"
    fake.unwritable_advice = windows.unwritable_advice
    monkeypatch.setattr(platforms, "current", lambda: fake)
    return fake


@pytest.fixture(scope="session")
def stand_in_windir(tmp_path_factory):
    """The WINDIR for the font tools on Linux (the stand-in fonts, laid out
    as the payload carries them); None on Windows, which has the real ones."""
    if sys.platform == "win32":
        return None
    import stand_in_fonts
    return stand_in_fonts.build(tmp_path_factory.mktemp("stand-in-fonts"))


@pytest.fixture(scope="module")
def stand_in_fonts_used(stand_in_windir):
    """The font tools read the stand-ins on Linux for this module (see
    `stand_in_fonts.use`). Windows: the real fonts, as always."""
    import stand_in_fonts
    with pytest.MonkeyPatch.context() as mp:
        stand_in_fonts.use(mp, stand_in_windir)
        yield


def pytest_collection_modifyitems(config, items):
    """`linux_only` / `windows_only` tests are skipped on the other system."""
    on_windows = sys.platform == "win32"
    skip_linux = pytest.mark.skip(reason="needs Linux")
    skip_windows = pytest.mark.skip(reason="needs Windows")
    for item in items:
        if "linux_only" in item.keywords and on_windows:
            item.add_marker(skip_linux)
        if "windows_only" in item.keywords and not on_windows:
            item.add_marker(skip_windows)


@pytest.fixture(scope="session")
def wrapped_v11_exe(tmp_path_factory):
    """The SecuROM-wrapped v1.1 exe: the official Polish patch applied (by
    installer.v11patch) to a copy of the European v1.0 install's files. Built
    once per session, in a tmp folder; the owner's files are only read."""
    from installer import v11patch
    from paths import PATCH_ZIPS, V10_DIR, have_patch, have_v10
    name = "blife11pl.zip"
    if not have_v10() or not have_patch(name):
        pytest.skip(f"needs the European v1.0 install ({V10_DIR}) and {name} "
                    f"({PATCH_ZIPS})")
    patch = v11patch.read_zip(PATCH_ZIPS / name)
    game = tmp_path_factory.mktemp("wrapped_v11") / "game"
    for e in patch.entries:
        rel = e.name.replace("\\", "/")
        dst = game / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(V10_DIR / rel, dst)
    plan = v11patch.prescan(patch, game)
    v11patch.apply(patch, game, plan, lambda line: None)
    exe = game / "BeachLife.exe"
    assert exe.is_file()
    return exe


# The European copy's language files, as globs under its folder: every
# language's text, menu script and Polish's own HUD, win screen and fonts.
# PhotoPol16 too: GUI_Polish.ble declares it, and the English install, which
# has the GuiFontPol* set, does not have it.
LOCALISED_FILES = ("Data/text_*.ble", "Data/Script/GUI/MainMenu_*.ble",
                   "Data/Script/GUI/GUI_Polish.ble",
                   "Data/Script/GUI/gamewon_pol.ble", "Data/Fonts/GuiFontPol*",
                   "Data/Fonts/PhotoPol16*")


@pytest.fixture(scope="session")
def localised_v11_files(tmp_path_factory):
    """The European copy's language files at v1.1, in a staging folder laid
    out like a game folder (`Data/...`). Only those files are copied from the
    European v1.0 install, and the official Polish patch (installer.v11patch)
    brings them to v1.1 there; the patch's other entries are absent, which its
    prescan skips. Staged once per session; the owner's files are only read.
    Each staged file the patch's run on the real install also produced is
    checked against that run's size and md5."""
    from installer import v11patch
    from paths import PATCH_ZIPS, V10_AFTER_JSON, V10_DIR, have_patch, have_v10
    name = "blife11pl.zip"
    if not have_v10() or not have_patch(name):
        pytest.skip(f"needs the European v1.0 install ({V10_DIR}) and {name} "
                    f"({PATCH_ZIPS})")
    stage = tmp_path_factory.mktemp("localised_v11") / "stage"
    for pattern in LOCALISED_FILES:
        for src in sorted(V10_DIR.glob(pattern)):
            dst = stage / src.relative_to(V10_DIR)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    patch = v11patch.read_zip(PATCH_ZIPS / name)
    plan = v11patch.prescan(patch, stage)
    assert plan.todo, "the staged files should need the update"
    v11patch.apply(patch, stage, plan, lambda line: None)

    after = {k.replace("\\", "/").lower(): v for k, v in
             json.loads(V10_AFTER_JSON.read_text(encoding="utf-8")).items()}
    for path in stage.rglob("*"):
        if path.is_file():
            rel = path.relative_to(stage).as_posix().lower()
            data = path.read_bytes()
            assert rel in after, rel
            assert [len(data), hashlib.md5(data).hexdigest()] == after[rel], rel
    return stage


def add_localised_files(game, files):
    """Copy the staged European language files (`localised_v11_files`) over
    a game folder, as the player would from their own European copy."""
    for src in files.rglob("*"):
        if src.is_file():
            dst = game / src.relative_to(files)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)


@pytest.fixture
def localised_v11_game(pristine_game, localised_v11_files):
    """The English `pristine_game` holding every language of the European
    copy at v1.1 (`localised_v11_files` copied over it), with `Language=5`.
    The exe stays the unprotected English one: the spec's in-game route, a
    language from the player's own European copy."""
    add_localised_files(pristine_game, localised_v11_files)
    (pristine_game / "BeachLife.ini").write_bytes(
        b"[Language]\r\nLanguage=5\r\n")
    return pristine_game
