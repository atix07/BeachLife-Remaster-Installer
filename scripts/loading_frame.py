#!/usr/bin/env python3
"""
Paint the progress-bar trough onto the loading screens.

    python scripts/loading_frame.py --check
    python scripts/loading_frame.py                 # paint it (idempotent)
    python scripts/loading_frame.py --dry-run

Operates on every loading_*.png in modding/screens_1080p_import/, which is what
screens_tool.py --import reads. The usual order is

    python scripts/screens_tool.py --normalise      # final art -> 1920x1080 import art
    python scripts/loading_frame.py                 # paint the trough
    python scripts/screens_tool.py --import --dir modding/screens_1080p_import

--------------------------------------------------------------------------
NOTHING IN THE EXE DRAWS THE TROUGH. This was checked, because it is the
natural thing to assume once the bar itself moves correctly:

  * DrawProgressBar (0x0040C2B0, see docs/reference/loading-screens.md) only FILLS
    `n` columns x `barH` rows with a per-column gradient. There is no outline
    anywhere in it, and the function ends at 0x0040C41F.
  * FillRect (0x0040C0F0) has 26 callers and its thin wrapper 0x0040C240 has
    three more (0x0047BFD1, 0x0047BFEE, 0x004A49E7). None is on the loading
    path.

So the box around the bar is art, and this script is the only thing that
produces it. Delete the call and you get a bare gradient bar over the water.

The geometry is imported from patch_beachlife.py rather than repeated here, so
the frame cannot drift from the rect the patched exe actually draws into.
Change LOADBAR_BAR_W / _H / _BOTTOM_GAP there and re-run this.

Style, measured from the original art rather than invented: a 2px stroke of
(250,253,255) with ONE soft blend pixel on the inner side.

HISTORY. This script used to also erase a frame at (44,545)-(754,576) -- the
one an earlier pass painted around the bar while it was still stuck at its
800x600 position. That migration is done and the source art no longer contains
it, so the erase step is gone. `git`-less project: the pre-migration PNGs are
in modding/backup/screens_1080p_import/.
"""

import argparse
import glob
import os
import re
import sys

import numpy as np
from PIL import Image

import patch_beachlife as P

SRC_DIR = os.path.join("modding", "screens_1080p_import")
CANVAS = (1920, 1080)

STROKE_RGB = (250, 253, 255)
SOFT_MIX = 0.40                     # measured: (208-180) / (250-180)

FRAME_MARGIN = 3                    # clear pixels between bar and frame interior
FRAME_STROKE = 2
FRAME_SOFT = 1


def screens():
    """Every loading screen PNG in the import dir, in numeric order."""
    found = []
    for p in glob.glob(os.path.join(SRC_DIR, "loading_*.png")):
        m = re.fullmatch(r"loading_(\d+)", os.path.splitext(os.path.basename(p))[0])
        if m:
            found.append((int(m.group(1)), p))
    return [p for _, p in sorted(found)]


def frame_rect():
    """Outer rect of the trough that matches the patched bar, on CANVAS."""
    w, h = CANVAS
    bx0 = (w - P.LOADBAR_BAR_W) // 2
    by0 = h - P.LOADBAR_BOTTOM_GAP - P.LOADBAR_BAR_H
    pad = FRAME_MARGIN + FRAME_SOFT + FRAME_STROKE
    return (bx0 - pad, by0 - pad,
            bx0 + P.LOADBAR_BAR_W - 1 + pad, by0 + P.LOADBAR_BAR_H - 1 + pad)


def edge_match(a, rect, stroke):
    """Fraction of each edge's stroke pixels that are already the frame colour."""
    x0, y0, x1, y1 = rect
    ix, iy = 20, 8                          # inset past the corners
    lo, hi = np.array(STROKE_RGB) - 12, np.array(STROKE_RGB) + 12
    report = {}
    for name, px in (
            ("top", a[y0:y0 + stroke, x0 + ix:x1 - ix]),
            ("bottom", a[y1 - stroke + 1:y1 + 1, x0 + ix:x1 - ix]),
            ("left", a[y0 + iy:y1 - iy, x0:x0 + stroke]),
            ("right", a[y0 + iy:y1 - iy, x1 - stroke + 1:x1 + 1])):
        assert px.size, f"{name} sample window is empty"
        report[name] = float(np.all((px >= lo) & (px <= hi), axis=2).mean())
    return report


