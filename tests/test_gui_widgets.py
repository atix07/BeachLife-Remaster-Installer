"""gui_widgets: the canvas-drawn controls (menu rows, tick boxes, the cycler,
the progress bar). Needs a display; skipped where Tk cannot open one."""
import tkinter as tk

import pytest

from installer import gui_widgets as W


@pytest.fixture(scope="module")
def root():
    try:
        r = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    r.withdraw()
    yield r
    r.destroy()


@pytest.fixture
def canvas(root):
    c = tk.Canvas(root, width=800, height=400)
    yield c
    c.destroy()


def test_row_invokes_only_when_enabled(canvas):
    hits = []
    row = W.Row(canvas, 20, 100, 300, "INSTALL", lambda: hits.append(1))
    row.invoke()
    row.set_enabled(False)
    row.invoke()
    assert hits == [1]


def test_row_focus_turns_sun(canvas):
    row = W.Row(canvas, 20, 100, 300, "OPTIONS", lambda: None)
    row.focus(True)
    assert canvas.itemcget(row.text_id, "fill") == W.SUN
    row.focus(False)
    assert canvas.itemcget(row.text_id, "fill") == W.WHITE
    row.set_enabled(False)
    assert canvas.itemcget(row.text_id, "fill") == W.GREY


def test_row_without_rule_draws_only_text(canvas):
    """Over mainmenu.tga the rules are in the art; the row adds only text."""
    row = W.Row(canvas, 20, 100, 300, "INSTALL", lambda: None, rule=False)
    kinds = {canvas.type(i) for i in canvas.find_withtag(row.tag)}
    assert kinds == {"text"}


def test_row_set_label(canvas):
    row = W.Row(canvas, 20, 100, 300, "a", lambda: None)
    row.set_label("b")
    assert canvas.itemcget(row.text_id, "text") == "b"


def test_tickbox_toggles_variable(root, canvas):
    var = tk.BooleanVar(root, value=True)
    box = W.TickBox(canvas, 20, 100, "Modern controls", var)
    box.invoke()
    assert var.get() is False
    box.invoke()
    assert var.get() is True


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


def test_bar_fill_width(canvas):
    bar = W.Bar(canvas, 100, 300, 400, 18)
    bar.set(22, 44)
    x0, _, x1, _ = canvas.coords(bar.fill_id)
    inner = bar.inner_width
    assert abs((x1 - x0) - inner / 2) <= 1
    bar.set(0, 44)
    x0, _, x1, _ = canvas.coords(bar.fill_id)
    assert x1 - x0 <= 1


def test_bar_without_frame_draws_only_the_fill(canvas):
    """On the loading art the trough is painted in; only the fill is drawn."""
    bar = W.Bar(canvas, 100, 300, 400, 18, frame=False)
    assert canvas.find_withtag(bar.tag) == (bar.fill_id,)
    bar.set(44, 44)
    x0, _, x1, _ = canvas.coords(bar.fill_id)
    assert abs((x1 - x0) - 400) <= 1


def test_destroy_removes_items(canvas):
    row = W.Row(canvas, 20, 100, 300, "QUIT", lambda: None)
    assert canvas.find_withtag(row.tag)
    row.destroy()
    assert canvas.find_withtag(row.tag) == ()


def test_shadow_text_draws_two_items(canvas):
    shadow, text = W.shadow_text(canvas, 10, 10, "hello", 14)
    assert canvas.itemcget(shadow, "fill") == W.SHADOW
    assert canvas.itemcget(text, "fill") == W.WHITE
