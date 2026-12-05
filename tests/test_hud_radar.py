"""--hud-scale, Task 9: the minimap (radar) follows the HUD tier.

The radar is built by 0x004AFC90 from the scenario loader, before the in-game
GUI load chooses the tier; every GUI load re-creates it when the tier changed
(patch_beachlife.apply_hud_radar). These tests run the exe's own code under
unicorn (tests/emu.py) through the real sequence -- start-up surfaces, the
scenario's create, GUI loads at any tier, toggles, the offscreen draw, the
screen pass's lines and dots, a click -- and check:

- every sprite drawn into the radar's surface lands inside it (the target
  draw clips to the screen only, never to its surface);
- the frame, picture, button and surface are the tier's (hud_tier.sc of the
  stock sizes and offsets), and tier 0 is the shipping build's, exactly;
- a click on the radar picks the same world point as the equivalent click on
  the stock radar;
- the camera rectangle (with --wide-zoom's clamp) and the dots stay inside
  the picture.

Every scaled number is derived from hud_tier.TIERS through hud_tier.sc().
The mechanism: docs/reference/hud.md, "Radar (minimap)".
"""
import re
import struct

import pytest

import hud_tier
import patch_beachlife as pb
from test_hud_geometry import (PANEL, PanelRig, _call_target, _ret_stub, _tier_names,
                               DISPLAY_PTR, GUI_LAYOUT, IMAGE_BASE_CTOR, sc)
from test_hud_scale import build, cstr, needs_game

TIER_IDS = tuple(int(t) for t in hud_tier.TIERS)
ALL_TIERS = (0,) + TIER_IDS

WORLD_PTR = 0x005A8958            # [+0xCC]/[+0xD0] map size, [+0xE4]/[+0xE8] camera
SIM_PTR = 0x005BABA8              # the running scenario, 0 outside a game
SIM_LISTS_PTR = 0x005AB14C        # the radar's object lists
COLOUR = 0x00411A60               # thiscall display (r, g, b) -> pixel, ret 0xC
WIDGET_UNLINK = 0x004ADA40        # thiscall widget (flag), ret 4: the Image's dtor
WIDGET_DTOR = 0x004ADA20          # thiscall widget, ret
SURFACE_BLIT = 0x0040E650         # thiscall display (x, y, index), ret 0xC
DRAW_LINE = 0x004118A0            # thiscall display (x0, y0, x1, y1, colour), ret 0x14
FILL_RECT = 0x0040C0F0            # thiscall display (rect*, colour), ret 8
PUT_PIXEL = 0x00410C40            # thiscall display (x, y, colour), ret 0xC
SET_CAMERA = 0x0041A7C0           # thiscall world (x, y), ret 8
RADAR_CREATE = 0x004AFC90         # thiscall gui (x, y, picture name), ret 0xC
RADAR_TOGGLE = 0x004B0050
RADAR_VIEW = 0x004B0120           # the camera rectangle from the picture's rect
RADAR_CLICK = 0x004B0340          # thiscall gui (x, y, button), ret 0xC
RADAR_DRAW = 0x004B0640           # the camera rectangle and the dots (screen pass)
OFFSCREEN_FROM, OFFSCREEN_TO = 0x004AFAC6, 0x004AFB32   # the radar's part of 0x004AF9A0
GUI_LOAD_PROGRESS_CALL = 0x004AF1E4                     # the GUI load's call of 0x004B0E40

MAP = 4096
RADAR = {"ui3_scanner_paneldown": (138, 152), "ui3_scanner_panelup": (138, 19),
         "ui3_scanner_upbutton": (130, 13), "ui3_scanner_downbutton": (130, 13),
         "scanner1": (128, 128), "scanner2": (128, 128)}
POS = (9, 0)                      # RADAR_POSX / RADAR_POSY of the scenarios
IMG_DX, IMG_DY, BTN_DX = 5, 0x13, 4


def f_of(tier):
    return hud_tier.TIERS[str(tier)]


def pname(stock, tier):
    return stock if tier == 0 else hud_tier.scaled_sprite_name(stock, str(tier))


@pytest.fixture(scope="module")
def shipping(tmp_path_factory):
    from paths import have_game
    if not have_game():
        pytest.skip("no development Beach Life install")
    return build(tmp_path_factory.mktemp("ship"))


