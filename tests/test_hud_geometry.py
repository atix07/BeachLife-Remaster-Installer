"""--hud-scale, Task 7: exe code that assumes stock HUD sizes.

Each test runs the patched exe's own code under unicorn (tests/emu.py) and
checks one of the geometry hooks of patch_beachlife.apply_hud_geometry:

- saved dialog positions are clamped on screen (tier 15/20; tier 0 is stock);
- MP3_VOL_PIPS steps by the drawn pip's height;
- the tooltip box (exe-drawn *_TIPTEXT_* text) scales its constants;
- a scaled toolbar button keeps its tier art when the exe swaps its picture;
- the build palette (ImageList) shows the scaled thumbnails;
- the progress panel and the toolbar fit their offscreen surfaces through
  start-up, GUI loads at any tier, toggles and save loads (PanelRig).

The audit behind them: docs/reference/hud.md, "Fixed HUD sizes in the exe
(audit)". Spec: docs/superpowers/specs/2026-12-04-hud-scale-tiers-design.md,
"Dialog positions" and "Hardcoded HUD geometry in the exe".
"""
import struct

import pytest

import hud_tier
import patch_beachlife as pb
from test_hud_scale import (PicRig, build, cstr, needs_game, ARCHIVE_PTR,
                            GUI_PTR, DRAW2_VA, RELEASE_VA)

DISPLAY_PTR = 0x005A88B0          # [ptr]+4 / +8: the live screen width / height
APP_PTR = 0x005BB02C
OPEN_DIALOG_FROM = 0x004B146D     # in GUI::OpenDialog 0x004B1320: the saved-position block
GET_DIALOG_POS = 0x004E68B0       # thiscall settings (id, &x, &y) -> al, ret 0xC
GET_RECT = 0x004ADC90             # thiscall widget (out) -> out, ret 4
MOVE_CALL = 0x004B14E6            # call [vtbl+0x2C](dx, dy): the dialog is moved
DROPPED = 0x004B14AD              # the saved position is ignored
TEXT_TABLE_PTR = 0x005BAEB4
TEXT_LOOKUP = 0x0049F370          # thiscall (id) -> text, ret 4
MEASURE = 0x0049FA30              # thiscall font (text) -> width, ret 4
WRAP = 0x0049FBC0                 # thiscall font (text, width, lines) -> width, ret 0xC
COUNT_LINES = 0x0049FAA0          # thiscall font (text, width, lines) -> lines, ret 0xC
DRAW_TEXT = 0x0049F780            # thiscall font (x, y, text), ret 0xC
TIP_SET_TEXT = 0x004C1170
TIP_DRAW_FROM, TIP_DRAW_TO = 0x004C1276, 0x004C1285
SET_IMAGE = 0x004A15C0            # thiscall button (command, sprite), ret 8
SET_IMAGE_TABLE = 0x0057D7A8      # {char *command, handler} x 120
FREE, MALLOC = 0x004EE6D6, 0x004EE6FC
CEIL_IAT = 0x004F3104
MUSIC_PTR = 0x005BAEF4            # [ptr]+0x10: the MP3 volume, 0..1
IMAGE_BASE_CTOR = 0x004AD990      # thiscall widget (rect by value), ret 0x10
IMAGELIST_ITEM_CALL = 0x004B47D0  # call Image::Image for each palette item
IMAGELIST_NAME_CALL = 0x004B4AC6  # call Image::SetName for each palette item
IMAGELIST_CELL_CALL = 0x004B46E9  # the first item's sprite: the cell size

TIERS = (0, 15, 20)


def sc(v, tier):
    return v if tier == 0 else hud_tier.sc(v, hud_tier.TIERS[str(tier)])


@pytest.fixture(scope="module")
def shipping(tmp_path_factory):
    from paths import have_game
    if not have_game():
        pytest.skip("no development Beach Life install")
    return build(tmp_path_factory.mktemp("ship"))


@pytest.fixture(scope="module")
def hud(tmp_path_factory, shipping):
    return build(tmp_path_factory.mktemp("hud"), ["--hud-scale"])


def _emu(image, tier=0):
    emu = pytest.importorskip("emu")
    e = emu.Emu(image)
    e.w32(pb.HUD_TIER_STATE, tier)
    return e


# ---------------------------------------------------------------------------
# Saved dialog positions


def _place(image, tier, screen, rect, saved):
    """Run GUI::OpenDialog's saved-position block. Returns the dialog's new
    top-left, or None if the saved position was dropped."""
    import emu as E
    e = _emu(image, tier)
    disp = e.alloc(0x100)
    e.w32(disp + 4, screen[0])
    e.w32(disp + 8, screen[1])
    e.w32(DISPLAY_PTR, disp)
    app = e.alloc(0x100)
    e.w32(app + 0x54, e.alloc(0x100))
    e.w32(APP_PTR, app)
    got = {}

    def getpos(e):
        esp = e.reg("esp")
        got["id"] = e.r32(esp + 4)
        e.w32(e.r32(esp + 8) & 0xFFFFFFFF, saved[0])
        e.w32(e.r32(esp + 12) & 0xFFFFFFFF, saved[1])
        e.set("eax", 1)
        return 3

    def getrect(e):
        out = e.r32(e.reg("esp") + 4) & 0xFFFFFFFF
        for i, v in enumerate(rect):
            e.w32(out + 4 * i, v)
        e.set("eax", out)
        return 1

    def dropped(e):
        got["dropped"] = True
        e.uc.emu_stop()

    e.hook(GET_DIALOG_POS, getpos)
    e.hook(GET_RECT, getrect)
    e.watch(DROPPED, dropped)
    e.set("esp", E.STACK_TOP - 0x400)
    e.set("eax", 23)                                 # the dialog's id
    e.set("esi", e.alloc(0x100))
    e.set("edi", rect[2] - rect[0])                  # width and height, as
    e.set("ebx", rect[3] - rect[1])                  # the block finds them
    e.uc.emu_start(OPEN_DIALOG_FROM, MOVE_CALL, count=100_000)
    assert got["id"] == 23
    if got.get("dropped"):
        return None
    esp = e.reg("esp")
    return rect[0] + e.r32(esp), rect[1] + e.r32(esp + 4)


DIALOG = (100, 50, 858, 300)                         # 758 x 250


