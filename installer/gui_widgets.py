"""Canvas-drawn controls in the look of the game's own menus.

White bold text with a dark-blue drop shadow, rows sitting on thin white
rules (the lead-in lines of `mainmenu.tga`), the sun yellow for whatever the
mouse or the keyboard is on. Sizes are in pixels; the window scales them.

Canvas items with no fill do not take mouse events, so each canvas gets one
hit map (`_HitMap`): widgets register a box, and the map turns motion, clicks
and the wheel into `hover`, `click` and `step` calls on the widget under the
pointer. Keyboard focus is the window's business; it calls `focus(bool)` and
`invoke()`, the same protocol on every widget.
"""
import itertools
import tkinter as tk

FONT = "Trebuchet MS"
WHITE = "#ffffff"
SHADOW = "#0b3f6b"
SUN = "#ffd166"
GREY = "#9fb4c8"
GREEN = "#7ee08a"
RED = "#ff7a6b"
ABYSS = "#041d33"

_ids = itertools.count()


def font(size, weight="bold"):
    return (FONT, -int(size), weight)


def shadow_text(canvas, x, y, text, size, fill=WHITE, anchor="w", tag=None,
                weight="bold", width=0, off=2):
    """Text with a drop shadow `off` px down-right. Returns (shadow, text)."""
    tags = (tag,) if tag else ()
    f = font(size, weight)
    shadow = canvas.create_text(x + off, y + off, fill=SHADOW, text=text,
                                font=f, anchor=anchor, tags=tags, width=width)
    item = canvas.create_text(x, y, fill=fill, text=text, font=f,
                              anchor=anchor, tags=tags, width=width)
    return shadow, item


class _HitMap:
    """One per canvas: routes pointer events to the widget under them."""

    def __init__(self, canvas):
        self.canvas = canvas
        self.widgets = []
        self.hovered = None
        self.on_hover = None            # the window's hook: keyboard follows mouse
        canvas.bind("<Motion>", self._motion, add="+")
        canvas.bind("<Leave>", lambda _e: self._set(None), add="+")
        canvas.bind("<Button-1>", self._click, add="+")
        canvas.bind("<MouseWheel>", self._wheel, add="+")

    @classmethod
    def of(cls, canvas):
        hit = getattr(canvas, "_hitmap", None)
        if hit is None:
            hit = canvas._hitmap = cls(canvas)
        return hit

    def at(self, x, y):
        for w in reversed(self.widgets):
            if w.covered:                 # under an open panel: out of reach
                continue
            x0, y0, x1, y1 = w.box
            if x0 <= x <= x1 and y0 <= y <= y1:
                return w
        return None

    def _set(self, widget):
        if widget is self.hovered:
            return
        if self.hovered is not None:
            self.hovered.hover(False)
        self.hovered = widget
        if widget is not None:
            widget.hover(True)
            if self.on_hover:
                self.on_hover(widget)
        self.canvas.configure(
            cursor="hand2" if widget is not None and widget.enabled else "")

    def _motion(self, e):
        self._set(self.at(e.x, e.y))

    def _click(self, e):
        w = self.at(e.x, e.y)
        if w is not None and w.enabled:
            w.click(e.x, e.y)

    def _wheel(self, e):
        w = self.at(e.x, e.y)
        if w is not None and hasattr(w, "step"):
            w.step(+1 if e.delta < 0 else -1)

    def remove(self, widget):
        if widget in self.widgets:
            self.widgets.remove(widget)
        if self.hovered is widget:
            self.hovered = None
            self.canvas.configure(cursor="")


class _Widget:
    def __init__(self, canvas):
        self.canvas = canvas
        self.tag = f"w{next(_ids)}"
        self.enabled = True
        self.focused = False
        self.hovering = False
        self.covered = False      # set by the window while a panel hides it
        self.box = (0, 0, 0, 0)
        _HitMap.of(canvas).widgets.append(self)

    # the focus protocol -------------------------------------------------
    def focus(self, on):
        self.focused = on
        self._paint()

    def hover(self, on):
        self.hovering = on
        self._paint()

    def set_enabled(self, on):
        self.enabled = on
        self._paint()

    def invoke(self):
        raise NotImplementedError

    def click(self, x, y):
        self.invoke()

    def _colour(self):
        if not self.enabled:
            return GREY
        return SUN if (self.focused or self.hovering) else WHITE

    def _paint(self):
        raise NotImplementedError

    def destroy(self):
        self.canvas.delete(self.tag)
        _HitMap.of(self.canvas).remove(self)


class Row(_Widget):
    """A menu row: a label on a white rule, like the game's main menu."""

    def __init__(self, canvas, x, y, width, label, command, enabled=True,
                 size=20, rule=True):
        """`rule=False` for art that has the rule painted in (mainmenu)."""
        super().__init__(canvas)
        self.command = command
        self.enabled = enabled
        rule_y = y + round(size * 0.85)
        if rule:
            canvas.create_line(x, rule_y + 1, x + width, rule_y + 1,
                               fill=SHADOW, tags=(self.tag,))
            canvas.create_line(x, rule_y, x + width, rule_y, fill=WHITE,
                               tags=(self.tag,))
        self.shadow_id, self.text_id = shadow_text(
            canvas, x + 4, y, label, size, tag=self.tag, width=width - 8)
        self.box = (x, y - size, x + width, rule_y + 4)
        self._paint()

    def set_label(self, label):
        self.canvas.itemconfigure(self.shadow_id, text=label)
        self.canvas.itemconfigure(self.text_id, text=label)

    def invoke(self):
        if self.enabled:
            self.command()

    def _paint(self):
        self.canvas.itemconfigure(self.text_id, fill=self._colour())


