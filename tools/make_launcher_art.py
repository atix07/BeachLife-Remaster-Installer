#!/usr/bin/env python3
"""Build the launcher's art, `assets/launcher/`, from the remaster's own art.

Run from the installer root:

    python tools/make_launcher_art.py            # rebuild assets/launcher
    python tools/make_launcher_art.py --check    # rebuild into a temporary
                                                 # folder, compare byte for byte

The sources live in the outer (private) repository, beside this one:

    ../website/assets/hero/sky.png          -> sky.jpg       2240x1260, q88
    ../website/assets/hero/woman.png        -> figure.png    96% of 1260 high
    ../website/assets/hero/simpleLogo.webp  -> logo.png      58% of 1260 high
                                            -> logomark.png  128x128
    ../modding/screens_1080p_final/loading_1..6.png
                                            -> loading_1..6.jpg, same size, q88

The layers are cut for a 2240x1260 scene (the launcher's 1120x630 window
body at 2x); `installer/gui_art.py` places them, at whatever size the window
is, by the fractions of mockups.html it shares with this tool. Why each
source was picked is in `assets/launcher/README.md`.

Without `../website` the tool skips (exit 0), and without `../modding` it
skips the loading screens: the committed files are what the installer repo
builds from, with no game and no website present.
"""
import argparse
import filecmp
import os
import sys
import tempfile
from pathlib import Path

from PIL import Image, __version__ as PILLOW_VERSION, features

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from installer import gui_art                                   # noqa: E402

OUT = ROOT / "assets" / "launcher"
WEBSITE = ROOT.parent / "website"
MODDING = ROOT.parent / "modding"

SCENE_W, SCENE_H = gui_art.LAUNCHER_ART_SIZE
QUALITY = 88
LOGOMARK = 128
LOADING = [f"loading_{i}" for i in range(1, 7)]

# The encoders the committed files were made with. `--check` compares bytes,
# and another zlib or libjpeg may encode the same pixels differently, so the
# test skips (and --check says why) when these differ.
BUILT_WITH = {"Pillow": "12.3.0", "zlib": "1.3.1.zlib-ng",
              "libjpeg_turbo": "3.1.4.1"}


def codecs() -> dict:
    return {"Pillow": PILLOW_VERSION, "zlib": features.version("zlib"),
            "libjpeg_turbo": features.version("libjpeg_turbo")}


def hero(website: Path) -> Path:
    return website / "assets" / "hero"


def screens(modding: Path) -> Path:
    return modding / "screens_1080p_final"


def _cut(path: Path) -> Image.Image:
    """An RGBA image cropped to the bounding box of its alpha."""
    with Image.open(path) as src:
        img = src.convert("RGBA")
    return img.crop(img.getchannel("A").getbbox())


def _to_height(img: Image.Image, height: int) -> Image.Image:
    return img.resize((round(img.width * height / img.height), height),
                      Image.LANCZOS)


def _jpeg(img: Image.Image, path: Path):
    img.convert("RGB").save(path, "JPEG", quality=QUALITY, optimize=True)


def _png(img: Image.Image, path: Path):
    img.save(path, "PNG", optimize=True)


def make_sky(src: Path) -> Image.Image:
    """Cropped to 16:9 around the centre, then scaled to the scene."""
    with Image.open(src) as im:
        img = im.convert("RGB")
    w, h = img.size
    if w * SCENE_H > h * SCENE_W:                       # too wide
        cw, ch = round(h * SCENE_W / SCENE_H), h
    else:
        cw, ch = w, round(w * SCENE_H / SCENE_W)
    x, y = (w - cw) // 2, (h - ch) // 2
    return img.crop((x, y, x + cw, y + ch)).resize((SCENE_W, SCENE_H),
                                                   Image.LANCZOS)


def make_logomark(src: Path) -> Image.Image:
    """The mark fitted into a transparent 128x128 square, centred."""
    mark = _cut(src)
    scale = LOGOMARK / max(mark.size)
    mark = mark.resize((max(1, round(mark.width * scale)),
                        max(1, round(mark.height * scale))), Image.LANCZOS)
    out = Image.new("RGBA", (LOGOMARK, LOGOMARK), (0, 0, 0, 0))
    out.paste(mark, ((LOGOMARK - mark.width) // 2,
                     (LOGOMARK - mark.height) // 2))
    return out


def build(out: Path, website: Path, modding: Path) -> list[str]:
    """Write every layer it has the sources for into `out`; the names."""
    out.mkdir(parents=True, exist_ok=True)
    h = hero(website)
    written = []

    _jpeg(make_sky(h / "sky.png"), out / "sky.jpg")
    written.append("sky.jpg")
    _png(_to_height(_cut(h / "woman.png"),
                    round(SCENE_H * gui_art.FIGURE_HEIGHT)), out / "figure.png")
    written.append("figure.png")
    _png(_to_height(_cut(h / "simpleLogo.webp"),
                    round(SCENE_H * gui_art.LOGO_HEIGHT)), out / "logo.png")
    written.append("logo.png")
    _png(make_logomark(h / "simpleLogo.webp"), out / "logomark.png")
    written.append("logomark.png")

    s = screens(modding)
    if s.is_dir():
        for name in LOADING:
            with Image.open(s / f"{name}.png") as im:
                _jpeg(im, out / f"{name}.jpg")
            written.append(f"{name}.jpg")
    else:
        print(f"  skip: {s} not found -- the loading screens are left as "
              f"they are")
    return written


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true",
                    help="rebuild into a temporary folder and compare with "
                         "--out byte for byte; write nothing")
    ap.add_argument("--website", type=Path, default=WEBSITE)
    ap.add_argument("--modding", type=Path, default=MODDING)
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args(argv)

    if not hero(a.website).is_dir():
        print(f"skip: {hero(a.website)} not found -- the launcher art needs "
              f"the outer repo's website/; the committed assets stand")
        return 0

    if not a.check:
        for name in build(a.out, a.website, a.modding):
            print(f"  {name:14} {os.path.getsize(a.out / name):>9,} bytes")
        return 0

    with tempfile.TemporaryDirectory() as tmp:
        names = build(Path(tmp), a.website, a.modding)
        stale = [n for n in names
                 if not (a.out / n).is_file()
                 or not filecmp.cmp(Path(tmp) / n, a.out / n, shallow=False)]
    if stale:
        print("stale: " + ", ".join(stale)
              + " -- run python tools/make_launcher_art.py")
        if codecs() != BUILT_WITH:
            print(f"  note: the files were built with {BUILT_WITH}; this "
                  f"Pillow is {codecs()}, which may encode differently")
        return 1
    print(f"up to date: {len(names)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
