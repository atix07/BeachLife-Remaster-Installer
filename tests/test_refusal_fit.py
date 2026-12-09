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

from installer import (disc, editions, gui_fonts, launch, gui_widgets as W, patch_fetch,
                       preflight, runner)
from installer.gui_layout import SIZE, TILES, TILE_PAD_X, TILE_RING, _wrap

DISC_LINES, FOLDER_LINES = 3, 4
WRAPPED = fake_pe((".text", ".cms_t", ".cms_d"), 5000)
FILES = {"BeachLife.exe": b"MZ" + b"e" * 3000, "Data/text_uk.ble": b"t" * 7000}


# The launcher's window scale runs from 0.5 (the floor of gui._scale_for) to 2.5;
# the tile text is laid out at that scale (font and width both round to
# whole pixels, so the wrap differs from scale to scale).
SCALES = [0.5 + 0.05 * k for k in range(41)]


@pytest.fixture(scope="module")
def lines_of(tk_root):
    gui_fonts.register()
    base = TILES[1][2] - TILES[1][0] - 2 * (TILE_RING + TILE_PAD_X)
    assert base == TILES[0][2] - TILES[0][0] - 2 * (TILE_RING + TILE_PAD_X)
    fonts = {}

    def measure(text, scale=1.0):
        """How many tile lines `text` takes at window scale `scale`."""
        if scale not in fonts:
            fonts[scale] = tkfont.Font(
                root=tk_root, font=W.font(round(SIZE["tile_body"] * scale),
                                          "normal"))
        return len(_wrap(fonts[scale], text, round(base * scale), 99))

    def widest(text):
        """The most lines `text` takes at any scale of the launcher's range."""
        return max(measure(text, sc) for sc in SCALES)

    measure.widest = widest
    return measure


def _first_line(tmp_path, monkeypatch, **kw):
    _, man = build_disc(tmp_path / "en", FILES)
    header = b"MZ" + b"1" * 3000
    monkeypatch.setattr(disc, "V10_EXE_MD5", hashlib.md5(header).hexdigest())
    iso, _ = build_disc(tmp_path / "other", {**FILES, "BeachLife.exe": WRAPPED},
                        header_files={"BeachLife.exe": header}, **kw)
    with disc.open_source(iso) as source:
        return disc.recognise(source, disc.load_manifest(man)).messages[0]


@pytest.mark.parametrize("layout", [
    dict(comp_group="Odd Comp", uncomp_group="Odd Uncomp",      # "a Beach Life disc"
         extra_groups=[("Blanks", {"Music/x": b"x"})]
         + [(f"Ess_{e.name}", {"BeachLife.ini": b"x"}) for e in editions.EDITIONS[1:]]),
])
def test_a_disc_refusal_fits_the_disc_tile(tmp_path, monkeypatch, lines_of, layout):
    # The UK and European layouts are installed; a layout the launcher does
    # not know is the longest refusal left.
    first = _first_line(tmp_path, monkeypatch, **layout)
    assert "version 1.0, copy-protected" in first and first.endswith("cannot unpack.")
    assert lines_of.widest(first) <= DISC_LINES, first


@pytest.mark.parametrize("edition", editions.EDITIONS, ids=lambda e: e.name)
@pytest.mark.parametrize("exe", ["BeachLife.exe", "BeachLife-backup.exe"])
def test_a_protected_folder_refusal_fits_the_folder_tile(tmp_path, lines_of, edition, exe):
    path = tmp_path / exe
    path.write_bytes(WRAPPED)
    first = preflight._protected(tmp_path, edition, path).messages[0]
    assert first.endswith(preflight.NOT_THE_BUILD)
    assert lines_of.widest(first) <= FOLDER_LINES, first


def test_the_v10_refusals_fit_their_tiles(tmp_path, monkeypatch, lines_of):
    """C1: a v1.0 copy the official patch the launcher uses does not update
    is refused before INSTALL (the folder tile), a v1.0 disc of such a
    pressing at recognition (the disc tile); and the update's last check,
    the exe it would leave not being the build (the folder tile)."""
    assert lines_of.widest(preflight.V10_NOT_COVERED) <= FOLDER_LINES
    assert preflight.V10_NOT_COVERED.endswith(preflight.NOTHING_CHANGED)
    for lay in disc.LAYOUTS:
        first = disc._not_covered(lay, list(lay.language_groups))[0]
        assert lines_of.widest(first) <= DISC_LINES, first
    after = runner.NOT_THE_BUILD_AFTER.format(file="BeachLife.exe")
    assert lines_of.widest(after) <= FOLDER_LINES, after


def test_the_v10_state_line_fits_the_folder_tile(lines_of):
    # v1.0 is no longer refused: its first line is the state, the update
    # notice an advisory (whose tile fit is the window's, Task 7).
    assert lines_of.widest(preflight.V10_STATE) <= FOLDER_LINES


def test_v10_notice_and_protected_line_fit_their_tile(lines_of):
    # The folder tile shows a v1.0 copy's notice as its line, under one line
    # of path: 4 lines. The protected line is the dock's detail (and an
    # advisory in a v1.1 copy's tile).
    assert lines_of.widest(preflight.V10_NOTICE) <= FOLDER_LINES
    assert lines_of.widest(preflight.PROTECTED_ADVISORY) <= FOLDER_LINES