@pytest.fixture(scope="module")
def hud(tmp_path_factory, shipping):
    return build(tmp_path_factory.mktemp("hud"), ["--hud-scale"])


@pytest.fixture(scope="module")
def hud_wide(shipping):
    """--wide-zoom (stub sea table) then --hud-scale, as patch() orders them."""
    from test_wide_zoom import stub_keys, stub_table
    data = bytearray(shipping)
    name, _, _, raw = pb.WIDE_SECTION
    sec_off, sec_va = pb.add_section(data, name, raw)
    at = pb.WIDE_CODE_OFF
    at += pb.apply_wide_camera(data, sec_off, sec_va, at)
    at += pb.apply_wide_zoom(data, sec_off, sec_va, at, stub_table(), stub_keys())
    at += pb.apply_wide_pick(data, sec_off, sec_va, at)
    pb.apply_wide_radar(data, sec_off, sec_va, at)
    pb.apply_hud_scale(data)
    pb.apply_hud_pictures(data)
    pb.apply_hud_geometry(data)
    pb.apply_hud_radar(data)
    return bytes(data)


class RadarRig(PanelRig):
    """PanelRig's GUI, surfaces and archive, plus the world, the scenario and
    the radar's own calls."""

    def __init__(self, image, names=None, screen=(2560, 1440), in_game=True):
        sizes = dict(_tier_names(PANEL))
        sizes.update(_tier_names(RADAR) if names is None else names)
        super().__init__(image, names=sizes, screen=screen)
        e = self.e
        for n, (w, h) in sizes.items():              # PanelRig's SCANNER entry
            rec = e.r32(e.r32(self.rig.entries[n.lower()] + 0xC))
            e.write(rec + 0xE, struct.pack("<HH", w, h))
        self.image = image
        e.w32(DISPLAY_PTR, self.disp)
        e.w32(self.disp + 0x54, 1)                   # zoom level 1
        self.world = e.alloc(0x100)
        e.w32(self.world + 0xCC, MAP)
        e.w32(self.world + 0xD0, MAP)
        e.wf(self.world + 0xE4, 2048.0)
        e.wf(self.world + 0xE8, 1024.0)
        e.w32(WORLD_PTR, self.world)
        self.sim = e.alloc(0x40)
        e.w32(SIM_PTR, self.sim if in_game else 0)
        e.w32(self.vtbl, _ret_stub(e, 1))            # the button's deleting dtor
        e.hook(COLOUR, lambda e: (e.set("eax", 0x7E0), 3)[1])
        e.hook(WIDGET_UNLINK, lambda e: 1)
        e.hook(WIDGET_DTOR, lambda e: 0)

        def base(e):                                 # the widget base keeps the rect
            esp, obj = e.reg("esp"), e.reg("ecx")
            for i in range(4):
                e.w32(obj + 4 + 4 * i, e.r32(esp + 4 + 4 * i))
            return 4
        e.hook(IMAGE_BASE_CTOR, base)
        self.lines, self.fills, self.pixels, self.clicks = [], [], [], []
        e.hook(DRAW_LINE, lambda e: (self.lines.append(self._args(4)), 5)[1])
        e.hook(PUT_PIXEL, lambda e: (self.pixels.append(self._args(2)), 3)[1])

        def fill(e):
            r = self._args(1)[0] & 0xFFFFFFFF
            self.fills.append([e.r32(r + 4 * i) for i in range(4)])
            return 2
        e.hook(FILL_RECT, fill)
        e.hook(SET_CAMERA, lambda e: (self.clicks.append(self._args(2)), 2)[1])
        e.hook(SURFACE_BLIT, lambda e: 3)

    # -- the sequence -----------------------------------------------------
    def create(self, tier=None, picture="SCANNER1", pos=POS):
        """The scenario loader's call; `tier` is whatever the last GUI load
        left (the front end's 0 when a game starts)."""
        if tier is not None:
            self.e.w32(pb.HUD_TIER_STATE, tier)
        self.e.call(RADAR_CREATE, ecx=self.gui, args=(*pos, self.rig.string(picture)))
        return self

    def load(self, tier):
        """A GUI load: the getter sets the tier, then 0x004B2600 and the call
        at 0x004AF1E4 (the progress panel, and the radar's re-create)."""
        self.e.w32(pb.HUD_TIER_STATE, tier)
        self.call(GUI_LAYOUT)
        self.call(_call_target(self.image, GUI_LOAD_PROGRESS_CALL))
        return self

    def view(self):
        self.call(RADAR_VIEW)                        # 0x004AF220 after the in-game load
        return self

    def toggle_radar(self):
        self.call(RADAR_TOGGLE)
        return self

    def draw_radar(self):
        """The radar's part of the offscreen pass, dirty, with every draw
        recorded with its target."""
        e, g = self.e, self.gui
        self.draws = []
        e.write(g + 0xFA, b"\x01")
        e.write(e.r32(g + 0xFC) + 0x43, b"\x01")      # the picture is dirty too
        e.set("esi", g)
        e.set("esp", 0x10100000 - 0x400)
        e.uc.emu_start(OFFSCREEN_FROM, OFFSCREEN_TO, count=200_000)
        return self.draws

    def screen_pass(self, objects=()):
        """DrawRadar: the camera rectangle and the dots, on the screen."""
        e = self.e
        lists = e.alloc(0x14000 + 0x1000)
        kinds = {"building": (0x12120, 4), "person": (0x14060, 0xC), "guest": (0x128F0, 8)}
        by = {k: [] for k in kinds}
        for kind, obj in objects:
            by[kind].append(obj)
        for kind, (at, count) in kinds.items():
            e.w32(lists + count, len(by[kind]))
            for i, obj in enumerate(by[kind]):
                e.w32(lists + at + 4 * i, obj)
        e.w32(SIM_LISTS_PTR, lists)
        self.lines, self.fills, self.pixels = [], [], []
        self.call(RADAR_DRAW)
        return self

    def thing(self, x, y, kind=0, footprint=(2, 3)):
        e = self.e
        obj = e.alloc(0x80)
        e.wf(obj + 0x30, float(x))
        e.wf(obj + 0x34, float(y))
        e.write(obj + 0x2C, bytes([kind]))
        btype = e.alloc(0x200)
        e.w32(btype + 0x1D4, footprint[0])
        e.w32(btype + 0x1D8, footprint[1])
        e.w32(obj + 0x60, btype)
        rot = e.alloc(0x20)
        e.w32(obj + 0x44, rot)
        return obj

    def click(self, x, y):
        self.clicks = []
        self.e.call(RADAR_CLICK, ecx=self.gui, args=(x, y, 1))
        return self.clicks[0]

    # -- what to check ----------------------------------------------------
    def r(self, va):
        return self.e.r32(va)

    def radar_surface(self):
        return self.surf[self.r(self.gui + 0xB0)]

    def picture(self):
        img = self.r(self.gui + 0xFC)
        return cstr(self.e, img + 0x48).lower(), [self.r(img + o) for o in (4, 8, 0xC, 0x10)]

    def button(self):
        b = self.r(self.gui + 0x100)
        return cstr(self.e, self.r(b + 0x70)).lower(), [self.r(b + o) for o in (4, 8, 0xC, 0x10)]

    def radar(self):
        e, g = self.e, self.gui
        return {"panel": [self.r(g + o) for o in (0xE8, 0xEC, 0xF0, 0xF4)],
                "frame": cstr(e, self.r(self.r(g + 0x104))).lower(),
                "picture": self.picture(), "button": self.button(),
                "view": [self.r(g + o) for o in (0x108, 0x10C, 0x110, 0x114)],
                "flags": bytes(e.read(g + 0xF8, 3)),
                "surface": list(self.radar_surface())}


