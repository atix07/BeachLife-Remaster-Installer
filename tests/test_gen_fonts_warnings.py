"""gen_fonts on a machine that is not the development one.

- T12-M1: the --match-weight search can end at its maximum without reaching
  the stock weight, or settle on a render whose 'H' is not the cap height
  (another Arial / Tahoma version). Either one is printed as a WARNING and
  the font is still written. It is never an error: a player's install must
  not abort and roll back over a font that is a pixel off. The header
  pointSize stays the cap, so the rows of the drop-downs cannot drift.
  make_hud_tier passes the warning on to its own output, which is the
  installer's log.
- m3: the default TrueType fonts follow %WINDIR%, as make_hud_tier.BOLD_TTF
  does, so a Windows installed on another drive still finds Arial.
"""
import os

import pytest

import gen_fonts as G
import make_hud_tier as M

ARIAL = G.windows_font("arial.ttf")
needs_arial = pytest.mark.skipif(not os.path.isfile(ARIAL), reason="no Arial")
CODEPOINTS = [ord(c) for c in "HAWxyz"]


def _atlas(weight):
    return G.build_atlas(ARIAL, 13, CODEPOINTS, weight=weight)


@needs_arial
def test_weight_search_at_its_maximum_warns_and_goes_on(capsys):
    *_, wr = _atlas((10, 11, 10 ** 9, 1.25))      # a weight no render reaches
    out = capsys.readouterr().out
    assert wr.k == G.MAX_EMBOLDEN
    assert "WARNING" in out and "maximum" in out


@needs_arial
def test_cap_rows_off_the_cap_warn(capsys, monkeypatch):
    real = G.cap_rows
    monkeypatch.setattr(G, "cap_rows", lambda cell, row_h: real(cell, row_h) + 1)
    _atlas((10, 11, 0, 1.25))
    out = capsys.readouterr().out
    assert "WARNING" in out and "cap" in out


@needs_arial
def test_a_normal_search_is_silent(capsys):
    *_, wr = _atlas((10, 11, 0, 1.25))
    assert "WARNING" not in capsys.readouterr().out


def test_make_hud_tier_passes_warnings_on(capsys):
    M.forward_warnings("GuiFont8x15", "Data/Fonts/GuiFont8x15.dat\n"
                       "  WARNING: something\nwrote 3 files\n")
    assert capsys.readouterr().out == "  font GuiFont8x15:   WARNING: something\n"


def test_default_fonts_follow_windir(monkeypatch):
    monkeypatch.setenv("WINDIR", r"D:\Win")
    assert G.windows_font("arial.ttf") == os.path.join(r"D:\Win", "Fonts", "arial.ttf")
    monkeypatch.delenv("WINDIR")
    assert G.windows_font("arial.ttf") == os.path.join(r"C:\Windows", "Fonts", "arial.ttf")
