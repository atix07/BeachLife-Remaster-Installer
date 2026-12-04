#!/usr/bin/env python
"""Scale the front-end corner buttons (back / play) and print their new rects.

`Button(x, y, 0, 0, SPRITE, ...)` uses **x2 = y2 = 0 as markers meaning "use the
sprite's own size"** (see docs/reference/front-end.md 4c), so these buttons cannot be resized from
the script at all -- the sprite IS the size. Growing them means rewriting the
sprite and then moving the anchor so the margin is preserved.

Three sprites, all 182x46 with three chunks (normal / mouse-over / pressed):

    UI3_fe_ss_back_e     ScenarioScreen, bottom-left
    UI3_fe_ss_letsgo_e   ScenarioScreen, bottom-right
    UI3_fe_ex_back_e     ExtrasScreen and CreditsScreen, bottom-left

All three are done together: they are the same visual element in the same screen
position, so scaling only one would be visibly inconsistent.

Resampling
----------
These are soft pill shapes with antialiased edges, so nearest-neighbour (what
scale_hud.py uses to keep palette indices byte-exact) would look ragged. They
are resampled with Lanczos on **premultiplied alpha** instead -- straight RGBA
resizing bleeds the colour of fully transparent pixels into the edge, because
index 0's palette entry is not the button colour.

`blsprite.py --import` then quantises onto the sprite's EXISTING palette and
sets index 0 wherever alpha < 128, so no new colours are introduced and the
transparent key is preserved.

Usage
-----
    python scripts/make_fe_buttons.py --check          # report sizes and rects only
    python scripts/make_fe_buttons.py                  # build at the default scale
    python scripts/make_fe_buttons.py --scale 1.5
    python scripts/make_fe_buttons.py --dry-run
"""

import argparse
import os
import sys

import blsprite

ORIG_DIR = os.path.join("modding", "fe_buttons", "orig")
NEW_DIR = os.path.join("modding", "fe_buttons", "new")

BACKUP_HDR = os.path.join("modding", "backup", "Sprites", "BLSprite.hdr")
BACKUP_DAT = os.path.join("modding", "backup", "Sprites", "BLSprite.dat")

SCREEN_W, SCREEN_H = 1920, 1080
MARGIN = 20                     # the shipped corner margin at 1080p

# sprite -> (corner, script line description)
BUTTONS = {
    "ui3_fe_ss_back_e":   ("bottom-left",  "ScenarioScreen back"),
    "ui3_fe_ss_letsgo_e": ("bottom-right", "ScenarioScreen play"),
    "ui3_fe_ex_back_e":   ("bottom-left",  "ExtrasScreen / CreditsScreen back"),
}


def _pil():
    try:
        from PIL import Image
    except ImportError:
        sys.exit("Pillow is required: pip install Pillow")
    return Image


def open_archive():
    """Prefer the pristine backup so re-running never compounds a scale."""
    if os.path.exists(BACKUP_HDR) and os.path.exists(BACKUP_DAT):
        return blsprite.Archive(BACKUP_HDR, BACKUP_DAT), True
    return blsprite.Archive(), False


def anchor(corner, w, h):
    x = MARGIN if corner.endswith("left") else SCREEN_W - MARGIN - w
    y = SCREEN_H - MARGIN - h
    return x, y