def _expect(tier, picture="scanner1", sizes=None):
    """The radar's frame, picture and button rects at a tier, from the stock
    sizes and offsets through hud_tier.sc."""
    sizes = dict(_tier_names(RADAR)) if sizes is None else sizes
    x, y = (sc(v, tier) for v in POS)
    fw, fh = sizes[pname("ui3_scanner_paneldown", tier)]
    pw, ph = sizes[pname(picture, tier)]
    bw, bh = sizes[pname("ui3_scanner_upbutton", tier)]
    ix, iy, bx = x + sc(IMG_DX, tier), y + sc(IMG_DY, tier), x + sc(BTN_DX, tier)
    return {"panel": [x, y, x + fw, y + fh],
            "picture": (pname(picture, tier), [ix, iy, ix + pw, iy + ph]),
            "button": (pname("ui3_scanner_upbutton", tier), [bx, y, bx + bw, y + bh])}


# ---------------------------------------------------------------------------
# The radar at each tier


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
def test_radar_follows_the_gui_load(hud, tier):
    """The scenario builds the radar at the front end's tier 0; the in-game
    GUI load at the tier re-creates it at the tier's size."""
    r = RadarRig(hud).startup().create(tier=0).load(tier).view()
    got, want = r.radar(), _expect(tier)
    assert got["panel"] == want["panel"]
    assert got["frame"] == pname("ui3_scanner_paneldown", tier)
    assert got["picture"] == want["picture"]
    assert got["button"] == want["button"]
    fw, fh = got["panel"][2] - got["panel"][0], got["panel"][3] - got["panel"][1]
    assert got["surface"] == [fw, fh, *got["panel"][:2]]       # the frame's size, at (x, y)
    assert r.r(pb.RADAR_TIER_STATE) == tier
    r.assert_inside(r.draw_radar())