@needs_game
@pytest.mark.parametrize("tier", (15, 20))
@pytest.mark.parametrize("saved,want", [
    ((2456, 40), (1162, 40)),                        # 2456 + 758 > 1920
    ((300, 200), (300, 200)),                        # on screen: unchanged
    ((1162, 830), (1162, 830)),                      # flush with both edges
    ((-50, -30), (0, 0)),
    ((100, 1000), (100, 830)),                       # 1000 + 250 > 1080
    ((5000, 5000), (1162, 830)),
])
def test_saved_dialog_position_is_clamped(hud, tier, saved, want):
    assert _place(hud, tier, (1920, 1080), DIALOG, saved) == want


@needs_game
def test_stock_drops_an_off_screen_position(shipping):
    """The stock exe ignores a saved position that runs off the right or
    bottom edge (and one flush with it), and keeps a negative one."""
    assert _place(shipping, 0, (1920, 1080), DIALOG, (2456, 40)) is None
    assert _place(shipping, 0, (1920, 1080), DIALOG, (1162, 40)) is None
    assert _place(shipping, 0, (1920, 1080), DIALOG, (300, 200)) == (300, 200)
    assert _place(shipping, 0, (1920, 1080), DIALOG, (-50, 40)) == (-50, 40)


@needs_game
@pytest.mark.parametrize("saved", [(2456, 40), (1162, 40), (1162, 830), (-50, 40),
                                   (300, 200), (100, 1000), (-5000, -5000)])
def test_clamp_tier_0_is_stock(hud, shipping, saved):
    """At 1x the saved position is handled exactly as today: dropped when it
    overflows or is flush with an edge, kept when negative."""
    got = _place(hud, 0, (1920, 1080), DIALOG, saved)
    assert got == _place(shipping, 0, (1920, 1080), DIALOG, saved)
    if saved == (2456, 40):
        assert got is None


@needs_game
def test_clamp_uses_the_live_screen(hud):
    assert _place(hud, 20, (2560, 1440), DIALOG, (2456, 1300)) == (2560 - 758, 1440 - 250)


@needs_game
@pytest.mark.parametrize("tier", (15, 20))
def test_clamp_dialog_bigger_than_the_screen(hud, tier):
    """A dialog wider/taller than the screen keeps its top-left corner on it."""
    assert _place(hud, tier, (1920, 1080), (0, 0, 2000, 1200), (300, 200)) == (0, 0)
    assert _place(hud, tier, (1920, 1080), (0, 0, 2000, 1200), (-40, -40)) == (0, 0)


# ---------------------------------------------------------------------------
# MP3_VOL_PIPS


def _pips(image, tier, rect, heights, volume=0.5):
    rig = PicRig(image, list(heights), tier, widths={n: h for n, h in heights.items()})
    e = rig.e
    for n, h in heights.items():
        rec = e.r32(e.r32(rig.entries[n.lower()] + 0xC))
        e.write(rec + 0x10, struct.pack("<H", h))
    music = e.alloc(0x20)
    e.wf(music + 0x10, volume)
    e.w32(MUSIC_PTR, music)
    ceil = e.alloc(0x10)                             # ceil(): exact for 50.0
    e.write(ceil, bytes.fromhex("dd442404" "d9fc" "c3"))
    e.w32(CEIL_IAT, ceil)
    e.call(DRAW2_VA, ecx=rig.widget("MP3_VOL_PIPS", rect=rect))
    return rig


PIP_H = 12                                           # ui3_mp3_pips: one 12-px pip a frame
PIPS = {"UI3_mp3_pips": PIP_H,
        **{f"u{t}_mp3_pips": sc(PIP_H, t) for t in (15, 20)}}
PIPS_RECT = (38, 101, 50, 221)                       # MP3_VOL_PIPS in the stock script


def _pips_rect(tier):
    """The tier script's MP3_VOL_PIPS rect: a plain (unmatched) rect, so
    every value is sc() of the stock one."""
    return tuple(sc(v, tier) for v in PIPS_RECT)


@needs_game
@pytest.mark.parametrize("tier", TIERS)
def test_mp3_pips_step_by_the_pip_height(hud, tier):
    rect = _pips_rect(tier)
    rig = _pips(hud, tier, rect, PIPS)
    h = sc(PIP_H, tier)
    want = "ui3_mp3_pips" if tier == 0 else f"u{tier}_mp3_pips"
    assert [n.lower() for n in rig.looked_up] == [want]
    assert [b[2] for b in rig.blits] == [rect[3] - h * k for k in range(1, 11)]
    assert rig.blits[-1][2] == rect[1]                # ten pips fill the box exactly
    assert {b[1] for b in rig.blits} == {rect[0]}
    assert [b[3] for b in rig.blits] == [1] * 5 + [0] * 5      # volume 0.5: 5 lit


@needs_game
@pytest.mark.parametrize("tier", [t for t in TIERS if t])
def test_mp3_pips_rect_is_the_tier_scripts(tier):
    """The rect the test above uses is the one the tier script holds, and
    ten scaled pips fill it exactly at the tier's factor."""
    import re
    import scale_hud as S
    from paths import GAME_ROOT
    stock = (GAME_ROOT / "modding/backup/Script/GUI/GUI.ble").read_bytes()
    out, _ = S.make_tier_script(stock, str(tier), {})
    text = bytes(x ^ 0xFF for x in out).decode("latin-1")
    m = re.search(r"VariableImage\((\d+), (\d+), (\d+), (\d+), MP3_VOL_PIPS\)", text)
    rect = tuple(int(v) for v in m.groups())
    assert rect == _pips_rect(tier)
    assert rect[3] - rect[1] == 10 * sc(PIP_H, tier)


@needs_game
def test_mp3_pips_tier_0_is_stock(hud, shipping):
    for vol in (0.0, 0.5, 1.0):
        a = _pips(hud, 0, PIPS_RECT, PIPS, vol)
        b = _pips(shipping, 0, PIPS_RECT, PIPS, vol)
        assert (a.looked_up, a.blits) == (b.looked_up, b.blits)
        assert a.stricmps == 0


@needs_game
def test_mp3_pips_without_a_copy_step_by_the_stock_pip(hud):
    rect = _pips_rect(20)
    rig = _pips(hud, 20, rect, {"UI3_mp3_pips": PIP_H})
    assert [b[2] for b in rig.blits] == [rect[3] - PIP_H * k for k in range(1, 11)]


# ---------------------------------------------------------------------------
# Tooltips


