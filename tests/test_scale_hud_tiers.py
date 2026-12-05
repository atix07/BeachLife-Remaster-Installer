"""make_tier_script: the HUD script scaler for any factor (the tiers are
hud_tier.TIERS, 1.25x / 1.75x; it was 1.5x / 2x in the first build).

Spec: docs/superpowers/specs/2026-12-04-hud-scale-tiers-design.md
"""
import hashlib
import re

import pytest

from paths import GAME_ROOT, have_game

import blsprite
import gui_parse
import hud_tier as T
import scale_hud as S

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")

STOCK = GAME_ROOT / "modding" / "backup" / "Script" / "GUI" / "GUI.ble"
# sha256 of rescale_script(<decoded stock GUI.ble>, 2, True, {}).
# It was 6211097b...6f4da142, computed with the integer-only scaler before it
# was generalised to floats. That output differs from today's in exactly six
# lines, the six edge-anchored DialogItem headers (BuildPanel, CancelBuildMode,
# TickerList800, TickerList640, CameraControls, SceneryPanel): the old
# "x2 = x1 + 2*(x2 - x1)" made x2/y2 NEGATIVE for R/B anchors (BuildPanel
# y2 -230, CameraControls -167/-65 ...), which the parser, having no minus
# sign, reads as huge numbers (gui_parse). Every other line is unchanged.
LEGACY_2X_SHA256 = "d824df9e46886923911b647d60bf84991431efb26e59da64c16c6477f060fe4f"
LIMITS = T.TIER_SCREENS


@pytest.fixture(scope="module")
def stock():
    if not have_game():
        pytest.skip("no development Beach Life install")
    return STOCK.read_bytes()


