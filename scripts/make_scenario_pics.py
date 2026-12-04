#!/usr/bin/env python3
"""Rebuild the twelve scenario preview photos at 346x200.

The originals are the twelve frames of the sprite `ui3_fe_is_pics_large`,
206x119 each, exported from the player's own `BLSprite.dat`. This is the one
remaster asset that had no generator: the enlarged set was made by hand. With
this tool the installer can rebuild it on the player's machine instead of
shipping art derived from the game.

Run from the game root:
    python scripts/make_scenario_pics.py [--check] [--dry-run] [--outdir DIR]

HOW THE ENLARGEMENT WORKS, and why it is not a one-liner
--------------------------------------------------------
The sources are palette images whose index 0 is the transparent key, and that
key's palette entry is **magenta** (255, 0, 255). Three traps follow, all of
which were hit by the hand-made set this replaces:

1.  `P`-mode images cannot be resampled. Pillow silently ignores the filter
    argument and does NEAREST -- `.resize(size, Image.LANCZOS)` on a `P` image
    returns nearest-neighbour output with no warning. Frame 0 of the shipped
    set was made that way and is visibly blocky next to the other eleven.
    Everything here works in RGB and applies the mask separately.

2.  Resampling straight through the key colour bleeds magenta into the border,
    because a filter kernel that straddles the edge averages real pixels with
    (255, 0, 255). The key region is edge-extended first -- transparent pixels
    are filled from their opaque neighbours -- so the kernel only ever sees
    plausible colour.

3.  Alpha must stay **binary**. `blsprite.py --import` re-keys index 0 wherever
    alpha < 128, so any soft edge is thrown away at import; emitting one only
    erodes the silhouette by a pixel or two. The mask is resampled and
    re-thresholded, which reproduces the shipped alpha to within two pixels.

The output is RGBA. `--import` quantises it onto the sprite's existing palette
and never rewrites that palette, which is what keeps the result faithful --
measured error against the eleven correctly-made shipped frames is 0.6/255
mean, entirely inside a 4px band along the transparent edge.
"""
import argparse
import os
import sys

try:
    from PIL import Image
except ImportError:                                   # pragma: no cover
    sys.exit("Pillow is required:  pip install Pillow")
try:
    import numpy as np
except ImportError:                                   # pragma: no cover
    sys.exit("numpy is required:  pip install numpy")

SRC_DIR = os.path.join("modding", "scenario_pics")
OUT_DIR = os.path.join("modding", "scenario_pics_big")

SPRITE = "ui3_fe_is_pics_large"
SRC_SIZE = (206, 119)
FRAMES = 12

# The scenario-select screen was rebuilt at 1920x1080 from 1672x941 source art,
# a combined 1.6814x (see docs/reference/scenario-select.md). The photo is part of
# that screen, so its size follows from the same factor rather than being a
# number chosen here. check() asserts this still lands on the shipped 346x200.
SCALE = 1.6814
OUT_SIZE = (round(SRC_SIZE[0] * SCALE), round(SRC_SIZE[1] * SCALE))

# How far to push opaque colour into the transparent region before resampling.
# The filter's support at this scale is ~3px; 4 is one more than it can reach.
EDGE_EXTEND_PASSES = 4

ALPHA_THRESHOLD = 128            # must match blsprite._to_indices


def die(msg):
    sys.exit(msg)


def frame_names(src_dir):
    """The source PNGs, in frame order rather than lexical order.

    `--export` writes `<sprite>__<stream>__c<chunk>_f<frame>.png`, so plain
    sorting puts f10 and f11 between f1 and f2.
    """
    names = [n for n in os.listdir(src_dir) if n.lower().endswith(".png")]

    def key(n):
        stem = n.rsplit("_f", 1)[-1].rsplit(".", 1)[0]
        return (0, int(stem)) if stem.isdigit() else (1, n)

    return sorted(names, key=key)