def resize_rgba(im, w, h, Image):
    """Lanczos on premultiplied alpha, then un-premultiply."""
    import numpy as np
    im = im.convert("RGBA")
    arr = np.asarray(im, dtype=float)
    al = arr[:, :, 3:4] / 255.0
    pm = np.concatenate([arr[:, :, :3] * al, arr[:, :, 3:4]], axis=2)
    pim = Image.fromarray(pm.round().clip(0, 255).astype("uint8"), "RGBA")
    pim = pim.resize((w, h), Image.LANCZOS)
    out = np.asarray(pim, dtype=float)
    oa = out[:, :, 3:4] / 255.0
    rgb = np.divide(out[:, :, :3], oa, out=np.zeros_like(out[:, :, :3]),
                    where=oa > 0.003)
    fin = np.concatenate([rgb, out[:, :, 3:4]], axis=2)
    return Image.fromarray(fin.round().clip(0, 255).astype("uint8"), "RGBA")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scale", type=float, default=1.3,
                    help="size multiplier (default 1.3)")
    ap.add_argument("--check", action="store_true",
                    help="report current sizes and the resulting rects only")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--lang", default="e", choices=list("efgips"),
                    help="language letter of the button variants to scale "
                         "(default e). Every language's buttons are the same "
                         "size, so the anchors are identical")
    a = ap.parse_args()

    if not os.path.exists(blsprite.HDR):
        sys.exit(f"run from the game root; {blsprite.HDR} not found")
    Image = _pil()
    ar, from_backup = open_archive()
    print(f"archive: {'pristine backup' if from_backup else 'LIVE (no backup)'}")

    # Live regression test of the anchor rule: at scale 1.0 it must reproduce
    # the positions MainMenu.pis shipped with. Same idea as align_menu.py
    # re-deriving ExtrasScreen's untouched buttons.
    SHIPPED = {"ui3_fe_ss_back_e": (20, 1014),
               "ui3_fe_ss_letsgo_e": (1718, 1014),
               "ui3_fe_ex_back_e": (20, 1014)}
    bad = []
    for name, (corner, _) in BUTTONS.items():
        sp = ar.find(name)
        st = sp.streams[0]
        if anchor(corner, st.width, st.height) != SHIPPED[name]:
            bad.append(f"{name}: rule gives {anchor(corner, st.width, st.height)}, "
                       f"shipped {SHIPPED[name]}")
    if bad:
        print("ANCHOR CHECK FAILED:")
        for b in bad:
            print("  " + b)
        return 1
    print(f"anchor check: all {len(SHIPPED)} shipped positions re-derived exactly "
          f"({MARGIN}px margin at {SCREEN_W}x{SCREEN_H})\n")

    plan = []
    for name, (corner, desc) in BUTTONS.items():
        name = name[:-1] + a.lang          # the regression test above stays _e
        sp = ar.find(name)
        if sp is None:
            sys.exit(f"{name}: not in the archive")
        st = sp.streams[0]
        nw = int(round(st.width * a.scale))
        nh = int(round(st.height * a.scale))
        ox, oy = anchor(corner, st.width, st.height)
        x, y = anchor(corner, nw, nh)
        print(f"  {name:22} {st.width}x{st.height} -> {nw}x{nh}   "
              f"({ox},{oy}) -> ({x},{y})   {desc}")
        plan.append((sp, st, nw, nh, x, y))

    print(f"\nscript rects (Button x2/y2 stay 0 -- the sprite is the size):")
    for (sp, st, nw, nh, x, y) in plan:
        print(f"  Button({x}, {y}, 0, 0, {st.name}, ...)")

    if a.check:
        return 0

    os.makedirs(ORIG_DIR, exist_ok=True)
    if not a.dry_run:
        os.makedirs(NEW_DIR, exist_ok=True)

    print()
    for sp, st, nw, nh, x, y in plan:
        pal = sp.palette
        for c, f, px in ar.frames(st):
            im = Image.new("P", (st.width, st.height))
            im.putpalette(pal)
            im.frombytes(px)
            im.info["transparency"] = 0
            fn = blsprite.frame_png_name(sp, st, c, f)
            if not a.dry_run:
                im.save(os.path.join(ORIG_DIR, fn), transparency=0)
            big = resize_rgba(im, nw, nh, Image)
            if not a.dry_run:
                big.save(os.path.join(NEW_DIR, fn))
        print(f"  {st.name:22} {st.width}x{st.height} -> {nw}x{nh}  "
              f"({st.chunks} chunk(s))")

    if a.dry_run:
        print("\n(dry run - nothing written)")
        return 0

    print(f"\nWrote {NEW_DIR} (pristine copies in {ORIG_DIR})")
    print("\nNext:")
    for sp, st, nw, nh, x, y in plan:
        print(f"  python scripts/blsprite.py --import {sp.name} --indir {NEW_DIR} --resize")
    print("\nthen move the Button anchors in MainMenu.ble to the rects above.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
