"""Shared test fixtures.

`scripts/` is a flat directory of tools, not a package. Putting it on
`sys.path` here is the same thing Python does for the tools themselves --
they cross-import each other (`loading_frame` -> `patch_beachlife`) because
the interpreter puts a script's own directory first.
"""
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
    """
    if not have_game():
        pytest.skip("no development Beach Life install (set BEACHLIFE_DIR)")

    game = tmp_path / "game"
    (game / "Data" / "Script").mkdir(parents=True)
    shutil.copy2(PRISTINE_EXE, game / "BeachLife.exe")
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