@pytest.fixture(scope="module")
def dims():
    if not have_game():
        pytest.skip("no development Beach Life install")
    out = {}
    for sp in blsprite.Archive(str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.hdr"),
                                 str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.dat")).sprites:
        for st in sp.streams:
            if st.width and st.height:
                out[sp.name.lower()] = (st.width, st.height)
                break
    return out


@pytest.fixture(scope="module")
def outs(stock, dims):
    return {t: S.make_tier_script(stock, t, dims) for t in T.TIERS}


@pytest.fixture(scope="module")
def out_2x(stock, dims):
    """make_tier_script at the integer factor 2 (tier "20"'s slot, its factor
    set to 2.0 for the call): the generalised scaler checked against the
    legacy integer one. Not a shipped tier."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(T.TIERS, "20", 2.0)
        return S.make_tier_script(stock, "20", dims)


def dec(b):
    return bytes(x ^ 0xFF for x in b).decode("latin-1")


def block_lines(text, name):
    lines = text.split("\r\n")
    a, b = S.find_blocks(lines)[name]
    return lines[a:b + 1]


@needs_game
def test_2x_matches_legacy_integer_scaler(stock, dims, out_2x):
    """The legacy `scale_hud.py --scale 2` CLI (integer only, not a tier) is
    pinned by its hash; the tier scaler at factor 2 reproduces it line for
    line, so the generalised scaler is the integer one at an integer factor."""
    data = bytes(x ^ 0xFF for x in stock)
    legacy = S.rescale_script(data, 2, True, {})
    assert hashlib.sha256(legacy).hexdigest() == LEGACY_2X_SHA256
    new = dec(out_2x[0]).split("\r\n")
    old = legacy.decode("latin-1").split("\r\n")
    st = data.decode("latin-1").split("\r\n")
    assert len(new) == len(old)
    photo = set()
    for name, (a, b) in S.find_blocks(st).items():
        if name == "CameraControls" or any(S.PHOTO_SPRITE.search(x) for x in st[a:b + 1]):
            photo.update(range(a, b + 1))
    sub = lambda m: T.scaled_sprite_name(m.group(0), "20")
    for i, (n, o) in enumerate(zip(new, old)):
        if i in photo:
            assert n == st[i], i
        elif S.FONT_LINE.match(st[i]):
            assert n.startswith("Font(") and (n == st[i] or n.endswith("x20)")), i
        elif st[i].lstrip().startswith("VariableImage"):
            assert n == o, (i, n, o)            # a variable name, never renamed
        else:
            assert n == re.sub(r"(?i)\bUI3_\w+", sub, _scroll_2x(o)), (i, n, o)


def _scroll_2x(line):
    """The tier scaler keeps a Table / ListBox scroll rect's inclusive width
    and a ComboBox's inclusive height (sc(v1) + sc(d + 1) - 1, Task 11: the
    scrollbar is drawn sc(14) wide, the ComboBox's arrow sc(16) high); the
    legacy one scales x2 / y2 per value. At 2x that is x2 + 1 / y2 + 1."""
    m = re.match(r"^(\s*<?(Table|ListBox|ComboBox)\s*\()([^()]*)(\).*)$", line)
    if not m:
        return line
    args = m.group(3).split(",")
    lo, hi = (1, 3) if m.group(2) == "ComboBox" else (4, 6)
    try:
        if m.group(2) != "ComboBox" and [a.strip() for a in args[4:8]] == ["0"] * 4:
            return line
        if int(args[hi]) <= int(args[lo]):
            return line
    except (ValueError, IndexError):
        return line
    raw = args[hi]
    args[hi] = raw.replace(raw.strip(), str(int(raw) + 1))
    return m.group(1) + ",".join(args) + m.group(4)


@needs_game
@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_every_dialog_fits_its_tier(outs, tier):
    """Every DialogItem, anchors resolved the parser's way, is fully on the
    tier's smallest screen; nothing breaks the parser's rules."""
    w, h = LIMITS[tier]
    text = dec(outs[tier][0])
    res = gui_parse.parse(text, w, h)
    assert len(res.dialogs) == 117
    off = [(n, r) for n, r, _ in res.dialogs
           if not (0 <= r[0] <= r[2] <= w and 0 <= r[1] <= r[3] <= h)]
    assert off == []
    assert gui_parse.violations(text, w, h) == []


@needs_game
@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_no_negative_numbers(outs, tier):
    assert gui_parse.negatives(dec(outs[tier][0])) == []
    assert not re.search(r"[(,]\s*-\d", dec(outs[tier][0]))


# The edge-anchored dialog headers, exactly: the size is sc(size), and the
# position scales about the anchoring screen edge like the toolbar does.
# Stock (flags, x1, y1, x2, y2); R / B axes hold distances from that edge.
ANCHORED_STOCK = {
    "BuildPanel": ("BC", 10, 426, 613, 98),
    "CancelBuildMode": ("BR", 104, 160, 10, 100),
    "TickerList800": ("B", 88, 124, 522, 15),
    "TickerList640": ("B", 71, 105, 416, 12),
    "SceneryPanel": ("R", 202, 0, 0, 370),
}
# At the first build's 1.5x / 2x the rule gave these (the headers the 2x
# build ran in game with); kept to pin the rule itself, factor by factor.
ANCHORED_FIRST_BUILD = {
    1.5: {"BuildPanel": "BC10, 639, 915, 147",
          "CancelBuildMode": "BR156, 240, 15, 150",
          "TickerList800": "B132, 187, 783, 23",
          "TickerList640": "B107, 158, 625, 18",
          "SceneryPanel": "R303, 0, 0, 555"},
    2.0: {"BuildPanel": "BC10, 852, 1216, 196",
          "CancelBuildMode": "BR208, 320, 20, 200",
          "TickerList800": "B176, 248, 1044, 30",
          "TickerList640": "B142, 210, 832, 24",
          "SceneryPanel": "R404, 0, 0, 740"},
}


def anchored_args(name, f):
    """The header's four numbers at factor f. Edge axis (R for x, B for y):
    gap sc(near), size sc(far - near). Centred axis (C / Y): v1 kept, size
    scaled. Any other axis of an edge-anchored header: sc(v1), size scaled."""
    flags, x1, y1, x2, y2 = ANCHORED_STOCK[name]

    def axis(v1, v2, edge, centred):
        if edge:
            n2 = T.sc(v2, f)
            return n2 + T.sc(v1 - v2, f), n2
        if centred:
            return v1, v1 + T.sc(v2 - v1, f)
        return T.sc(v1, f), T.sc(v1, f) + T.sc(v2 - v1, f)
    nx1, nx2 = axis(x1, x2, "R" in flags, "C" in flags)
    ny1, ny2 = axis(y1, y2, "B" in flags, "Y" in flags)
    return f"{flags}{nx1}, {ny1}, {nx2}, {ny2}"


@pytest.mark.parametrize("f", sorted(ANCHORED_FIRST_BUILD))
def test_anchored_rule_reproduces_the_first_build(f):
    for name, args in ANCHORED_FIRST_BUILD[f].items():
        assert anchored_args(name, f) == args, name
        st = {}
        line = f"DialogItem {name}({anchored_args(name, 1.0)}, X, 0, 1)"
        assert S.scale_dialog_header(line, f, st) == f"DialogItem {name}({args}, X, 0, 1)"


@needs_game
@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_anchored_headers(outs, tier):
    text = dec(outs[tier][0])
    f = T.TIERS[tier]
    for name in ANCHORED_STOCK:
        assert re.search(rf"DialogItem {name}\({anchored_args(name, f)},", text), name
    w, h = LIMITS[tier]
    res = gui_parse.parse(text, w, h)
    rect = {n: r for n, r, _ in res.dialogs}
    bar = h - T.sc(94, f)                       # the tier toolbar's top edge
    # the build panel and the cancel box sit above the toolbar, as in stock
    assert rect["BuildPanel"][3] == h - T.sc(98, f) <= bar
    assert rect["CancelBuildMode"][3] == h - T.sc(100, f) <= bar
    assert rect["CancelBuildMode"][2] == w - T.sc(10, f)
    # the ticker history box lines up with the toolbar's ticker, as in stock
    tick = next(c.rect for c in res.calls if c.kw == "TickerText")
    assert rect["TickerList800"][3] == tick[3] == h - T.sc(15, f)
    assert rect["TickerList800"][0] == T.sc(88, f) < tick[0] == T.sc(96, f)
    assert rect["SceneryPanel"][2] == w and rect["SceneryPanel"][1] == 0
    # and the size of each is its scaled sprite's
    for name, sp in (("BuildPanel", (603, 328)), ("CancelBuildMode", (94, 60)),
                     ("TickerList800", (434, 109)), ("SceneryPanel", (202, 370))):
        r = rect[name]
        assert (r[2] - r[0], r[3] - r[1]) == (T.sc(sp[0], f), T.sc(sp[1], f)), name


@needs_game
@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_towerinfo_radio_group_holds_its_buttons(outs, tier):
    """The silent exit: per-value rounding made the group 76 high at 1.5x and
    its second button reached 77. A container is now sc(x1) + sc(w) like a
    sprite-matched rect, so the group (stock 341, 121, 419, 172) is exactly
    sc(51) high and its second button (stock 0, 27, 78, 51, matched to its
    78 x 24 sprite) ends exactly on it, with nothing clamped."""
    f = T.TIERS[tier]
    lines = dec(outs[tier][0]).split("\r\n")
    x1, y1 = T.sc(341, f), T.sc(121, f)
    assert lines[921].strip() == (f"RadioGroup({x1}, {y1}, {x1 + T.sc(78, f)}, "
                                  f"{y1 + T.sc(51, f)}, STAFF_BEACH_OPEN, None)")
    by = T.sc(27, f)
    assert lines[924].strip().startswith(
        f"RadioButton(0, {by}, {T.sc(78, f)}, {by + T.sc(24, f)}, u{tier}_bi_lg_closed")
    assert by + T.sc(24, f) == T.sc(51, f)           # flush: one pixel less exits
    assert outs[tier][1]["clamped"] == []


def test_fit_children_clamps_a_rounding_overflow():
    lines = ["DialogItem D(10, 10, 768, 444, NONE, 0, 1)", "{",
             "    RadioGroup(512, 182, 629, 258, V, None)", "    {",
             "        RadioButton(0, 41, 117, 77, s, 0, 0, a, b)",
             "        RadioButton(0, 0, 118, 24 s, 0, 0, a, b)",
             "    }", "}"]
    done = S.fit_children(lines, 1920, 1080)
    assert done == [(5, "RadioButton", 0, 1), (6, "RadioButton", 1, 0)]
    assert lines[4] == "        RadioButton(0, 41, 117, 76, s, 0, 0, a, b)"
    assert lines[5] == "        RadioButton(0, 0, 117, 24 s, 0, 0, a, b)"
    assert gui_parse.violations("\r\n".join(lines), 1920, 1080) == []


@pytest.mark.parametrize("child", [
    "ComboBox(0, 0, 101, 20, L, 5, 0, 0, 1, 0, )",
    "Slider(0, 0, 101, 20, V, 0, 1, 1)",
    "NumberAdjust(0, 0, 101, 20, 0, 0, V, 0, T)",
    "Table(0, 0, 50, 20, 80, 0, 101, 20, V)",
    "ListBox(0, 0, 50, 20, 80, 0, 100, 21, V)",
])
def test_fit_children_refuses_to_clamp_a_control_bearing_widget(child):
    """A 1-px rounding overflow on a widget whose exe-built controls hang off
    its rect (a ComboBox's arrow at x2, a scroll rect's arrows, a Slider's
    thumb, NumberAdjust's buttons) is an error, not a clamp: clamping would
    pull the rect in and leave the controls where they were, past it
    (T11-M5). A plain widget's 1-px overflow is still clamped."""
    lines = ["DialogItem D(10, 10, 110, 30, NONE, 0, 1)", "{", "    " + child, "}"]
    with pytest.raises(ValueError, match="builds controls"):
        S.fit_children(lines, 1920, 1080)
    plain = ["DialogItem D(10, 10, 110, 30, NONE, 0, 1)", "{",
             "    Text(0, 0, 101, 20, T, 0, 0, 2)", "}"]
    assert S.fit_children(plain, 1920, 1080) == [(3, "Text", 1, 0)]


def test_fit_children_refuses_a_layout_error():
    lines = ["DialogItem D(10, 10, 768, 444, NONE, 0, 1)", "{",
             "    Text(0, 0, 800, 20, T, 0, 0, 2)", "}"]
    with pytest.raises(ValueError, match="not a rounding overflow"):
        S.fit_children(lines, 1920, 1080)


@needs_game
def test_make_tier_script_refuses_a_script_the_parser_rejects(stock, dims):
    text = dec(stock).replace("RadioGroup(341, 121, 419, 172, STAFF_BEACH_OPEN",
                              "RadioGroup(341, 121, 419, 150, STAFF_BEACH_OPEN")
    with pytest.raises(ValueError):
        S.make_tier_script(bytes(x ^ 0xFF for x in text.encode("latin-1")), "15", dims)


def test_dialog_header_anchor_rules():
    st = {}
    hd = lambda a, n=1.5: S.scale_dialog_header(f"DialogItem X({a}, NONE, 0, 1)", n, st)
    assert hd("10, 10, 515, 299") == "DialogItem X(10, 10, 768, 444, NONE, 0, 1)"
    assert hd("CY10, 190, 515, 481") == "DialogItem X(CY10, 190, 768, 627, NONE, 0, 1)"
    assert hd("BR167, 65, 0, 0", 2) == "DialogItem X(BR334, 130, 0, 0, NONE, 0, 1)"
    with pytest.raises(ValueError, match="read as digits"):
        hd("10, B10, 515, 299")
    with pytest.raises(ValueError, match="S anchor"):
        hd("BS10, 10, 515, 299")


@needs_game
@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_every_matched_rect_still_matches(stock, dims, outs, tier):
    _, stats = outs[tier]
    f = T.TIERS[tier]
    assert stats["broken"] == []
    # 359 in the whole file = 355 here + 3 UI2_ (MainItem640) + 1 ui3_cam_grab (photo mode)
    assert stats["matched"] == 355
    data = bytes(x ^ 0xFF for x in stock)
    new = outs[tier][0]
    after = {i: (w, h) for i, kw, sp, w, h in S._rects(bytes(x ^ 0xFF for x in new))}
    n = 0
    for i, kw, sp, w, h in S._rects(data):
        if dims.get(sp) == (w, h) and sp.startswith("ui3_") and "cam_" not in sp:
            assert after[i] == (T.sc(w, f), T.sc(h, f)), (i, sp)
            n += 1
    assert n == 355


@needs_game
@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_camera_controls_untouched(stock, outs, tier):
    old = block_lines(dec(stock), "CameraControls")
    new = block_lines(dec(outs[tier][0]), "CameraControls")
    assert new == old
    assert f"u{tier}_cam" not in dec(outs[tier][0]).lower()
    assert "CameraControls" in outs[tier][1]["kept"]


@needs_game
def test_fonts_swapped_but_photo16_kept(outs):
    t = dec(outs["15"][0])
    assert "Font(GuiFont8x15)" in t
    assert "Font(Photo16)" in t
    assert "Font(GuiFont8)" not in t.split("\r\n")
    assert outs["15"][1]["fonts"] == 4


@needs_game
@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_mainitem640_untouched(stock, outs, tier):
    assert block_lines(dec(outs[tier][0]), "MainItem640") == block_lines(dec(stock), "MainItem640")


@needs_game
@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_no_stock_ui3_name_left_in_scaled_blocks(stock, outs, tier):
    text = dec(outs[tier][0])
    lines = text.split("\r\n")
    for name, (a, b) in S.find_blocks(lines).items():
        if name in ("MainItem640",) or name in outs[tier][1]["kept"]:
            continue
        # VariableImage's argument is a variable the exe strcmps, not a sprite
        chunk = "\n".join(x for x in lines[a:b + 1]
                          if not x.lstrip().startswith("VariableImage"))
        assert not re.search(r"(?i)\bUI3_", chunk), name


@needs_game
@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_output_is_crlf_and_round_trips_ble(stock, outs, tier):
    enc = outs[tier][0]
    text = dec(enc)
    assert "\n" not in text.replace("\r\n", "")
    assert text.count("\r\n") == dec(stock).count("\r\n")
    assert bytes(x ^ 0xFF for x in enc) == text.encode("latin-1")


def test_unknown_tier_is_rejected():
    with pytest.raises(KeyError):
        S.make_tier_script(b"", "99", {})


@needs_game
@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_table_row_height_rounds_down_and_rows_fit(stock, outs, tier):
    old = dec(stock)
    f = T.TIERS[tier]
    new = dec(outs[tier][0])
    assert S._row_fits(old.encode("latin-1"), new.encode("latin-1")) == []
    n = 0
    for o, w in zip(old.split("\r\n"), new.split("\r\n")):
        g, h = S._table_geom(o), S._table_geom(w)
        if g and h:
            assert h[1] == int(g[1] * f)         # floor, never sc(): rows fit
            n += 1
    assert n > 0
    # the guest list's 15-px rows: 18 at 1.25x (18.75, where sc() would give
    # 19), 26 at 1.75x
    assert next(l for l in new.split("\r\n") if f"GUESTS, {int(15 * f)}, 7" in l)


@needs_game
def test_row_overflow_is_detected(stock):
    old = dec(stock).encode("latin-1")
    bad = old.replace(b"GUESTS, 15, 7", b"GUESTS, 23, 7")
    assert S._row_fits(old, bad)


@needs_game
@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_variable_image_names_are_not_renamed(stock, outs, tier):
    """UI3_PANEL_REPEAT is the toolbar filler's VARIABLE (0x004CB9F3 strcmps
    it, case-sensitively); a tier script that renamed it drew nothing."""
    new = dec(outs[tier][0]).split("\r\n")
    old = dec(stock).split("\r\n")
    var = lambda ln: ln.split("(", 1)[1].split(",")[4].strip(" )")
    pairs = [(o, n) for o, n in zip(old, new) if o.lstrip().startswith("VariableImage(")]
    assert len(pairs) == 102                     # every VariableImage widget line
    for o, n in pairs:
        assert var(n) == var(o), (o, n)
    assert any(var(n) == "UI3_PANEL_REPEAT" for _, n in pairs)


# The toolbar is drawn into its own surface, screenW x [gui+0xA8] high
# (94 stock; the exe's --hud-scale makes it sc(94): 118 / 165 at 1.25x /
# 1.75x). The drawing code clips to the screen, never to that surface, so a
# bottom-anchored MainItem widget reaching above it would write before the
# surface's buffer.
TOOLBAR_SURFACE_H = {"0": 94, **{t: T.sc(94, f) for t, f in T.TIERS.items()}}


def _mainitem_bottom_ys(text):
    """Every y argument of a bottom-anchored (B, BR, BC, BS) MainItem widget."""
    out = []
    for line in block_lines(text, "MainItem"):
        m = re.match(r"\s*(\w+)\s*\((.*?)\)", line)
        if not m or line.strip().startswith("//"):
            continue
        args = [a.strip() for a in m.group(2).split(",")]
        if len(args) >= 4 and re.fullmatch(r"B[CRS]?-?\d+", args[0]):
            out += [(m.group(1), int(args[1])), (m.group(1), int(args[3]))]
    return out


def _toolbar_fits(text, tier):
    ys = _mainitem_bottom_ys(text)
    assert len(ys) > 40
    h = TOOLBAR_SURFACE_H[tier]
    assert all(0 <= y <= h for _, y in ys), [(w, y) for w, y in ys if not 0 <= y <= h]
    assert max(y for _, y in ys) == h                # the panels fill it exactly


def test_stock_toolbar_fits_its_surface(stock):
    _toolbar_fits(dec(stock), "0")


@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_tier_toolbar_fits_its_surface(outs, tier):
    _toolbar_fits(dec(outs[tier][0]), tier)


@needs_game
@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_installed_tier_toolbar_fits_its_surface(tier):
    path = GAME_ROOT / "Data" / "Script" / "GUI" / f"GUI{tier}.ble"
    if not path.exists():
        pytest.skip(f"no {path.name}")
    _toolbar_fits(dec(path.read_bytes()), tier)


@pytest.mark.parametrize("tier", ["0", *sorted(T.TIERS)])
def test_progress_dialogs_fit_the_progress_surface(stock, outs, tier):
    """The Scenario*Progress dialogs are drawn into the progress panel's
    surface at (sc(5), sc(6)); the exe sizes it at least sc(103) x sc(84)."""
    text = dec(stock if tier == "0" else outs[tier][0])
    f = 1.0 if tier == "0" else T.TIERS[tier]
    found = re.findall(r"DialogItem\s+Scenario\d+Progress\((-?\d+),\s*(-?\d+),\s*(-?\d+),\s*(-?\d+)",
                       text)
    assert len(found) == 12
    for x1, y1, x2, y2 in found:
        w, h = int(x2) - int(x1), int(y2) - int(y1)
        assert T.sc(5, f) + w <= T.sc(103, f) and T.sc(6, f) + h <= T.sc(84, f)
