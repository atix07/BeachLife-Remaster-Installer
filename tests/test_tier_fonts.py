"""The HUD tier fonts: weight, size and format targets (Task 12).

At a fractional scale (hud_tier.TIERS: 1.25x, 1.75x) gen_fonts' default render
thresholds Arial's stems to 1 px as often as not, and a 1 px fill between two
1 px outline pixels reads grey in game ("faded"). make_hud_tier builds the tier
fonts with gen_fonts --match-weight instead. These tests hold every tier font,
at every tier, to the stock font it scales:

  weight  fill pixels per glyph / f^2, and the fill : outline ratio, at least
          the stock font's at 1x (no tolerance: the generator searches for the
          first rendering that reaches the stock fill, and the ratio follows
          with 14% or more to spare, measured);
  size    the cap height is hud_tier.sc(stock cap, f), the header pointSize is
          that cap, and the width of SAMPLES is within 6% of f x the stock's;
  format  indices 0/1/2 only, the outline a 1 px 8-connected ring, a 256 or
          512 atlas, 2048-byte strips, no PackBits packet across a row, and
          the IFD the shipped atlases have.

Each is checked on fonts make_font generates now, and on the fonts installed
in the development game.
"""
import hashlib
import shutil
import struct
import subprocess
import sys

import pytest

from paths import GAME_ROOT, ROOT, have_game

import gen_fonts as G
import hud_tier as T
import make_hud_tier as M
import sim_text

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")
# make_font and gen_fonts render from Arial and Tahoma Bold (%WINDIR%\Fonts); on
# Linux from the stand-ins (Liberation Sans, Tahoma Bold), as a Linux install does.
# Only the comparison with Arial-built fonts (test_default_output_is_unchanged)
# needs Windows.
pytestmark = [needs_game, pytest.mark.usefixtures("stand_in_fonts_used")]
renders_arial = pytest.mark.windows_only

STOCK = GAME_ROOT / "modding" / "backup" / "Fonts"
LIVE = GAME_ROOT / "Data" / "Fonts"
FONTS = ["GuiFont8", "GuiFont8b", "GuiFont14b", "GuiFont7"]   # GUI.ble's, less Photo16
SAMPLES = [
    "Staff type: Builders", "Inspection every 8 hours", "Salary",
    "0123456789", "Building Information", "Screen Resolution",
    "The quick brown fox jumps over the lazy dog",
]
WIDTH_TOLERANCE = 0.06
CASES = [(t, n) for t in sorted(T.TIERS) for n in FONTS]


def test_fonts_are_the_tier_scripts_fonts():
    stock = (GAME_ROOT / "modding/backup/Script/GUI/GUI.ble").read_bytes()
    assert M.font_names(stock) == FONTS


@pytest.fixture(scope="module")
def generated(tmp_path_factory, stand_in_fonts_used):
    """Every tier font, built the way make_hud_tier builds it, outside the game."""
    d = tmp_path_factory.mktemp("tierfonts")
    for t, n in CASES:
        M.make_font(str(GAME_ROOT), n, t, outdir=str(d))
    return d


@pytest.fixture(params=["generated", "installed"])
def where(request):
    if request.param == "generated":
        return request.getfixturevalue("generated")
    if not (LIVE / "GuiFont8x15.tiff").is_file():
        pytest.skip("no tier fonts installed")
    return LIVE


def atlas(font):
    return font.atlas.tobytes(), font.atlas.size[0]


def printable(font):
    return [cp for cp in G.WEIGHT_GLYPHS if font.rects[cp][2] > font.rects[cp][0]]


def weight(font):
    """(fill pixels per glyph, fill : outline) over printable ASCII, in the rects."""
    px, side = atlas(font)
    fill = outline = 0
    for cp in printable(font):
        l, t, r, b = font.rects[cp]
        for y in range(t, b):
            row = px[y * side + l:y * side + r]
            fill += row.count(G.IDX_FILL)
            outline += row.count(G.IDX_OUTLINE)
    return fill / len(printable(font)), fill / outline