def _tip(image, tier, width, wrapped=150, lines=3):
    e = _emu(image, tier)
    tip = e.alloc(0x40)
    gui = e.alloc(0x100)
    font = e.alloc(0x40)
    e.w32(gui + 0x2C, font)
    e.w32(GUI_PTR, gui)
    e.w32(TEXT_TABLE_PTR, e.alloc(0x10))
    text = e.alloc(0x40)
    seen = {}

    def lookup(e):
        e.set("eax", text)
        return 1

    def measure(e):
        e.set("eax", width)
        return 1

    def wrap(e):
        seen["wrap"] = e.r32(e.reg("esp") + 8)
        e.set("eax", wrapped)
        return 3

    def count(e):
        seen["count"] = e.r32(e.reg("esp") + 8)
        e.set("eax", lines)
        return 3

    e.hook(TEXT_LOOKUP, lookup)
    e.hook(MEASURE, measure)
    e.hook(WRAP, wrap)
    e.hook(COUNT_LINES, count)
    e.call(TIP_SET_TEXT, ecx=tip, args=(7,))
    assert e.r32(tip + 8) == text
    return [e.r32(tip + o) for o in (0xC, 0x10, 0x14, 0x18)], seen


@needs_game
@pytest.mark.parametrize("tier", TIERS)
def test_tooltip_one_line_box_scales(hud, tier):
    box, seen = _tip(hud, tier, 100)
    assert box == [100, sc(15, tier), 100 + sc(10, tier), sc(21, tier)]
    assert not seen


@needs_game
@pytest.mark.parametrize("tier", TIERS)
def test_tooltip_wrapped_box_scales(hud, tier):
    box, seen = _tip(hud, tier, sc(160, tier) + 1)
    w = 150 + sc(10, tier)
    assert seen == {"wrap": sc(160, tier), "count": w}
    assert box == [w, 3 * sc(12, tier), w, 3 * sc(12, tier) + sc(6, tier)]


@needs_game
def test_tooltip_tier_0_is_stock(hud, shipping):
    for w in (0, 100, 160, 161, 400):
        assert _tip(hud, 0, w) == _tip(shipping, 0, w)


@needs_game
def test_tooltip_wraps_at_the_scaled_width(hud):
    # 200 px of 2x text is a one-line tip at 2x; stock would wrap it
    assert _tip(hud, 20, 200)[1] == {}
    assert _tip(hud, 0, 200)[1] != {}


def _tip_draw(image, tier):
    e = _emu(image, tier)
    tip = e.alloc(0x40)
    text = e.alloc(0x10)
    e.w32(tip + 8, text)
    drawn = []

    def draw(e):
        esp = e.reg("esp")
        drawn.append((e.r32(esp + 4), e.r32(esp + 8), e.r32(esp + 12)))
        return 3

    e.hook(DRAW_TEXT, draw)
    e.set("esi", tip)
    e.set("edi", e.alloc(0x40))
    e.set("esp", pytest.importorskip("emu").STACK_TOP - 0x400)
    e.uc.emu_start(TIP_DRAW_FROM, TIP_DRAW_TO, count=10_000)
    assert len(drawn) == 1 and drawn[0][2] == text
    return drawn[0][:2]


@needs_game
@pytest.mark.parametrize("tier", TIERS)
def test_tooltip_text_inset_scales(hud, tier):
    assert _tip_draw(hud, tier) == (sc(5, tier), sc(3, tier))


# ---------------------------------------------------------------------------
# Toolbar buttons whose picture the exe swaps (UI3_sc_in/out, ...)


def _set_image(image, tier, current, new, names):
    rig = PicRig(image, names, tier)
    e = rig.e
    command = e.r32(SET_IMAGE_TABLE) & 0xFFFFFFFF
    handler = e.r32(SET_IMAGE_TABLE + 4) & 0xFFFFFFFF
    btn = e.alloc(0x100)
    e.w32(btn + 0x5C, handler)
    e.w32(btn + 0x70, rig.string(current))
    e.write(btn + 0x30, b"\x01")                     # shown: the sprite is held

    def malloc(e):
        e.set("eax", e.alloc(e.r32(e.reg("esp") + 4)))
        return 0

    e.hook(MALLOC, malloc)
    e.hook(FREE, lambda e: 0)
    e.call(SET_IMAGE, ecx=btn, args=(command, rig.string(new)))
    return cstr(e, e.r32(btn + 0x70) & 0xFFFFFFFF), rig.looked_up


SC_ALL = ["UI3_sc_in", "UI3_sc_out", "u15_sc_in", "u15_sc_out", "u20_sc_in", "u20_sc_out"]


@needs_game
@pytest.mark.parametrize("tier,current,names,want", [
    (20, "u20_sc_in", SC_ALL, "u20_sc_out"),
    (15, "u15_sc_in", SC_ALL, "u15_sc_out"),
    (20, "U20_SC_IN", SC_ALL, "u20_sc_out"),
    (20, "u20_sc_in", ["UI3_sc_out", "u20_sc_in"], "UI3_sc_out"),   # no copy: stock
    (20, "UI3_scanner_upbutton", SC_ALL, "UI3_sc_out"),             # a stock button stays stock
    (0, "UI3_sc_in", SC_ALL, "UI3_sc_out"),
])
def test_swapped_button_picture_keeps_the_tier(hud, tier, current, names, want):
    name, looked = _set_image(hud, tier, current, "UI3_sc_out", names)
    assert name == want
    assert looked == [want]


@needs_game
def test_set_image_tier_0_is_stock(hud, shipping):
    for cur in ("UI3_sc_in", "u20_sc_in"):
        assert _set_image(hud, 0, cur, "UI3_sc_out", SC_ALL) == \
            _set_image(shipping, 0, cur, "UI3_sc_out", SC_ALL)


# ---------------------------------------------------------------------------
# The build palette (ImageList items)


def _call_target(image, va):
    o = va - 0x400000
    assert image[o] == 0xE8
    return struct.unpack_from("<i", image, o + 1)[0] + va + 5


def _palette_item(image, tier, names, name="UI3_bp_thumb"):
    rig = PicRig(image, names, tier, widths={"UI3_bp_thumb": 55, "u15_bp_thumb": 83,
                                              "u20_bp_thumb": 110})
    e = rig.e
    e.uc.mem_map(0, 0x1000)                          # fs:[0], the SEH chain head

    def base(e):                                     # the widget base keeps the rect
        esp, obj = e.reg("esp"), e.reg("ecx")
        for i in range(4):
            e.w32(obj + 4 + 4 * i, e.r32(esp + 4 + 4 * i))
        return 4

    e.hook(IMAGE_BASE_CTOR, base)
    obj = e.alloc(0x100)
    ctor = _call_target(image, IMAGELIST_ITEM_CALL)
    e.call(ctor, ecx=obj, args=(300, 200, 0, 0, rig.string(name)))
    return rig, cstr(e, obj + 0x48), e.r32(obj + 0xC)