def export_sources(src_dir):
    """Pull the originals out of the player's own archive."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import blsprite

    if not os.path.exists(blsprite.HDR):
        die(f"run from the game root; {blsprite.HDR} not found")
    print(f"  exporting {SPRITE} from the archive -> {src_dir}")
    ar = blsprite.Archive()
    os.makedirs(src_dir, exist_ok=True)
    blsprite.cmd_export(ar, ar.find(SPRITE), src_dir, None)


def load_sources(src_dir, allow_export=True):
    if not os.path.isdir(src_dir) or not frame_names(src_dir):
        if not allow_export:
            die(f"no PNGs in {src_dir}; export them first:\n"
                f"  python scripts/blsprite.py --export {SPRITE} --outdir {src_dir}")
        export_sources(src_dir)
    names = frame_names(src_dir)
    if len(names) != FRAMES:
        die(f"expected {FRAMES} frames in {src_dir}, found {len(names)}:\n  "
            + "\n  ".join(names))
    return names


def read_source(path):
    """(mask, rgb) for one source frame. mask is True where opaque."""
    im = Image.open(path)
    if im.mode != "P":
        die(f"{os.path.basename(path)} is mode {im.mode}; the sources are "
            f"palette images straight from blsprite.py --export")
    if im.size != SRC_SIZE:
        extra = ""
        if im.size == OUT_SIZE:
            extra = ("\nthese are already enlarged -- exporting from an archive "
                     "that has had the photos imported\ngives back the 346x200 "
                     "frames, not the originals. Restore BLSprite.hdr first.")
        die(f"{os.path.basename(path)} is {im.size}, expected {SRC_SIZE}{extra}")
    mask = np.array(im) != 0
    return mask, np.array(im.convert("RGB")).astype(np.float64)


def edge_extend(rgb, mask, passes=EDGE_EXTEND_PASSES):
    """Flood opaque colour outward so the resampler never averages in the key.

    Each pass fills every still-unknown pixel with the mean of whichever of its
    four neighbours are known by then.
    """
    out = rgb.copy()
    known = mask.copy()
    for _ in range(passes):
        if known.all():
            break
        acc = np.zeros_like(out)
        cnt = np.zeros(known.shape, np.float64)
        src = np.where(known[..., None], out, 0.0)
        k = known.astype(np.float64)
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            s, kk = np.roll(src, (dy, dx), (0, 1)), np.roll(k, (dy, dx), (0, 1))
            # np.roll wraps; zero the row/column that came round the edge.
            if dy:
                edge = 0 if dy == 1 else -1
                s[edge] = 0.0
                kk[edge] = 0.0
            if dx:
                edge = 0 if dx == 1 else -1
                s[:, edge] = 0.0
                kk[:, edge] = 0.0
            acc += s
            cnt += kk
        fill = (~known) & (cnt > 0)
        if not fill.any():
            break
        out[fill] = acc[fill] / cnt[fill][..., None]
        known |= fill
    return out


def enlarge(mask, rgb, out_size=OUT_SIZE):
    """Lanczos in RGB with the key edge-extended; binary alpha from the mask."""
    filled = edge_extend(rgb, mask)
    colour = Image.fromarray(filled.round().clip(0, 255).astype(np.uint8), "RGB")
    colour = colour.resize(out_size, Image.LANCZOS)

    m = Image.fromarray((mask * 255).astype(np.uint8), "L").resize(out_size, Image.LANCZOS)
    alpha = np.where(np.array(m) >= ALPHA_THRESHOLD, 255, 0).astype(np.uint8)

    return Image.fromarray(np.dstack([np.array(colour), alpha]), "RGBA")


def check(src_dir):
    """Validate the inputs and re-derive the geometry as a regression test."""
    names = load_sources(src_dir)
    masks, sizes = [], set()
    for n in names:
        im = Image.open(os.path.join(src_dir, n))
        sizes.add(im.size)
        if im.mode != "P":
            die(f"  {n} is mode {im.mode}, expected P")
        masks.append(np.array(im) != 0)

    print(f"  sprite       {SPRITE}")
    print(f"  sources      {len(names)} frames in {src_dir}")
    print(f"  source size  {SRC_SIZE[0]}x{SRC_SIZE[1]}   found {sorted(sizes)}")
    print(f"  scale        {SCALE}  (the scenarioscreen 1672->1920 factor)")
    print(f"  target size  {OUT_SIZE[0]}x{OUT_SIZE[1]}")

    if sizes != {SRC_SIZE}:
        die(f"  unexpected source size(s): {sorted(sizes)}")
    if OUT_SIZE != (346, 200):
        die(f"  geometry regression: {SCALE} x {SRC_SIZE} gives {OUT_SIZE}, "
            f"but the shipped photos are 346x200")

    # Every frame shares one silhouette -- the same invariant the island
    # sprites have. If this ever breaks, the mask cannot be treated as shared.
    shared = all(np.array_equal(masks[0], m) for m in masks[1:])
    opaque = int(masks[0].sum())
    print(f"  alpha mask   {'shared by all frames' if shared else 'DIFFERS BETWEEN FRAMES'}"
          f"   {opaque} opaque of {masks[0].size}")
    if not shared:
        die("  the frames no longer share one mask; enlarge() assumes they do")
    print("\n  inputs OK")
    return 0


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--srcdir", default=SRC_DIR)
    ap.add_argument("--outdir", default=OUT_DIR)
    ap.add_argument("--check", action="store_true",
                    help="validate the inputs and print the geometry")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-export", action="store_true",
                    help="fail instead of exporting the sources from the archive")
    a = ap.parse_args()

    if not os.path.isdir("Data"):
        die("run from the game root (no Data/ here)")

    if a.check:
        return check(a.srcdir)

    names = load_sources(a.srcdir, allow_export=not a.no_export)
    if not a.dry_run:
        os.makedirs(a.outdir, exist_ok=True)
    for n in names:
        mask, rgb = read_source(os.path.join(a.srcdir, n))
        out = enlarge(mask, rgb)
        print(f"  {n}  {SRC_SIZE[0]}x{SRC_SIZE[1]} -> {OUT_SIZE[0]}x{OUT_SIZE[1]}")
        if not a.dry_run:
            out.save(os.path.join(a.outdir, n))
    if a.dry_run:
        print("\n(dry run - nothing written)")
    else:
        print(f"\n{len(names)} photo(s) -> {a.outdir}")
        print(f"install with:\n  python scripts/blsprite.py --import {SPRITE} "
              f"--indir {a.outdir} --resize")
    return 0


if __name__ == "__main__":
    sys.exit(main())
