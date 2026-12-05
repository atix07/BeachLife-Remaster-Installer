"""--hud-scale, Task 11: the controls the exe builds inside widgets follow the tier.

ComboBox arrows and text areas, the drop-down list, scrollbars (Table,
ListBox, the drop-down), Slider thumbs and tracks, NumberAdjust's value pill
and its - + buttons, table-cell buttons, the MP3 playlist's and the ticker
history's columns (patch_beachlife.apply_hud_controls). These tests run the
exe's own code under unicorn (tests/emu.py): the widgets' real constructors
and the Panel class's real draw dispatcher, with the archive, the display's
colour / FillRect / DrawLine / sprite blit and Button::Button recorded.

For every tier in hud_tier.TIERS they check that each control:
- is the tier's picture (u15_ / u20_), placed and sized from hud_tier.sc of
  the stock offsets, so the rect the widget hit-tests is the one drawn;
- lies inside its widget (and so inside the dialog's surface, which the
  parser keeps around every widget) -- the target draw clips to the screen,
  never to the surface;
and that tier 0 is the shipping build's, call for call. A widget built at one
tier and drawn (or ranged, dragged, opened) after the tier changed draws at
its build tier: every ordered pair of tiers (the end of this file).

The Panel's procedural styles are checked three ways: PANEL_OPS at scale 1
paints exactly the pixels the stock function paints; each tier paints the
ops at its factor; and every stock row / column r of a striped style becomes
the band [sc(r), sc(r + 1)) in the same colour, with no gap.

The mechanism: docs/reference/hud.md, "Exe-built controls".
"""
import re
import struct

import pytest

import hud_tier
import patch_beachlife as pb
from test_hud_geometry import (_tier_names, _rig, _ret_stub, DISPLAY_PTR, FREE, MALLOC,
                               SET_IMAGE_TABLE)
from test_hud_scale import build, cstr, needs_game, GUI_PTR, SPRINTF_IAT

TIER_IDS = tuple(int(t) for t in hud_tier.TIERS)
ALL_TIERS = (0,) + TIER_IDS

COLOUR = 0x00411A60               # thiscall display (a, b, c) -> colour, ret 0xC
FILL_RECT = 0x0040C0F0            # thiscall display (rect *, colour), ret 8
DRAW_LINE = 0x004118A0            # thiscall display (x0, y0, x1, y1, colour), ret 0x14
BUTTON_CTOR = 0x004A0B40          # thiscall (rect by value, name, 3 strings, command?), ret 0x20
NODE_ALLOC = 0x00412240           # cdecl (size) -> a list node
COMBO_TABLES = 0x004A3330         # start-up: the arrow names -> 0x005BAEBC
TEXTAREA_TABLES = 0x004C73A0      # start-up: the text area's caps -> 0x005BAEE0
COMBO_CTOR = 0x004A3360           # thiscall (rect, name, ?, font, rows, style, above), ret 0x28
SCROLL_CTOR = 0x004B4EE0          # thiscall (rect, pos, count, visible, flags), ret 0x20
SLIDER_CTOR = 0x004B5B00          # thiscall (rect, name, min, max, shown), ret 0x20
NUMADJ_CTOR = 0x004C5E00          # thiscall (rect, mode, font, name, 0, tips), ret 0x24
PANEL_DRAW = 0x004C7890           # the Panel's vtable +0x0C: its style's function
SET_TEXT_RECT = 0x0049F9E0        # thiscall font (x, y, w, h), ret 0x10
PANEL_CTOR = 0x004C73D0           # thiscall (rect by value, style), ret 0x14
# A widget is allocated as the game does it, through the call to operator
# new at one of its class's allocation sites: in the --hud-scale build that
# records its build tier (patch_beachlife.HUD_CONTROL_ALLOCS).
ALLOC_SITE = {COMBO_CTOR: (0x004AC232, "ComboBox"), SCROLL_CTOR: (0x004B8407, "scrollbar"),
              SLIDER_CTOR: (0x004ACA0F, "Slider"), NUMADJ_CTOR: (0x004AD390, "NumberAdjust"),
              PANEL_CTOR: (0x004ABA21, "Panel")}

COMBO = {"ui3_combobox_button": (17, 16), "ui3_combobox_button_w": (17, 16),
         "ui3_combobox_button_b": (17, 16), "ui3_combobox_textarea": (7, 16),
         "ui3_combobox_textarea_w": (7, 16), "ui3_combobox_textarea_b": (7, 16)}
SCROLL = {"ui3_scrollbar_up": (14, 15), "ui3_scrollbar_down": (14, 15),
          "ui3_scrollbar_back": (14, 3), "ui3_scrollbar_slider": (12, 3)}
SLIDER = {"ui3_slider_button": (7, 13)}
NUMADJ = {"ui3_field_n_left": (27, 13), "ui3_field_n_right": (17, 13),
          "ui3_dec_flat": (8, 12), "ui3_inc_flat": (8, 12)}
CELLS = {"ui3_ob_goto": (16, 13), "ui3_mp3_icon_repeat": (13, 13),
         "ui3_mp3_icon_sun": (13, 13), "ui3_mp3_icon_moon": (13, 13),
         "ui3_bar_message_goto": (16, 13)}
ALL = {**COMBO, **SCROLL, **SLIDER, **NUMADJ, **CELLS}


def f_of(tier):
    return 1 if tier == 0 else hud_tier.TIERS[str(tier)]


def sc(v, tier):
    return hud_tier.sc(v, f_of(tier))


def pname(stock, tier):
    return stock if tier == 0 else hud_tier.scaled_sprite_name(stock, str(tier))


def size(stock, tier):
    w, h = ALL[stock]
    return sc(w, tier), sc(h, tier)


@pytest.fixture(scope="module")
def shipping(tmp_path_factory):
    from paths import have_game
    if not have_game():
        pytest.skip("no development Beach Life install")
    return build(tmp_path_factory.mktemp("ship"))


@pytest.fixture(scope="module")
def hud(tmp_path_factory, shipping):
    return build(tmp_path_factory.mktemp("hud"), ["--hud-scale"])


def _call_target(e, va):
    """The target of the rel32 call at va, in the emulated image."""
    return (va + 5 + e.r32(va + 1)) & 0xFFFFFFFF


class Rig:
    """An archive of the controls' pictures (stock and tier copies), the
    display's drawing calls and Button::Button recorded in one ordered list,
    malloc, and the start-up tables of the ComboBox and text-area names."""

    def __init__(self, image, tier, names=None):
        sizes = _tier_names(ALL) if names is None else names
        self.r = r = _rig(image, tier, sizes)
        self.sizes = {n.lower(): v for n, v in sizes.items()}
        e = self.e = r.e
        e.uc.mem_map(0, 0x1000)                      # fs:[0]
        self.disp = e.alloc(0x100)
        e.w32(DISPLAY_PTR, self.disp)
        self.ops = []
        self.vtbl = e.alloc(0x80)
        for slot in range(0, 0x80, 4):
            e.w32(self.vtbl + slot, _ret_stub(e, 1 if slot in (0x24, 0x50, 0x2C) else 0))
        e.w32(self.vtbl + 0x2C, _ret_stub(e, 2))
        e.hook(COLOUR, self._colour)
        e.hook(FILL_RECT, self._fill)
        e.hook(DRAW_LINE, self._line)
        e.hook(pb.BLIT_VA, self._blit)
        e.hook(BUTTON_CTOR, self._button)
        e.hook(MALLOC, lambda e: (e.set("eax", e.alloc(e.r32(e.reg("esp") + 4) + 4)), 0)[1])
        e.hook(FREE, lambda e: 0)
        e.hook(NODE_ALLOC, lambda e: (e.set("eax", e.alloc(0x20)), 0)[1])
        e.import_hook(SPRINTF_IAT, lambda e: 0)
        e.call(COMBO_TABLES)
        e.call(TEXTAREA_TABLES)
        gui = e.alloc(0x40)
        font = e.alloc(0x10810)
        e.w32(font + 0x10804, 8 if tier == 0 else round(8 * f_of(tier)))   # point size
        e.w32(gui + 4, font)
        e.w32(GUI_PTR, gui)

    def args(self, n):
        esp = self.e.reg("esp")
        return [self.e.r32(esp + 4 + 4 * i) for i in range(n)]

    def _colour(self, e):
        a, b, c = self.args(3)
        e.set("eax", (a << 16) | (b << 8) | c)
        return 3

    def _fill(self, e):
        p, colour = self.args(2)
        self.ops.append(("fill", *[e.r32((p & 0xFFFFFFFF) + 4 * i) for i in range(4)],
                         colour))
        return 2

    def _line(self, e):
        self.ops.append(("line", *self.args(5)))
        return 5

    def _blit(self, e):
        x, y = self.args(2)
        inst = e.reg("ecx")
        name = cstr(e, e.r32(inst)).lower()
        self.ops.append(("blit", name, x, y, e.r32(inst + 0x14)))
        return 4

    def _button(self, e):
        """Button::Button: its rect is (x1, y1) + its picture's size."""
        x1, y1, _, _, name = self.args(5)
        b = e.reg("ecx")
        sname = cstr(e, name).lower()
        w, h = self.sizes.get(sname, (32, 10))
        e.w32(b, self.vtbl)
        for o, v in ((4, x1), (8, y1), (0xC, x1 + w), (0x10, y1 + h)):
            e.w32(b + o, v)
        e.w32(b + 0x70, self.r.string(sname))
        self.ops.append(("button", sname, x1, y1, w, h))
        e.set("eax", b)
        return 8

    def rect(self, obj):
        return tuple(self.e.r32(obj + o) for o in (4, 8, 0xC, 0x10))

    def name_of(self, obj, at):
        return cstr(self.e, self.e.r32(obj + at)).lower()

    def new(self, ctor, rect, *args, n=None):
        """A widget, allocated through its class's call to operator new (in
        the --hud-scale build, the stub that records the build tier), then
        constructed."""
        site, cls = ALLOC_SITE[ctor]
        obj = self.e.call(_call_target(self.e, site), args=(pb.STAMPED[cls],))
        self.e.call(ctor, ecx=obj, args=(*rect, *args))
        return obj

    def tier(self, t):
        """Set HUD_TIER_STATE: a GUI load changing the tier after a build."""
        self.e.w32(pb.HUD_TIER_STATE, t)

    def panel(self, style, rect, sub=0):
        """A Panel's style function, as the dispatcher calls it."""
        p = self.e.alloc(0x10)
        for i, v in enumerate(rect):
            self.e.w32(p + 4 * i, v)
        self.ops = []
        site, _ = pb.PANEL_STYLE_SITES[style]
        self.e.call(site, args=(p, sub))
        return self.ops

    def draw(self, panel):
        """The Panel's own draw (vtable +0x0C), dirty."""
        self.e.write(panel + 0x43, b"\x01")
        self.ops = []
        self.e.call(PANEL_DRAW, ecx=panel)
        return self.ops