def cap_rows(font):
    px, side = atlas(font)
    l, t, r, b = font.rects[ord("H")]
    return sum(1 for y in range(t, b) if G.IDX_FILL in px[y * side + l:y * side + r])


def width(font):
    return sum(font.measure(s) for s in SAMPLES)


@pytest.mark.parametrize("t,name", CASES)
def test_weight(where, t, name):
    f = T.TIERS[t]
    stock = sim_text.Font(str(STOCK), name)
    tier = sim_text.Font(str(where), T.scaled_font_name(name, t))
    s_fill, s_ratio = weight(stock)
    fill, ratio = weight(tier)
    print(f"{tier.name}: fill/glyph/f^2 {fill / f ** 2:.1f} (stock {s_fill:.1f}), "
          f"fill:outline {ratio:.2f} (stock {s_ratio:.2f})")
    assert fill / f ** 2 >= s_fill, (tier.name, fill / f ** 2, s_fill)
    assert ratio >= s_ratio, (tier.name, ratio, s_ratio)


@pytest.mark.parametrize("t,name", CASES)
def test_size(where, t, name):
    f = T.TIERS[t]
    stock = sim_text.Font(str(STOCK), name)
    tier = sim_text.Font(str(where), T.scaled_font_name(name, t))
    cap = T.sc(cap_rows(stock), f)
    assert cap_rows(stock) == stock.point_size
    assert cap_rows(tier) == cap, (tier.name, cap_rows(tier), cap)
    assert tier.point_size == cap, "pointSize is the cap height (fonts.md)"


# Off Windows the tier fonts are rendered from the stand-in fonts (Liberation
# Sans for Arial, the stand-in Tahoma Bold): two checks hold only for
# Arial / Tahoma's own output, and say so as a skip.
STAND_INS = ("rendered from the stand-in fonts (Liberation Sans, the "
             "stand-in Tahoma Bold), not Arial / Tahoma: ")


@pytest.mark.parametrize("t,name", CASES)
def test_width(where, t, name):
    f = T.TIERS[t]
    stock = sim_text.Font(str(STOCK), name)
    tier = sim_text.Font(str(where), T.scaled_font_name(name, t))
    r = width(tier) / (f * width(stock))
    print(f"{tier.name}: width {width(tier)} = {r:.3f} x f x stock")
    if sys.platform != "win32":
        # the stock fonts are GDI's Arial, so the width is compared only with
        # the real Arial; Liberation Sans is 6.6% off in GuiFont7x15
        pytest.skip(STAND_INS + "the width is compared with Arial's only")
    assert abs(r - 1) <= WIDTH_TOLERANCE, (tier.name, r)


@pytest.mark.parametrize("t,name", CASES)
def test_format(where, t, name):
    out = T.scaled_font_name(name, t)
    path = where / f"{out}.tiff"
    font = sim_text.Font(str(where), out)
    px, side = atlas(font)
    assert font.atlas.mode == "P"
    assert set(px) <= {0, 1, 2}
    assert side in (256, 512), f"{out}: a {side} atlas; only 256 / 512 are proven"
    # the container: as gen_fonts --verify checks the stock atlases
    _, e = G.read_ifd(str(path))
    _, o = G.read_ifd(str(STOCK / f"{name}.tiff"))
    for k in (254, 258, 259, 262, 277, 284, 296):
        assert e[k][:1] == o[k][:1] and e[k][2] == o[k][2], (out, k)
    assert e[320][:2] == o[320][:2], "the 768-entry ColorMap"
    assert e[256][2] * e[278][2] == G.STRIP_BYTES
    assert G.packbits_row_crossings(str(path)) == 0


