"""Canvas-drawn controls for the launcher's light, frosted look (style B).

Dark navy text on frosted white, one blue accent, the pills and buttons of
`mockups.html`. Every rounded shape is a Pillow image (`surface`), drawn at
4x and reduced, so the edges are smooth: the Tk canvas has no antialiased
rounded rectangle. Sizes are in canvas pixels; the window scales them.

Canvas items with no fill do not take mouse events, so each canvas gets one
hit map (`_HitMap`): widgets register a box, and the map turns motion, clicks
and the wheel into `hover`, `click` and `step` calls on the widget under the
pointer. Keyboard focus is the window's business; it calls `focus(bool)` and
`invoke()`, the same protocol on every widget. Focus and hover show the same
way ("lit"): the keyboard and the mouse share one highlight.

The text family is set once by the window (`set_family`, with what
`gui_fonts.register()` returned) before any widget is made.
"""
import itertools
import tkinter as tk
from tkinter import font as tkfont

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageTk

from installer import gui_fonts

# The palette (mockups.html; the accent and the text colour are the brief's).
INK = "#0b2545"          # text on the frosted white
NAVY = "#0b3a6e"         # pill text, the open panel's pill, values
MUTED = "#4a678a"        # the dock's detail line
NOTE = "#5d7797"         # small notes in a panel
ACCENT = "#1f8bf0"       # the primary button, ticks
ACCENT_LIT = "#1272d6"   # the primary button under focus or the mouse
LINK = "#1e6fd0"         # secondary buttons, links, chevrons
OFF = "#b9c6d6"          # a disabled primary button
GREY = "#8a9bb0"         # disabled text
RULE = "#e2eaf3"         # row separators in a panel
WHITE = "#ffffff"
PILL_LIT = "#e3f0fe"     # a pill under focus or the mouse
NAVY_LIT = "#14508f"     # the open panel's pill, lit
TINT = (31, 139, 240, 34)  # a secondary button's fill when lit
TRACK = "#d5e0ec"        # the progress bar's trough
SUN = "#ffd166"          # the progress bar, left
AMBER = "#ffb020"        # the progress bar, right; the "attention" dot
GREEN = "#3ddc84"
RED = "#e5484d"
ABYSS = "#041d33"        # the window behind the art, before it loads

DOTS = {"green": GREEN, "amber": AMBER, "grey": "#9fb0c4", "red": RED}

PILL_ALPHA = 0.72        # .links div { background: rgba(255,255,255,.72) }

_ids = itertools.count()
_family = gui_fonts.fallback()


# --- type -------------------------------------------------------------------

def set_family(name: str) -> None:
    """The family every widget's text uses (from `gui_fonts.register()`)."""
    global _family
    _family = name


def family() -> str:
    return _family


def font(size, weight="bold", underline=False):
    """A Tk font description at `size` pixels. `weight` is "normal", "bold"
    or "heavy" (the ExtraBold face, `gui_fonts.heavy`)."""
    fam = _family
    if weight == "heavy":
        fam, weight = gui_fonts.heavy(_family)
    spec = (fam, -int(round(size)), weight)
    return spec + ("underline",) if underline else spec


def text_width(canvas, text, size, weight="bold") -> int:
    """How wide `text` is at `size` in the widgets' family, in pixels."""
    return tkfont.Font(root=canvas, font=font(size, weight)).measure(text)


def line_height(canvas, size, weight="bold") -> int:
    return tkfont.Font(root=canvas, font=font(size, weight)).metrics("linespace")


def text(canvas, x, y, label, size, fill=INK, weight="normal", anchor="w",
         width=0, tags=()):
    """A plain text item in the widgets' family. Returns its id."""
    return canvas.create_text(x, y, text=label, fill=fill, anchor=anchor,
                              font=font(size, weight), width=width,
                              tags=tags)


# --- rounded surfaces -----------------------------------------------------------

def _rgba(colour, alpha=1.0):
    if isinstance(colour, tuple):
        return colour if len(colour) == 4 else colour + (round(255 * alpha),)
    return ImageColor.getrgb(colour)[:3] + (round(255 * alpha),)