@needs_game
@pytest.mark.parametrize("tier,names,want,w", [
    (0, ["UI3_bp_thumb", "u15_bp_thumb", "u20_bp_thumb"], "UI3_bp_thumb", 55),
    (15, ["UI3_bp_thumb", "u15_bp_thumb", "u20_bp_thumb"], "u15_bp_thumb", 83),
    (20, ["UI3_bp_thumb", "u15_bp_thumb", "u20_bp_thumb"], "u20_bp_thumb", 110),
    (20, ["UI3_bp_thumb", "u15_bp_thumb"], "UI3_bp_thumb", 55),
])
def test_palette_item_is_the_tier_copy(hud, tier, names, want, w):
    rig, name, x2 = _palette_item(hud, tier, names)
    assert name == want
    assert rig.looked_up == [want]
    assert x2 == 300 + w                              # the item is the sprite's size


@needs_game
def test_palette_item_tier_0_is_stock(hud, shipping):
    names = ["UI3_bp_thumb", "u20_bp_thumb"]
    a, b = _palette_item(hud, 0, names), _palette_item(shipping, 0, names)
    assert (a[0].looked_up, a[1:]) == (b[0].looked_up, b[1:])


@needs_game
def test_palette_set_name_takes_the_tier_copy(hud):
    rig, _, _ = _palette_item(hud, 20, ["UI3_bp_thumb", "UI3_bp_thumb_grey",
                                        "u20_bp_thumb", "u20_bp_thumb_grey"])
    e = rig.e
    obj = e.alloc(0x100)
    e.call(_call_target(hud, IMAGELIST_ITEM_CALL), ecx=obj,
           args=(300, 200, 0, 0, rig.string("UI3_bp_thumb")))
    rig.looked_up.clear()
    e.call(_call_target(hud, IMAGELIST_NAME_CALL), ecx=obj,
           args=(rig.string("UI3_bp_thumb_grey"),))
    assert rig.looked_up == ["u20_bp_thumb_grey"]
    assert cstr(e, obj + 0x48) == "u20_bp_thumb_grey"
    rig.looked_up.clear()                            # the same picture again: no lookup
    e.call(_call_target(hud, IMAGELIST_NAME_CALL), ecx=obj,
           args=(rig.string("UI3_bp_thumb_grey"),))
    assert rig.looked_up == []


@needs_game
def test_palette_cell_size_takes_the_tier_copy(hud):
    sec_off, sec_va, _ = pb.hud_section(bytearray(hud))
    e20, _, _ = pb.build_hud_lookup_stub(sec_va)
    assert _call_target(hud, IMAGELIST_CELL_CALL) == e20


# ---------------------------------------------------------------------------
# The patch itself


# ---------------------------------------------------------------------------
# The progress panel (PROGRESS_DIALOG)

PROGRESS_CREATE = 0x004B0BE0
PROGRESS_REPOSITION = 0x004B0D80
SURFACE_POS = 0x0040E330          # thiscall display (index, x, y), ret 0xC
RESIZE_SURFACE = 0x0040E3D0       # thiscall display (index, w, h), ret 0xC
BUTTON_CTOR = 0x004A0B40
SET_Y = 0x004ADD60                # thiscall widget (x, y), ret 8
SET_RECT = 0x0049F9E0             # thiscall font (x, y, w, h), ret 0x10
PANEL = {"ui3_progress_paneldown": (103, 84), "ui3_progress_panelup": (103, 19),
         "ui3_progress_downbutton": (95, 13), "ui3_progress_upbutton": (95, 13)}


def _tier_names(sizes, tiers=(15, 20)):
    """Stock name -> size, plus every tier copy at sc(w), sc(h)."""
    out = dict(sizes)
    for t in tiers:
        for n, (w, h) in sizes.items():
            out[hud_tier.scaled_sprite_name(n, str(t))] = (sc(w, t), sc(h, t))
    return out


def _rig(image, tier, sizes):
    rig = PicRig(image, list(sizes), tier, widths={n: w for n, (w, h) in sizes.items()})
    e = rig.e
    for n, (w, h) in sizes.items():
        rec = e.r32(e.r32(rig.entries[n.lower()] + 0xC))
        e.write(rec + 0x10, struct.pack("<H", h))
    return rig


def _instance(rig, name):
    """A sprite instance like the lookup's, for a sprite in the rig."""
    e = rig.e
    inst = e.alloc(0x40)
    e.w32(inst, rig.string(name))
    e.w32(inst + 0x30, rig.entries[name.lower()])
    return inst


def _gui(e, w, h):
    disp = e.alloc(0x100)
    e.w32(disp + 4, w)
    e.w32(disp + 8, h)
    gui = e.alloc(0x200)
    e.w32(gui, disp)
    e.w32(gui + 0xB8, 7)                             # the progress surface's index
    return gui, disp


def _ret_stub(e, n):
    code = e.alloc(0x10)
    e.write(code, bytes.fromhex("c2") + struct.pack("<H", 4 * n))
    return code


SURF_CREATE = 0x0040DEF0          # thiscall display (w, h, flag) -> index, ret 0xC
SURF_CLEAR = 0x0040E0D0           # thiscall display (index), ret 4
SURF_RECREATE = 0x0040E4C0        # thiscall display (index), ret 4
SET_TARGET = 0x0040E230           # thiscall display (index), ret 4
BLIT = 0x00412C30                 # thiscall instance (x, y, 0xFFFF, float), ret 0x10
STARTUP_SURFACES = 0x004B24B0     # app constructor: toolbar, cursor, radar, progress surfaces
GUI_LAYOUT = 0x004B2600           # every GUI load: [gui+0xA8], the toolbar surface
SAVE_LOAD_LAYOUT = 0x004B2470     # the save-game loader: [gui+0xA8]
PROGRESS_LOAD = 0x004B0E40        # every GUI load: 0x004B0D80, then the panel's dialog
PROGRESS_DRAW = 0x004B0F30
PROGRESS_TOGGLE = 0x004B1010
SCANNER = {"ui3_scanner_paneldown": (170, 150)}