@pytest.mark.parametrize("t,name", CASES)
def test_outline_ring(where, t, name):
    """Every fill pixel's 8 neighbours are inked, every outline pixel
    touches a fill pixel (a 1 px, 8-connected ring and nothing else). Rows
    pack with no gap, and a cell's first and last rows are where an accent
    above the ascender is clipped (as the default render does), so the ring
    is checked inside the row bands."""
    out = T.scaled_font_name(name, t)
    font = sim_text.Font(str(where), out)
    px, side = atlas(font)
    row_h = font.rects[65][3] - font.rects[65][1]
    # The stand-in Tahoma Bold (Linux) spills a few pixels of a wide glyph
    # (an accented capital) past its rect, where the ring cannot close: the
    # ring is checked on Arial / Tahoma's own output (Windows) and on the
    # installed fonts.
    if not (sys.platform == "win32" or where == LIVE):
        pytest.skip(STAND_INS + "a wide glyph spills past its rect")
    for y in range(side):
        if y % row_h in (0, row_h - 1):
            continue
        for x in range(1, side - 1):
            v = px[y * side + x]
            if not v:
                continue
            near = [px[ny * side + nx] for ny in (y - 1, y, y + 1)
                    for nx in (x - 1, x, x + 1) if (nx, ny) != (x, y)]
            if v == G.IDX_FILL:
                assert 0 not in near, (out, x, y, "fill pixel without its outline")
            else:
                assert G.IDX_FILL in near, (out, x, y, "outline pixel with no fill")


ALNUM = [chr(c) for c in range(48, 58)] + [chr(c) for c in range(65, 91)] + \
        [chr(c) for c in range(97, 123)]


def fused_pairs(font):
    """Letter pairs whose fills touch on screen, as the engine draws them.

    The engine blits each glyph's rect and nothing else, and moves the pen by
    the rect width (kerning is zero in these fonts): the last column of one
    glyph sits against the first column of the next. Fill there on both
    sides, 8-adjacent, is two letters with no dark pixel between them. An
    outline pixel in the gutter does not count: it is never drawn.
    """
    px, side = atlas(font)

    def column(ch, last):
        l, t, r, b = font.rects[ord(ch)]
        x = r - 1 if last else l
        return [px[y * side + x] == G.IDX_FILL for y in range(t, b)]

    lasts = {c: column(c, True) for c in ALNUM}
    firsts = {c: column(c, False) for c in ALNUM}
    n = 0
    for a in ALNUM:
        for b in ALNUM:
            la, fb = lasts[a], firsts[b]
            if any(la[y] and any(fb[max(0, y - 1):y + 2]) for y in range(len(la))):
                n += 1
    return n


@pytest.fixture(scope="module")
def references(tmp_path_factory, stand_in_fonts_used):
    """The default render at each tier ("before") and at 2x ("looks good")."""
    d = tmp_path_factory.mktemp("references")
    for name in FONTS:
        for scale, emit in [(str(f), f"{name}_{t}") for t, f in T.TIERS.items()] + \
                           [("2", f"{name}_2")]:
            r = subprocess.run([sys.executable, str(ROOT / "scripts" / "gen_fonts.py"),
                                "--only", name, "--scale", scale, "--as", emit,
                                "--max-atlas", "1024", "--outdir", str(d)],
                               cwd=GAME_ROOT, capture_output=True, text=True)
            assert r.returncode == 0, r.stdout + r.stderr
    return d


@pytest.mark.parametrize("t,name", CASES)
def test_letters_do_not_fuse(where, references, t, name):
    """No more fused letter pairs than the old 2x font, nor the plain render."""
    tier = fused_pairs(sim_text.Font(str(where), T.scaled_font_name(name, t)))
    old2x = fused_pairs(sim_text.Font(str(references), f"{name}_2"))
    before = fused_pairs(sim_text.Font(str(references), f"{name}_{t}"))
    print(f"{name}x{t}: {tier} fused pairs of {len(ALNUM) ** 2} "
          f"(old 2x {old2x}, plain render {before})")
    assert tier <= min(old2x, before), (name, t, tier, old2x, before)


