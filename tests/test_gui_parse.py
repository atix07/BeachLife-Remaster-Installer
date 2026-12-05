"""gui_parse: the model of the exe's GUI script parser, and the real parser.

The model (scripts/gui_parse.py) decides whether a script would make the game
exit silently (GUIManager::Read_in_bounds, 0x004AAD30 -> 0x004EA170). These
tests pin the model's rules on small scripts, and then run the REAL
0x004AAD30 under the emulator on every rect the model reads in the stock and
generated HUD scripts: same rect, same verdict, same characters consumed.
The parser code is identical in every build (the patches never touch
0x004AA560..0x004AD9A0), so the pristine exe is used.
"""
import pytest

from paths import GAME_ROOT, PRISTINE_EXE, have_game

import blsprite
import emu
import gui_parse as G
import hud_tier as T
import scale_hud as S

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")

STOCK = GAME_ROOT / "modding" / "backup" / "Script" / "GUI" / "GUI.ble"
DISPLAY_PTR = 0x005A88B0


def script(*lines):
    return "\r\n".join(lines) + "\r\n"


# -- the model's rules, on small scripts -------------------------------------

def test_numbers_have_no_minus_sign():
    # '-' is a digit worth -3: "-66" -> (-3)*10 + 6 - ... = -234
    rect, _, _ = G.read_rect("0, 0, -66, -230)", 0, 1920, 1080)
    assert rect == (0, 0, -234, -2770)
    rect, _, _ = G.read_rect("0, 0, -101, 5)", 0, 1920, 1080)
    assert rect[2] == -2899


@pytest.mark.parametrize("args, want", [
    ("10, 20, 110, 70)", (10, 20, 110, 70)),
    ("R202, 0, 0, 370)", (1718, 0, 1920, 370)),          # both x from the right
    ("B88, 124, 522, 15)", (88, 956, 522, 1065)),        # both y from the bottom
    ("BR104, 160, 10, 100)", (1816, 920, 1910, 980)),
    ("BS556, 88, 244, 0)", (556, 992, 1676, 1080)),      # S: x2 only
    ("CY10, 190, 515, 481)", (708, 395, 1213, 686)),     # centred both ways
    ("BC10, 426, 613, 98)", (659, 654, 1262, 982)),
    ("RS10, 0, 30, 5)", (1910, 0, 30, 5)),               # R then S: x2 back
    ("TL10, 0, 30, 5)", (10, 0, 30, 5)),                 # T, L: no effect
])
def test_anchor_flags(args, want):
    rect, _, _ = G.read_rect(args, 0, 1920, 1080)
    assert rect == want


def test_letters_after_the_first_number_are_digits():
    rect, _, _ = G.read_rect("10, B20, 30, 40)", 0, 1920, 1080)
    assert rect[1] == (ord("B") - 0x30) * 100 + 20


def test_bounds_rule():
    assert G.in_bounds((0, 0, 10, 10), None) == ((0, 0, 10, 10), True)
    assert G.in_bounds((0, 0, 99, 99), (5, 5, 5, 50))[1]          # degenerate
    assert G.in_bounds((0, 0, 10, 45), (5, 5, 20, 50)) == ((5, 5, 15, 50), True)
    assert not G.in_bounds((0, 0, 10, 46), (5, 5, 20, 50))[1]
    assert not G.in_bounds((0, 0, 16, 1), (5, 5, 20, 50))[1]
    assert G.in_bounds((-50, -50, 1, 1), (5, 5, 20, 50))[1]      # x1/y1 unchecked


def _bad_lines(text, w=1920, h=1080):
    return [c.line for c in G.parse(text, w, h).calls if not c.ok]


def test_dialog_children_checked_against_its_size():
    ok = script("DialogItem D(100, 100, 200, 150, NONE, 0, 1)", "{",
                "    Text(0, 0, 100, 50, T, 0, 0, 2)", "}")
    assert _bad_lines(ok) == []
    assert _bad_lines(ok.replace("100, 50, T", "101, 50, T")) == [3]
    assert _bad_lines(ok.replace("100, 50, T", "100, 51, T")) == [3]


def test_dialog_and_tabwindow_rects_are_never_checked():
    t = script("DialogItem D(0, 0, 50, 50, NONE, 0, 1)", "{",
               "    TabWindow(0, 0, 900, 900, 0)", "    {",
               "        <TABA(10, 10, 999, 999, x, y)>", "        {",
               "            Text(0, 0, 880, 880, T, 0, 0, 2)",
               "        }", "    }", "}")
    assert _bad_lines(t) == []                 # the tab's children: vs TabWindow
    assert _bad_lines(t.replace("880, 880", "901, 880")) == [7]


def test_tabwindow_offsets_its_children():
    t = script("DialogItem D(0, 0, 500, 500, NONE, 0, 1)", "{",
               "    TabWindow(100, 71, 428, 215, 0)", "    {",
               "        <TABA(1, 1, 2, 2, x, y)>", "        {",
               "            Text(0, 0, 328, 144, T, 0, 0, 2)",
               "        }", "    }", "}")
    assert _bad_lines(t) == []
    assert _bad_lines(t.replace("328, 144", "329, 144")) == [7]