class PanelRig:
    """The GUI's surfaces and the progress panel, run through the real
    sequence: start-up (tier 0), GUI loads at any tier, toggles, save loads,
    draws. The display's surfaces are a table {index: [w, h, x, y]}; every
    sprite drawn and the button are recorded with the surface they went to."""

    def __init__(self, image, names=None, screen=(2560, 1440)):
        sizes = dict(_tier_names(PANEL) if names is None else names)
        sizes.update(SCANNER)
        self.rig = rig = _rig(image, 0, sizes)
        e = self.e = rig.e
        e.uc.mem_map(0, 0x1000)                      # fs:[0]
        self.disp = e.alloc(0x100)
        e.w32(self.disp + 4, screen[0])
        e.w32(self.disp + 8, screen[1])
        self.gui = gui = e.alloc(0x200)
        e.w32(gui, self.disp)
        e.w32(gui + 0x128, 4)                        # the game's GUI mode
        e.w32(gui + 0x12C, 4)
        node = e.alloc(0x10)
        e.w32(node, node)                            # no open dialogs
        e.w32(gui + 0xBC, node)
        self.surf, self.draws, self.target = {}, [], 0
        self.vtbl = e.alloc(0x80)
        for slot, n in ((0x18, 0), (0x24, 1), (0x50, 1)):
            e.w32(self.vtbl + slot, _ret_stub(e, n))
        self.button_draw = _ret_stub(e, 0)
        e.w32(self.vtbl + 0x0C, self.button_draw)
        e.hook(self.button_draw, self._draw_button)
        e.hook(SURF_CREATE, self._create)
        e.hook(SURF_CLEAR, lambda e: 1)
        e.hook(SURF_RECREATE, lambda e: 1)
        e.hook(RESIZE_SURFACE, self._resize)
        e.hook(SURFACE_POS, self._pos)
        e.hook(SET_TARGET, self._set_target)
        e.hook(BLIT, self._blit)
        e.hook(MALLOC, lambda e: (e.set("eax", e.alloc(e.r32(e.reg("esp") + 4) + 4)), 0)[1])
        e.hook(FREE, lambda e: 0)
        e.hook(BUTTON_CTOR, self._button)

    # -- the display ----------------------------------------------------
    def _args(self, n):
        esp = self.e.reg("esp")
        return [self.e.r32(esp + 4 + 4 * i) for i in range(n)]

    def _create(self, e):
        w, h, _ = self._args(3)
        idx = len(self.surf) + 1
        self.surf[idx] = [w, h, 0, 0]
        e.set("eax", idx)
        return 3

    def _resize(self, e):
        idx, w, h = self._args(3)
        changed = self.surf[idx][:2] != [w, h]
        self.surf[idx][:2] = [w, h]
        e.set("eax", int(changed))
        return 3

    def _pos(self, e):
        idx, x, y = self._args(3)
        self.surf[idx][2:] = [x, y]
        return 3

    def _set_target(self, e):
        self.target = self._args(1)[0]
        return 1

    def dims(self, inst):
        e = self.e
        rec = e.r32(e.r32(e.r32(inst + 0x30) + 0xC) + 4 * e.r32(inst + 0x10))
        return struct.unpack("<HH", bytes(e.uc.mem_read(rec + 0xE, 4)))

    def _blit(self, e):
        x, y = self._args(2)
        inst = e.reg("ecx")
        w, h = self.dims(inst)
        self.draws.append((self.target, cstr(e, e.r32(inst)).lower(), x, y, w, h))
        return 4

    def _draw_button(self, e):
        b = e.reg("ecx")
        x1, y1, x2, y2 = (e.r32(b + o) for o in (4, 8, 0xC, 0x10))
        name = cstr(e, e.r32(b + 0x70)).lower()
        self.draws.append((self.target, "button " + name, x1, y1, x2 - x1, y2 - y1))
        return 0

    def _button(self, e):
        """Button::Button(rect, name, ..., command, ...): the rect from the
        picture's size, as the real constructor does."""
        x1, y1, _, _, name, _, command, _ = self._args(8)
        b = e.reg("ecx")
        sname = cstr(e, name)
        w, h = self.dims(self.rig_lookup(sname))
        e.w32(b, self.vtbl)
        for o, v in ((4, x1), (8, y1), (0xC, x1 + w), (0x10, y1 + h)):
            e.w32(b + o, v)
        e.w32(b + 0x70, self.rig.string(sname))
        cmd = cstr(e, command)
        for at in range(SET_IMAGE_TABLE + 4, 0x0057DB6C, 8):
            if cstr(e, e.r32(at - 4)) == cmd:
                e.w32(b + 0x5C, e.r32(at))
        e.set("eax", b)
        return 8

    def rig_lookup(self, name):
        inst = self.e.alloc(0x40)
        entry = self.rig.entries.get(name.lower(), self.rig.entries["dummy"])
        self.e.w32(inst, self.rig.string(name))
        self.e.w32(inst + 0x30, entry)
        return inst

    # -- the sequence ---------------------------------------------------
    def call(self, va):
        self.e.call(va, ecx=self.gui)

    def startup(self):
        self.e.w32(pb.HUD_TIER_STATE, 0)
        self.call(STARTUP_SURFACES)
        self.call(PROGRESS_CREATE)
        self.e.write(self.gui + 0x15C, b"\x01")     # a scenario shows the panel
        return self

    def load(self, tier):
        """A GUI load: the tier getter chooses the tier, then the loader runs
        0x004B2600 (0x004AF1DD) and 0x004B0E40 (0x004AF1E4)."""
        self.e.w32(pb.HUD_TIER_STATE, tier)
        self.call(GUI_LAYOUT)
        self.call(PROGRESS_LOAD)
        return self

    def save_load(self):
        self.call(SAVE_LOAD_LAYOUT)
        return self

    def toggle(self):
        self.call(PROGRESS_TOGGLE)
        return self

    def draw(self):
        self.draws = []
        self.e.write(self.gui + 0x15E, b"\x01")     # the panel is dirty
        self.call(PROGRESS_DRAW)
        return self.draws

    # -- what to check --------------------------------------------------
    def a8(self):
        return self.e.r32(self.gui + 0xA8)

    def toolbar(self):
        return self.surf[self.e.r32(self.gui + 0xAC)]

    def panel(self):
        return self.surf[self.e.r32(self.gui + 0xB8)]

    def frame(self):
        return cstr(self.e, self.e.r32(self.e.r32(self.gui + 0x164))).lower()

    def state(self):
        e, g = self.e, self.gui
        b = e.r32(g + 0x160)
        return {"frame": self.frame(), "expanded": e.r32(g + 0x15D) & 0xFF,
                "rect": [e.r32(g + o) for o in (0x14C, 0x150, 0x154, 0x158)],
                "button": (cstr(e, e.r32(b + 0x70)).lower(),
                           [e.r32(b + o) for o in (4, 8, 0xC, 0x10)]),
                "panel": list(self.panel()), "toolbar": list(self.toolbar()),
                "a8": self.a8()}

    def assert_inside(self, draws):
        """Everything drawn lands inside the surface it is drawn into."""
        assert draws
        for target, what, x, y, w, h in draws:
            sw, sh, sx, sy = self.surf[target]
            assert 0 <= x - sx and x - sx + w <= sw, (what, x, sx, w, sw)
            assert 0 <= y - sy and y - sy + h <= sh, (what, y, sy, h, sh)


