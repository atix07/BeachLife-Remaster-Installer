"""gui_fonts: the launcher's one bundled font, Nunito, registered privately on
Windows; a system fallback whenever it cannot be had."""
import struct
import subprocess
import sys

import pytest

from installer import gui_art, gui_fonts
from paths import ROOT

FONTS = ROOT / "assets" / "launcher" / "fonts"
FILES = ["Nunito-Regular.ttf", "Nunito-Bold.ttf", "Nunito-ExtraBold.ttf"]


def _fallback(platform):
    return "Segoe UI" if platform == "win32" else "DejaVu Sans"


@pytest.fixture
def calls(monkeypatch):
    """Every private registration, recorded instead of made."""
    seen = []

    def add(path):
        seen.append(path)
        return True

    monkeypatch.setattr(gui_fonts, "_add_private_font", add)
    return seen


def _fonts(d):
    for name in FILES:
        (d / name).write_bytes(b"\x00\x01\x00\x00fake")
    return d


def test_register_falls_back_when_files_are_missing(tmp_path, calls):
    assert gui_fonts.register(dirs=[tmp_path]) == _fallback(sys.platform)
    assert calls == []


def test_register_falls_back_when_one_weight_is_missing(tmp_path, calls, monkeypatch):
    monkeypatch.setattr(gui_fonts.sys, "platform", "win32")
    _fonts(tmp_path)
    (tmp_path / "Nunito-ExtraBold.ttf").unlink()
    assert gui_fonts.register(dirs=[tmp_path]) == "Segoe UI"
    assert calls == []


def test_register_adds_each_ttf_privately_on_windows(tmp_path, calls, monkeypatch):
    monkeypatch.setattr(gui_fonts.sys, "platform", "win32")
    empty, full = tmp_path / "empty", tmp_path / "full"
    empty.mkdir()
    full.mkdir()
    _fonts(full)
    assert gui_fonts.register(dirs=[empty, full]) == "Nunito"
    assert sorted(calls) == sorted(str(full / n) for n in FILES)


def test_register_falls_back_when_windows_refuses(tmp_path, monkeypatch):
    monkeypatch.setattr(gui_fonts.sys, "platform", "win32")
    monkeypatch.setattr(gui_fonts, "_add_private_font", lambda path: False)
    assert gui_fonts.register(dirs=[_fonts(tmp_path)]) == "Segoe UI"


def test_register_off_windows_is_the_fallback_for_now(tmp_path, calls, monkeypatch):
    """Linux registration is stage 4; until then it never touches ctypes."""
    monkeypatch.setattr(gui_fonts.sys, "platform", "linux")
    assert gui_fonts.register(dirs=[_fonts(tmp_path)]) == "DejaVu Sans"
    assert calls == []


def test_the_default_dirs_are_the_launcher_dirs():
    assert gui_fonts.font_dirs() == [d / "fonts" for d in gui_art.launcher_dirs()]


def test_heavy_names_the_extrabold_family():
    """The static ExtraBold is its own GDI family; the fallbacks use bold."""
    assert gui_fonts.heavy("Nunito") == ("Nunito ExtraBold", "normal")
    assert gui_fonts.heavy("Segoe UI") == ("Segoe UI", "bold")


def test_ctypes_is_only_reached_on_the_windows_path():
    """`ctypes.windll` does not exist on Linux: the module must not touch
    ctypes at import, only inside the Windows registration."""
    assert "ctypes" not in vars(gui_fonts)
    code = ("import sys; sys.platform = 'linux'; "
            "from installer import gui_fonts; print(gui_fonts.register())")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "DejaVu Sans"


def _tables(path):
    data = path.read_bytes()
    assert data[:4] == b"\x00\x01\x00\x00", path.name
    n = struct.unpack(">H", data[4:6])[0]
    return {data[12 + 16 * i:16 + 16 * i] for i in range(n)}


@pytest.mark.parametrize("name", FILES)
def test_the_bundled_fonts_are_static_ttfs(name):
    tables = _tables(FONTS / name)
    assert b"glyf" in tables and b"fvar" not in tables and b"gvar" not in tables


def test_the_licence_and_its_record_travel_with_them():
    assert "SIL Open Font License" in (FONTS / "OFL.txt").read_text(encoding="utf-8")
    readme = (FONTS / "README.md").read_text(encoding="utf-8")
    assert "github.com/googlefonts/nunito" in readme
    for name in FILES:
        assert name in readme
