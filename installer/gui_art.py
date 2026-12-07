"""The installer's backdrops: the remaster's own 1080p screens, scaled.

The art is the payload's `screens/*.tga`, the same files the install imports
into the game, so the installer looks like the menus the player is about to
get. Every load falls back to a sea-blue gradient when a file is missing or
will not decode: a cosmetic file must never stop the window opening.

The launcher's art is layered instead (`assets/launcher/`, built by
`tools/make_launcher_art.py` from the website's hero layers): a sky, the
figure on the right and the big logo on the left, composited here at any
size by `scene`. `frosted` cuts the white frosted dock, pills and panels out
of it, once per screen change. The same gradient rule holds throughout.
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from installer import cli

SCREEN_SIZE = (1120, 630)
MAIN = "mainmenu"
DONE = "FrontScreen"
LOADING = [f"loading_{i}" for i in range(1, 7)]

TOP = (0x4A, 0x8A, 0xCE)
BOTTOM = (0x0B, 0x3F, 0x6B)
ABYSS = (0x04, 0x1D, 0x33)

_cache: dict = {}


def art_dirs() -> list[Path]:
    """Where the screens may be, in search order: the payload (frozen or
    built), then the source tree's committed assets."""
    return [cli.default_payload_dir() / "screens",
            Path(__file__).resolve().parents[1] / "assets" / "screens"]


def gradient(size) -> Image.Image:
    w, h = size
    column = Image.new("RGB", (1, h))
    for y in range(h):
        t = y / max(h - 1, 1)
        column.putpixel((0, y), tuple(
            round(a + (b - a) * t) for a, b in zip(TOP, BOTTOM)))
    return column.resize((w, h), Image.NEAREST)


def load(name: str, size=SCREEN_SIZE, dirs=None) -> Image.Image:
    """`<name>.tga` scaled to `size`, RGB; the gradient if it cannot be had."""
    dirs = list(art_dirs() if dirs is None else dirs)
    key = (name, tuple(size), tuple(str(d) for d in dirs))
    if key not in _cache:
        img = None
        for d in dirs:
            path = Path(d) / f"{name}.tga"
            if not path.is_file():
                continue
            try:
                with Image.open(path) as src:
                    img = src.convert("RGB").resize(tuple(size), Image.LANCZOS)
                break
            except Exception:                          # noqa: BLE001
                continue
        _cache[key] = img if img is not None else gradient(size)
    return _cache[key]


def dimmed(img: Image.Image, amount: float) -> Image.Image:
    """Blend toward the deep-sea colour; 0 leaves it, 1 is flat abyss."""
    return Image.blend(img, Image.new("RGB", img.size, ABYSS), amount)


# --- the launcher ----------------------------------------------------------

# The size the launcher layers are cut for: the window body (1120x630, the
# mockups' 1120x660 less the title bar) at 2x, so a high-DPI window still
# downscales. Placement follows mockups.html, as fractions of the body:
# `.big-logo { left: 9%; top: 9%; height: 58% }` and
# `.woman { right: 7%; bottom: 0; height: 96% }`.
LAUNCHER_ART_SIZE = (2240, 1260)
LOGO_LEFT, LOGO_TOP, LOGO_HEIGHT = 0.09, 0.09, 0.58
FIGURE_RIGHT, FIGURE_HEIGHT = 0.07, 0.96

LAYERS = {"sky": "sky.jpg", "figure": "figure.png", "logo": "logo.png",
          "logomark": "logomark.png"}
LOGOS = ("big", "none")


def launcher_dirs() -> list[Path]:
    """Where the launcher art may be: the payload, then the source tree."""
    return [cli.default_payload_dir() / "launcher",
            Path(__file__).resolve().parents[1] / "assets" / "launcher"]