def _pname(stock, tier):
    """The tier copy's name (lower case), or the stock one at tier 0."""
    return stock if tier == 0 else hud_tier.scaled_sprite_name(stock, str(tier))


@needs_game
@pytest.mark.parametrize("tier", TIERS)
def test_progress_panel_follows_the_gui_load(hud, tier):
    """Created at start-up (tier 0), then a GUI load at the tier: frame,
    x, button and surface are the tier's, and everything fits the surface."""
    r = PanelRig(hud).startup().load(tier)
    s = r.state()
    x, y = sc(9, tier), 1440 - sc(190, tier)
    assert s["frame"] == _pname("ui3_progress_paneldown", tier)
    assert s["rect"] == [x, y, x + sc(84, tier), y + sc(103, tier)]   # the stock w/h mix-up
    bx, by = x + sc(4, tier), y + sc(69, tier)
    assert s["button"] == (_pname("ui3_progress_downbutton", tier),
                           [bx, by, bx + sc(95, tier), by + sc(13, tier)])
    assert s["panel"] == [sc(103, tier), sc(84, tier), x, y]
    draws = r.draw()
    assert [d[1] for d in draws] == [_pname("ui3_progress_paneldown", tier),
                                     "button " + _pname("ui3_progress_downbutton", tier)]
    r.assert_inside(draws)


@needs_game
@pytest.mark.parametrize("tiers", [(20, 15), (20, 0), (15, 20), (20, 0, 20), (0, 20, 15, 0)])
def test_progress_panel_toggled_then_reloaded(hud, tiers):
    """Collapse it at the first tier, then reload at the others (a resolution
    change): the frame always matches the tier and fits the surface, and
    expanding it again works too."""
    r = PanelRig(hud).startup().load(tiers[0])
    r.toggle()
    assert r.frame() == _pname("ui3_progress_panelup", tiers[0])
    r.assert_inside(r.draw())
    for tier in tiers[1:]:
        r.load(tier)
        s = r.state()
        assert s["frame"] == _pname("ui3_progress_panelup", tier)
        assert s["button"][0] == _pname("ui3_progress_upbutton", tier)
        assert s["panel"][:2] == [sc(103, tier), sc(84, tier)]
        r.assert_inside(r.draw())
    r.toggle()
    tier = tiers[-1]
    assert r.frame() == _pname("ui3_progress_paneldown", tier)
    assert r.state()["button"][0] == _pname("ui3_progress_downbutton", tier)
    r.assert_inside(r.draw())


@needs_game
def test_progress_panel_collapsed_bar_is_bottom_aligned(hud):
    for tier in TIERS:
        r = PanelRig(hud).startup().load(tier).toggle()
        frame = [d for d in r.draw() if not d[1].startswith("button")][0]
        _, _, _, y = r.panel()
        assert frame[3] - y + frame[5] == sc(84, tier), tier


@needs_game
def test_progress_panel_clears_the_scaled_toolbar(hud):
    """Stock: the expanded panel ends 12 px above the 94-px toolbar. The whole
    bottom-anchored layout scales about the bottom edge, so that gap is
    sc(12) at every tier, and the panel never reaches the toolbar."""
    for tier in TIERS:
        r = PanelRig(hud).startup().load(tier)
        w, h, x, y = r.panel()
        assert r.toolbar()[3] - (y + h) == sc(12, tier), tier


@needs_game
@pytest.mark.parametrize("names", [
    PANEL,                                            # no tier copies at all
    {**_tier_names(PANEL), "u20_progress_paneldown": None},
    {**_tier_names(PANEL), "u20_progress_downbutton": None, "u20_progress_upbutton": None},
], ids=["none", "no-frame", "no-button"])
def test_progress_panel_missing_copies_still_fit(hud, names):
    """A tier copy the archive lacks falls back to the stock picture; the
    layout is the tier's, so the surface keeps the tier's size and every
    picture fits it."""
    names = {k: v for k, v in names.items() if v}
    r = PanelRig(hud, names).startup().load(20)
    assert r.panel()[:2] == [sc(103, 20), sc(84, 20)]  # the floor: the frame's size
    r.assert_inside(r.draw())
    r.toggle()
    r.assert_inside(r.draw())
    r.load(0)
    assert r.panel()[:2] == [103, 84]
    r.assert_inside(r.draw())


@needs_game
def test_progress_panel_tier_0_is_stock(hud, shipping):
    """The same sequence at tier 0 in both builds: same state, same draws."""
    def run(image):
        r = PanelRig(image).startup().load(0)
        out = [r.state(), r.draw()]
        r.toggle()
        out += [r.state(), r.draw()]
        r.load(0).save_load()
        out += [r.state(), r.draw()]
        r.toggle().load(0)
        out += [r.state(), r.draw()]
        return out
    a, b = run(hud), run(shipping)
    assert a == b
    assert a[0]["frame"] == "ui3_progress_paneldown" and a[0]["rect"][0] == 9


# ---------------------------------------------------------------------------
# The toolbar's surface: [gui+0xA8] always equals its height


@needs_game
@pytest.mark.parametrize("tier", TIERS)
def test_toolbar_surface_after_a_gui_load(hud, tier):
    r = PanelRig(hud).startup().load(tier)
    h = sc(94, tier)
    assert r.toolbar() == [2560, h, 0, 1440 - h]
    assert r.a8() == h
    r.save_load()                                    # the save-game loader, after it
    assert r.a8() == r.toolbar()[1] == h
    assert r.toolbar()[3] == 1440 - h


@needs_game
@pytest.mark.parametrize("tiers", [(20, 0), (0, 20), (15, 20, 0), (20, 15)])
def test_toolbar_surface_across_tier_changes(hud, tiers):
    r = PanelRig(hud).startup()
    for tier in tiers:
        r.load(tier).save_load()
        assert r.a8() == r.toolbar()[1] == sc(94, tier), tier
        assert r.toolbar()[3] == 1440 - sc(94, tier)


@needs_game
def test_toolbar_surface_tier_0_is_stock(hud, shipping):
    def run(image):
        r = PanelRig(image).startup().load(0)
        out = [r.state()]
        r.save_load()
        return out + [r.state()]
    assert run(hud) == run(shipping)
    assert run(hud)[1]["toolbar"] == [2560, 94, 0, 1346]