@needs_game
@pytest.mark.parametrize("tiers", [(20, 15), (20, 0), (15, 20), (0, 20, 15, 0),
                                   (20, 0, 20), (15, 15, 20)])
@pytest.mark.parametrize("collapse", [False, True])
def test_radar_fits_its_surface_across_tier_changes(hud, tiers, collapse):
    """Resolution changes in both directions, toggled or not: everything drawn
    into the radar's surface lands inside it, and the radar is the tier's."""
    tiers = tuple(t for t in tiers if t in ALL_TIERS)
    r = RadarRig(hud).startup().create(tier=0)
    for tier in tiers:
        r.load(tier)
        if collapse:
            r.toggle_radar()
            r.assert_inside(r.draw_radar())
            assert r.radar()["frame"] == pname("ui3_scanner_panelup", tier)
            r.toggle_radar()
        r.assert_inside(r.draw_radar())
        assert r.radar()["picture"] == _expect(tier)["picture"], tier


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
def test_collapsed_radar_stays_collapsed_through_a_reload(hud, tier):
    r = RadarRig(hud).startup().create(tier=0).load(0).toggle_radar()
    assert r.radar()["flags"][1] == 0
    r.load(tier)
    got = r.radar()
    assert got["flags"][1] == 0                      # still collapsed
    assert got["frame"] == pname("ui3_scanner_panelup", tier)
    assert got["button"][0] == pname("ui3_scanner_downbutton", tier)
    r.assert_inside(r.draw_radar())
    r.toggle_radar()                                 # and opens at the tier
    assert r.radar()["frame"] == pname("ui3_scanner_paneldown", tier)
    assert r.radar()["button"][0] == pname("ui3_scanner_upbutton", tier)
    r.assert_inside(r.draw_radar())


PHOTO_HIDE = 0x004A63B0          # photo mode: ... mov byte [[this+4]+0xF8],0


@needs_game
@pytest.mark.parametrize("collapse", [False, True])
@pytest.mark.parametrize("tiers", [(0, max(TIER_IDS)), (max(TIER_IDS), 0),
                                   (min(TIER_IDS), max(TIER_IDS))])
def test_hidden_radar_stays_hidden_through_a_reload(hud, tiers, collapse):
    """Photo mode hides the radar with [gui+0xF8] = 0 (0x004A63B0); the
    create sets it to 1. A GUI load that re-creates the radar (a tier change)
    keeps it hidden, and keeps it collapsed or not; shown again, it is the
    tier's radar and fits its surface."""
    first, then = tiers
    r = RadarRig(hud).startup().create(tier=0).load(first)
    if collapse:
        r.toggle_radar()
    r.e.write(r.gui + 0xF8, b"\x00")                 # photo mode hides it
    r.load(then)
    assert r.r(pb.RADAR_TIER_STATE) == then           # it was re-created
    got = r.radar()
    assert got["flags"][0] == 0                      # still hidden
    assert got["flags"][1] == (0 if collapse else 1)  # and collapsed as it was
    frame = "ui3_scanner_panelup" if collapse else "ui3_scanner_paneldown"
    assert got["frame"] == pname(frame, then)
    assert got["picture"] == _expect(then)["picture"]
    r.e.write(r.gui + 0xF8, b"\x01")                 # photo mode ends
    r.assert_inside(r.draw_radar())
    r.toggle_radar()
    r.assert_inside(r.draw_radar())