# ---------------------------------------------------------------------------
# The Panel's styles


def _anchors(style, rect, tier, cap):
    """The anchors the style function computes: the rect, A and B."""
    x1, y1, x2, y2 = rect
    a = b = 0
    if style == 1:
        a = x1 + cap[0]
    if style == 5:
        a = y1 + cap[1]
        b = a + max(0, y2 - y1 - 2 * cap[1])
    return (x1, y1, x2, y2, a, b)


def _model(style, rect, f, cap):
    """PANEL_OPS evaluated in Python: [(x0, y0, x1, y1, colour)]."""
    anc = _anchors(style, rect, 0, cap)
    out = []
    for colour, *coords in pb.PANEL_OPS[style]:
        v = [anc[a] + hud_tier.sc(s, f) + raw for a, s, raw in coords]
        out.append((*v, (colour[0] << 16) | (colour[1] << 8) | colour[2]))
    return out


def _paint(ops):
    """The pixels the stripes paint, {(x, y): colour}, in drawing order:
    a FillRect is [x0, x1) x [y0, y1); a DrawLine (always horizontal or
    vertical here) includes both ends."""
    px = {}
    for op in ops:
        if op[0] == "fill":
            _, x0, y0, x1, y1, c = op
            for y in range(y0, y1):
                for x in range(x0, x1):
                    px[(x, y)] = c
        elif op[0] == "line":
            _, x0, y0, x1, y1, c = op
            assert x0 == x1 or y0 == y1
            for y in range(min(y0, y1), max(y0, y1) + 1):
                for x in range(min(x0, x1), max(x0, x1) + 1):
                    px[(x, y)] = c
    return px


# A rect per style, stock, about the size the script gives the widget.
PANEL_RECTS = {1: (235, 103, 393, 118), 2: (235, 119, 393, 201), 3: (235, 20, 393, 102),
               4: (366, 121, 379, 201), 5: (367, 140, 379, 170), 6: (247, 140, 397, 143),
               7: (300, 200, 470, 245)}
CAPS = {1: "ui3_combobox_textarea", 4: "ui3_scrollbar_back", 5: "ui3_scrollbar_slider"}
# rows (styles 1, 6) or columns (4, 5) a style stripes, stock
STRIPES = {1: ("y", 16), 6: ("y", 3), 4: ("x", 14), 5: ("x", 12)}


def _tier_rect(rect, tier, style=None):
    """The rect a tier script gives: each value sc(), as the widgets' are.
    The scrollbar's track keeps its inclusive width (the tier scripts' scroll
    rects) and its thumb is x1 + sc(1) .. x1 + sc(13) of the scrollbar."""
    x1, y1, x2, y2 = (sc(v, tier) for v in rect)
    if style == 4:
        x2 = x1 + sc(rect[2] - rect[0] + 1, tier) - 1
    if style == 5:
        x0 = sc(rect[0] - 1, tier)
        x1, x2 = x0 + sc(1, tier), x0 + sc(13, tier)
    if style == "combo":                             # keeps its inclusive height
        y2 = y1 + sc(rect[3] - rect[1] + 1, tier) - 1
    return (x1, y1, x2, y2)


@needs_game
@pytest.mark.parametrize("style", sorted(pb.PANEL_STYLE_SITES))
def test_panel_ops_at_scale_1_paint_the_stock_pixels(shipping, style):
    """PANEL_OPS, read off 0x004C7990..0x004C8247, paints exactly what the
    stock function paints (its caps aside), in the same colours."""
    rig = Rig(shipping, 0)
    rect = PANEL_RECTS[style]
    ops = rig.panel(style, rect)
    cap = ALL.get(CAPS.get(style), (0, 0))
    model = [("fill", *o) for o in _model(style, rect, 1, cap)]
    stripes = [o for o in ops if o[0] in ("fill", "line")]
    assert stripes
    assert _paint(stripes) == _paint(model)


@needs_game
@pytest.mark.parametrize("style", sorted(pb.PANEL_STYLE_SITES))
def test_panel_tier_0_is_stock(hud, shipping, style):
    rect = PANEL_RECTS[style]
    for sub in (0, 1, 2) if style == 1 else (0,):
        assert Rig(hud, 0).panel(style, rect, sub) == Rig(shipping, 0).panel(style, rect, sub)


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
@pytest.mark.parametrize("style", sorted(pb.PANEL_STYLE_SITES))
def test_panel_draws_its_stripes_at_the_tier(hud, style, tier):
    """At a tier the style paints PANEL_OPS at the tier's factor (fills
    only), and its caps are the tier copies at the stock places."""
    rect = _tier_rect(PANEL_RECTS[style], tier, style)
    ops = Rig(hud, tier).panel(style, rect)
    cap = size(CAPS[style], tier) if style in CAPS else (0, 0)
    fills = [o[1:] for o in ops if o[0] == "fill"]
    assert [o for o in ops if o[0] == "line"] == []
    assert fills == _model(style, rect, f_of(tier), cap)
    blits = [o[1:] for o in ops if o[0] == "blit"]
    x1, y1, x2, y2 = rect
    if style == 1:
        n = pname("ui3_combobox_textarea", tier)
        assert blits == [(n, x1, y1, 0), (n, x2 - cap[0] + 1, y1, 1)]
    elif style == 4:
        n = pname("ui3_scrollbar_back", tier)
        assert blits == [(n, x1, y1, 0), (n, x1, y2 - cap[1], 1)]
    elif style == 5:
        n = pname("ui3_scrollbar_slider", tier)
        assert blits == [(n, x1, y1, 0), (n, x1, y2 - cap[1], 1)]
    else:
        assert blits == []


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
@pytest.mark.parametrize("style", sorted(STRIPES))
def test_panel_stripes_are_the_stock_ones_scaled(hud, shipping, style, tier):
    """Every stock row / column r of a striped style is the tier's band
    [sc(r), sc(r + 1)) in the same colour: no gap, no stock-sized stripe.
    Checked on the painted pixels, independently of PANEL_OPS."""
    axis, n = STRIPES[style]
    stock_rect = PANEL_RECTS[style]
    rect = _tier_rect(stock_rect, tier, style)
    before = _paint(Rig(shipping, 0).panel(style, stock_rect))
    after = _paint(Rig(hud, tier).panel(style, rect))
    cap0 = ALL.get(CAPS.get(style), (0, 0))
    cap = size(CAPS[style], tier) if style in CAPS else (0, 0)
    # a line across the stripes, away from the caps
    if axis == "y":
        at0 = (stock_rect[0] + stock_rect[2]) // 2
        at = (rect[0] + rect[2]) // 2
        for r in range(n):
            want = before[(at0, stock_rect[1] + r)]
            for y in range(sc(r, tier), sc(r + 1, tier)):
                assert after[(at, rect[1] + y)] == want, (r, y)
    else:
        lo0 = stock_rect[1] + cap0[1] + 1 if style == 5 else stock_rect[1] + 5
        lo = rect[1] + cap[1] + 1 if style == 5 else rect[1] + 5
        for c in range(n):
            want = before[(stock_rect[0] + c, lo0)]
            for x in range(sc(c, tier), sc(c + 1, tier)):
                assert after[(rect[0] + x, lo)] == want, (c, x)


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
@pytest.mark.parametrize("style", sorted(pb.PANEL_STYLE_SITES))
def test_panel_stays_inside_its_rect(hud, style, tier):
    """Every pixel a style paints is inside its rect, counting x2 / y2 (the
    widgets' hit test does), except the drop-down's top border above it
    (style 3), which stock draws 2 px above too: sc(2) at a tier."""
    rect = _tier_rect(PANEL_RECTS[style], tier, style)
    rig = Rig(hud, tier)
    ops = rig.panel(style, rect)
    x1, y1, x2, y2 = rect
    top = y1 - sc(2, tier) if style == 3 else y1
    for (x, y) in _paint(ops):
        assert x1 <= x <= x2 and top <= y <= y2, (x, y, rect)
    for _, name, x, y, _ in [o for o in ops if o[0] == "blit"]:
        w, h = rig.sizes[name]
        assert x1 <= x and x + w <= x2 + 1 and y1 <= y and y + h <= y2 + 1, (name, x, y)


@needs_game
def test_panel_thumb_with_no_middle_draws_only_its_caps(hud):
    """A thumb at its minimum height (two caps) draws no stripes, as stock."""
    for tier in TIER_IDS:
        h = 2 * sc(3, tier)
        ops = Rig(hud, tier).panel(5, (100, 100, 100 + sc(12, tier), 100 + h))
        assert [o[0] for o in ops] == ["blit", "blit"]


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
def test_panel_caps_fall_back_to_the_stock_picture(hud, tier):
    """Without tier copies the caps are the stock pictures, and the stripes
    still stay inside the rect."""
    rect = _tier_rect(PANEL_RECTS[1], tier)
    rig = Rig(hud, tier, names=dict(COMBO))
    ops = rig.panel(1, rect)
    assert {o[1] for o in ops if o[0] == "blit"} == {"ui3_combobox_textarea"}
    assert [o[1:] for o in ops if o[0] == "fill"] == _model(1, rect, f_of(tier), (7, 16))


# ---------------------------------------------------------------------------
# ComboBox


COMBO_RECT = (235, 103, 410, 118)                    # BeerList, the stock script


def _combo(image, tier, style=0, names=None):
    rig = Rig(image, tier, names)
    name = rig.r.string("TestList")
    rect = _tier_rect(COMBO_RECT, tier, "combo")
    obj = rig.new(COMBO_CTOR, rect, name, 5, 0, 5, style, 0, n=0x100)
    return rig, obj, rect


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
@pytest.mark.parametrize("style", (0, 1, 2))
def test_combobox_arrow_and_text_area(hud, tier, style):
    """The arrow is the tier's picture at x2 - its width, the text area the
    rest; both inside the ComboBox, and the text area's draw too."""
    rig, obj, rect = _combo(hud, tier, style)
    x1, y1, x2, y2 = rect
    arrow = ["ui3_combobox_button", "ui3_combobox_button_w", "ui3_combobox_button_b"][style]
    w, h = size(arrow, tier)
    b = rig.e.r32(obj + 0x84)
    assert rig.name_of(b, 0x70) == pname(arrow, tier)
    assert rig.rect(b) == (x2 - w, y1, x2, y1 + h)   # drawn at its rect: the hit rect
    assert y1 + h <= y2 + 1
    area = rig.e.r32(obj + 0x68)
    assert rig.rect(area) == (x1, y1, x2 - w, y2)
    ops = rig.draw(area)
    caps = ["ui3_combobox_textarea", "ui3_combobox_textarea_w", "ui3_combobox_textarea_b"][style]
    assert {o[1] for o in ops if o[0] == "blit"} == {pname(caps, tier)}
    for (x, y) in _paint(ops):
        assert x1 <= x <= x2 - w and y1 <= y <= y2