def _open_first(filename: str, dirs) -> Image.Image | None:
    """The first copy of `filename` in `dirs` that decodes, unscaled."""
    for d in dirs:
        path = Path(d) / filename
        if not path.is_file():
            continue
        try:
            with Image.open(path) as src:
                src.load()
                return src.copy()
        except Exception:                              # noqa: BLE001
            continue
    return None


def _source(filename: str, dirs) -> Image.Image | None:
    dirs = list(launcher_dirs() if dirs is None else dirs)
    key = ("source", filename, tuple(str(d) for d in dirs))
    if key not in _cache:
        _cache[key] = _open_first(filename, dirs)
    return _cache[key]


def layer(name: str, size, dirs=None) -> Image.Image | None:
    """Launcher layer `name` (sky, figure, logo, logomark) as RGBA at `size`,
    or None when it cannot be had."""
    size = tuple(size)
    key = ("layer", name, size,
           tuple(str(d) for d in (launcher_dirs() if dirs is None else dirs)))
    if key not in _cache:
        src = _source(LAYERS[name], dirs)
        _cache[key] = (None if src is None else
                       src.convert("RGBA").resize(size, Image.LANCZOS))
    return _cache[key]


def _paste_scaled(base: Image.Image, name: str, height: int, place, dirs):
    """Layer `name` scaled to `height`, keeping its shape; `place(w)` gives
    its top-left corner from its scaled width."""
    src = _source(LAYERS[name], dirs)
    if src is None or height < 1:
        return
    width = max(1, round(src.width * height / src.height))
    img = layer(name, (width, height), dirs)
    base.paste(img, place(width), img)


def scene(size, logo: str, dirs=None) -> Image.Image:
    """The sky, the figure and (`logo="big"`) the logo, composited at `size`,
    RGB. `logo="none"` leaves the logo out for the screens where a chip
    stands in for it. The gradient when the sky cannot be had."""
    if logo not in LOGOS:
        raise ValueError(f"logo must be one of {LOGOS}, not {logo!r}")
    size = tuple(size)
    w, h = size
    key = ("scene", size, logo,
           tuple(str(d) for d in (launcher_dirs() if dirs is None else dirs)))
    if key not in _cache:
        sky = _source(LAYERS["sky"], dirs)
        if sky is None:
            _cache[key] = gradient(size)
            return _cache[key]
        base = ImageOps.fit(sky.convert("RGB"), size, Image.LANCZOS)
        if logo == "big":
            _paste_scaled(base, "logo", round(h * LOGO_HEIGHT),
                          lambda lw: (round(w * LOGO_LEFT), round(h * LOGO_TOP)),
                          dirs)
        fh = round(h * FIGURE_HEIGHT)
        _paste_scaled(base, "figure", fh,
                      lambda fw: (w - round(w * FIGURE_RIGHT) - fw, h - fh), dirs)
        _cache[key] = base
    return _cache[key]


def _rounded_mask(size, radius: int) -> Image.Image:
    """An L mask, opaque inside a rectangle with corners of `radius`,
    antialiased by drawing at 4x and box-reducing."""
    w, h = size
    k = 4
    big = Image.new("L", (w * k, h * k), 0)
    ImageDraw.Draw(big).rounded_rectangle(
        (0, 0, w * k - 1, h * k - 1), radius=max(0, radius) * k, fill=255)
    return big.reduce(k)


def frosted(img: Image.Image, box, radius: int, *, blur=14,
            white=0.62) -> Image.Image:
    """The crop of `img` in `box`, blurred by `blur`, blended toward white by
    `white`, with corners of `radius` rounded to transparent. RGBA.

    The blur reads `img` beyond the box (where there is any), so the panel's
    edge shows what is really behind it instead of darkening."""
    x0, y0, x1, y1 = (round(v) for v in box)
    margin = int(blur * 3) + 1
    ex0, ey0 = max(0, x0 - margin), max(0, y0 - margin)
    ex1, ey1 = min(img.width, x1 + margin), min(img.height, y1 + margin)
    region = img.convert("RGB").crop((ex0, ey0, ex1, ey1))
    if blur > 0:
        region = region.filter(ImageFilter.GaussianBlur(blur))
    region = region.crop((x0 - ex0, y0 - ey0, x1 - ex0, y1 - ey0))
    if white > 0:
        region = Image.blend(region, Image.new("RGB", region.size,
                                               (255, 255, 255)), white)
    out = region.convert("RGBA")
    out.putalpha(_rounded_mask(out.size, radius))
    return out