@needs_game
def test_shown_flag_written_only_by_photo_mode_and_the_create(shipping):
    """The flag the re-create keeps: photo mode's 0x004A63E3 clears it, the
    create's 0x004AFD4A sets it (the pristine bytes the test above relies on)."""
    assert shipping[0x004A63E3 - 0x400000:][:7] == bytes.fromhex("c680f800000000")
    assert shipping[0x004AFD4A - 0x400000:][:7] == bytes.fromhex("c686f800000001")
    assert PHOTO_HIDE < 0x004A63E3 < PHOTO_HIDE + 0x40


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
def test_scenario_built_at_a_stale_tier(hud, tier):
    """A create at another tier than the next load (the scenario loader runs
    before the getter): the load puts the radar at its tier, and in between
    the radar fits its surface at the tier it was built at."""
    other = max(ALL_TIERS) if tier != max(ALL_TIERS) else 0
    r = RadarRig(hud).startup().create(tier=other)
    assert r.radar()["picture"] == _expect(other)["picture"]
    r.assert_inside(r.draw_radar())
    r.load(tier)
    assert r.radar()["picture"] == _expect(tier)["picture"]
    r.assert_inside(r.draw_radar())


@needs_game
def test_no_re_create_outside_a_game(hud):
    """Outside a game ([0x005BABA8] == 0) a GUI load leaves the radar as it
    is: it is not shown, and the world may be gone."""
    top = max(TIER_IDS)
    r = RadarRig(hud).startup().create(tier=0).load(top)
    before = r.radar()
    r.e.w32(SIM_PTR, 0)
    r.load(0)                                        # the front end's script
    assert r.radar() == before
    assert r.r(pb.RADAR_TIER_STATE) == top
    r.assert_inside(r.draw_radar())


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
@pytest.mark.parametrize("missing", [("ui3_scanner_paneldown",), ("ui3_scanner_panelup",),
                                     ("scanner1",), ("ui3_scanner_upbutton",),
                                     ("ui3_scanner_downbutton", "ui3_scanner_paneldown")])
def test_missing_tier_copies_still_fit(hud, tier, missing):
    """A tier copy the archive lacks falls back to the stock picture; the
    surface still covers whatever was built."""
    names = {n: s for n, s in _tier_names(RADAR).items()
             if not any(n == pname(m, tier) for m in missing)}
    r = RadarRig(hud, names=names).startup().create(tier=0).load(tier)
    r.assert_inside(r.draw_radar())
    r.toggle_radar()
    r.assert_inside(r.draw_radar())
    r.toggle_radar().load(0)
    r.assert_inside(r.draw_radar())


@needs_game
def test_radar_tier_0_is_stock(hud, shipping):
    """The whole sequence at tier 0 in both builds: same radar, same draws,
    same lines, dots and click."""
    def run(image):
        r = RadarRig(image).startup().create(tier=0).load(0).view()
        out = [r.radar(), r.draw_radar()]
        r.toggle_radar()
        out += [r.radar(), r.draw_radar()]
        r.load(0).toggle_radar()
        out += [r.radar(), r.draw_radar()]
        objs = [("building", r.thing(1000, 3000)), ("person", r.thing(2000, 2000, kind=8)),
                ("person", r.thing(500, 600, kind=13)), ("guest", r.thing(3000, 1500))]
        r.screen_pass(objs)
        out += [r.lines, r.fills, r.pixels, r.click(60, 80)]
        return out
    a, b = run(hud), run(shipping)
    assert a == b
    assert a[0]["panel"] == [9, 0, 147, 152]
    assert a[0]["surface"] == [138, 152, 9, 0]


