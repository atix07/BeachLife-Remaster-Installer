"""gui_widgets: the launcher's canvas-drawn controls (buttons, pills, tick
boxes, the cycler, the progress bar, the status dot) on the light frosted
look. Needs a display; skipped where Tk cannot open one."""
import pytest

tk = pytest.importorskip("tkinter")       # no tkinter in the Linux test Python

from installer import gui_widgets as W


@pytest.fixture
def root(tk_root):
    return tk_root


@pytest.fixture
def canvas(root):
    c = tk.Canvas(root, width=800, height=400)
    yield c
    c.destroy()


# --- fonts and surfaces -------------------------------------------------------

def test_font_uses_the_registered_family():
    before = W.family()
    try:
        W.set_family("Nunito")
        assert W.font(12) == ("Nunito", -12, "bold")
        assert W.font(12, "normal") == ("Nunito", -12, "normal")
        # Tk sees the ExtraBold as its own family (gui_fonts.heavy)
        assert W.font(20, "heavy") == ("Nunito ExtraBold", -20, "normal")
        W.set_family("Segoe UI")
        assert W.font(20, "heavy") == ("Segoe UI", -20, "bold")
    finally:
        W.set_family(before)


def test_surface_is_rounded_and_antialiased():
    img, pad = W.surface((60, 30), 15, fill=(31, 139, 240, 255))
    assert pad == 0 and img.size == (60, 30) and img.mode == "RGBA"
    assert img.getpixel((0, 0))[3] == 0                  # the corner is cut
    assert img.getpixel((30, 15)) == (31, 139, 240, 255)
    edge = [img.getpixel((x, 15))[3] for x in range(0, 3)]
    assert any(0 < a < 255 for a in edge) or edge[0] > 0  # soft, not stepped
    shadowed, pad = W.surface((60, 30), 15, fill=(31, 139, 240, 255),
                              shadow=(4, 6))
    assert pad > 0 and shadowed.size == (60 + 2 * pad, 30 + 2 * pad)
    # the shadow falls below the shape
    assert shadowed.getpixel((pad + 30, pad + 30 + 3))[3] > 0


# --- Button -------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["primary", "secondary", "link"])
def test_button_invokes_only_when_enabled(canvas, kind):
    hits = []
    b = W.Button(canvas, 20, 20, 160, 40, "PLAY", lambda: hits.append(1),
                 kind=kind)
    b.invoke()
    b.set_enabled(False)
    b.invoke()
    assert hits == [1]
    assert b.box == (20, 20, 180, 60)


def test_button_rejects_an_unknown_kind(canvas):
    with pytest.raises(ValueError):
        W.Button(canvas, 0, 0, 10, 10, "x", lambda: None, kind="big")


def test_primary_button_fills_with_the_accent(canvas):
    b = W.Button(canvas, 20, 20, 160, 50, "PLAY", lambda: None)
    assert b.fill == W.ACCENT
    assert canvas.itemcget(b.text_id, "fill") == W.WHITE
    b.hover(True)
    assert b.fill == W.ACCENT_LIT
    b.hover(False)
    b.set_enabled(False)
    assert b.fill == W.OFF


def test_secondary_button_is_an_outline_and_link_is_text(canvas):
    ghost = W.Button(canvas, 20, 20, 120, 30, "Close", lambda: None,
                     kind="secondary")
    assert ghost.fill == W.LINK
    assert canvas.itemcget(ghost.text_id, "fill") == W.LINK
    link = W.Button(canvas, 20, 80, 120, 20, "Details", lambda: None,
                    kind="link")
    kinds = {canvas.type(i) for i in canvas.find_withtag(link.tag)}
    assert kinds == {"text"}
    assert canvas.itemcget(link.text_id, "fill") == W.LINK
    link.set_enabled(False)
    assert canvas.itemcget(link.text_id, "fill") == W.GREY


def test_button_set_label_and_anchor(canvas):
    b = W.Button(canvas, 300, 100, 120, 40, "a", lambda: None, anchor="e")
    assert b.box == (180, 80, 300, 120)
    b.set_label("b")
    assert canvas.itemcget(b.text_id, "text") == "b"


# --- Pill ---------------------------------------------------------------------

def test_pill_active_is_navy_with_white_text(canvas):
    hits = []
    p = W.Pill(canvas, 20, 20, "Options", lambda: hits.append(1))
    assert canvas.itemcget(p.text_id, "fill") == W.NAVY
    assert not p.active
    p.set_active(True)
    assert p.fill == W.NAVY
    assert canvas.itemcget(p.text_id, "fill") == W.WHITE
    p.invoke()
    assert hits == [1]


def test_pill_takes_its_width_from_the_text_or_the_caller(canvas):
    short = W.Pill(canvas, 20, 20, "About", lambda: None)
    long = W.Pill(canvas, 20, 60, "Game files", lambda: None)
    assert long.box[2] - long.box[0] > short.box[2] - short.box[0]
    fixed = W.Pill(canvas, 400, 20, "About", lambda: None, width=90,
                   height=30, anchor="ne")
    assert fixed.box == (310, 20, 400, 50)


# --- TickBox, Cycler ------------------------------------------------------------

def test_tickbox_toggles_variable_and_its_tick(root, canvas):
    var = tk.BooleanVar(root, value=True)
    box = W.TickBox(canvas, 20, 100, "Modern controls", var)
    assert canvas.itemcget(box.tick_id, "state") != "hidden"
    assert canvas.itemcget(box.text_id, "fill") == W.INK
    box.invoke()
    assert var.get() is False
    assert canvas.itemcget(box.tick_id, "state") == "hidden"
    box.invoke()
    assert var.get() is True