@needs_game
def test_combobox_tier_0_is_stock(hud, shipping):
    for style in (0, 1, 2):
        a, oa, _ = _combo(hud, 0, style)
        b, ob, _ = _combo(shipping, 0, style)
        assert a.ops == b.ops
        assert a.rect(a.e.r32(oa + 0x84)) == b.rect(b.e.r32(ob + 0x84))
        assert a.draw(a.e.r32(oa + 0x68)) == b.draw(b.e.r32(ob + 0x68))


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
def test_combobox_without_copies_is_stock_sized(hud, tier):
    rig, obj, rect = _combo(hud, tier, names=dict(COMBO))
    b = rig.e.r32(obj + 0x84)
    assert rig.name_of(b, 0x70) == "ui3_combobox_button"
    assert rig.rect(b) == (rect[2] - 17, rect[1], rect[2], rect[1] + 16)


# ---------------------------------------------------------------------------
# The scrollbar


SCROLL_RECT = (366, 106, 379, 216)                   # GUESTS, the stock script


def _scroll_rect(tier):
    """The tier script's scroll rect: x2 keeps the inclusive width."""
    x1, y1, x2, y2 = SCROLL_RECT
    if tier == 0:
        return SCROLL_RECT
    return (sc(x1, tier), sc(y1, tier), sc(x1, tier) + sc(x2 - x1 + 1, tier) - 1,
            sc(y2, tier))


def _scroll(image, tier, count=20, visible=7, rect=None, names=None):
    rig = Rig(image, tier, names)
    rect = rect or _scroll_rect(tier)
    obj = rig.new(SCROLL_CTOR, rect, 0, count, visible, 3, n=0x100)
    return rig, obj, rect


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
def test_scrollbar_arrows_track_and_thumb(hud, tier):
    rig, obj, rect = _scroll(hud, tier)
    x1, y1, x2, y2 = rect
    e = rig.e
    w, h = size("ui3_scrollbar_up", tier)
    up, down = e.r32(obj + 0x58), e.r32(obj + 0x5C)
    assert rig.name_of(up, 0x70) == pname("ui3_scrollbar_up", tier)
    assert rig.name_of(down, 0x70) == pname("ui3_scrollbar_down", tier)
    assert rig.rect(up) == (x1, y1, x1 + w, y1 + h)
    assert rig.rect(down) == (x1, y2 - h, x1 + w, y2)
    assert e.r32(obj + 0x6C) == h                    # the arrow's height: the track's ends
    assert x1 + w <= x2 + 1                          # the arrows fit the scroll rect
    track, thumb = e.r32(obj + 0x64), e.r32(obj + 0x60)
    assert rig.rect(track) == rect
    tx1, ty1, tx2, ty2 = rig.rect(thumb)
    assert (tx1, tx2) == (x1 + sc(1, tier), x1 + sc(13, tier))
    assert y1 + h <= ty1 and ty2 <= y2 - h
    for part in (track, thumb):
        ops = rig.draw(part)
        px = _paint(ops)
        assert px
        for (x, y) in px:
            assert x1 <= x <= x2 and y1 <= y <= y2
        for _, name, bx, by, _ in [o for o in ops if o[0] == "blit"]:
            assert name in (pname("ui3_scrollbar_back", tier), pname("ui3_scrollbar_slider", tier))
            bw, bh = rig.sizes[name]
            assert x1 <= bx and bx + bw <= x2 + 1 and y1 <= by and by + bh <= y2 + 1
    # the thumb is drawn where it is hit-tested
    ops = rig.draw(thumb)
    xs = {x for x, _ in _paint(ops)}
    assert min(xs) == tx1 and max(xs) == tx1 + sc(12, tier) - 1 <= tx2


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
def test_scrollbar_thumb_minimum_is_its_two_caps(hud, tier):
    rig, obj, _ = _scroll(hud, tier, count=10000, visible=1)
    assert rig.e.r32(obj + 0x74) == 2 * sc(3, tier)
    thumb = rig.e.r32(obj + 0x60)
    _, ty1, _, ty2 = rig.rect(thumb)
    assert ty2 - ty1 == 2 * sc(3, tier)


