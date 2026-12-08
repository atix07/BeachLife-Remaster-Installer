"""Every refusal's first line fits its tile, measured with the real font.

The window shows only `messages[0]` (a refused disc in the disc tile, under
its name; a refused folder in the folder tile, under its path), cut with an
ellipsis when it runs out of lines. So that line must say what the copy is
and what the remaster needs within the room: 3 lines in the disc tile, 4 in
the folder tile (the path gives up its second line to a long message).
The rest of the messages go to Details.
"""
import hashlib
import tkinter.font as tkfont

import pytest

from discfix import build_disc, fake_pe

from installer import disc, editions, gui_fonts, gui_widgets as W, preflight
from installer.gui_layout import SIZE, TILES, TILE_PAD_X, TILE_RING, _wrap

DISC_LINES, FOLDER_LINES = 3, 4
WRAPPED = fake_pe((".text", ".cms_t", ".cms_d"), 5000)
FILES = {"BeachLife.exe": b"MZ" + b"e" * 3000, "Data/text_uk.ble": b"t" * 7000}


@pytest.fixture(scope="module")
def lines_of(tk_root):
    gui_fonts.register()
    font = tkfont.Font(root=tk_root, font=W.font(SIZE["tile_body"], "normal"))
    width = TILES[1][2] - TILES[1][0] - 2 * (TILE_RING + TILE_PAD_X)
    assert width == TILES[0][2] - TILES[0][0] - 2 * (TILE_RING + TILE_PAD_X)
    return lambda text: len(_wrap(font, text, width, 99))


def _first_line(tmp_path, monkeypatch, **kw):
    _, man = build_disc(tmp_path / "en", FILES)
    header = b"MZ" + b"1" * 3000
    monkeypatch.setattr(disc, "V10_EXE_MD5", hashlib.md5(header).hexdigest())
    iso, _ = build_disc(tmp_path / "other", {**FILES, "BeachLife.exe": WRAPPED},
                        header_files={"BeachLife.exe": header}, **kw)
    with disc.open_source(iso) as source:
        return disc.recognise(source, disc.load_manifest(man)).messages[0]


@pytest.mark.parametrize("layout", [
    dict(comp_group="EURO Comp", uncomp_group="EURO Uncomp",
         extra_groups=[(f"Ess_{e.name}", {"BeachLife.ini": b"x"})
                       for e in editions.EDITIONS[1:]]),
    dict(),                                             # a UK disc
    dict(comp_group="Odd Comp", uncomp_group="Odd Uncomp",      # "a Beach Life disc"
         extra_groups=[("Blanks", {"Music/x": b"x"})]),
])
def test_a_disc_refusal_fits_the_disc_tile(tmp_path, monkeypatch, lines_of, layout):
    first = _first_line(tmp_path, monkeypatch, **layout)
    assert "version 1.0, copy-protected" in first and first.endswith(disc.NEEDS_ENGLISH_CD)
    assert lines_of(first) <= DISC_LINES, first


@pytest.mark.parametrize("edition", editions.EDITIONS, ids=lambda e: e.name)
@pytest.mark.parametrize("exe", ["BeachLife.exe", "BeachLife-backup.exe"])
def test_a_protected_folder_refusal_fits_the_folder_tile(tmp_path, lines_of, edition, exe):
    path = tmp_path / exe
    path.write_bytes(WRAPPED)
    first = preflight._protected(tmp_path, edition, path).messages[0]
    assert first.endswith(preflight.NEEDS_ENGLISH_EXE)
    assert lines_of(first) <= FOLDER_LINES, first


def test_the_v10_refusal_fits_the_folder_tile(lines_of):
    assert preflight.V10_MESSAGES[0].endswith(preflight.NEEDS_ENGLISH_EXE)
    assert lines_of(preflight.V10_MESSAGES[0]) <= FOLDER_LINES


def test_the_us_refusals_fit_their_tiles(tmp_path, lines_of):
    (tmp_path / "SpringBreak.exe").write_bytes(b"MZ")
    folder = preflight.check(tmp_path).messages[0]
    assert folder.startswith("This is the US") and lines_of(folder) <= FOLDER_LINES
    disc_line = "This is the US Virtual Resort: Spring Break disc. " + disc.NEEDS_ENGLISH_CD
    assert lines_of(disc_line) <= DISC_LINES