def test_close_brace_closes_a_tab_before_a_radiogroup():
    """`}` closes an open TAB before it pops the parent: a RadioGroup inside a
    tab stays the parent until the NEXT `}` (TowerInfo's shape)."""
    t = script("DialogItem D(0, 0, 500, 500, NONE, 0, 1)", "{",
               "    TabWindow(0, 0, 500, 500, 0)", "    {",
               "        <TABA(1, 1, 2, 2, x, y)>", "        {",
               "            RadioGroup(10, 10, 60, 30, V, None)", "            {",
               "                RadioButton(0, 0, 50, 20, s, 0, 0, a, b)",
               "            }",
               "            Text(0, 0, 400, 400, T, 0, 0, 2)",
               "        }", "    }", "}")
    assert _bad_lines(t) == [11]               # checked against the RadioGroup


def test_define_bodies_and_mainitem_children_are_unchecked():
    t = script("Define BIG", "{", "    Text(0, 0, 5000, 5000, T, 0, 0, 2)", "}",
               "MainItem", "{", "    Image(B0, 94, 9999, 0, X)", "}",
               "DialogItem D(0, 0, 50, 50, NONE, 0, 1)", "{", "    BIG", "}")
    res = G.parse(t, 1920, 1080)
    assert res.errors == [] and all(c.ok for c in res.calls)


def test_containers_inside_a_define_are_checked():
    t = script("Define RG", "{", "    RadioGroup(0, 0, 50, 20, V, None)", "    {",
               "        RadioButton(0, 0, 51, 20, s, 0, 0, a, b)", "    }", "}")
    assert _bad_lines(t) == [5]


def test_table_scroll_rect_is_checked_and_cols_are_not():
    t = script("DialogItem D(0, 0, 100, 100, NONE, 0, 1)", "{",
               "    Table(0, 0, 100, 100,  90, 0, 100, 100, V, 15, 6, 0)", "    {",
               "        <COL1 (0, 0, VAR, 0, 9999, 0, 0)>", "    }", "}")
    assert _bad_lines(t) == []
    assert _bad_lines(t.replace("90, 0, 100, 100", "90, 0, 101, 100")) == [3]


def test_mainitem640_skipped_and_comments_ignored():
    t = script("/ DialogItem X(0, 0, -5, 5)", "MainItem640", "{",
               "    Image(0, 0, 9999, 9999, X)", "}",
               "DialogItem D(0, 0, 50, 50, NONE, 0, 1)", "{",
               "    Text(0, 0, 5, 5, T, 0, 0, 2) // Text(0, 0, 999, 9, T)", "}")
    res = G.parse(t, 1920, 1080)
    assert res.errors == [] and [c.line for c in res.calls] == [6, 8]


def test_violations_rules():
    neg = script("DialogItem D(BC10, 426, 915, -66, NONE, 5, 1)", "{", "}")
    v = G.violations(neg, 1920, 1080)
    assert any("negative" in x for x in v) and any("not fully on" in x for x in v)
    off = script("DialogItem D(10, 10, 1930, 50, NONE, 5, 1)", "{", "}")
    assert any("not fully on" in x for x in G.violations(off, 1920, 1080))
    assert G.violations(off, 2560, 1440) == []
    assert G.violations(script("DialogItem D(0, 0, 5, 5, NONE, 0, 1)", "{"), 1920, 1080)


def test_screens_for():
    assert G.screens_for("GUI20.ble") == [(2560, 1440)]
    assert G.screens_for("GUI_Polish15.ble") == [(1920, 1080)]
    assert G.screens_for("GUI.ble") == [(1920, 1080), (1280, 720)]
    assert G.screens_for("MainMenu.ble") == [(1920, 1080)]


# -- the shipped scripts -----------------------------------------------------

@pytest.fixture(scope="module")
def stock_text():
    if not have_game():
        pytest.skip("no development Beach Life install")
    return G.decode(STOCK.read_bytes())


@pytest.fixture(scope="module")
def tiers():
    if not have_game():
        pytest.skip("no development Beach Life install")
    ar = blsprite.Archive(str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.hdr"),
                          str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.dat"))
    dims = {}
    for sp in ar.sprites:
        st = next((st for st in sp.streams if st.width and st.height), None)
        if st:
            dims[sp.name.lower()] = (st.width, st.height)
    return {t: G.decode(S.make_tier_script(STOCK.read_bytes(), t, dims)[0])
            for t in T.TIERS}


def plant_short_group(text):
    """Put back the defect that made the first GUI15.ble (1.5x) exit on a
    resolution change, at the current factor: the TowerInfo RadioGroup one
    pixel shorter than its second RadioButton (per-value rounding made it
    76 high against a 77-high button). The generator makes the button end
    exactly on the group's height, so one pixel less is the defect."""
    import re
    lines = text.split("\r\n")
    m = re.fullmatch(r"\s*RadioGroup\((\d+), (\d+), (\d+), (\d+), STAFF_BEACH_OPEN, None\)",
                     lines[921])
    b = re.match(r"\s*RadioButton\(0, (\d+), (\d+), (\d+), u\d\d_bi_lg_closed", lines[924])
    assert m and b, (lines[921], lines[924])
    x1, y1, x2, y2 = (int(v) for v in m.groups())
    assert int(b.group(3)) == y2 - y1                # flush with the group's bottom
    lines[921] = lines[921].replace(f"{x2}, {y2},", f"{x2}, {y2 - 1},")
    return "\r\n".join(lines)


def old_gui15(tiers):
    return plant_short_group(tiers["15"])


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (2560, 1440), (1366, 768)])
def test_stock_script_has_no_violation(stock_text, size):
    """Guards the model: the shipped script loads at every size."""
    res = G.parse(stock_text, *size)
    assert len(res.dialogs) == 117 and res.errors == []
    assert sum(1 for c in res.calls if c.parent and c.parent[0] != c.parent[2]
               and c.parent[1] != c.parent[3]) > 1000       # really checked
    assert G.violations(stock_text, *size) == []