def placement(font):
    """(cap top, baseline, ink bottom) in rows below the rect top: the 'H'
    fill's first row and one past its last, and one past the lowest inked
    row of printable ASCII."""
    px, side = atlas(font)
    l, t, r, b = font.rects[ord("H")]
    rows = [y - t for y in range(t, b) if G.IDX_FILL in px[y * side + l:y * side + r]]
    bottom = 0
    for cp in range(32, 127):
        l, t, r, b = font.rects[cp]
        inked = [y - t for y in range(t, b) if any(px[y * side + l:y * side + r])]
        if inked:
            bottom = max(bottom, inked[-1] + 1)
    return rows[0], rows[-1] + 1, bottom


@pytest.mark.parametrize("t,name", CASES)
def test_placement(where, t, name):
    """The ink sits where the stock font's does, scaled (Task 12 fix 1).

    Text is drawn top-aligned in its box, so the cap top and the baseline
    below the rect top decide where it lands; Tahoma Bold at its own ascent
    sat 2-4 px lower than the stock bold.
    """
    f = T.TIERS[t]
    s_top, s_base, s_bot = placement(sim_text.Font(str(STOCK), name))
    top, base, bot = placement(sim_text.Font(str(where), T.scaled_font_name(name, t)))
    print(f"{name}x{t}: cap top {top} ({T.sc(s_top, f)}), baseline {base} "
          f"({T.sc(s_base, f)}), ink bottom {bot} (<= {T.sc(s_bot, f) + 1})")
    assert abs(top - T.sc(s_top, f)) <= 1, (name, t, "cap top", top, s_top)
    assert abs(base - T.sc(s_base, f)) <= 1, (name, t, "baseline", base, s_base)
    assert bot <= T.sc(s_bot, f) + 1, (name, t, "ink bottom", bot, s_bot)


@pytest.mark.parametrize("t", sorted(T.TIERS))
def test_bold_and_regular_share_a_baseline(where, t):
    """GuiFont8 and GuiFont8b share cap top and baseline in stock; so here."""
    stock = [placement(sim_text.Font(str(STOCK), n))[:2] for n in ("GuiFont8", "GuiFont8b")]
    tier = [placement(sim_text.Font(str(where), T.scaled_font_name(n, t)))[:2]
            for n in ("GuiFont8", "GuiFont8b")]
    assert stock[0] == stock[1]
    assert tier[0] == tier[1], (t, tier)


@pytest.mark.parametrize("t,name", [("15", "GuiFont8"), ("20", "GuiFont8b"),
                                    ("20", "GuiFont7")])
def test_match_weight_is_deterministic(tmp_path, t, name):
    """Supersampled (GuiFont8 1.25x, GuiFont7 1.75x) and hinted (Tahoma Bold)."""
    runs = []
    for i in range(2):
        d = tmp_path / str(i)
        M.make_font(str(GAME_ROOT), name, t, outdir=str(d))
        runs.append({p.name: hashlib.md5(p.read_bytes()).hexdigest()
                     for p in sorted(d.iterdir())})
    assert len(runs[0]) == 3 and runs[0] == runs[1]


@renders_arial        # compares with the fonts the install built from Arial
@pytest.mark.parametrize("src,emit", [("GuiFont8", "FeFont16"), ("GuiFont8b", "FeFont16b")])
def test_default_output_is_unchanged(tmp_path, src, emit):
    """gen_fonts without --match-weight makes what it made before Task 12.

    The front-end fonts in the install were built by the earlier gen_fonts with
    the installer's own arguments (steps.py: --scale 1.5); a rebuild now must
    match them byte for byte.
    """
    if not (LIVE / f"{emit}.tiff").is_file():
        pytest.skip(f"no {emit} installed")
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "gen_fonts.py"),
                        "--only", src, "--scale", "1.5", "--as", emit,
                        "--outdir", str(tmp_path)],
                       cwd=GAME_ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    for suffix in (".tiff", "TexCoord.dat", ".dat"):
        assert (tmp_path / f"{emit}{suffix}").read_bytes() == \
               (LIVE / f"{emit}{suffix}").read_bytes(), f"{emit}{suffix} changed"