# ---------------------------------------------------------------------------
# What the radar shows


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
@pytest.mark.parametrize("u,v", [(0.5, 0.5), (0.1, 0.9), (0.8, 0.25), (0.0, 0.0), (1.0, 1.0)])
def test_click_picks_the_same_world_point(hud, shipping, tier, u, v):
    """A click at the same place on the stock and the tier radar moves the
    camera to the same world point, within one tier radar pixel either way
    (each build rounds its own view rectangle)."""
    def world(image, t):
        r = RadarRig(image).startup().create(tier=0).load(t).view()
        _, (x1, y1, x2, y2) = r.picture()
        return r.click(x1 + round(u * (x2 - x1)), y1 + round(v * (y2 - y1))), x2 - x1
    (sx, sy), _ = world(shipping, 0)
    (tx, ty), w = world(hud, tier)
    tol = 2 * MAP / w                                # a pixel of each radar, and rounding
    assert abs(tx - sx) <= tol and abs(ty - sy) <= tol, ((sx, sy), (tx, ty), tol)


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
def test_camera_rectangle_scales_with_the_picture(hud, shipping, tier):
    """The view rectangle's size follows the picture's: sc() of the stock
    size within rounding."""
    def view(image, t):
        r = RadarRig(image).startup().create(tier=0).load(t).view()
        x1, y1, x2, y2 = r.radar()["view"]
        return x2 - x1, y2 - y1
    sw, sh = view(shipping, 0)
    tw, th = view(hud, tier)
    f = f_of(tier)
    assert abs(tw - sw * f) <= 1 + f and abs(th - sh * f) <= 1 + f


@needs_game
@pytest.mark.parametrize("tier", ALL_TIERS)
@pytest.mark.parametrize("camera", [(2048.0, 1024.0), (64.0, 32.0), (4032.0, 4064.0)])
def test_camera_rectangle_stays_inside_the_picture(hud_wide, tier, camera):
    """--wide-zoom's clamp reads the picture's own rect, so the camera
    rectangle stays inside the scaled picture too (inclusive bounds)."""
    r = RadarRig(hud_wide).startup().create(tier=0).load(tier).view()
    r.e.wf(r.world + 0xE4, camera[0])
    r.e.wf(r.world + 0xE8, camera[1])
    r.e.write(r.gui + 0xF9, b"\x01")
    r.call(0x004B04B0)                               # the per-frame view update
    r.screen_pass()
    _, (x1, y1, x2, y2) = r.picture()
    assert len(r.lines) == 4
    for x0, y0, xa, ya in r.lines:
        assert x1 <= min(x0, xa) and max(x0, xa) <= x2, (r.lines, (x1, x2))
        assert y1 <= min(y0, ya) and max(y0, ya) <= y2, (r.lines, (y1, y2))


@needs_game
@pytest.mark.parametrize("tier", TIER_IDS)
def test_dots_scale_with_the_radar(hud, shipping, tier):
    """A building's rect is the stock rect of a footprint sc(A) x sc(B)
    (B/2 wide, A/2 high, not centred on the building); a member of staff's
    rect grows sc(w) about its centre; guests and other one-pixel dots become
    sc(1)-square rects. All inside the picture."""
    A, B = 4, 3
    objs = lambda r: [("building", r.thing(1000, 3000, footprint=(B, A))),
                      ("person", r.thing(2000, 2000, kind=8)),
                      ("person", r.thing(500, 600, kind=13)),
                      ("guest", r.thing(3000, 1500)),
                      ("guest", r.thing(0, 0))]
    s = RadarRig(shipping).startup().create(tier=0).load(0)
    s.screen_pass(objs(s))
    t = RadarRig(hud).startup().create(tier=0).load(tier)
    t.screen_pass(objs(t))
    f = f_of(tier)
    assert t.pixels == []                            # every dot is a rect now
    assert len(t.fills) == len(s.fills) + len(s.pixels) == 5
    for rig, a_, b_ in ((s, A, B), (t, hud_tier.sc(A, f), hud_tier.sc(B, f))):
        x1, y1, x2, y2 = rig.fills[0]
        assert abs((x2 - x1) - b_ / 2) <= 1 and abs((y2 - y1) - a_ / 2) <= 1, (rig.fills[0], a_, b_)
    (sa, sb, sc_, sd), (a, b, c, d) = s.fills[1], t.fills[1]
    assert (c - a, d - b) == (hud_tier.sc(sc_ - sa, f), hud_tier.sc(sd - sb, f))
    _, (x1, y1, x2, y2) = t.picture()
    n = hud_tier.sc(1, f)
    for a, b, c, d in t.fills:
        assert x1 <= a and c <= x2 and y1 <= b and d <= y2, ((a, b, c, d), (x1, y1, x2, y2))
    for a, b, c, d in t.fills[2:]:
        assert 0 < c - a <= n and 0 < d - b <= n
    assert t.fills[2][2] - t.fills[2][0] == n        # an unclipped one is the full size