@needs_game
def test_shipping_save_load_leaves_94(shipping):
    """The bug the hook fixes, in the stock code: 0x004B2470 writes 94
    whatever the surface's height (here, a surface left at 188)."""
    r = PanelRig(shipping).startup().load(0)
    r.surf[r.e.r32(r.gui + 0xAC)][1] = 188
    r.save_load()
    assert r.a8() == 94


def _snip(image, tier, start, stop, regs, hooks=()):
    """Run image's code from start to stop with regs, stack scratch below."""
    import emu as E
    e = _emu(image, tier)
    e.set("esp", E.STACK_TOP - 0x400)
    for va, fn in hooks:
        e.hook(va, fn)
    for r, v in regs(e).items():
        e.set(r, v)
    e.uc.emu_start(start, stop, count=100_000)
    return e


def _content_place(image, tier):
    def regs(e):
        gui = e.alloc(0x200)
        e.w32(gui + 0x14C, 9)
        e.w32(gui + 0x150, 700)
        rect = e.alloc(0x10)
        for i, v in enumerate((100, 200, 300, 400)):
            e.w32(rect + 4 * i, v)
        dlg = e.alloc(0x40)
        e.w32(dlg, e.alloc(0x40))
        return {"eax": rect, "edi": gui, "esi": dlg}
    e = _snip(image, tier, 0x004B0EC5, 0x004B0EF6, regs)
    esp = e.reg("esp")
    return e.r32(esp), e.r32(esp + 4)                # dx, dy


@needs_game
@pytest.mark.parametrize("tier", TIERS)
def test_progress_dialog_offset_scales(hud, tier):
    assert _content_place(hud, tier) == (9 + sc(5, tier) - 100, 700 + sc(6, tier) - 200)


def _collapsed(image, tier):
    def regs(e):
        gui = e.alloc(0x200)
        e.w32(gui + 0x14C, 9)
        e.w32(gui + 0x150, 700)
        return {"esi": gui}
    e = _snip(image, tier, 0x004B0F92, 0x004B0FA3, regs)
    esp = e.reg("esp")
    return e.r32(esp), e.r32(esp + 4)


@needs_game
@pytest.mark.parametrize("tier", TIERS)
def test_progress_collapsed_bar_stays_bottom_aligned(hud, tier):
    """Collapsed, the panelup bar is drawn at y + (paneldown - panelup)."""
    assert _collapsed(hud, tier) == (9, 700 + sc(84, tier) - sc(19, tier))


@needs_game
def test_progress_snippets_tier_0_are_stock(hud, shipping):
    assert _content_place(hud, 0) == _content_place(shipping, 0)
    assert _collapsed(hud, 0) == _collapsed(shipping, 0)


# ---------------------------------------------------------------------------
# The toolbar's surface, and the build palette's frame and labels


def _toolbar_height(image, tier):
    def regs(e):
        return {"esi": e.alloc(0x200)}
    e = _snip(image, tier, 0x004B2617, 0x004B2621, regs)
    return e.r32(e.reg("esi") + 0xA8)


@needs_game
@pytest.mark.parametrize("tier", TIERS)
def test_toolbar_surface_height_scales(hud, shipping, tier):
    assert _toolbar_height(hud, tier) == sc(94, tier)
    assert _toolbar_height(shipping, tier) == 94


def _frame_offset(image, tier):
    def regs(e):
        rect = e.alloc(0x10)
        for i, v in enumerate((300, 200, 410, 274)):
            e.w32(rect + 4 * i, v)
        lst = e.alloc(0x100)
        e.w32(lst + 0x50, e.alloc(0x40))
        return {"eax": rect, "ebp": lst}
    e = _snip(image, tier, 0x004B3A8B, 0x004B3AAB, regs)
    esp = e.reg("esp")
    return e.r32(esp), e.r32(esp + 4)


@needs_game
@pytest.mark.parametrize("tier", TIERS)
def test_palette_highlight_frame_offset_scales(hud, tier):
    """The highlight frame (bp_frame, 59 px: the 55-px thumbnail + 2 px each
    way) sits at item - 2. At a tier it is item - sc(2): the scaled frame is
    d = sc(59) - sc(55) px bigger, and sc(2) is half of that, rounded up when
    d is odd (1.25x: d = 5, k = 3; 1.75x: d = 7, k = 4), so the thumbnail
    sits centred to the half pixel, the odd pixel on the right / bottom, and
    inside the frame."""
    k = sc(2, tier)
    d = sc(59, tier) - sc(55, tier)
    assert _frame_offset(hud, tier) == (300 - k, 200 - k)
    assert k == (d + 1) // 2                         # centred: 2k - d is 0 or 1
    assert 0 <= k and k + sc(55, tier) <= sc(59, tier)


def _label(image, tier):
    out = {}

    def regs(e):
        label = e.alloc(0x100)
        out["label"] = label
        rect = e.alloc(0x10)
        for i, v in enumerate((300, 200, 410, 274)):
            e.w32(rect + 4 * i, v)
        return {"esi": label, "eax": rect}
    e = _snip(image, tier, 0x004B494D, 0x004B4957, regs)
    width = e.r32(out["label"] + 0x90)
    e2 = _snip(image, tier, 0x004B4961, 0x004B4970, regs)
    x = e2.r32(out["label"] + 0x88)
    rects = []

    def setrect(e):
        esp = e.reg("esp")
        rects.append(tuple(e.r32(esp + 4 + 4 * i) for i in range(4)))
        return 4

    def regs3(e):
        label = e.alloc(0x100)
        for o, v in ((0x88, 303), (0x8C, 200), (0x90, 50)):
            e.w32(label + o, v)
        return {"esi": label, "edi": e.alloc(0x40)}
    _snip(image, tier, 0x004B3AF8, 0x004B3B16, regs3, hooks=[(SET_RECT, setrect)])
    return width, x, rects


@needs_game
@pytest.mark.parametrize("tier", TIERS)
def test_palette_label_box_scales(hud, tier):
    width, x, rects = _label(hud, tier)
    assert width == sc(50, tier)
    assert x == 300 + sc(3, tier)
    assert rects == [(303, 200, 50, sc(15, tier))]


@needs_game
def test_palette_snippets_tier_0_are_stock(hud, shipping):
    assert _frame_offset(hud, 0) == _frame_offset(shipping, 0)
    assert _label(hud, 0) == _label(shipping, 0)


