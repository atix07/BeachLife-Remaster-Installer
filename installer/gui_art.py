"""The installer's backdrops: the remaster's own 1080p screens, scaled.

The art is the payload's `screens/*.tga`, the same files the install imports
into the game, so the installer looks like the menus the player is about to
get. Every load falls back to a sea-blue gradient when a file is missing or
will not decode: a cosmetic file must never stop the window opening.
"""
from pathlib import Path

from PIL import Image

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