# ---------------------------------------------------------------------------
# The patch itself


@needs_game
def test_radar_sites_hold_pristine_bytes(shipping):
    for off, orig, what in pb.HUD_RADAR_SITES:
        assert bytes(shipping[off:off + len(orig)]) == orig, what


@needs_game
def test_radar_sites_are_patched(hud):
    for off, orig, what in pb.HUD_RADAR_SITES:
        assert bytes(hud[off:off + len(orig)]) != orig, what


@needs_game
def test_radar_sprites_come_from_the_exe(shipping):
    """HUD_RADAR_SPRITES are the cells 0x0057FB68..0x0057FB74 the create and
    the toggle read; RADAR_PICTURES the twelve scenarios' RADAR_IMAGE."""
    def name_at(cell):
        p = struct.unpack_from("<I", shipping, cell - 0x400000)[0] - 0x400000
        return shipping[p:shipping.index(b"\0", p)].decode().lower()
    assert sorted(name_at(c) for c in range(0x0057FB68, 0x0057FB78, 4)) == pb.HUD_RADAR_SPRITES
    from paths import GAME_ROOT
    pics = set()
    for pis in (GAME_ROOT / "Data" / "Scenario").glob("*/*.pis"):
        m = re.search(rb"'RADAR_IMAGE'\s+\"(\w+)\"", pis.read_bytes())
        pics.add(m.group(1).decode().lower())
    assert sorted(pics) == pb.RADAR_PICTURES


@needs_game
def test_runtime_sprites_include_the_radar():
    import make_hud_tier as M
    assert set(pb.HUD_RADAR_SPRITES) <= set(M.RUNTIME_SPRITES)
    assert set(pb.RADAR_PICTURES) <= set(M.RUNTIME_SPRITES)


@needs_game
def test_radar_branch_targets_avoid_the_replaced_bytes(shipping):
    """No branch in the radar's functions lands inside a replaced range."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    funcs = [(0x004AFC90, 0x004B004F), (0x004B0050, 0x004B0117), (0x004AEDF0, 0x004AF21B),
             (0x004B08D0, 0x004B0BD3)]
    targets = set()
    for lo, hi in funcs:
        for i in md.disasm(shipping[lo - 0x400000:hi - 0x400000], lo):
            if i.mnemonic.startswith(("j", "call")) and i.op_str.startswith("0x"):
                targets.add(int(i.op_str, 16))
    for off, orig, what in pb.HUD_RADAR_SITES:
        va = off + 0x400000
        assert not [t for t in targets if va < t < va + len(orig)], what


@needs_game
def test_radar_hooks_re_disassemble(hud, shipping):
    """Every site decodes to one jmp/call into .hudsc (plus nops), the bytes
    after it are untouched, and the radar's stubs decode from their first
    byte to their last, branching only inside .hudsc or to known originals,
    and touching only known data."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    sec_off, sec_va, sec_len = pb.hud_section(bytearray(hud))
    for off, orig, what in pb.HUD_RADAR_SITES:
        va = off + 0x400000
        ins = list(md.disasm(hud[off:off + len(orig)], va))
        assert sum(i.size for i in ins) == len(orig), what
        assert ins[0].mnemonic in ("jmp", "call"), what
        assert all(i.mnemonic == "nop" for i in ins[1:]), what
        assert sec_va <= int(ins[0].op_str, 16) < sec_va + sec_len, what
        for k in range(off + len(orig), off + len(orig) + 8):
            if not any(o <= k < o + len(b) for o, b, _ in pb.HUD_RADAR_SITES
                       + pb.HUD_GEOMETRY_SITES):
                assert hud[k] == shipping[k], (what, hex(k))
    lo, hi = pb.HUDSC_GEOMETRY_END, pb.HUDSC_RADAR_END
    e20, _, _ = pb.build_hud_lookup_stub(sec_va)
    _, gent = pb.build_hud_geometry(sec_va + pb.HUDSC_PICTURES_END, e20)
    want, _ = pb.build_hud_radar(sec_va + lo, e20, gent["scaled_name"], gent["item"])
    code = hud[sec_off + lo:sec_off + lo + len(want)]
    assert code == want                              # (it ends in ret 0xC: a 00 byte)
    assert not any(hud[sec_off + lo + len(want):sec_off + hi])
    ins = list(md.disasm(code, sec_va + lo))
    assert sum(i.size for i in ins) == len(code)
    starts = {i.address for i in ins}
    known = set(pb.HUD_RADAR_TARGETS)
    for i in ins:
        if i.mnemonic.startswith(("j", "call", "loop")) and i.op_str.startswith("0x"):
            t = int(i.op_str, 16)
            assert t in starts or t in known or sec_va <= t < sec_va + lo, \
                (hex(i.address), i.mnemonic, i.op_str)
    state = range(pb.RADAR_TIER_STATE, pb.RADAR_NAME_STATE + pb.RADAR_NAME_LEN)
    data = {pb.HUD_TIER_STATE, pb.SPRITE_ARCHIVE_PTR, SIM_PTR, pb.RADAR_UP_FRAME_CELL,
            pb.RADAR_DOWN_BUTTON_CELL, pb.RADAR_NAME_STATE}
    for i in ins:
        for a in (int(x, 16) for x in re.findall(r"\[(0x[0-9a-f]+)\]", i.op_str)):
            assert a in data or a in state, (hex(i.address), i.op_str)


