"""The payload carries free stand-ins for the Windows fonts the font tools read.

On Linux there is no %WINDIR%\\Fonts. A later stage points WINDIR at
payload/fonts, so the stand-ins sit under the Windows file names in a Fonts/
folder. Windows keeps its own fonts and is not touched by any of this.
"""
import importlib
import sys

import pytest

from paths import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import build_payload                                            # noqa: E402

ASSET_DIR = ROOT / "assets" / "fonts"
LICENCES = ["LICENSE-Liberation.txt", "COPYING.LIB-Wine.txt"]


def test_the_stand_ins_are_in_assets():
    assert build_payload.FONT_STAND_INS == {
        "arial.ttf": "LiberationSans-Regular.ttf",
        "arialbd.ttf": "LiberationSans-Bold.ttf",
        "tahomabd.ttf": "tahomabd.ttf",
    }
    for src in build_payload.FONT_STAND_INS.values():
        data = (ASSET_DIR / src).read_bytes()
        assert data[:4] == b"\x00\x01\x00\x00", src


@pytest.fixture
def fonts_dir(tmp_path):
    build_payload.copy_fonts(str(tmp_path))
    return tmp_path / "fonts"


def test_the_payload_ships_them_under_windows_names(fonts_dir):
    for win_name, src in build_payload.FONT_STAND_INS.items():
        out = fonts_dir / "Fonts" / win_name
        assert out.is_file(), win_name
        assert out.read_bytes() == (ASSET_DIR / src).read_bytes()


def test_the_licences_travel_with_them(fonts_dir):
    for name in LICENCES + ["README.md"]:
        assert (fonts_dir / name).is_file(), name
        assert (fonts_dir / name).read_bytes() == (ASSET_DIR / name).read_bytes()


def test_the_tools_accept_the_folder(fonts_dir, monkeypatch):
    monkeypatch.setenv("WINDIR", str(fonts_dir))
    saved_path = list(sys.path)
    had = "gen_fonts" in sys.modules
    old = sys.modules.get("gen_fonts")
    sys.modules.pop("gen_fonts", None)
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        gen_fonts = importlib.import_module("gen_fonts")
        for name in ("arial.ttf", "arialbd.ttf"):
            assert (fonts_dir / "Fonts" / name).samefile(
                gen_fonts.windows_font(name))
    finally:
        sys.path[:] = saved_path
        sys.modules.pop("gen_fonts", None)
        if had:
            sys.modules["gen_fonts"] = old