@needs_game
def test_scrollbar_tier_0_is_stock(hud, shipping):
    for count, visible in ((20, 7), (10000, 1), (3, 7)):
        a, oa, _ = _scroll(hud, 0, count, visible)
        b, ob, _ = _scroll(shipping, 0, count, visible)
        assert a.ops == b.ops
        for o in (0x58, 0x5C, 0x60, 0x64):
            assert a.rect(a.e.r32(oa + o)) == b.rect(b.e.r32(ob + o))
        for o in (0x68, 0x6C, 0x70, 0x74):
            assert a.e.r32(oa + o) == b.e.r32(ob + o)


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
def test_tier_scroll_rects_hold_the_scrollbar(tier):
    """Every Table / ListBox scroll rect of the tier scripts is at least the
    scaled arrow wide (both edges counted), so the arrows and the track lie
    inside it."""
    import scale_hud as S
    import make_hud_tier as M
    from paths import GAME_ROOT
    import blsprite as B
    ar = B.Archive(str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.hdr"),
                   str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.dat"))
    stock = (GAME_ROOT / "modding/backup/Script/GUI/GUI.ble").read_bytes()
    out, _ = S.make_tier_script(stock, str(tier), M.sprite_dims(ar))
    text = bytes(x ^ 0xFF for x in out).decode("latin-1")
    n = 0
    for m in re.finditer(r"(?m)^\s*(?:Table|ListBox)\(([^()]*)\)", text):
        a = [int(v) for v in m.group(1).split(",")[4:8]]
        if a == [0, 0, 0, 0]:
            continue
        n += 1
        assert a[2] - a[0] + 1 >= sc(14, tier), m.group(0)
        assert a[3] - a[1] + 1 >= 2 * sc(15, tier), m.group(0)
    assert n >= 8


_SCRIPTS = {}


def _script_parse(tier):
    """(text, gui_parse result) of the tier script (the stock one at tier 0),
    at the tier's screen. Cached: the tier script takes a few seconds."""
    if tier not in _SCRIPTS:
        import gui_parse
        import scale_hud as S
        import make_hud_tier as M
        import blsprite as B
        from paths import GAME_ROOT
        stock = (GAME_ROOT / "modding/backup/Script/GUI/GUI.ble").read_bytes()
        if tier:
            ar = B.Archive(str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.hdr"),
                           str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.dat"))
            stock, _ = S.make_tier_script(stock, str(tier), M.sprite_dims(ar))
        text = gui_parse.decode(stock)
        _SCRIPTS[tier] = (text, _parse_at(text, tier))
    return _SCRIPTS[tier]


def _parse_at(text, tier):
    import gui_parse
    w, h = hud_tier.TIER_SCREENS[str(tier)] if tier else (1280, 720)
    return gui_parse.parse(text, w, h)


def _script_calls(tier):
    """(text, gui_parse calls) of the tier script (the stock one at tier 0)."""
    text, res = _script_parse(tier)
    return text, res.calls


def _int_args(text, c):
    """The arguments after a call's rect, up to its ')': ints, else strings."""
    rest = text[c.end:text.find(")", c.end)]
    out = []
    for a in rest.split(","):
        a = a.strip()
        out.append(int(a) if re.fullmatch(r"\d+", a) else a)
    return out


def _children(kw, rect, args, tier):
    """The far corner of what the exe builds inside a widget, absolute."""
    x1, y1, x2, y2 = rect
    if kw == "NumberAdjust":
        x = x1 + sc(33, tier) + (sc(24, tier) if args[0] == 1 else 0) + sc(10, tier)
        return x + size("ui3_inc_flat", tier)[0], y1 + size("ui3_field_n_left", tier)[1]
    if kw == "Slider":
        cx = x1 + (x2 - x1) // 2 - sc(5, tier)
        w, h = size("ui3_slider_button", tier)
        return cx + w, y1 + h
    if kw == "ComboBox":
        return x2, y1 + size("ui3_combobox_button", tier)[1]
    return x2, y2


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
def test_script_controls_fit_their_dialogs(tier):
    """In the script the tier loads, every NumberAdjust's pill and buttons,
    every Slider's thumb and every ComboBox's arrow end inside the dialog
    (the surface they are drawn into), as in stock; a ComboBox's arrow and a
    Slider's thumb also end inside the widget."""
    text, calls = _script_calls(tier)
    n = 0
    for c in calls:
        if c.kw not in ("NumberAdjust", "Slider", "ComboBox") or c.parent is None                 or c.parent[2] == c.parent[0]:       # in a Define: its dialog comes later
            continue
        rest = text[c.end:text.find(")", c.end)]
        args = [int(a) for a in re.findall(r"(?<![\w])\d+(?![\w])", rest)[:1]] or [0]
        fx, fy = _children(c.kw, c.abs, args, tier)
        px1, py1, px2, py2 = c.parent
        assert fx <= px2 + 1 and fy <= py2 + 1, (c.line, c.kw, c.abs, (fx, fy), c.parent)
        if c.kw != "NumberAdjust":
            assert fx <= c.abs[2] + 1 and fy <= c.abs[3] + 1, (c.line, c.kw)
        n += 1
    assert n >= 25


CONTROL_KWS = ("NumberAdjust", "Slider", "ComboBox")


def _define_overhangs(text, res, tier):
    """(problems, number of widget x dialog pairs checked) for every widget
    inside a Define (REPAIRTAB, BEERSHOP, STAFFPCASHTAB ...). A problem is
    (line, "rect" / "controls" / "no dialog", message).

    The parser checks nothing there: a Define's direct children have a zero
    parent, and using its name later only links the built objects. So each
    widget is checked against every dialog that uses the Define, directly or
    through another Define, in that dialog's frame (gui_parse.dialog_frames).
    - "rect": its rect obeys the parser's own rule there: x2 <= the dialog's
      width, y2 <= its height.
    - "controls": the controls the exe builds inside it (NumberAdjust's pill
      and buttons, a Slider's thumb, a ComboBox's arrow) end inside the
      dialog's surface. That uses the same +1 as
      test_script_controls_fit_their_dialogs.
    - "no dialog": the Define reaches no dialog, so nothing would check it."""
    import gui_parse
    bad, n = [], 0
    for c in res.calls:
        if not c.chain or c.chain[0][0] != "Define":
            continue
        frames = gui_parse.dialog_frames(res, c.chain)
        if not frames:
            bad.append((c.line, "no dialog",
                        f"line {c.line}: {c.kw} in Define {c.chain[0][2]} reaches no dialog"))
        for dname, (x1, y1, x2, y2), (dx, dy) in frames:
            w, h = x2 - x1, y2 - y1
            if c.abs[2] + dx > w or c.abs[3] + dy > h:
                bad.append((c.line, "rect", f"line {c.line}: {c.kw} {c.abs} + {(dx, dy)} "
                                            f"past {dname} {w}x{h}"))
            if c.kw in CONTROL_KWS:
                args = [a for a in _int_args(text, c) if isinstance(a, int)][:1] or [0]
                fx, fy = _children(c.kw, c.abs, args, tier)
                if fx + dx > w + 1 or fy + dy > h + 1:
                    bad.append((c.line, "controls",
                                f"line {c.line}: {c.kw}'s controls end at "
                                f"{(fx + dx, fy + dy)}, past {dname} {w}x{h}"))
            n += 1
    return bad, n


# Define widgets whose rect stock already puts past a dialog that uses it:
# STAFFMESSAGETAB's title Text, x2 535 in the 505-wide staff dialogs. A Text
# box past the dialog is harmless while its text is short (the glyph loop
# clips to the box, fonts.md), and the tier scripts scale it with the dialog.
STOCK_RECT_OVERHANGS = {632}


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
def test_define_widgets_fit_every_dialog_that_uses_them(tier):
    """The widgets inside Define blocks, which the previous test cannot see
    (their dialog comes later), checked in every dialog that links them:
    REPAIRTAB's NumberAdjust in 38 dialogs, BEERSHOP's ComboBox, Slider and
    NumberAdjust, STAFFPCASHTAB's NumberAdjust, and the rest. A rect past
    its dialog is allowed only where stock has the same one."""
    text, res = _script_parse(tier)
    bad, n = _define_overhangs(text, res, tier)
    assert [b[2] for b in bad
            if not (b[1] == "rect" and b[0] in STOCK_RECT_OVERHANGS)] == []
    if tier == 0:
        assert {b[0] for b in bad} == STOCK_RECT_OVERHANGS
    controls = {(c.line, c.kw) for c in res.calls
                if c.kw in CONTROL_KWS and c.chain and c.chain[0][0] == "Define"}
    assert len(controls) >= 6                        # REPAIRTAB, BEERSHOP x3, STAFFPCASHTAB ...
    assert n >= 2800


def _plant(text, old, new):
    assert text.count(old) >= 1, old
    return text.replace(old, new, 1)


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
def test_define_check_catches_a_planted_overhang(tier):
    """REPAIRTAB's NumberAdjust moved right in the Define: the parser model
    accepts it, which is the gap, but the Define check reports it in every
    dialog that uses REPAIRTAB."""
    import gui_parse
    text, res = _script_parse(tier)
    c = next(c for c in res.calls if c.kw == "NumberAdjust"
             and c.chain and c.chain[0][2] == "REPAIRTAB")
    line = text.split("\r\n")[c.line - 1]
    x1, y1, x2, y2 = c.rect
    moved = line.replace(f"NumberAdjust({x1}, {y1}, {x2}, {y2}",
                         f"NumberAdjust({x1 + sc(250, tier)}, {y1}, {x2}, {y2}", 1)
    assert moved != line
    planted = _plant(text, line, moved)
    w, h = hud_tier.TIER_SCREENS[str(tier)]
    assert gui_parse.violations(planted, w, h) == []        # the parser misses it
    before, _ = _define_overhangs(text, res, tier)
    after, _ = _define_overhangs(planted, _parse_at(planted, tier), tier)
    new = [b for b in after if b not in before]
    users = {dn for dn, _, _ in gui_parse.dialog_frames(res, c.chain)}
    assert len(users) >= 30
    assert len(new) == len(users) and all(b[:2] == (c.line, "controls") for b in new)


# ---------------------------------------------------------------------------
# Every ComboBox drop-down, opened, against its dialog's surface


def _font_points(text):
    """The point size of each font slot the script loads, in order (the
    header's pointSize, which the ComboBox doubles into its row height)."""
    from paths import GAME_ROOT
    out = []
    for m in re.finditer(r"(?m)^[ \t]*Font\((\w+)\)", text):
        dat = GAME_ROOT / "Data" / "Fonts" / f"{m.group(1)}TexCoord.dat"
        out.append(struct.unpack_from("<I", dat.read_bytes())[0])
    return out


def _drop_down_extent(image, tier, text, c, items=None):
    """A script ComboBox built by its real constructor at its parsed rect,
    with its script's rows, font, style and direction, filled with more
    items than rows, opened by a click and drawn. Returns
    (the ComboBox's rect, everything the drop-down puts on the dialog as
    [x1, y1, x2, y2) boxes, the drop-down's rect)."""
    name, rows, a2, font, style, above = _int_args(text, c)[:6]
    rig = Rig(image, tier)
    e = rig.e
    _text_hooks(rig)
    gui = e.r32(GUI_PTR)
    for i, pt in enumerate(_font_points(text)):
        f = e.alloc(0x10810)
        e.w32(f + 0x10804, pt)
        e.w32(gui + 4 + 4 * i, f)
    rect = c.abs
    obj = rig.new(COMBO_CTOR, rect, rig.r.string(name), a2, font, rows, style, above,
                  n=0x100)
    items = rows + 3 if items is None else items
    vec = e.alloc(4 * items)
    for i in range(items):
        it = e.alloc(8)
        e.w32(it, rig.r.string(f"Item {i}"))
        e.w32(vec + 4 * i, it)
    for o, v in ((0x78, vec), (0x7C, vec + 4 * items), (0x80, vec + 4 * items)):
        e.w32(obj + o, v)
    rig.ops = []
    e.call(COMBO_MOUSE, ecx=obj, args=((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2, 1))
    drop = e.r32(obj + 0x64)
    assert e.r32(obj + 0x44) == 1 and drop, (c.line, "did not open")
    built = rig.ops
    ops = []
    e.write(obj + 0x43, b"\x01")
    rig.ops = []
    e.call(DROP_DRAW, ecx=obj)
    ops += rig.ops
    ops += rig.draw(drop)                            # the frame, style 2 / 3
    sb = e.r32(obj + 0x60)
    if sb:
        for o in (0x60, 0x64):                       # the thumb and the track
            ops += rig.draw(e.r32(sb + o))
    boxes = [(x, y, x + 1, y + 1) for x, y in _paint(ops)]
    for _, bname, bx, by, _ in [o for o in ops if o[0] == "blit"]:
        bw, bh = rig.sizes[bname]
        boxes.append((bx, by, bx + bw, by + bh))
    for _, bname, bx, by, bw, bh in [o for o in built if o[0] == "button"]:
        boxes.append((bx, by, bx + bw, by + bh))     # the scrollbar's arrows
    return rect, boxes, rig.rect(drop)


def _drop_down_overhangs(image, text, res, tier):
    """(problems, number of ComboBox x dialog pairs checked): every pixel,
    picture and arrow of every ComboBox's opened drop-down (below or above,
    style 2 / 3 frame included) inside its dialog's surface, which is
    (x2 - x1) x (y2 - y1) and holds dialog-relative [0, w) x [0, h). The draws
    clip to the screen only, never to the surface ("Offscreen surfaces")."""
    import gui_parse
    bad, n = [], 0
    for c in res.calls:
        if c.kw != "ComboBox":
            continue
        frames = gui_parse.dialog_frames(res, c.chain)
        if not frames:
            bad.append(f"line {c.line}: ComboBox reaches no dialog")
            continue
        _, boxes, drect = _drop_down_extent(image, tier, text, c)
        ex1 = min(b[0] for b in boxes)
        ey1 = min(b[1] for b in boxes)
        ex2 = max(b[2] for b in boxes)
        ey2 = max(b[3] for b in boxes)
        for dname, (x1, y1, x2, y2), (dx, dy) in frames:
            w, h = x2 - x1, y2 - y1
            got = (ex1 + dx, ey1 + dy, ex2 + dx, ey2 + dy)
            if got[0] < 0 or got[1] < 0 or got[2] > w or got[3] > h:
                bad.append(f"line {c.line}: drop-down {drect} covers {got} in "
                           f"{dname} {w}x{h}")
            n += 1
    return bad, n


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
def test_every_drop_down_fits_its_dialog(hud, tier):
    """Every ComboBox of the script the tier loads (11, two of them opening
    above: EventType2 and StaffHire), opened at full height, stays on its
    dialog's surface, at its build tier's geometry."""
    text, res = _script_parse(tier)
    bad, n = _drop_down_overhangs(hud, text, res, tier)
    assert bad == []
    assert n >= 11


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
def test_drop_down_check_catches_a_planted_overhang(hud, tier):
    """StaffHire's drop-down opens above it; with 30 rows instead of 6 it runs
    off the top of StaffBrowser. The parser model cannot see that (the list
    is not in the script), and the drop-down check reports it."""
    import gui_parse
    text, _ = _script_parse(tier)
    m = re.search(r"ComboBox\(([^()]*), StaffHire, 6,", text)
    planted = _plant(text, m.group(0), m.group(0).replace(", 6,", ", 30,"))
    w, h = hud_tier.TIER_SCREENS[str(tier)]
    assert gui_parse.violations(planted, w, h) == []
    res = _parse_at(planted, tier)
    only = [c for c in res.calls if c.kw == "ComboBox" and "StaffHire" in
            planted[c.end:c.end + 20]]
    res.calls = only
    bad, n = _drop_down_overhangs(hud, planted, res, tier)
    assert n == 1 and len(bad) == 1 and "StaffBrowser" in bad[0]


# ---------------------------------------------------------------------------
# Slider


SLIDER_RECT = (247, 135, 397, 150)                   # BEER_STRENGTH, the stock script


def _slider(image, tier, names=None):
    rig = Rig(image, tier, names)
    rect = _tier_rect(SLIDER_RECT, tier)
    obj = rig.new(SLIDER_CTOR, rect, rig.r.string("BEER_STRENGTH"), 0, 0x3F800000, 1, n=0x100)
    return rig, obj, rect


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
def test_slider_track_and_thumb(hud, tier):
    rig, obj, rect = _slider(hud, tier)
    x1, y1, x2, y2 = rect
    e = rig.e
    track, thumb = e.r32(obj + 0x50), e.r32(obj + 0x54)
    assert rig.rect(track) == (x1, y1 + sc(5, tier), x2, y1 + sc(5, tier) + sc(3, tier))
    w, h = size("ui3_slider_button", tier)
    assert rig.name_of(e.r32(thumb + 0x44), 0) == pname("ui3_slider_button", tier)
    cx = x1 + (x2 - x1) // 2
    assert rig.rect(thumb) == (cx - sc(5, tier), y1, cx - sc(5, tier) + w, y1 + h)
    assert y1 + h <= y2
    assert e.r32(obj + 0x60) == (x2 - x1) - w        # the thumb's travel
    for (x, y) in _paint(rig.draw(track)):
        assert x1 <= x <= x2 and y1 <= y <= y2


def _drag_stop(image, tier, rect, mouse):
    """The drag's clamp (0x004B5DC0..0x004B5DD3): the thumb's new x1."""
    import emu as E
    e = E.Emu(image)
    e.w32(pb.HUD_TIER_STATE, tier)
    s = e.alloc(0x80)
    for i, v in enumerate(rect):
        e.w32(s + 4 + 4 * i, v)
    e.w32(s + pb.STAMPED["Slider"], tier)            # its build tier
    e.set("esp", E.STACK_TOP - 0x400)
    e.set("esi", s)
    e.set("edi", mouse)
    e.uc.emu_start(0x004B5DC0, 0x004B5DD3, count=1000)
    return e.reg("edi")


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
def test_slider_drag_keeps_the_thumb_inside(hud, tier):
    rect = _tier_rect(SLIDER_RECT, tier)
    w = size("ui3_slider_button", tier)[0]
    assert _drag_stop(hud, tier, rect, rect[2] + 50) == rect[2] - w
    assert _drag_stop(hud, tier, rect, rect[0] - 50) == rect[0]
    assert _drag_stop(hud, tier, rect, rect[0] + 10) == rect[0] + 10


@needs_game
def test_slider_tier_0_is_stock(hud, shipping):
    a, oa, _ = _slider(hud, 0)
    b, ob, _ = _slider(shipping, 0)
    for o in (0x50, 0x54):
        assert a.rect(a.e.r32(oa + o)) == b.rect(b.e.r32(ob + o))
    assert a.e.r32(oa + 0x60) == b.e.r32(ob + 0x60)
    for m in (0, 300, 500):
        assert _drag_stop(hud, 0, SLIDER_RECT, m) == _drag_stop(shipping, 0, SLIDER_RECT, m)


# ---------------------------------------------------------------------------
# NumberAdjust


NUMADJ_RECT = {0: (234, 178, 430, 193), 1: (195, 193, 224, 208)}   # the stock script


def _numadj(image, tier, mode, names=None):
    rig = Rig(image, tier, names)
    rect = _tier_rect(NUMADJ_RECT[mode], tier)
    obj = rig.new(NUMADJ_CTOR, rect, mode, 0, rig.r.string("BUILDING_REPAIRINTERVAL"), 0, 0,
                  n=0x100)
    return rig, obj, rect


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
@pytest.mark.parametrize("mode", (0, 1))
def test_numberadjust_pill_and_buttons(hud, tier, mode):
    rig, obj, rect = _numadj(hud, tier, mode)
    x1, y1, x2, y2 = rect
    e = rig.e
    left = e.r32(obj + 0x58)
    assert rig.name_of(e.r32(left + 0x44), 0) == pname("ui3_field_n_left", tier)
    lw, lh = size("ui3_field_n_left", tier)
    assert rig.rect(left) == (x1, y1, x1 + lw, y1 + lh)
    x = x1 + sc(33, tier)
    if mode == 1:
        right = e.r32(obj + 0x5C)
        assert rig.name_of(e.r32(right + 0x44), 0) == pname("ui3_field_n_right", tier)
        rw, rh = size("ui3_field_n_right", tier)
        assert rig.rect(right) == (x, y1, x + rw, y1 + rh)
        x += sc(24, tier)
    dec, inc = e.r32(obj + 0x4C), e.r32(obj + 0x48)
    bw, bh = size("ui3_dec_flat", tier)
    assert rig.name_of(dec, 0x70) == pname("ui3_dec_flat", tier)
    assert rig.name_of(inc, 0x70) == pname("ui3_inc_flat", tier)
    assert rig.rect(dec) == (x, y1, x + bw, y1 + bh)
    x += sc(10, tier)
    assert rig.rect(inc) == (x, y1, x + bw, y1 + bh)
    if mode == 0:                                    # stock: mode 1 overruns its rect
        assert x + bw <= x2 and y1 + max(bh, lh) <= y2 + 1


@needs_game
def test_numberadjust_tier_0_is_stock(hud, shipping):
    for mode in (0, 1):
        a, oa, _ = _numadj(hud, 0, mode)
        b, ob, _ = _numadj(shipping, 0, mode)
        assert a.ops == b.ops
        for o in (0x48, 0x4C, 0x58):
            assert a.rect(a.e.r32(oa + o)) == b.rect(b.e.r32(ob + o))


def _pushes(image, tier, start, stop, regs, n):
    """Run image's code from start to stop; the top n stack dwords."""
    import emu as E
    e = E.Emu(image)
    e.w32(pb.HUD_TIER_STATE, tier)
    e.set("esp", E.STACK_TOP - 0x400)
    for r, v in regs.items():
        e.set(r, v)
    e.uc.emu_start(start, stop, count=1000)
    esp = e.reg("esp")
    return [e.r32(esp + 4 * i) for i in range(n)]


# (start, stop, regs, the pushed values at stock, which of them scale)
TEXT_BOXES = [
    (0x004C655B, 0x004C656B, {"ebx": 300, "ebp": 200}, [300, 200, 23, 13], (2, 3)),
    (0x004C65B1, 0x004C65BF, {"ebx": 300, "ebp": 200}, [309, 202, 23, 13], (0, 1, 2, 3)),
    (0x004C6616, 0x004C6626, {"eax": 300, "ecx": 200}, [300, 200, 15, 13], (2, 3)),
]


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
@pytest.mark.parametrize("box", range(len(TEXT_BOXES)))
def test_numberadjust_text_boxes_scale(hud, shipping, tier, box):
    start, stop, regs, stock, scaled = TEXT_BOXES[box]
    got = _pushes(hud, tier, start, stop, regs, 4)
    want = list(stock)
    for i in scaled:
        base = (300, 200)[i] if i < 2 else 0
        want[i] = base + sc(stock[i] - base, tier)
    assert got == want
    assert _pushes(shipping, tier, start, stop, regs, 4) == stock


# ---------------------------------------------------------------------------
# The drop-down list, the table cells and the playlists' columns: constants


def up(v, tier):
    """A stock offset added: + sc(v)."""
    return sc(v, tier)


def down(v, tier):
    """A stock offset taken away: - sc(v) (the stubs subtract sc(v))."""
    return -sc(v, tier)


# Each replaced block run on its own: (start, stop, regs, [(stack slot or
# register, value at a tier)]). start / stop are the block's ends.
SNIPPETS = {
    "combo text x": (0x004A4665, 0x004A466B, {"eax": 300}, [(0, lambda t: 300 + up(6, t))]),
    "combo text y": (0x004A4677, 0x004A467D, {}, [(0, lambda t: 0), (1, lambda t: up(1, t))]),
    "row from x1 + 2": (0x004A479A, 0x004A47A2, {"edx": 300},
                        [("edx", lambda t: 300 + up(2, t))]),
    "row to x2 - 2": (0x004A47AD, 0x004A47B4, {"ecx": 500}, [("ecx", lambda t: 500 + down(2, t))]),
    "row text": (0x004A481C, 0x004A4822, {}, [(0, lambda t: up(4, t)), (1, lambda t: up(1, t))]),
    "row text 2": (0x004A4872, 0x004A4878, {}, [(0, lambda t: up(4, t)), (1, lambda t: up(1, t))]),
    "list scrollbar": (0x004A4108, 0x004A4110, {"ebp": 500}, [("ebp", lambda t: 500 + down(15, t))]),
    "frame below": (0x004A41F3, 0x004A41F9, {"edx": 80, "ebx": 300},
                    [("edi", lambda t: 380 + up(2, t))]),
    "frame above": (0x004A4240, 0x004A4245, {"edi": 300}, [("edi", lambda t: 300 + down(2, t))]),
    "separator x": (0x004A49AD, 0x004A49B4, {"eax": 300}, [("eax", lambda t: 300 + up(4, t))]),
    "thumb x": (0x004B50B8, 0x004B50BE, {"edi": 300},
                [("edi", lambda t: 300 + up(1, t)), ("edx", lambda t: 300 + up(13, t))]),
    "slider track": (0x004B5B5A, 0x004B5B60, {"esi": 200},
                     [("esi", lambda t: 200 + up(5, t)), ("edx", lambda t: 200 + up(5, t) + up(3, t))]),
    "slider thumb": (0x004B5BC4, 0x004B5BCB, {"ecx": 300, "eax": 50},
                     [("edi", lambda t: 350 + down(5, t)),
                      ("eax", lambda t: 350 + down(5, t) + up(7, t))]),
    "slider thumb h": (0x004B5BD2, 0x004B5BD9, {"esi": 200}, [("ebx", lambda t: 200 + up(13, t))]),
    "numadj x": (0x004C5EE5, 0x004C5EEB, {"esi": 300}, [("esi", lambda t: 300 + up(33, t))]),
    "numadj right w": (0x004C5EED, 0x004C5EF2, {"esi": 300}, [("edi", lambda t: 300 + up(17, t))]),
    "numadj + 24": (0x004C5F43, 0x004C5F48, {"esi": 300}, [("esi", lambda t: 300 + up(24, t))]),
    "numadj dec w": (0x004C5F53, 0x004C5F5B, {"esi": 300}, [("edi", lambda t: 300 + up(8, t))]),
    "numadj inc x": (0x004C5FC8, 0x004C5FD3, {"esi": 300},
                     [("esi", lambda t: 300 + up(10, t)), ("edi", lambda t: 300 + up(10, t) + up(8, t))]),
    "filter bar": (0x004B64E2, 0x004B64E9, {"edi": 200}, [("edx", lambda t: 200 + up(13, t))]),
    "mp3 title": (0x004C2E67, 0x004C2E6E, {}, [(0, lambda t: up(240, t)), (1, lambda t: 15)]),
    "mp3 repeat": (0x004C2E80, 0x004C2E86, {"edi": 3}, [(0, lambda t: 3), (1, lambda t: up(240, t))]),
    "mp3 title 2": (0x004C2E99, 0x004C2EA0, {}, [(0, lambda t: up(240, t))]),
    "mp3 sun": (0x004C2ECE, 0x004C2ED4, {"edi": 3}, [(1, lambda t: up(255, t))]),
    "mp3 time": (0x004C2F3E, 0x004C2F47, {},
                 [(0, lambda t: up(285, t)), (1, lambda t: up(320, t) - up(285, t))]),
    "save empty": (0x004E4F34, 0x004E4F3B, {}, [(0, lambda t: up(260, t))]),
    "load name": (0x004E500C, 0x004E5013, {}, [(0, lambda t: up(300, t))]),
    "load date": (0x004E5057, 0x004E5060, {},
                  [(0, lambda t: up(279, t)), (1, lambda t: up(385, t) - up(279, t))]),
    "load time": (0x004E50C4, 0x004E50CD, {},
                  [(0, lambda t: up(390, t)), (1, lambda t: up(505, t) - up(390, t))]),
    **{f"save details {k}": (va, va + 7, {}, [(0, lambda t: up(350, t))])
       for k, va in enumerate((0x004E518F, 0x004E5256, 0x004E5296, 0x004E52FD, 0x004E5338))},
    "ticker text x": (0x004C8913, 0x004C8919, {"eax": 7}, [(0, lambda t: 7), (1, lambda t: up(5, t))]),
}


def _snippet(image, tier, start, stop, regs):
    import emu as E
    e = E.Emu(image)
    e.w32(pb.HUD_TIER_STATE, tier)
    e.set("esp", E.STACK_TOP - 0x400)
    for r, v in regs.items():
        e.set(r, v)
    if start in pb.HUD_CONTROL_TIER_AT:              # reads its widget's build tier
        reg, off = pb.HUD_CONTROL_TIER_AT[start]
        obj = e.alloc(off + 4)
        e.w32(obj + off, tier)
        e.set(reg, obj)
    e.uc.emu_start(start, stop, count=1000)
    return e


def _read(e, where):
    if isinstance(where, str):
        v = e.reg(where)
        return v - (1 << 32) if v >= 1 << 31 else v
    return e.r32(e.reg("esp") + 4 * where)


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
@pytest.mark.parametrize("what", sorted(SNIPPETS))
def test_constant_scales(hud, shipping, tier, what):
    """Each constant site holds the stock offset +- sc(v) at the tier, and
    the stock value at tier 0 and in the shipping build."""
    start, stop, regs, checks = SNIPPETS[what]
    e = _snippet(hud, tier, start, stop, regs)
    s = _snippet(shipping, tier, start, stop, regs)
    for where, want in checks:
        assert _read(e, where) == want(tier), (what, where)
        assert _read(s, where) == want(0), (what, where)


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
def test_ticker_history_columns(hud, tier):
    e = _snippet(hud, tier, 0x004C8848, 0x004C8855, {})
    assert e.reg("ebp") == sc(405, tier) - sc(5, tier)
    assert e.r32(e.reg("esp") + 0x10) == sc(410, tier)
    # the goto button ends inside the 434-px list
    assert sc(410, tier) + size("ui3_bar_message_goto", tier)[0] <= sc(434, tier)


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
def test_list_columns_keep_their_order(tier):
    """The scaled columns keep their stock order: the MP3 playlist's icons
    end before the time, the load list's date before its time, and the time
    ends at the list's scaled width (505), as in stock."""
    title, rep, sun, time_x = sc(240, tier), sc(240, tier), sc(255, tier), sc(285, tier)
    icon = size("ui3_mp3_icon_sun", tier)[0]
    assert title <= rep and rep + size("ui3_mp3_icon_repeat", tier)[0] <= sun
    assert sun + icon <= time_x
    assert sc(279, tier) + (sc(385, tier) - sc(279, tier)) <= sc(390, tier)
    assert sc(390, tier) + (sc(505, tier) - sc(390, tier)) <= sc(540, tier) - sc(35, tier) + 1


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
def test_separator_and_thumb_minimum(hud, tier):
    # the separator: x + sc(4), w - sc(8) (- sc(15) with a scrollbar), sc(2) high
    for scroll, want in ((0, 100 - sc(8, tier)), (1, 100 - sc(8, tier) - sc(15, tier))):
        e = _snippet(hud, tier, 0x004A4991, 0x004A499B, {"esi": 100, "eax": scroll})
        assert e.reg("esi") == want
    e = _snippet(hud, tier, 0x004A49D2, 0x004A49DA, {})
    assert e.r32(e.reg("esp") + 0x24) == sc(2, tier)


# ---------------------------------------------------------------------------
# The name wrappers and lookups at their sites


def _call_target_image(image, va):
    o = va - 0x400000
    assert image[o] == 0xE8
    return va + 5 + struct.unpack_from("<i", image, o + 1)[0]


@needs_game
def test_child_constructors_go_through_the_name_wrappers(hud):
    sec_off, sec_va, sec_len = pb.hud_section(bytearray(hud))
    e20, _, _ = pb.build_hud_lookup_stub(sec_va)
    _, gent = pb.build_hud_geometry(sec_va + pb.HUDSC_PICTURES_END, e20)
    _, rent = pb.build_hud_radar(sec_va + pb.HUDSC_GEOMETRY_END, e20,
                                 gent["scaled_name"], gent["item"])
    for va, ctor, what in pb.HUD_CONTROL_NAMED:
        want = rent["button"] if ctor == pb.BUTTON_CTOR_VA else gent["item"]
        assert _call_target_image(hud, va) == want, what
    for va, what in pb.HUD_CONTROL_LOOKUPS:
        assert _call_target_image(hud, va) == e20, what


def _cell_button(image, tier, va, stock):
    """Run one table-cell Button::Button call through the patched site."""
    rig = Rig(image, tier)
    e = rig.e
    b = e.alloc(0x100)
    name = rig.r.string(stock.upper())
    none = rig.r.string("NONE")
    esp = 0x10100000 - 0x400
    for i, v in enumerate((300, 200, 0, 0, name, none, none, none)):
        e.w32(esp + 4 + 4 * i, v)
    e.w32(esp, 0x30000000)
    e.set("esp", esp)
    e.set("ecx", b)
    e.uc.emu_start(_call_target_image(image, va), 0x30000000, count=200_000)
    return rig.name_of(b, 0x70), rig.rect(b)


CELL_BUTTONS = [(0x004B75CD, "ui3_ob_goto"), (0x004B7675, "ui3_ob_goto"),
                (0x004B771D, "ui3_ob_goto"), (0x004B77C5, "ui3_dec_flat"),
                (0x004B786D, "ui3_inc_flat"), (0x004C4FF3, "ui3_bar_message_goto")]


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
@pytest.mark.parametrize("va,stock", CELL_BUTTONS)
def test_cell_buttons_are_the_tier_copies(hud, tier, va, stock):
    name, rect = _cell_button(hud, tier, va, stock)
    w, h = size(stock, tier)
    assert name == pname(stock, tier)
    assert rect == (300, 200, 300 + w, 200 + h)


@needs_game
def test_cell_button_names_come_from_the_exe(shipping):
    """The cells each site pushes hold the stock names the test uses."""
    cells = {0x004B759D: "ui3_ob_goto", 0x004B7645: "ui3_ob_goto", 0x004B76ED: "ui3_ob_goto",
             0x004B7795: "ui3_dec_flat", 0x004B783D: "ui3_inc_flat",
             0x004C883E: "ui3_bar_message_goto"}
    for va, want in cells.items():
        o = va - 0x400000
        assert shipping[o:o + 2] in (b"\x8b\x0d", b"\x8b\x15")
        cell = struct.unpack_from("<I", shipping, o + 2)[0]
        p = struct.unpack_from("<I", shipping, cell - 0x400000)[0] - 0x400000
        assert shipping[p:shipping.index(b"\0", p)].decode().lower() == want


# ---------------------------------------------------------------------------
# The patch itself


@needs_game
def test_control_sprites_come_from_the_exe(shipping):
    """HUD_CONTROL_SPRITES are the names the hooked code can ask for: the
    pointer cells it reads, and they are in RUNTIME_SPRITES."""
    import make_hud_tier as M

    def name_at(cell):
        p = struct.unpack_from("<I", shipping, cell - 0x400000)[0] - 0x400000
        return shipping[p:shipping.index(b"\0", p)].decode().lower()
    cells = [0x0057E520, 0x0057E524, 0x0057E528,          # ComboBox arrows
             0x00581678, 0x0058167C, 0x00581680,          # text-area caps
             0x0057FF10, 0x0057FF0C, 0x00581670, 0x00581674,   # scrollbar
             0x0057FF3C,                                  # Slider thumb
             0x005815DC, 0x005815E0, 0x005815D8, 0x005815D4,   # NumberAdjust
             0x0057FFA0, 0x0057FFBC, 0x0057FFB8,          # table cells
             0x00581518, 0x00581510, 0x00581514, 0x00581714]   # MP3 icons, ticker goto
    assert sorted({name_at(c) for c in cells}) == pb.HUD_CONTROL_SPRITES
    assert set(pb.HUD_CONTROL_SPRITES) <= set(M.RUNTIME_SPRITES)


@needs_game
def test_control_sites_hold_pristine_bytes(shipping):
    for off, orig, what in pb.HUD_CONTROL_SITES:
        assert bytes(shipping[off:off + len(orig)]) == orig, what


@needs_game
def test_control_sites_are_patched(hud, shipping):
    for off, orig, what in pb.HUD_CONTROL_SITES:
        assert bytes(hud[off:off + len(orig)]) != orig, what


# The functions holding the constant sites and the Panel's styles.
CONTROL_FUNCS = [(0x004A3360, 0x004A36C1), (0x004A3E70, 0x004A42A9), (0x004A45D0, 0x004A4699),
                 (0x004A46C0, 0x004A48C6), (0x004A4940, 0x004A4A00), (0x004B4EE0, 0x004B51F2),
                 (0x004B58E0, 0x004B59CD), (0x004B5B00, 0x004B5CBA), (0x004B5D50, 0x004B5E7A),
                 (0x004B6300, 0x004B6700), (0x004B7250, 0x004B7990), (0x004C2D90, 0x004C2FB0),
                 (0x004C4780, 0x004C4A38), (0x004C4EF0, 0x004C5140), (0x004C5E00, 0x004C60AD),
                 (0x004E4F00, 0x004E4F8B), (0x004E4F90, 0x004E50FF), (0x004E5100, 0x004E5355),
                 (0x004C64C0, 0x004C6662), (0x004C8820, 0x004C8990),
                 (0x004C7890, 0x004C7923), (0x004C7990, 0x004C7A6A), (0x004C7A70, 0x004C7B4E),
                 (0x004C7B50, 0x004C7D12), (0x004C7D20, 0x004C7EB6), (0x004C7EC0, 0x004C7F49),
                 (0x004C7F50, 0x004C814A), (0x004C8150, 0x004C8248),
                 (0x004C1170, 0x004C11FE), (0x004C1200, 0x004C1296)]


@needs_game
def test_control_sites_have_no_inner_branch_targets(shipping):
    """No branch in the functions holding the sites lands inside a replaced
    range, and a replaced range holds no branch out of it (its bytes are
    replayed elsewhere)."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    targets = set()
    for lo, hi in CONTROL_FUNCS:
        for i in md.disasm(shipping[lo - 0x400000:hi - 0x400000], lo):
            if i.mnemonic.startswith(("j", "call", "loop")) and i.op_str.startswith("0x"):
                targets.add(int(i.op_str, 16))
    sites = [(va, orig) for va, orig, _, _, _ in pb.HUD_CONTROL_CONST_SITES]
    sites += list(pb.PANEL_STYLE_SITES.values())
    sites += [(va, orig) for va, orig, _, _, _ in pb.HUD_CONTROL_SCOPES]
    sites += [pb.TIP_SET_TEXT]
    for va, orig in sites:
        assert any(lo <= va < hi for lo, hi in CONTROL_FUNCS), hex(va)
        assert not [t for t in targets if va < t < va + len(orig)], hex(va)
        for i in md.disasm(orig, va):
            if i.mnemonic.startswith(("j", "call", "loop")):
                t = int(i.op_str, 16)
                assert va < t <= va + len(orig), (hex(va), i.mnemonic, i.op_str)


@needs_game
def test_control_hooks_re_disassemble(hud, shipping):
    """Every patched site decodes to a jmp/call into .hudsc (plus nops), the
    bytes after it are untouched, and the control stubs decode from their
    first byte to the tables, branching only inside .hudsc or to a known
    original address, and reading only the tier, the archive, the display
    and the name cells."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    sec_off, sec_va, sec_len = pb.hud_section(bytearray(hud))
    every = [(o, b) for o, b, _ in pb.HUD_CONTROL_SITES]
    for off, orig, what in pb.HUD_CONTROL_SITES:
        va = off + 0x400000
        ins = list(md.disasm(hud[off:off + len(orig)], va))
        assert sum(i.size for i in ins) == len(orig), what
        assert ins[0].mnemonic in ("jmp", "call"), what
        assert all(i.mnemonic == "nop" for i in ins[1:]), what
        t = int(ins[0].op_str, 16)
        assert sec_va <= t < sec_va + sec_len, what
        for k in range(off + len(orig), off + len(orig) + 8):
            if not any(o <= k < o + len(b) for o, b in every):
                assert hud[k] == shipping[k], (what, hex(k))
    lo = pb.HUDSC_RADAR_END
    e20, _, _ = pb.build_hud_lookup_stub(sec_va)
    _, gent = pb.build_hud_geometry(sec_va + pb.HUDSC_PICTURES_END, e20)
    code, entries = pb.build_hud_controls(sec_va + lo, e20, gent["item"], 0)
    tables = sum(len(pb.panel_ops(s, hud_tier.TIERS[str(t)]))
                 for s in pb.PANEL_STYLE_SITES for t in TIER_IDS)
    assert hud[sec_off + lo:sec_off + lo + len(code)] == code
    assert not any(hud[sec_off + lo + len(code):sec_off + pb.HUDSC_CONTROLS_END])
    stubs = code[:len(code) - tables]
    ins = list(md.disasm(stubs, sec_va + lo))
    assert sum(i.size for i in ins) == len(stubs)
    starts = {i.address for i in ins}
    for va, t in entries.items():
        if sec_va + lo <= t < sec_va + pb.HUDSC_CONTROLS_END:
            assert t in starts, hex(va)
    known = set(pb.HUD_CONTROL_TARGETS) | {e20}
    for i in ins:
        if i.mnemonic.startswith(("j", "call", "loop")) and i.op_str.startswith("0x"):
            t = int(i.op_str, 16)
            assert t in starts or t in known, (hex(i.address), i.mnemonic, i.op_str)
    data_ok = {pb.HUD_TIER_STATE, pb.SPRITE_ARCHIVE_PTR, DISPLAY_PTR, pb.SCROLL_SLIDER_CELL,
               pb.SCROLL_BACK_CELL, pb.TEXTAREA_CAPS}
    for i in ins:
        for a in (int(x, 16) for x in re.findall(r"\[(?:\w+\*4 \+ )?(0x[0-9a-f]+)\]",
                                                  i.op_str)):
            assert a in data_ok, (hex(i.address), i.op_str)


@needs_game
def test_apply_hud_controls_refuses(shipping):
    data = bytearray(shipping)
    with pytest.raises(ValueError):                  # no .hudsc yet
        pb.apply_hud_controls(data)
    pb.apply_hud_scale(data)
    pb.apply_hud_pictures(data)
    pb.apply_hud_geometry(data)
    with pytest.raises(ValueError):                  # no radar stubs yet
        pb.apply_hud_controls(data)
    pb.apply_hud_radar(data)
    for off, orig, what in pb.HUD_CONTROL_SITES:
        bad = bytearray(data)
        bad[off] ^= 0xFF
        with pytest.raises(ValueError):
            pb.apply_hud_controls(bad)
        assert bad[len(data) - pb.HUDSC_SIZE + pb.HUDSC_RADAR_END:].count(0) \
            == pb.HUDSC_SIZE - pb.HUDSC_RADAR_END, what   # nothing written
    pb.apply_hud_controls(data)
    with pytest.raises(ValueError):                  # already applied
        pb.apply_hud_controls(data)


def test_panel_ops_fit_their_bytes():
    for style in pb.PANEL_STYLE_SITES:
        for t in TIER_IDS:
            blob = pb.panel_ops(style, hud_tier.TIERS[str(t)])
            assert len(blob) % pb.PANEL_OP_SIZE == 0
            assert blob[-pb.PANEL_OP_SIZE + 3] == pb.PANEL_OPS_END


# ---------------------------------------------------------------------------
# Built at one tier, drawn at another (fix round 1). A widget's geometry is
# fixed at its build; a later draw, SetRange, drag or the drop-down's open
# must use that tier, whatever HUD_TIER_STATE holds by then (a GUI load or a
# resolution change in between). Every ordered pair of tiers: the draw stays
# inside the widget and equals the draw of the widget built and drawn at T1.

PAIRS = [(t1, t2) for t1 in ALL_TIERS for t2 in ALL_TIERS]
FONT_SETTERS = (0x0049FA20, 0x0049FA10, 0x0049FA00)  # thiscall font (v), ret 4
DRAW_TEXT = 0x0049F780            # thiscall font (x, y, text), ret 0xC
COMBO_DRAW, DROP_DRAW, COMBO_MOUSE = 0x004A45D0, 0x004A46C0, 0x004A3E70
NUMADJ_DRAW = 0x004C64C0
SET_RANGE = 0x004B58E0            # thiscall scrollbar (count), ret 4
TIP_CTOR, TIP_SET_TEXT, TIP_DRAW = 0x004C10E0, 0x004C1170, 0x004C1200


def _text_hooks(rig):
    """The font calls a draw makes, recorded: its text boxes and offsets."""
    e = rig.e
    for va in FONT_SETTERS:
        e.hook(va, lambda e: 1)
    e.hook(SET_TEXT_RECT, lambda e: (rig.ops.append(("textbox", *rig.args(4))), 4)[1])
    e.hook(DRAW_TEXT, lambda e: (rig.ops.append(("text", *rig.args(2))), 3)[1])
    e.w32(rig.vtbl + 0x3C, _ret_stub(e, 3))          # a child's mouse handler (x, y, button)


def _assert_inside(rig, ops, rect, top=None):
    """Every pixel and picture of ops inside rect (x2 / y2 inclusive); top:
    a lower bound for y (style 3's border above its rect)."""
    x1, y1, x2, y2 = rect
    top = y1 if top is None else top
    for (x, y) in _paint(ops):
        assert x1 <= x <= x2 and top <= y <= y2, (x, y, rect)
    for _, name, bx, by, _ in [o for o in ops if o[0] == "blit"]:
        w, h = rig.sizes[name]
        assert x1 <= bx and bx + w <= x2 + 1 and top <= by and by + h <= y2 + 1, (name, bx, by)


def _panel_at(image, style, t1, t2):
    rig = Rig(image, t1)
    rect = _tier_rect(PANEL_RECTS[style], t1, style)
    p = rig.new(PANEL_CTOR, rect, style)
    rig.tier(t2)
    ops = rig.draw(p)
    assert rig.e.r32(pb.HUD_TIER_STATE) == t2        # the scope restores it
    return rig, ops, rect


@needs_game
@pytest.mark.parametrize("t1,t2", PAIRS)
@pytest.mark.parametrize("style", sorted(pb.PANEL_STYLE_SITES))
def test_panel_drawn_at_another_tier(hud, style, t1, t2):
    rig, ops, rect = _panel_at(hud, style, t1, t2)
    assert ops == _panel_at(hud, style, t1, t1)[1]
    assert ops
    _assert_inside(rig, ops, rect, rect[1] - sc(2, t1) if style == 3 else None)


def _combo_at(image, t1, t2, items=20):
    """A ComboBox built at t1; at t2 its draw, then the drop-down opened by a
    click and drawn: (rig, the ComboBox's rect, its draw, the drop-down's
    rect, its draw)."""
    rig, obj, rect = _combo(image, t1)
    e = rig.e
    _text_hooks(rig)
    vec = e.alloc(4 * items)
    for i in range(items):
        it = e.alloc(8)
        e.w32(it, rig.r.string(f"Item {i}"))
        e.w32(vec + 4 * i, it)
    for o, v in ((0x78, vec), (0x7C, vec + 4 * items), (0x80, vec + 4 * items)):
        e.w32(obj + o, v)
    rig.tier(t2)
    rig.ops = []
    e.write(obj + 0x43, b"\x01")
    e.call(COMBO_DRAW, ecx=obj)
    box = rig.ops
    e.call(COMBO_MOUSE, ecx=obj, args=((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2, 1))
    drop = e.r32(obj + 0x64)
    assert e.r32(obj + 0x44) == 1 and drop                       # open
    rig.ops = []
    e.write(obj + 0x43, b"\x01")
    e.call(DROP_DRAW, ecx=obj)
    assert e.r32(pb.HUD_TIER_STATE) == t2
    return rig, obj, rect, box, rig.rect(drop), rig.ops


@needs_game
@pytest.mark.parametrize("t1,t2", PAIRS)
def test_combobox_and_drop_down_at_another_tier(hud, t1, t2):
    """The ComboBox's draw (its text area and text box), the drop-down's
    geometry (opened after the tier changed: its frame, rows and scrollbar)
    and its draw (rows, highlight, separators) are the build tier's."""
    rig, obj, rect, box, drect, drop = _combo_at(hud, t1, t2)
    ref = _combo_at(hud, t1, t1)
    assert (box, drect, drop) == ref[3:]
    assert [o for o in box if o[0] == "textbox"] and [o for o in drop if o[0] == "fill"]
    _assert_inside(rig, box, rect)
    _assert_inside(rig, drop, drect)
    sb = rig.e.r32(obj + 0x60)                                    # 20 items in 5 rows
    assert sb and rig.e.r32(sb + pb.STAMPED["scrollbar"]) == t1
    assert rig.rect(sb) == ref[0].rect(ref[0].e.r32(ref[1] + 0x60))
    w, _ = size("ui3_scrollbar_up", t1)
    assert rig.name_of(rig.e.r32(sb + 0x58), 0x70) == pname("ui3_scrollbar_up", t1)
    assert drect[0] <= rig.rect(sb)[0] and rig.rect(sb)[0] + w <= drect[2] + 1


def _numadj_at(image, mode, t1, t2):
    rig, obj, rect = _numadj(image, t1, mode)
    _text_hooks(rig)
    e = rig.e
    e.install_ftol()
    e.import_hook(0x004F3134, lambda e: 0)           # floor (cdecl double)
    e.import_hook(0x004F311C, lambda e: 0)           # sprintf
    rig.tier(t2)
    rig.ops = []
    e.write(obj + 0x43, b"\x01")
    e.call(NUMADJ_DRAW, ecx=obj)
    assert e.r32(pb.HUD_TIER_STATE) == t2
    return rig, rect, rig.ops


@needs_game
@pytest.mark.parametrize("t1,t2", PAIRS)
@pytest.mark.parametrize("mode", (0, 1))
def test_numberadjust_drawn_at_another_tier(hud, mode, t1, t2):
    rig, rect, ops = _numadj_at(hud, mode, t1, t2)
    assert ops == _numadj_at(hud, mode, t1, t1)[2]
    boxes = [o[1:] for o in ops if o[0] == "textbox"]
    assert len(boxes) == (1, 3)[mode]
    for x, y, w, h in boxes:                         # the text boxes sit in the widget
        assert rect[0] <= x and rect[1] <= y and y + h <= rect[3] + sc(3, t1)


def _set_range_at(image, t1, t2, visible):
    rig, obj, rect = _scroll(image, t1, count=20, visible=visible)
    rig.tier(t2)
    rig.e.call(SET_RANGE, ecx=obj, args=(5000,))
    assert rig.e.r32(pb.HUD_TIER_STATE) == t2
    thumb = rig.e.r32(obj + 0x60)
    draws = [rig.draw(rig.e.r32(obj + o)) for o in (0x60, 0x64)]
    return rig, rect, (rig.e.r32(obj + 0x70), rig.e.r32(obj + 0x74), rig.rect(thumb)), draws


@needs_game
@pytest.mark.parametrize("t1,t2", PAIRS)
@pytest.mark.parametrize("visible", (1, 7))
def test_scrollbar_set_range_at_another_tier(hud, visible, t1, t2):
    """SetRange (its thumb minimum, 2 x sc(3)) and the thumb's and track's
    draws are the build tier's."""
    rig, rect, thumb, draws = _set_range_at(hud, t1, t2, visible)
    assert (thumb, draws) == _set_range_at(hud, t1, t1, visible)[2:]
    if visible == 1:
        assert thumb[1] == 2 * sc(3, t1)
    for ops in draws:
        assert ops
        _assert_inside(rig, ops, rect)


@needs_game
@pytest.mark.parametrize("t1,t2", PAIRS)
def test_slider_at_another_tier(hud, t1, t2):
    """The drag's stop (its build tier from the Slider) and the track's draw."""
    rect = _tier_rect(SLIDER_RECT, t1)

    def stop(mouse, tier):
        import emu as E
        e = E.Emu(hud)
        e.w32(pb.HUD_TIER_STATE, tier)
        s = e.alloc(0x80)
        for i, v in enumerate(rect):
            e.w32(s + 4 + 4 * i, v)
        e.w32(s + pb.STAMPED["Slider"], t1)
        e.set("esp", E.STACK_TOP - 0x400)
        e.set("esi", s)
        e.set("edi", mouse)
        e.uc.emu_start(0x004B5DC0, 0x004B5DD3, count=1000)
        return e.reg("edi")

    for m in (rect[2] + 50, rect[0] - 50, rect[0] + 10):
        assert stop(m, t2) == stop(m, t1)
    assert stop(rect[2] + 50, t2) == rect[2] - size("ui3_slider_button", t1)[0]

    def track(tier):
        rig, obj, _ = _slider(hud, t1)
        rig.tier(tier)
        return rig, rig.draw(rig.e.r32(obj + 0x50))
    rig, ops = track(t2)
    assert ops == track(t1)[1]
    _assert_inside(rig, ops, rect)


def _tip_at(image, t1, t2):
    """The tooltip: created at start-up (tier 0), its text set at t1, drawn
    at t2."""
    from test_hud_geometry import TEXT_LOOKUP, MEASURE, TEXT_TABLE_PTR
    rig = Rig(image, 0)
    e = rig.e
    _text_hooks(rig)
    tip = e.alloc(0x40)
    e.call(TIP_CTOR, ecx=tip)
    e.w32(TEXT_TABLE_PTR, e.alloc(0x10))
    gui = e.r32(GUI_PTR)
    e.w32(gui + 0x2C, e.alloc(0x40))
    text = rig.r.string("A tip")
    e.hook(TEXT_LOOKUP, lambda e: (e.set("eax", text), 1)[1])
    e.hook(MEASURE, lambda e: (e.set("eax", 100), 1)[1])
    rig.tier(t1)
    e.call(TIP_SET_TEXT, ecx=tip, args=(7,))
    panel = e.r32(tip + 0x24)
    assert e.r32(panel + pb.STAMPED["Panel"]) == t1
    rig.tier(t2)
    rig.ops = []
    e.write(tip + 4, b"\x01")
    e.call(TIP_DRAW, ecx=tip)
    assert e.r32(pb.HUD_TIER_STATE) == t2
    return rig, rig.rect(panel), rig.ops


@needs_game
@pytest.mark.parametrize("t1,t2", PAIRS)
def test_tooltip_drawn_at_another_tier(hud, t1, t2):
    """Its box (Panel style 7) and text inset are SetText's tier."""
    rig, rect, ops = _tip_at(hud, t1, t2)
    assert ops == _tip_at(hud, t1, t1)[2]
    assert [o for o in ops if o[0] == "fill"] and [o for o in ops if o[0] == "textbox"]
    _assert_inside(rig, [o for o in ops if o[0] != "textbox"], rect)


@needs_game
def test_every_construction_records_its_build_tier(shipping, hud):
    """Each recorded class is constructed only right after one of its
    HUD_CONTROL_ALLOCS sites (every direct call of its constructor), which
    asks operator new for the class's stock size; in the --hud-scale build
    each such call goes to the recording stub."""
    ctors = {"Panel": PANEL_CTOR, "ComboBox": COMBO_CTOR, "scrollbar": SCROLL_CTOR,
             "Slider": SLIDER_CTOR, "NumberAdjust": NUMADJ_CTOR}
    by_class = {}
    for va, cls, _, _ in pb.HUD_CONTROL_ALLOCS:
        o = va - 0x400000
        assert shipping[o] == 0xE8 and _call_target_image(shipping, va) == pb.NEW_VA
        size = pb.STAMPED[cls]
        push = bytes([0x6A, size]) if size < 0x80 else b"\x68" + struct.pack("<I", size)
        assert push in shipping[o - 0x60:o], (hex(va), cls)
        assert _call_target_image(hud, va) != pb.NEW_VA
        by_class.setdefault(cls, []).append(va)
    for cls, ctor in ctors.items():
        callers = [0x400000 + i for i in range(0x1000, 0xF3000 - 5)
                   if shipping[i] == 0xE8
                   and 0x400000 + i + 5 + struct.unpack_from("<i", shipping, i + 1)[0] == ctor]
        assert len(callers) == len(by_class[cls]), cls
        for c in callers:
            assert any(c - 0x80 < a < c for a in by_class[cls]), (cls, hex(c))


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
def test_allocation_records_the_tier(hud, tier):
    """The recording operator new: size + 4 bytes, the tier in the last 4;
    the drop-down's take the ComboBox's (esi)."""
    rig = Rig(hud, tier)
    e = rig.e
    for va, cls, src, _ in pb.HUD_CONTROL_ALLOCS:
        size = pb.STAMPED[cls]
        regs = {}
        if src is not None:
            owner = e.alloc(0x100)
            e.w32(owner + src[1], 20 if tier != 20 else 15)
            regs = {src[0]: owner}
        obj = e.call(_call_target(e, va), args=(size,), regs=regs)
        want = tier if src is None else (20 if tier != 20 else 15)
        assert e.r32(obj + size) == want, (hex(va), cls)


@needs_game
def test_build_tier_paths_tier_0_is_stock(hud, shipping):
    """At tier 0 the recorded, scoped paths draw exactly what the shipping
    build draws, call for call."""
    for style in sorted(pb.PANEL_STYLE_SITES):
        assert _panel_at(hud, style, 0, 0)[1] == _panel_at(shipping, style, 0, 0)[1]
    assert _combo_at(hud, 0, 0)[3:] == _combo_at(shipping, 0, 0)[3:]
    for mode in (0, 1):
        assert _numadj_at(hud, mode, 0, 0)[2] == _numadj_at(shipping, mode, 0, 0)[2]
    for visible in (1, 7):
        assert _set_range_at(hud, 0, 0, visible)[2:] == _set_range_at(shipping, 0, 0, visible)[2:]
    assert _tip_at(hud, 0, 0)[1:] == _tip_at(shipping, 0, 0)[1:]