@needs_game
def test_radar_state_is_in_the_free_data_tail(shipping):
    tail_va, tail_len = pb.data_tail_padding(bytearray(shipping))
    lo = pb.wide_state_va(bytearray(shipping)) + pb.ST_SIZE
    assert lo <= pb.RADAR_TIER_STATE
    assert pb.RADAR_NAME_STATE + pb.RADAR_NAME_LEN <= pb.HUD_TIER_STATE
    assert pb.HUD_TIER_STATE + 8 <= tail_va + tail_len


@needs_game
def test_apply_hud_radar_refuses(shipping):
    data = bytearray(shipping)
    pb.apply_hud_scale(data)
    pb.apply_hud_pictures(data)
    with pytest.raises(ValueError):                  # no geometry stubs yet
        pb.apply_hud_radar(data)
    pb.apply_hud_geometry(data)
    for off, orig, what in pb.HUD_RADAR_SITES:
        bad = bytearray(data)
        bad[off] ^= 0xFF
        with pytest.raises(ValueError):
            pb.apply_hud_radar(bad)
        assert bad[len(data) - pb.HUDSC_SIZE + pb.HUDSC_GEOMETRY_END:].count(0) \
            == pb.HUDSC_SIZE - pb.HUDSC_GEOMETRY_END, what     # nothing written
    pb.apply_hud_radar(data)
    with pytest.raises(ValueError):                  # already applied
        pb.apply_hud_radar(data)


@needs_game
def test_scale_q10_is_hud_tier_sc():
    """The stubs scale run-time values as (v * F + 512) >> 10 with
    F = factor * 1024: exactly hud_tier.sc for every tier factor."""
    for t in hud_tier.TIERS:
        f = hud_tier.TIERS[t]
        q = pb.radar_q10(int(t))
        for v in range(-300, 3000):
            assert (v * q + 512) >> 10 == hud_tier.sc(v, f), (t, v)


def test_hud_sc_is_hud_tier_sc():
    """patch_beachlife.hud_sc, which every baked constant goes through, is
    hud_tier.sc for negative values too: the old int(v * f + 0.5) truncated
    toward zero (-3 at 1.25x gave int(-3.25) = -3, not -4). Every baked
    value today is sc() of a positive number, so the live exe did not
    change with the fix."""
    for f in (*hud_tier.TIERS.values(), 1.5, 2.0):
        for v in range(-300, 3000):
            assert pb.hud_sc(v, f) == hud_tier.sc(v, f), (f, v)
    assert pb.hud_sc(-3, 1.25) == -4 and pb.hud_sc(-5, 1.75) == -9