def test_the_short_disc_notices_fit(lines_of):
    """A v1.0 / protected disc's dock line (launcher_state.DISC_V10,
    DISC_PROTECTED) would fit even the disc tile; the window test pins that
    the two together are whole on the dock's line."""
    from installer import launcher_state
    for text in (launcher_state.DISC_V10, launcher_state.DISC_PROTECTED,
                 f"{launcher_state.DISC_V10} {launcher_state.DISC_PROTECTED}"):
        assert lines_of.widest(text) <= DISC_LINES, text


def test_the_failed_texts_after_the_update_fit(lines_of):
    """Fix round 1, I-2: the failed screen's texts for a run that updated a
    v1.0 copy first. The window test pins them whole on the failed dock
    beside BACK; here, the tile measure."""
    from installer import gui_layout
    for text in (gui_layout.FAILED_UPDATED, gui_layout.FAILED_DISC_UPDATED):
        assert "version 1.1" in text and "original" not in text
        assert lines_of.widest(text) <= FOLDER_LINES, text


def _longest_picked(name):
    """A file a browser saved twice, as a player would pick it."""
    stem, dot, ext = name.rpartition(".")
    return f"{stem} (1).{ext}"


@pytest.mark.parametrize("name", sorted(patch_fetch.load_pinned()))
def test_the_download_texts_fit_the_folder_tile(lines_of, name):
    """A refused install's reason is the folder tile's line (one line of
    path above it): the download failed, or the picked file is not the
    patch, with every pinned name and size."""
    pin = patch_fetch.load_pinned()[name]
    failed = patch_fetch.DOWNLOAD_FAILED.format(name=pin.name, size=pin.size)
    assert lines_of.widest(failed) <= FOLDER_LINES, failed
    wrong = patch_fetch.WRONG_PICK.format(file=_longest_picked(name), name=name)
    assert lines_of.widest(wrong) <= FOLDER_LINES, wrong


def _evidences(edition):
    return (f"BeachLife.ini sets Language={edition.index}",
            f"Data\\{edition.text} is present")


def _refusals(tmp_path):
    """Every preflight refusal's first line a v1.0 copy can meet once it is
    updated, for every edition and both kinds of evidence."""
    (tmp_path / "BeachLife.exe").write_bytes(b"MZ" + b"x" * 100)
    for e in editions.EDITIONS:
        for ev in _evidences(e):
            yield preflight._missing_fonts(tmp_path, e, ev, ["p"]).messages[0]
            yield preflight._unsupported_edition(tmp_path, e, ev, ["p"]).messages[0]
        yield preflight._unfit_hud(tmp_path, e, ["p"]).messages[0]
        yield preflight._scripts_modified(tmp_path, e, ["p"]).messages[0]


def test_a_refusal_after_the_update_fits_the_tile(tmp_path, lines_of):
    """After the update the refusal's reason (its "Nothing has been
    changed." dropped) is the tile's line, and "The game was updated to
    version 1.1, and stays so; nothing else has been changed." the dock's
    detail (runner.Refused.detail)."""
    for first in _refusals(tmp_path):
        reason = runner._updated_reason(first)
        assert preflight.NOTHING_CHANGED not in reason
        assert lines_of.widest(reason) <= FOLDER_LINES, reason
    offered = [e.name for e in editions.EDITIONS if e.name != "Italian"]
    language = runner._updated_reason(
        runner._language_refusal("Italian", offered))
    assert lines_of.widest(language) <= FOLDER_LINES, language
    assert lines_of.widest(runner.UPDATED_ONLY) <= FOLDER_LINES


@pytest.mark.parametrize("edition", editions.EDITIONS, ids=lambda e: e.name)
def test_the_left_out_line_fits_the_folder_tile(lines_of, edition):
    """An advisory in the folder tile; the problem itself is in Details."""
    line = preflight.LEFT_OUT.format(name=edition.name)
    assert line.endswith("The install remasters the other languages.")
    assert lines_of.widest(line) <= FOLDER_LINES, line


@pytest.mark.parametrize("edition", editions.EDITIONS, ids=lambda e: e.name)
def test_the_missing_fonts_refusal_fits_the_folder_tile(tmp_path, lines_of,
                                                        edition):
    """Task 4's refusal wrapped to 5 lines, so "Nothing has been changed."
    was cut off in the tile."""
    (tmp_path / "BeachLife.exe").write_bytes(b"MZ")
    for ev in _evidences(edition):
        first = preflight._missing_fonts(tmp_path, edition, ev,
                                         ["PhotoPol16.tiff is missing"]).messages[0]
        assert first.endswith(preflight.NOTHING_CHANGED)
        assert edition.name in first and ev in first and "Data\\Fonts" in first
        assert lines_of.widest(first) <= FOLDER_LINES, first


def test_the_language_block_fits_the_folder_tile(lines_of):
    """PLAY's refusal of a hand-set language, with the longest name and the
    longest raw value the launcher could show."""
    shown = [e.name for e in editions.EDITIONS] + ["Language=-2147483648",
                                                   "Language=" + "9" * 20]
    for name in shown:
        text = launch.LANGUAGE_NOT_REMASTERED.format(language=name)
        assert text.startswith("BeachLife.ini sets ")
        assert lines_of.widest(text) <= FOLDER_LINES, text


def test_the_us_refusals_fit_their_tiles(tmp_path, lines_of):
    (tmp_path / "SpringBreak.exe").write_bytes(b"MZ")
    folder = preflight.check(tmp_path).messages[0]
    assert folder.startswith("This is the US") and lines_of.widest(folder) <= FOLDER_LINES
    assert disc.US_DISC.startswith("This is the US Virtual Resort: Spring Break disc.")
    assert lines_of.widest(disc.US_DISC) <= DISC_LINES