def draw_frame(a, rect):
    """2px stroke with a 1px soft inner edge, matching the original art style."""
    x0, y0, x1, y1 = rect
    col = np.array(STROKE_RGB, dtype=float)
    s = FRAME_STROKE

    def blend(ys, xs):
        a[ys, xs] = np.round(a[ys, xs] * (1 - SOFT_MIX) + col * SOFT_MIX)

    # soft inner edge first, so the hard stroke overwrites none of it
    for i in range(FRAME_SOFT):
        blend(slice(y0 + s + i, y0 + s + i + 1), slice(x0 + s, x1 - s + 1))
        blend(slice(y1 - s - i, y1 - s - i + 1), slice(x0 + s, x1 - s + 1))
        blend(slice(y0 + s, y1 - s + 1), slice(x0 + s + i, x0 + s + i + 1))
        blend(slice(y0 + s, y1 - s + 1), slice(x1 - s - i, x1 - s - i + 1))

    a[y0:y0 + s, x0:x1 + 1] = col
    a[y1 - s + 1:y1 + 1, x0:x1 + 1] = col
    a[y0:y1 + 1, x0:x0 + s] = col
    a[y0:y1 + 1, x1 - s + 1:x1 + 1] = col


def describe():
    rect = frame_rect()
    w, h = CANVAS
    bx0 = (w - P.LOADBAR_BAR_W) // 2
    by0 = h - P.LOADBAR_BOTTOM_GAP - P.LOADBAR_BAR_H
    print(f"trough outer rect {rect} on {w}x{h}")
    print(f"  bar {P.LOADBAR_BAR_W}x{P.LOADBAR_BAR_H} at ({bx0},{by0}) sits "
          f"inside it with a {FRAME_MARGIN}px margin")
    return rect


def cmd_check():
    rect = describe()
    found = screens()
    if not found:
        print(f"no loading_*.png in {SRC_DIR}")
        return False
    ok = True
    for path in found:
        im = Image.open(path).convert("RGB")
        name = os.path.basename(path)
        if im.size != CANVAS:
            print(f"{name}: size is {im.size}, expected {CANVAS} "
                  f"-- run screens_tool.py --normalise first")
            ok = False
            continue
        r = edge_match(np.array(im), rect, FRAME_STROKE)
        edges = "  ".join(f"{k} {v:.0%}" for k, v in r.items())
        state = "trough painted" if min(r.values()) > 0.9 else "NOT painted"
        print(f"{name}: {im.size}  {state}   [{edges}]")
    return ok


def cmd_paint(dry_run):
    rect = describe()
    found = screens()
    if not found:
        print(f"no loading_*.png in {SRC_DIR}")
        return False

    x0, y0, x1, y1 = rect
    if not (0 <= x0 and 0 <= y0 and x1 < CANVAS[0] and y1 < CANVAS[1]):
        print(f"  trough {rect} does not fit {CANVAS}")
        return False

    # Load and size-check everything before writing anything.
    loaded = []
    for path in found:
        im = Image.open(path).convert("RGB")
        if im.size != CANVAS:
            print(f"  {os.path.basename(path)}: size is {im.size}, expected "
                  f"{CANVAS} -- run screens_tool.py --normalise first")
            return False
        loaded.append((path, np.array(im)))

    for path, a in loaded:
        name = os.path.basename(path)
        before = min(edge_match(a, rect, FRAME_STROKE).values())
        if before > 0.9:
            print(f"  {name}: already painted, unchanged")
            continue
        draw_frame(a, rect)
        if dry_run:
            print(f"  would paint {name}")
            continue
        Image.fromarray(a).save(path)
        print(f"  painted {name}")

    if dry_run:
        print("\n(dry run - nothing written)")
    else:
        print("\nNext:")
        print("  python scripts/screens_tool.py --import --dir modding/screens_1080p_import")
    return True


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true",
                    help="report the target rect and each screen's state")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.check:
        return 0 if cmd_check() else 1
    return 0 if cmd_paint(a.dry_run) else 1


if __name__ == "__main__":
    sys.exit(main())