@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_tier_scripts_have_no_violation(tiers, tier):
    assert G.violations(tiers[tier], *T.TIER_SCREENS[tier]) == []


@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_model_flags_the_known_bad_line(tiers, tier):
    bad = G.violations(plant_short_group(tiers[tier]), *T.TIER_SCREENS[tier])
    assert len(bad) == 1 and bad[0].startswith("line 925: RadioButton")


# -- the real parser (0x004AAD30) under the emulator --------------------------

class RealReadInBounds:
    """One emulator, reused: call 0x004AAD30 on a piece of script text."""

    def __init__(self):
        self.e = e = emu.Emu(PRISTINE_EXE.read_bytes())
        self.disp = e.alloc(0x40)
        e.w32(DISPLAY_PTR, self.disp)
        self.parser = e.alloc(0x40)
        self.out = e.alloc(0x10)
        self.pobj = e.alloc(0x20)
        self.buf = e.alloc(0x400)
        self.fatal = False

        def on_fatal(em):
            self.fatal = True
            em.uc.emu_stop()
        e.watch(G.FATAL_VA, on_fatal)

    def __call__(self, text, w, h, parent):
        """(rect, reached 0x004EA170, characters consumed)."""
        e = self.e
        e.w32(self.disp + 4, w)
        e.w32(self.disp + 8, h)
        e.write(self.buf, text.encode("latin-1")[:0x3F0] + b"\0")
        e.w32(self.parser + 4, 0)
        e.w32(self.parser + 8, self.buf)
        p = 0
        if parent is not None:
            for k, v in enumerate(parent):
                e.w32(self.pobj + 4 + 4 * k, v)
            p = self.pobj
        self.fatal = False
        e.call(G.READ_IN_BOUNDS_VA, ecx=self.parser, args=(self.out, p))
        rect = tuple(e.r32(self.out + 4 * k) for k in range(4))
        return rect, self.fatal, e.r32(self.parser + 4)


@pytest.fixture(scope="module")
def real():
    if not have_game():
        pytest.skip("no development Beach Life install")
    return RealReadInBounds()


def sweep(real, text, w, h):
    """Every Read_in_bounds call the model makes, run through the real code.
    Returns the lines where the real code reached 0x004EA170."""
    res = G.parse(text, w, h)
    fatal = []
    for c in res.calls:
        seg = text[c.pos:text.find("\n", c.pos)]
        rect, hit, used = real(seg, w, h, c.parent)
        assert (rect, not hit, used) == (c.abs, c.ok, c.end - c.pos), (c, rect, hit)
        if hit:
            fatal.append(c.line)
    assert len(res.calls) > 1600
    return fatal


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720)])
def test_real_parser_agrees_on_stock(real, stock_text, size):
    assert sweep(real, stock_text, *size) == []


@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_real_parser_never_exits_on_the_tier_scripts(real, tiers, tier):
    """Full sweep, every container/child pair and every top-level rect: the
    real 0x004AAD30 never reaches 0x004EA170 (about 0.1 s per file)."""
    assert sweep(real, tiers[tier], *T.TIER_SCREENS[tier]) == []


def test_real_parser_exits_on_the_old_line_925(real, tiers):
    assert sweep(real, old_gui15(tiers), 1920, 1080) == [925]
    # and on the literal lines of the crash
    group, _, _ = real("512, 182, 629, 258, STAFF_BEACH_OPEN, None)", 1920, 1080, None)
    assert group == (512, 182, 629, 258)
    rect, hit, _ = real("0, 41, 117, 77, u15_bi_lg_closed, 0, 0, X, Y)", 1920, 1080, group)
    assert hit and rect == (512, 223, 629, 259)


def test_real_parser_reads_minus_as_a_digit(real):
    for args in ("BC10, 426, 915, -66, u15_bp_panel, 5, 1)",
                 "R202, 0, -101, 555, u15_sc_panel, 8, 0)"):
        model, _, end = G.read_rect(args, 0, 1920, 1080)
        rect, hit, used = real(args, 1920, 1080, None)
        assert (rect, hit, used) == (model, False, end)
    assert real("BC10, 426, 915, -66, x)", 1920, 1080, None)[0][3] == 1080 + 234