@needs_game
def test_const_sites_have_no_inner_branch_targets(shipping):
    """No branch in the functions holding the constant sites lands inside a
    patched range (the replaced bytes are replayed elsewhere)."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    funcs = [(0x004B0BE0, 0x004B0D77), (0x004B0D80, 0x004B0E04), (0x004B0E40, 0x004B0F25),
             (0x004B0F30, 0x004B0FD4), (0x004B3A40, 0x004B3B39), (0x004B46B0, 0x004B4A70),
             (0x004B2600, 0x004B273C), (0x004B1320, 0x004B15AB), (0x004B2470, 0x004B24AA)]
    targets = set()
    for lo, hi in funcs:
        for i in md.disasm(shipping[lo - 0x400000:hi - 0x400000], lo):
            if i.mnemonic.startswith(("j", "call")) and i.op_str.startswith("0x"):
                targets.add(int(i.op_str, 16))
    sites = [(va, len(orig)) for va, orig, _, _, _ in pb.HUD_CONST_SITES]
    sites += [(pb.PROGRESS_APPLY_VA, 6), (pb.TOOLBAR_RELOAD_VA, 9), (pb.DIALOG_CLAMP_VA, 7)]
    for va, n in sites:
        assert not [t for t in targets if va < t < va + n], hex(va)


@needs_game
def test_progress_sprites_come_from_the_exe(shipping):
    def name_at(cell):
        p = struct.unpack_from("<I", shipping, cell - 0x400000)[0] - 0x400000
        return shipping[p:shipping.index(b"\0", p)].decode().lower()
    assert sorted(name_at(c) for c in range(0x0057FB7C, 0x0057FB8C, 4)) == pb.HUD_PROGRESS_SPRITES


@needs_game
def test_geometry_sites_hold_pristine_bytes(shipping):
    for off, orig, what in pb.HUD_GEOMETRY_SITES:
        assert bytes(shipping[off:off + len(orig)]) == orig, what


@needs_game
def test_geometry_sites_are_patched(hud, shipping):
    for off, orig, what in pb.HUD_GEOMETRY_SITES:
        assert bytes(hud[off:off + len(orig)]) != orig, what


@needs_game
def test_geometry_hooks_re_disassemble(hud, shipping):
    """Every patched site decodes to a jmp/call into .hudsc (plus nops), the
    bytes after it are untouched, and the geometry stubs decode from their
    first byte to their last, branching only inside .hudsc or to a known
    original address."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    sec_off, sec_va, sec_len = pb.hud_section(bytearray(hud))
    entries = set()
    for off, orig, what in pb.HUD_GEOMETRY_SITES:
        va = off + 0x400000
        ins = list(md.disasm(hud[off:off + len(orig)], va))
        assert sum(i.size for i in ins) == len(orig), what
        assert ins[0].mnemonic in ("jmp", "call"), what
        assert all(i.mnemonic == "nop" for i in ins[1:]), what
        t = int(ins[0].op_str, 16)
        assert sec_va <= t < sec_va + sec_len, what
        entries.add(t)
        for k in range(off + len(orig), off + len(orig) + 8):
            if not any(o <= k < o + len(b) for o, b, _ in pb.HUD_GEOMETRY_SITES):
                assert hud[k] == shipping[k], (what, hex(k))
    lo, hi = pb.HUDSC_PICTURES_END, pb.HUDSC_GEOMETRY_END
    code = hud[sec_off + lo:sec_off + hi].rstrip(b"\0")
    ins = list(md.disasm(code, sec_va + lo))
    assert sum(i.size for i in ins) == len(code)
    starts = {i.address for i in ins}
    e20, e30, _ = pb.build_hud_lookup_stub(sec_va)
    entries.discard(e20)                             # Task 6's entry (cell size, the toggle's frame)
    assert entries <= starts
    known = set(pb.HUD_GEOMETRY_TARGETS) | {e20}
    for i in ins:
        if i.mnemonic.startswith(("j", "call", "loop")) and i.op_str.startswith("0x"):
            t = int(i.op_str, 16)
            assert t in starts or t in known, (hex(i.address), i.mnemonic, i.op_str)
        if "ptr [0x" in i.op_str and i.mnemonic in ("call", "jmp"):
            assert i.op_str == f"dword ptr [0x{pb.STRICMP_IAT:x}]", hex(i.address)
    # data reads/writes stay on the tier dword, the archive and the display
    for i in ins:
        for a in (int(x, 16) for x in __import__("re").findall(r"\[(0x[0-9a-f]+)\]", i.op_str)):
            assert a in (pb.HUD_TIER_STATE, pb.SPRITE_ARCHIVE_PTR, DISPLAY_PTR,
                         pb.STRICMP_IAT, pb.PROGRESS_FRAME_CELL, pb.PROGRESS_UP_FRAME_CELL,
                         pb.PROGRESS_UP_BUTTON_CELL, pb.PROGRESS_DOWN_BUTTON_CELL), \
                (hex(i.address), i.op_str)


@needs_game
def test_apply_hud_geometry_refuses(shipping):
    data = bytearray(shipping)
    with pytest.raises(ValueError):                  # no .hudsc pictures yet
        pb.apply_hud_geometry(data)
    pb.apply_hud_scale(data)
    pb.apply_hud_pictures(data)
    for off, orig, what in pb.HUD_GEOMETRY_SITES:
        bad = bytearray(data)
        bad[off] ^= 0xFF
        with pytest.raises(ValueError):
            pb.apply_hud_geometry(bad)
        assert bad[len(data) - pb.HUDSC_SIZE + pb.HUDSC_PICTURES_END:].count(0) \
            == pb.HUDSC_SIZE - pb.HUDSC_PICTURES_END     # nothing written
    pb.apply_hud_geometry(data)
    with pytest.raises(ValueError):                  # already applied
        pb.apply_hud_geometry(data)


@needs_game
def test_swap_sprites_come_from_the_exe(shipping):
    """HUD_SWAP_SPRITES is every stock name the toolbar-toggle and palette
    hooks can be handed: the UI3_ toggles pushed to SetImage for MainItem
    buttons, and the ImageList item names (cells 0x57FD30..0x57FD54 and the
    grass literal)."""
    def name_at(va):
        o = va - 0x400000
        return shipping[o:shipping.index(b"\0", o)].decode().lower()
    cells = [name_at(struct.unpack_from("<I", shipping, c - 0x400000)[0])
             for c in range(0x0057FD30, 0x0057FD58, 4)]
    literals = [name_at(v) for v in (0x0057FDBC, 0x0057E2C4, 0x0057E2D0, 0x0057E2DC,
                                     0x0057E2F0, 0x0057FCC0, 0x0057FCE8)]
    assert sorted(set(cells + literals)) == pb.HUD_SWAP_SPRITES