class TickBox(_Widget):
    """A drawn tick box bound to a BooleanVar."""

    def __init__(self, canvas, x, y, label, variable, size=16):
        super().__init__(canvas)
        self.var = variable
        b = size + 2
        canvas.create_rectangle(x + 2, y - b // 2 + 2, x + b + 2, y + b // 2 + 2,
                                outline=SHADOW, width=2, tags=(self.tag,))
        self.box_id = canvas.create_rectangle(
            x, y - b // 2, x + b, y + b // 2, outline=WHITE, width=2,
            fill=ABYSS, stipple="gray50", tags=(self.tag,))
        self.tick_id = canvas.create_line(
            x + b * 0.2, y, x + b * 0.42, y + b * 0.28, x + b * 0.82, y - b * 0.3,
            fill=SUN, width=3, capstyle="round", joinstyle="round",
            tags=(self.tag,))
        self.shadow_id, self.text_id = shadow_text(
            canvas, x + b + 12, y, label, size, tag=self.tag)
        x1 = canvas.bbox(self.text_id)[2]
        self.box = (x, y - b, x1, y + b)
        self._trace = variable.trace_add("write", lambda *_: self._paint())
        self._paint()

    def invoke(self):
        if self.enabled:
            self.var.set(not self.var.get())

    def _paint(self):
        c = self._colour()
        self.canvas.itemconfigure(self.text_id, fill=c)
        self.canvas.itemconfigure(self.box_id, outline=c)
        self.canvas.itemconfigure(
            self.tick_id, state="normal" if self.var.get() else "hidden")

    def destroy(self):
        try:
            self.var.trace_remove("write", self._trace)
        except tk.TclError:
            pass
        super().destroy()


class Cycler(_Widget):
    """`label   <  value  >`: steps a StringVar through a list, wrapping."""

    def __init__(self, canvas, x, y, label, variable, values, size=18,
                 value_x=250, value_width=200):
        super().__init__(canvas)
        self.var = variable
        self.values = list(values)
        self.shadow_id, self.text_id = shadow_text(
            canvas, x, y, label, size, tag=self.tag)
        vx = x + value_x
        self.left_id = shadow_text(canvas, vx, y, "<", size, tag=self.tag)[1]
        self.value_shadow, self.value_id = shadow_text(
            canvas, vx + value_width // 2, y, "", size, anchor="center",
            tag=self.tag)
        self.right_id = shadow_text(canvas, vx + value_width, y, ">", size,
                                    anchor="e", tag=self.tag)[1]
        self.vx, self.mid = vx, vx + value_width // 2
        self.box = (x, y - size, vx + value_width + 4, y + size)
        self._trace = variable.trace_add("write", lambda *_: self._paint())
        self._paint()

    def step(self, delta):
        if not self.enabled or not self.values:
            return
        try:
            i = self.values.index(self.var.get())
        except ValueError:
            i = -1 if delta > 0 else 0
        self.var.set(self.values[(i + delta) % len(self.values)])

    def invoke(self):
        self.step(+1)

    def click(self, x, y):
        """The left half of the value steps back; anywhere else, forward."""
        self.step(-1 if self.vx - 10 <= x < self.mid else +1)

    def _paint(self):
        c = self._colour()
        value = self.var.get()
        for item in (self.text_id, self.left_id, self.right_id):
            self.canvas.itemconfigure(item, fill=c)
        self.canvas.itemconfigure(self.value_shadow, text=value)
        self.canvas.itemconfigure(self.value_id, text=value,
                                  fill=GREY if not self.enabled else WHITE)

    def destroy(self):
        try:
            self.var.trace_remove("write", self._trace)
        except tk.TclError:
            pass
        super().destroy()


class Bar:
    """The loading-screen progress bar: a white trough filled in sun yellow."""

    PAD = 3

    def __init__(self, canvas, x, y, width, height, frame=True):
        """`frame=False` draws the fill alone, edge to edge: for art that
        has the trough painted in (the loading screens, loading_frame.py)."""
        self.canvas = canvas
        self.tag = f"w{next(_ids)}"
        self.x, self.y, self.width, self.height = x, y, width, height
        self.PAD = self.PAD if frame else 0
        self.inner_width = width - 2 * self.PAD
        if frame:
            canvas.create_rectangle(x, y, x + width, y + height, fill=ABYSS,
                                    stipple="gray50", outline="",
                                    tags=(self.tag,))
            canvas.create_rectangle(x, y, x + width, y + height,
                                    outline=WHITE, width=2, tags=(self.tag,))
        p = self.PAD
        self.fill_id = canvas.create_rectangle(
            x + p, y + p, x + p, y + height - p, fill=SUN, outline="",
            tags=(self.tag,))

    def set(self, i, n):
        frac = 0 if n <= 0 else max(0.0, min(1.0, i / n))
        p = self.PAD
        x0 = self.x + p
        self.canvas.coords(self.fill_id, x0, self.y + p,
                           x0 + self.inner_width * frac,
                           self.y + self.height - p)

    def destroy(self):
        self.canvas.delete(self.tag)