def _mask(size, radius, ring=0, k=4):
    """An L mask of a rounded rectangle (or, with `ring`, its outline that
    many pixels wide), drawn at `k`x and box-reduced."""
    w, h = size
    big = Image.new("L", (max(1, w * k), max(1, h * k)), 0)
    d = ImageDraw.Draw(big)
    r = max(0, min(radius, min(w, h) / 2))
    d.rounded_rectangle((0, 0, w * k - 1, h * k - 1), radius=r * k, fill=255)
    if ring:
        i = ring * k
        d.rounded_rectangle((i, i, w * k - 1 - i, h * k - 1 - i),
                            radius=max(0, r - ring) * k, fill=0)
    return big.reduce(k)


def _flat(size, colour, mask):
    r, g, b, a = colour
    img = Image.new("RGBA", size, (r, g, b, 0))
    img.putalpha(mask if a == 255 else mask.point(lambda v: v * a // 255))
    return img


def surface(size, radius, fill=None, outline=None, ring=0, shadow=None):
    """A rounded rectangle as an RGBA image: `fill` and `outline` are RGBA
    tuples (or None), `ring` the outline's width. `shadow=(dy, blur)` adds a
    soft drop shadow (rgba(0, 40, 90, .3), as the mockups' box-shadow) and
    pads the image by the returned `pad` on every side. Returns (img, pad)."""
    w, h = (max(1, round(v)) for v in size)
    radius = round(radius)
    pad = 0
    if shadow:
        dy, blur = shadow
        pad = int(blur * 2 + abs(dy)) + 1
    out = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    if shadow:
        m = Image.new("L", out.size, 0)
        m.paste(_mask((w, h), radius), (pad, pad + dy))
        m = m.filter(ImageFilter.GaussianBlur(blur))
        out = Image.alpha_composite(out, _flat(out.size, (0, 40, 90, 90), m))
    if fill is not None:
        layer = Image.new("RGBA", out.size, (0, 0, 0, 0))
        layer.paste(_flat((w, h), fill, _mask((w, h), radius)), (pad, pad))
        out = Image.alpha_composite(out, layer)
    if outline is not None and ring:
        layer = Image.new("RGBA", out.size, (0, 0, 0, 0))
        layer.paste(_flat((w, h), outline, _mask((w, h), radius, ring)),
                    (pad, pad))
        out = Image.alpha_composite(out, layer)
    return out, pad


def drop_shadow(img, box, radius, dy, blur, colour=(0, 40, 90), alpha=0.3):
    """Paint a soft shadow of the rounded `box` onto the RGB `img`, `dy`
    pixels down: what the frosted dock and panels cast on the art."""
    x0, y0, x1, y1 = (round(v) for v in box)
    m = int(blur * 3) + abs(dy) + 1
    ex0, ey0 = max(0, x0 - m), max(0, y0 - m)
    ex1, ey1 = min(img.width, x1 + m), min(img.height, y1 + m)
    if ex1 <= ex0 or ey1 <= ey0:
        return
    layer = Image.new("L", (ex1 - ex0, ey1 - ey0), 0)
    ImageDraw.Draw(layer).rounded_rectangle(
        (x0 - ex0, y0 - ey0 + dy, x1 - ex0 - 1, y1 - ey0 - 1 + dy),
        radius=radius, fill=round(255 * alpha))
    layer = layer.filter(ImageFilter.GaussianBlur(blur))
    img.paste(Image.new("RGB", layer.size, colour), (ex0, ey0), layer)


def _anchor(x, y, w, h, anchor):
    """The top-left corner of a `w` x `h` box placed at (x, y) by `anchor`."""
    if "e" in anchor:
        x -= w
    elif "w" not in anchor:
        x -= w // 2
    if "s" in anchor:
        y -= h
    elif "n" not in anchor:
        y -= h // 2
    return round(x), round(y)


# --- the hit map ------------------------------------------------------------------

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
        self._photos = {}
        _HitMap.of(canvas).widgets.append(self)

    @property
    def lit(self):
        return self.enabled and (self.focused or self.hovering)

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

    def _paint(self):
        raise NotImplementedError

    def _photo(self, key, build):
        """The PhotoImage for one look of this widget, made once."""
        if key not in self._photos:
            img, pad = build()
            self._photos[key] = (ImageTk.PhotoImage(img, master=self.canvas),
                                 pad)
        return self._photos[key]

    def destroy(self):
        self.canvas.delete(self.tag)
        _HitMap.of(self.canvas).remove(self)
        self._photos.clear()


# --- buttons ----------------------------------------------------------------------

class Button(_Widget):
    """A button in a `w` x `h` box at (x, y), placed by `anchor`.

    - "primary": filled with the accent, white text (the dock's main
      button, Apply); grey when disabled.
    - "secondary": an accent outline and accent text on the frost (the
      mockups' ghost pills: Close, "Choose another folder…").
    - "link": accent text only, underlined when lit ("Details ▴").

    `radius` defaults to a full pill (h / 2). `size` is the text's pixel
    size (default 0.43 h), `weight` "bold" or "heavy"."""

    KINDS = ("primary", "secondary", "link")

    def __init__(self, canvas, x, y, w, h, label, command, kind="primary",
                 *, size=None, weight="bold", radius=None, enabled=True,
                 anchor="nw"):
        if kind not in self.KINDS:
            raise ValueError(f"kind must be one of {self.KINDS}, not {kind!r}")
        super().__init__(canvas)
        self.kind, self.command, self.enabled = kind, command, enabled
        self.w, self.h = round(w), round(h)
        self.size = size if size is not None else max(8, round(h * 0.43))
        self.weight = weight
        self.radius = self.h / 2 if radius is None else radius
        x0, y0 = _anchor(x, y, self.w, self.h, anchor)
        self.box = (x0, y0, x0 + self.w, y0 + self.h)
        self.image_id = None
        if kind != "link":
            self.image_id = canvas.create_image(x0, y0, anchor="nw",
                                                tags=(self.tag,))
        self.text_id = canvas.create_text(
            x0 + self.w / 2, y0 + self.h / 2, text=label, anchor="center",
            font=font(self.size, weight), tags=(self.tag,))
        self.fill = None
        self._paint()

    def set_label(self, label):
        self.canvas.itemconfigure(self.text_id, text=label)

    @property
    def label(self):
        return self.canvas.itemcget(self.text_id, "text")

    def invoke(self):
        if self.enabled and self.command is not None:
            self.command()

    def _paint(self):
        size, r = (self.w, self.h), self.radius
        ring = max(1, round(self.h / 18))
        if self.kind == "primary":
            self.fill = (OFF if not self.enabled
                         else ACCENT_LIT if self.lit else ACCENT)
            shadow = (max(1, round(self.h * 0.07)), max(1, self.h * 0.12))
            key = (self.fill, self.enabled)
            photo, pad = self._photo(key, lambda: surface(
                size, r, fill=_rgba(self.fill),
                shadow=shadow if self.enabled else None))
            colour = WHITE
        elif self.kind == "secondary":
            self.fill = LINK if self.enabled else GREY
            lit = self.lit
            photo, pad = self._photo((self.fill, lit), lambda: surface(
                size, r, fill=TINT if lit else None,
                outline=_rgba(self.fill), ring=ring))
            colour = self.fill
        else:
            self.fill = LINK if self.enabled else GREY
            self.canvas.itemconfigure(
                self.text_id, fill=self.fill,
                font=font(self.size, self.weight, underline=self.lit))
            return
        x0, y0 = self.box[:2]
        self.canvas.itemconfigure(self.image_id, image=photo)
        self.canvas.coords(self.image_id, x0 - pad, y0 - pad)
        self.canvas.itemconfigure(self.text_id, fill=colour)


class Pill(_Widget):
    """One of the small rounded links at the top right (Options, Game
    files, About): white at 72 % over the art, navy when its panel is open
    (`active`). Its width comes from the text unless given."""

    def __init__(self, canvas, x, y, label, command, active=False, *,
                 size=13, width=None, height=None, anchor="nw"):
        super().__init__(canvas)
        self.command, self.active = command, active
        pad_x, pad_y = round(size * 1.09), round(size * 0.46)
        w = width if width is not None else (
            text_width(canvas, label, size) + 2 * pad_x)
        h = height if height is not None else (
            line_height(canvas, size) + 2 * pad_y)
        self.w, self.h = round(w), round(h)
        x0, y0 = _anchor(x, y, self.w, self.h, anchor)
        self.box = (x0, y0, x0 + self.w, y0 + self.h)
        self.image_id = canvas.create_image(x0, y0, anchor="nw",
                                            tags=(self.tag,))
        self.text_id = canvas.create_text(
            x0 + self.w / 2, y0 + self.h / 2, text=label, anchor="center",
            font=font(size, "bold"), tags=(self.tag,))
        self.fill = None
        self._paint()

    def set_active(self, on):
        self.active = on
        self._paint()

    def invoke(self):
        if self.enabled:
            self.command()

    def _paint(self):
        if self.active:
            self.fill = NAVY_LIT if self.lit else NAVY
            alpha, colour = 1.0, WHITE
        else:
            self.fill = PILL_LIT if self.lit else WHITE
            alpha = 0.95 if self.lit else PILL_ALPHA
            colour = (GREY if not self.enabled
                      else LINK if self.lit else NAVY)
        photo, _ = self._photo((self.fill, alpha), lambda: surface(
            (self.w, self.h), self.h / 2, fill=_rgba(self.fill, alpha)))
        self.canvas.itemconfigure(self.image_id, image=photo)
        self.canvas.itemconfigure(self.text_id, fill=colour)


class Area(_Widget):
    """An invisible clickable box (a first-start tile): the hand cursor
    and `command` when enabled. Widgets made after it inside the box (the
    tile's own buttons) win the click. Not meant for the keyboard's focus."""

    def __init__(self, canvas, box, command, enabled=True):
        super().__init__(canvas)
        self.command, self.enabled = command, enabled
        self.box = tuple(round(v) for v in box)
        self.fill = None

    def invoke(self):
        if self.enabled and self.command is not None:
            self.command()

    def _paint(self):
        pass


# --- rows in a panel ----------------------------------------------------------------

class TickBox(_Widget):
    """A rounded tick box and its label, bound to a BooleanVar. (x, y) is
    the box's left edge and the row's vertical middle; `width` makes the
    whole row the hit box (as a panel row), else it ends with the label."""

    def __init__(self, canvas, x, y, label, variable, size=14, *, width=None):
        super().__init__(canvas)
        self.var = variable
        b = self.b = max(8, round(size * 1.12))
        top = round(y - b / 2)
        self.image_id = canvas.create_image(x, top, anchor="nw",
                                            tags=(self.tag,))
        self.tick_id = canvas.create_line(
            x + b * 0.24, top + b * 0.52, x + b * 0.43, top + b * 0.72,
            x + b * 0.78, top + b * 0.3, fill=WHITE,
            width=max(2, round(b * 0.13)), capstyle="round",
            joinstyle="round", tags=(self.tag,))
        self.text_id = canvas.create_text(
            x + b + round(size * 0.72), y, text=label, anchor="w",
            font=font(size, "normal"), tags=(self.tag,))
        x1 = x + width if width is not None else canvas.bbox(self.text_id)[2]
        half = max(b, line_height(canvas, size, "normal")) / 2 + 2
        self.box = (x, round(y - half), x1, round(y + half))
        self._trace = variable.trace_add("write", lambda *_: self._paint())
        self._paint()

    def invoke(self):
        if self.enabled:
            self.var.set(not self.var.get())

    def _paint(self):
        on, b = bool(self.var.get()), self.b
        r = max(2, round(b * 0.22))
        if on:
            fill = (OFF if not self.enabled
                    else ACCENT_LIT if self.lit else ACCENT)
            key = ("on", fill)
            build = lambda: surface((b, b), r, fill=_rgba(fill))  # noqa: E731
        else:
            edge = GREY if not self.enabled else ACCENT if self.lit else "#9fb0c4"
            key = ("off", edge)
            build = lambda: surface((b, b), r, fill=_rgba(WHITE),  # noqa: E731
                                    outline=_rgba(edge),
                                    ring=max(1, round(b / 9)))
        photo, _ = self._photo(key, build)
        self.canvas.itemconfigure(self.image_id, image=photo)
        self.canvas.itemconfigure(self.tick_id,
                                  state="normal" if on else "hidden")
        self.canvas.itemconfigure(
            self.text_id, fill=(GREY if not self.enabled
                                else LINK if self.lit else INK))

    def destroy(self):
        try:
            self.var.trace_remove("write", self._trace)
        except tk.TclError:
            pass
        super().destroy()


class ActionRow(_Widget):
    """`label ............ hint ›`: a panel row that runs `command` (Game
    files' Repair, Uninstall, ...), drawn as the Options rows are. The label
    at x, the chevron right-aligned at x + width, an optional muted `hint`
    left of it; the whole row is the hit box."""

    def __init__(self, canvas, x, y, label, command, size=14, *, width=300,
                 hint="", enabled=True):
        super().__init__(canvas)
        self.command, self.enabled = command, enabled
        x1 = x + width
        self.text_id = canvas.create_text(
            x, y, text=label, anchor="w", font=font(size, "normal"),
            tags=(self.tag,))
        self.chevron_id = canvas.create_text(
            x1, y, text="›", anchor="e", font=font(size, "bold"),
            tags=(self.tag,))
        cx0 = canvas.bbox(self.chevron_id)[0]
        self.hint_id = canvas.create_text(
            cx0 - round(size * 0.56), y, text=hint, anchor="e",
            font=font(round(size * 0.93), "normal"), tags=(self.tag,))
        half = line_height(canvas, size, "normal") / 2 + 4
        self.box = (x, round(y - half), x1, round(y + half))
        self.fill = None
        self._paint()

    @property
    def label(self):
        return self.canvas.itemcget(self.text_id, "text")

    def invoke(self):
        if self.enabled and self.command is not None:
            self.command()

    def _paint(self):
        if not self.enabled:
            self.fill = chevron = hint = GREY
        else:
            self.fill = LINK if self.lit else INK
            chevron, hint = LINK, MUTED
        self.canvas.itemconfigure(self.text_id, fill=self.fill)
        self.canvas.itemconfigure(self.chevron_id, fill=chevron)
        self.canvas.itemconfigure(self.hint_id, fill=hint)


class Cycler(_Widget):
    """`label .......... ‹ value ›`: steps a StringVar through a list,
    wrapping. The label at x, the value group right-aligned at x + width,
    as the Options rows of mockup 4. A click left of the value's middle
    steps back; anywhere else, forward."""

    def __init__(self, canvas, x, y, label, variable, values, size=14, *,
                 width=300):
        super().__init__(canvas)
        self.var = variable
        self.values = list(values)
        self.x1 = x + width
        self.gap = round(size * 0.56)
        self.text_id = canvas.create_text(
            x, y, text=label, anchor="w", font=font(size, "normal"),
            tags=(self.tag,))
        self.left_id = canvas.create_text(
            0, y, text="‹", anchor="e", font=font(size, "bold"),
            tags=(self.tag,))
        self.value_id = canvas.create_text(
            0, y, text="", anchor="e", font=font(size, "bold"),
            tags=(self.tag,))
        self.right_id = canvas.create_text(
            self.x1, y, text="›", anchor="e", font=font(size, "bold"),
            tags=(self.tag,))
        self.vx = self.mid = self.x1
        half = line_height(canvas, size, "normal") / 2 + 4
        self.box = (x, round(y - half), self.x1, round(y + half))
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
        self.step(-1 if self.vx - 4 <= x < self.mid else +1)

    def _paint(self):
        c = self.canvas
        y = c.coords(self.text_id)[1]
        c.itemconfigure(self.value_id, text=self.var.get())
        rx0 = c.bbox(self.right_id)[0]
        c.coords(self.value_id, rx0 - self.gap, y)
        vx0, _, vx1, _ = c.bbox(self.value_id)
        c.coords(self.left_id, vx0 - self.gap, y)
        self.vx = c.bbox(self.left_id)[0]
        self.mid = (vx0 + vx1) / 2
        if not self.enabled:
            label = chevron = value = GREY
        else:
            label = LINK if self.lit else INK
            chevron, value = LINK, NAVY
        c.itemconfigure(self.text_id, fill=label)
        c.itemconfigure(self.left_id, fill=chevron)
        c.itemconfigure(self.right_id, fill=chevron)
        c.itemconfigure(self.value_id, fill=value)

    def destroy(self):
        try:
            self.var.trace_remove("write", self._trace)
        except tk.TclError:
            pass
        super().destroy()


# --- the progress bar and the status dot ---------------------------------------------

class Bar:
    """The dock's progress bar (mockup 3): a rounded pale-blue trough, the
    fill a sun-to-amber gradient; red after `set_failed(True)`."""

    def __init__(self, canvas, x, y, width, height):
        self.canvas = canvas
        self.tag = f"w{next(_ids)}"
        self.x, self.y = round(x), round(y)
        self.width, self.height = round(width), round(height)
        self.inner_width = self.width
        self.fraction = 0.0
        self.fill_width = 0
        self.colour = SUN
        self.failed = False
        self.moving = False          # the indeterminate mode, see start_moving
        self._job = None
        self._phase = 0
        self._segment = 0
        img, _ = surface((self.width, self.height), self.height / 2,
                         fill=_rgba(TRACK))
        self._track = ImageTk.PhotoImage(img, master=canvas)
        self._fill = None
        canvas.create_image(self.x, self.y, anchor="nw", image=self._track,
                            tags=(self.tag,))
        self.fill_id = canvas.create_image(self.x, self.y, anchor="nw",
                                           state="hidden", tags=(self.tag,))

    def set(self, i, n):
        self.stop_moving()
        self.fraction = 0.0 if n <= 0 else max(0.0, min(1.0, i / n))
        self._paint()

    # The indeterminate mode ("Starting Beach Life…": nobody knows how long):
    # one fill-coloured segment sliding to and fro along the trough. It runs
    # on Tk's `after` (never a thread) and ends with `stop_moving`, `set` or
    # `destroy`.
    MOVE_EVERY = 33              # ms between steps
    MOVE_STEPS = 60              # steps from one end to the other

    def start_moving(self):
        if self.moving:
            return
        h = self.height
        self._segment = max(h, round(self.width * 0.3))
        self._fill = ImageTk.PhotoImage(self._fill_image(self._segment),
                                        master=self.canvas)
        self.moving, self._phase = True, 0
        self.canvas.itemconfigure(self.fill_id, image=self._fill,
                                  state="normal")
        self._tick()

    def stop_moving(self):
        was, self.moving = self.moving, False
        if self._job is not None:
            try:
                self.canvas.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        if was:
            try:
                self.canvas.coords(self.fill_id, self.x, self.y)
                self.canvas.itemconfigure(self.fill_id, state="hidden")
            except tk.TclError:
                pass

    def _tick(self):
        """One step: the segment's place along a triangle wave."""
        self._job = None
        if not self.moving:
            return
        n = self.MOVE_STEPS
        k = self._phase % (2 * n)
        t = (k if k <= n else 2 * n - k) / n
        x = self.x + round((self.width - self._segment) * t)
        self.canvas.coords(self.fill_id, x, self.y)
        self._phase += 1
        try:
            self._job = self.canvas.after(self.MOVE_EVERY, self._tick)
        except tk.TclError:
            self.moving = False

    def _fill_image(self, shown):
        """The fill: `shown` wide, the sun-to-amber gradient (red when
        failed), a rounded end."""
        h = self.height
        mask = _mask((shown, h), h / 2)
        if self.failed:
            img = Image.new("RGBA", (shown, h), _rgba(RED))
        else:
            a, b = ImageColor.getrgb(SUN), ImageColor.getrgb(AMBER)
            # linear_gradient runs 0 (top) to 255; turned, 0 is the left
            ramp = Image.linear_gradient("L").rotate(90).resize((shown, h))
            img = Image.composite(Image.new("RGB", (shown, h), b),
                                  Image.new("RGB", (shown, h), a),
                                  ramp).convert("RGBA")
        img.putalpha(mask)
        return img

    def set_failed(self, on):
        self.failed = on
        self.colour = RED if on else SUN
        self._paint()

    def _paint(self):
        w = round(self.width * self.fraction)
        self.fill_width = w
        if w <= 0:
            self.canvas.itemconfigure(self.fill_id, state="hidden")
            return
        shown = max(w, self.height)    # a rounded end is never thinner than h
        img = self._fill_image(shown)
        self._fill = ImageTk.PhotoImage(img, master=self.canvas)
        self.canvas.itemconfigure(self.fill_id, image=self._fill,
                                  state="normal")

    def destroy(self):
        self.stop_moving()
        self.canvas.delete(self.tag)


class Dot:
    """The dock's round status light; `set` takes a name from DOTS or a
    colour."""

    def __init__(self, canvas, cx, cy, d, colour="grey"):
        self.canvas = canvas
        self.tag = f"w{next(_ids)}"
        self.d = max(4, round(d))
        self._photos = {}
        self.colour = None
        self.id = canvas.create_image(round(cx), round(cy), anchor="center",
                                      tags=(self.tag,))
        self.set(colour)

    def set(self, colour):
        self.colour = DOTS.get(colour, colour)
        if self.colour not in self._photos:
            img, _ = surface((self.d, self.d), self.d / 2,
                             fill=_rgba(self.colour))
            self._photos[self.colour] = ImageTk.PhotoImage(img,
                                                           master=self.canvas)
        self.canvas.itemconfigure(self.id, image=self._photos[self.colour])

    def destroy(self):
        self.canvas.delete(self.tag)