ICONS = ("folder", "disc")


def icon(name: str, size: int) -> Image.Image:
    """The first-start tiles' icons (mockups 1 and 2 use the folder and disc
    emoji, which Tk cannot draw in colour): an amber folder or a pale
    lavender disc, RGBA, `size` square, drawn at 4x and reduced."""
    if name not in ICONS:
        raise ValueError(f"icon must be one of {ICONS}, not {name!r}")
    size = max(4, int(size))
    key = ("icon", name, size)
    if key in _cache:
        return _cache[key]
    k = 4
    s = size * k
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def box(x0, y0, x1, y1):
        return (round(x0 * s), round(y0 * s), round(x1 * s), round(y1 * s))

    if name == "folder":
        r = round(0.07 * s)
        # the back, with its tab, darker; the front flap lighter, a gradient
        d.rounded_rectangle(box(0.04, 0.14, 0.44, 0.34), radius=r,
                            fill=(232, 160, 48, 255))
        d.rounded_rectangle(box(0.04, 0.22, 0.96, 0.86), radius=r,
                            fill=(232, 160, 48, 255))
        front = Image.new("L", (s, s), 0)
        ImageDraw.Draw(front).rounded_rectangle(box(0.04, 0.33, 0.96, 0.88),
                                                radius=r, fill=255)
        top, bottom = (255, 214, 102), (250, 186, 58)
        ramp = Image.linear_gradient("L").resize((s, s))
        flap = Image.composite(Image.new("RGB", (s, s), bottom),
                               Image.new("RGB", (s, s), top), ramp)
        img.paste(flap, (0, 0), front)
    else:
        d.ellipse(box(0.05, 0.05, 0.95, 0.95), fill=(214, 204, 236, 255),
                  outline=(176, 162, 210, 255), width=max(1, round(0.025 * s)))
        # two pale sheens across the surface, as the emoji's light
        sheen = Image.new("L", (s, s), 0)
        sd = ImageDraw.Draw(sheen)
        sd.pieslice(box(0.07, 0.07, 0.93, 0.93), 200, 250, fill=150)
        sd.pieslice(box(0.07, 0.07, 0.93, 0.93), 20, 70, fill=110)
        img.paste(Image.new("RGB", (s, s), (250, 248, 255)), (0, 0), sheen)
        d.ellipse(box(0.33, 0.33, 0.67, 0.67), fill=(196, 184, 226, 255))
        d.ellipse(box(0.40, 0.40, 0.60, 0.60), fill=(150, 136, 190, 255))
        d.ellipse(box(0.43, 0.43, 0.57, 0.57), fill=(255, 255, 255, 255))
    _cache[key] = img.reduce(k)
    return _cache[key]


def loading_scene(k: int, size, dirs=None, tga_dirs=None) -> Image.Image:
    """Installing backdrop `k` (0-5) at `size`, RGB: the full-colour
    `loading_<k+1>.jpg` from the launcher art, else the payload's 256-colour
    `loading_<k+1>.tga` (`load`), else the gradient."""
    size = tuple(size)
    filename = f"loading_{k + 1}.jpg"
    key = ("loading", k, size,
           tuple(str(d) for d in (launcher_dirs() if dirs is None else dirs)))
    if key not in _cache:
        src = _source(filename, dirs)
        _cache[key] = (None if src is None else
                       src.convert("RGB").resize(size, Image.LANCZOS))
    if _cache[key] is not None:
        return _cache[key]
    return load(LOADING[k], size, dirs=tga_dirs)