def test_tickbox_row_width_is_the_hit_box(root, canvas):
    var = tk.BooleanVar(root, value=True)
    box = W.TickBox(canvas, 20, 100, "x", var, width=400)
    assert box.box[0] == 20 and box.box[2] == 420


def test_cycler_wraps(root, canvas):
    var = tk.StringVar(root, value="c")
    cyc = W.Cycler(canvas, 20, 100, "Resolution", var, ["a", "b", "c"])
    cyc.step(+1)
    assert var.get() == "a"
    cyc.step(-1)
    assert var.get() == "c"
    cyc.invoke()
    assert var.get() == "a"


def test_cycler_disabled_does_not_step(root, canvas):
    var = tk.StringVar(root, value="a")
    cyc = W.Cycler(canvas, 20, 100, "Scaling", var, ["a", "b"])
    cyc.set_enabled(False)
    cyc.invoke()
    cyc.step(+1)
    assert var.get() == "a"


def test_cycler_value_sits_at_the_right_end(root, canvas):
    """`label .......... ‹ value ›`, as in mockup 4; a click left of the
    value's middle steps back."""
    var = tk.StringVar(root, value="1920x1080")
    cyc = W.Cycler(canvas, 20, 100, "Resolution", var,
                   ["1280x720", "1920x1080", "2560x1440"], width=400)
    right = canvas.bbox(cyc.right_id)
    assert abs(right[2] - 420) <= 2
    value = canvas.bbox(cyc.value_id)
    assert canvas.bbox(cyc.left_id)[2] <= value[0] <= value[2] <= right[0]
    cyc.click(value[0] + 1, 100)
    assert var.get() == "1280x720"
    cyc.click(right[0] + 1, 100)
    assert var.get() == "1920x1080"


def test_action_row_runs_its_command_and_greys(canvas):
    """`label ...... hint ›`: Game files' rows; the whole row is the hit
    box, the chevron at the right end."""
    ran = []
    row = W.ActionRow(canvas, 20, 100, "Repair", lambda: ran.append(1),
                      width=400, hint="C:\\Games\\Beach Life")
    assert row.label == "Repair"
    assert row.box[0] == 20 and row.box[2] == 420
    chevron, hint = canvas.bbox(row.chevron_id), canvas.bbox(row.hint_id)
    assert abs(chevron[2] - 420) <= 2 and hint[2] <= chevron[0]
    row.invoke()
    assert ran == [1] and row.fill == W.INK
    row.hover(True)
    assert row.fill == W.LINK
    row.set_enabled(False)
    row.invoke()
    assert ran == [1] and row.fill == W.GREY


# --- Bar, Dot -----------------------------------------------------------------

def test_bar_fill_width(canvas):
    bar = W.Bar(canvas, 100, 300, 400, 14)
    bar.set(22, 44)
    assert abs(bar.fill_width - 200) <= 1
    bar.set(0, 44)
    assert bar.fill_width == 0
    assert canvas.itemcget(bar.fill_id, "state") == "hidden"
    bar.set(44, 44)
    assert bar.fill_width == 400


def test_bar_turns_red_on_failure(canvas):
    bar = W.Bar(canvas, 100, 300, 400, 14)
    bar.set(3, 4)
    assert bar.colour == W.SUN
    bar.set_failed(True)
    assert bar.colour == W.RED


def test_dot_takes_named_colours(canvas):
    dot = W.Dot(canvas, 50, 50, 10, "green")
    assert dot.colour == W.GREEN
    dot.set("amber")
    assert dot.colour == W.AMBER
    dot.set("#123456")
    assert dot.colour == "#123456"


# --- the hit map and the protocol ----------------------------------------------

def test_destroy_removes_items_and_the_hit_box(canvas):
    b = W.Button(canvas, 20, 100, 300, 40, "QUIT", lambda: None)
    assert canvas.find_withtag(b.tag)
    b.destroy()
    assert canvas.find_withtag(b.tag) == ()
    assert W._HitMap.of(canvas).at(50, 120) is None


def test_hit_map_skips_covered_widgets(canvas):
    under = W.Button(canvas, 20, 20, 100, 40, "under", lambda: None)
    hit = W._HitMap.of(canvas)
    assert hit.at(50, 40) is under
    under.covered = True
    assert hit.at(50, 40) is None


def test_hit_map_click_invokes(canvas):
    hits = []
    W.Button(canvas, 20, 20, 100, 40, "go", lambda: hits.append(1))
    W._HitMap.of(canvas)._click(type("E", (), {"x": 50, "y": 40})())
    assert hits == [1]


def test_the_bar_moves_to_and_fro_until_it_is_stopped(canvas):
    """The indeterminate mode: a segment along the trough on Tk's `after`,
    stopped by `set`, `stop_moving` or `destroy`."""
    bar = W.Bar(canvas, 100, 300, 400, 14)
    bar.start_moving()
    assert bar.moving and canvas.itemcget(bar.fill_id, "state") == "normal"
    xs = []
    for _ in range(bar.MOVE_STEPS + 1):
        xs.append(canvas.coords(bar.fill_id)[0])
        bar._tick()
    assert min(xs) == 100 and max(xs) <= 100 + 400 - bar._segment
    assert max(xs) > 100 + 400 - bar._segment - 10      # reaches the far end
    bar.set(1, 4)                                        # a real value ends it
    assert not bar.moving and bar.fill_width == 100
    bar.start_moving()
    bar.destroy()
    assert not bar.moving and bar._job is None
