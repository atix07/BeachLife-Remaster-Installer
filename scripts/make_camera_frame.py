#!/usr/bin/env python
"""Resize the in-game camera (photo mode) frame strips to fit a resolution.

Photo mode draws a camera-body frame around the screen: four detailed CORNER
sprites, always drawn, plus four plain filler strips that bridge the gaps
between them, plus a decorative filmstrip along the bottom.

    ui3_cam_upper_left   470x242  at (0, 0)
    ui3_cam_upper_right  170x242  at (screenW-170, 0)
    ui3_cam_lowleft      470x238  at (0, screenH-238)
    ui3_cam_lowright     170x238  at (screenW-170, screenH-238)

    ui3_cam_?_top        at (470, 0)                 width  = screenW - 640
    ui3_cam_?_bottom     at (470, screenH-113)       width  = screenW - 640
    ui3_cam_?_left       at (0, 242)                 height = screenH - 480
    ui3_cam_?_right      at (screenW-67, 242)        height = screenH - 480
    ui3_cam_?_filmstrip  at (463, screenH-70)

The engine reads each strip's size from the sprite itself at draw time, so
resizing the sprite is all that is needed -- there is no rect in any script to
keep in step. The three shipped sets `_a_` / `_b_` / `_c_` are sized for
800x600, 1024x768 and 1280x960 respectively, and the width rules above hold
exactly for all three, which is what confirms them.

`patch_beachlife.py --photo-mode` makes every width above 1024 use the `_c_`
set, so `_c_` is the one to resize. See the comment above PHOTO_SITES there for
the crash this pairs with.

How the strips are extended
---------------------------
Measured on the shipped `_c_` art rather than assumed:

  * top / bottom / left / right carry film grain but NO gradient along the
    axis being extended -- the mean profile drifts by <0.25 out of ~100 from
    one end to the other, against a per-column noise std of 0.5-1.0. So they
    are extended by tiling grain from the middle of the strip, which is
    seamless by construction. Both original ends are kept verbatim.

  * the filmstrip is a genuine repeating pattern: a 66px left cap, whole
    sprocket cells of exactly 69px, and a 10px right cap (66 + 8*69 + 10 =
    628). It is extended by whole cells only, so widths are 76 + 69k.

Everything is done on PALETTE INDICES and written back as mode-P PNGs carrying
the sprite's own palette, so blsprite.py --import reads the indices verbatim
(`_to_indices` returns `im.tobytes()` for mode P). No requantisation, no new
colours, no dither -- the same guarantee scale_hud.py relies on.

Usage
-----
    python scripts/make_camera_frame.py --check              # report, change nothing
    python scripts/make_camera_frame.py                      # build for 1920x1080
    python scripts/make_camera_frame.py --res 2560x1440
    python scripts/make_camera_frame.py --dry-run

then write them into the archive:

    python scripts/blsprite.py --import ui3_cam_c_top       --indir modding/camera_frame/new --resize
    python scripts/blsprite.py --import ui3_cam_c_bottom    --indir modding/camera_frame/new --resize
    python scripts/blsprite.py --import ui3_cam_c_left      --indir modding/camera_frame/new --resize
    python scripts/blsprite.py --import ui3_cam_c_right     --indir modding/camera_frame/new --resize
    python scripts/blsprite.py --import ui3_cam_c_filmstrip --indir modding/camera_frame/new --resize

--build-cmd prints exactly those lines.
"""

import argparse
import os
import sys

import blsprite

ORIG_DIR = os.path.join("modding", "camera_frame", "orig")
NEW_DIR = os.path.join("modding", "camera_frame", "new")

# The pristine archive, so re-running after an import still reads stock art.
BACKUP_HDR = os.path.join("modding", "backup", "Sprites", "BLSprite.hdr")
BACKUP_DAT = os.path.join("modding", "backup", "Sprites", "BLSprite.dat")

SET = "c"                       # the set --photo-mode routes every wide mode to
STRIPS = [f"ui3_cam_{SET}_{p}" for p in
          ("top", "bottom", "left", "right", "filmstrip")]
CORNERS = ["ui3_cam_upper_left", "ui3_cam_upper_right",
           "ui3_cam_lowleft", "ui3_cam_lowright"]

# Filmstrip structure, measured on ui3_cam_c_filmstrip (628x62).
FILM_CAP_L = 66
FILM_PERIOD = 69
FILM_CAP_R = 10
FILM_X = 463                    # push 0x1CF at 0x004A6BA2, hardcoded
# Clearance the shipped sets leave between the filmstrip and the lower-right
# corner: 22 at 800, 39 at 1024, 19 at 1280. Keep at least the smallest.
FILM_MIN_CLEAR = 19

# Grain is sampled from the strip's interior, never from the outermost columns
# or rows, so an end bevel (if any) is never repeated into the middle.
EDGE_KEEP = 24


def _pil():
    try:
        from PIL import Image
    except ImportError:
        sys.exit("Pillow is required: pip install Pillow")
    return Image


def parse_res(s):
    try:
        w, h = (int(v) for v in s.lower().split("x"))
    except Exception:
        raise argparse.ArgumentTypeError(f"want WxH, e.g. 1920x1080; got {s!r}")
    return w, h


def open_archive():
    """Prefer the pristine backup so this tool is idempotent."""
    if os.path.exists(BACKUP_HDR) and os.path.exists(BACKUP_DAT):
        return blsprite.Archive(BACKUP_HDR, BACKUP_DAT), True
    return blsprite.Archive(), False


def corner_sizes(ar):
    out = {}
    for name in CORNERS:
        sp = ar.find(name)
        if sp is None:
            sys.exit(f"{name}: not in the archive")
        st = sp.streams[0]
        out[name] = (st.width, st.height)
    return out


def target_sizes(w, h, corners):
    """Filler sizes for a screen, derived from the corner sprites."""
    ul = corners["ui3_cam_upper_left"]
    ur = corners["ui3_cam_upper_right"]
    ll = corners["ui3_cam_lowleft"]
    lr = corners["ui3_cam_lowright"]

    side_w = ul[0] + ur[0]          # 640
    side_h = ul[1] + ll[1]          # 480
    fill_w = w - side_w
    fill_h = h - side_h
    if fill_w <= 0 or fill_h <= 0:
        sys.exit(f"{w}x{h} is smaller than the corner sprites "
                 f"({side_w}x{side_h}); no filler fits")

    # Filmstrip: whole cells only, ending clear of the lower-right corner.
    budget = w - lr[0] - FILM_X - FILM_MIN_CLEAR
    k = (budget - FILM_CAP_L - FILM_CAP_R) // FILM_PERIOD
    if k < 1:
        sys.exit(f"no room for the filmstrip at {w}x{h} "
                 f"(budget {budget}px from x={FILM_X})")
    film_w = FILM_CAP_L + k * FILM_PERIOD + FILM_CAP_R
    return {
        f"ui3_cam_{SET}_top": ("x", fill_w),
        f"ui3_cam_{SET}_bottom": ("x", fill_w),
        f"ui3_cam_{SET}_left": ("y", fill_h),
        f"ui3_cam_{SET}_right": ("y", fill_h),
        f"ui3_cam_{SET}_filmstrip": ("film", film_w),
    }, k, w - lr[0] - FILM_X - film_w


# The three shipped sets and the resolution each was authored for. Re-deriving
# these from the rules above is a live regression test of the whole model: it
# has to reproduce all twelve numbers, the filmstrip widths included, from the
# corner sprites alone. Same idea as align_menu.py re-deriving ExtrasScreen's
# two untouched button positions on every run.
SHIPPED = {
    "a": (800, 600),
    "b": (1024, 768),
    "c": (1280, 960),
}


def verify_model(ar, corners):
    """Reproduce every shipped set's dimensions from the derived rules."""
    bad = []
    for tag, (w, h) in sorted(SHIPPED.items()):
        want, _, _ = target_sizes(w, h, corners)
        for part in ("top", "bottom", "left", "right", "filmstrip"):
            sp = ar.find(f"ui3_cam_{tag}_{part}")
            if sp is None:
                bad.append(f"ui3_cam_{tag}_{part}: not in the archive")
                continue
            st = sp.streams[0]
            axis, target = want[f"ui3_cam_{SET}_{part}"]
            got = st.height if axis == "y" else st.width
            if got != target:
                bad.append(f"ui3_cam_{tag}_{part}: shipped {got}, "
                           f"rules give {target} at {w}x{h}")
    if bad:
        print("MODEL CHECK FAILED:")
        for b in bad:
            print("  " + b)
        return False
    n = len(SHIPPED) * 5
    print(f"model check: all {n} shipped strip dimensions re-derived exactly "
          f"({', '.join(f'{w}x{h}' for w, h in sorted(SHIPPED.values()))})")
    return True


def extend_grain(px, w, h, axis, target):
    """Extend a grain-only strip, keeping both original ends verbatim.

    px is a flat bytes() of palette indices, row-major.
    """
    src = [px[y * w:(y + 1) * w] for y in range(h)]
    if axis == "x":
        n = w
    else:
        n = h
    extra = target - n
    if extra < 0:
        sys.exit(f"  refusing to SHRINK {n} -> {target}; this tool only extends")

    keep_lo = min(EDGE_KEEP, n // 2)
    keep_hi = min(EDGE_KEEP, n - keep_lo)
    mid_lo, mid_hi = keep_lo, n - keep_hi
    if mid_hi <= mid_lo:
        mid_lo, mid_hi = 0, n

    # Index map from the output axis back into the source axis.
    idx = list(range(keep_lo))
    for i in range(extra + (mid_hi - mid_lo)):
        idx.append(mid_lo + i % (mid_hi - mid_lo))
    idx += list(range(mid_hi, n))
    assert len(idx) == target, (len(idx), target)

    if axis == "x":
        rows = [bytes(row[i] for i in idx) for row in src]
        return b"".join(rows), target, h
    rows = [src[i] for i in idx]
    return b"".join(rows), w, target


def extend_film(px, w, h, target):
    """Extend the filmstrip by whole sprocket cells."""
    src = [px[y * w:(y + 1) * w] for y in range(h)]
    body_lo, body_hi = FILM_CAP_L, w - FILM_CAP_R
    body = body_hi - body_lo
    if body <= 0 or body % FILM_PERIOD:
        sys.exit(f"  filmstrip body {body}px is not a whole number of "
                 f"{FILM_PERIOD}px cells; the measured structure no longer holds")
    cells = (target - FILM_CAP_L - FILM_CAP_R) // FILM_PERIOD
    if FILM_CAP_L + cells * FILM_PERIOD + FILM_CAP_R != target:
        sys.exit(f"  {target}px is not 76 + {FILM_PERIOD}k")

    idx = list(range(FILM_CAP_L))
    for i in range(cells * FILM_PERIOD):
        idx.append(body_lo + i % body)          # cycle the shipped cells
    idx += list(range(body_hi, w))
    assert len(idx) == target, (len(idx), target)
    rows = [bytes(row[i] for i in idx) for row in src]
    return b"".join(rows), target, h


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--res", type=parse_res, default=(1920, 1080),
                    metavar="WxH", help="target screen resolution "
                                        "(default 1920x1080)")
    ap.add_argument("--check", action="store_true",
                    help="report current vs required sizes, change nothing")
    ap.add_argument("--dry-run", action="store_true",
                    help="do everything except write the PNGs")
    ap.add_argument("--build-cmd", action="store_true",
                    help="print the blsprite.py --import lines and exit")
    a = ap.parse_args()

    if not os.path.exists(blsprite.HDR):
        sys.exit(f"run from the game root; {blsprite.HDR} not found")

    if a.build_cmd:
        for name in STRIPS:
            print(f"python scripts/blsprite.py --import {name} "
                  f"--indir {NEW_DIR} --resize")
        return 0

    Image = _pil()
    ar, from_backup = open_archive()
    print(f"archive: {'pristine backup' if from_backup else 'LIVE (no backup found)'}")

    corners = corner_sizes(ar)
    for name, (cw, ch) in corners.items():
        print(f"  corner {name:22} {cw}x{ch}")

    print()
    if not verify_model(ar, corners):
        return 1

    w, h = a.res
    want, cells, clear = target_sizes(w, h, corners)
    print(f"\ntarget {w}x{h}:")

    todo = []
    for name in STRIPS:
        sp = ar.find(name)
        if sp is None:
            sys.exit(f"{name}: not in the archive")
        st = sp.streams[0]
        axis, target = want[name]
        cur = st.width if axis in ("x", "film") else st.height
        new_w = target if axis in ("x", "film") else st.width
        new_h = target if axis == "y" else st.height
        flag = "ok" if cur == target else f"-> {new_w}x{new_h}"
        print(f"  {name:24} {st.width}x{st.height:<4} {axis:5} {cur:5} {flag}")
        todo.append((sp, st, axis, target))
    print(f"  filmstrip: {cells} cells, {clear}px clear of the "
          f"lower-right corner (shipped sets leave 19-39)")

    if a.check:
        return 0

    os.makedirs(ORIG_DIR, exist_ok=True)
    if not a.dry_run:
        os.makedirs(NEW_DIR, exist_ok=True)

    print()
    for sp, st, axis, target in todo:
        pal = sp.palette
        got = list(ar.frames(st))
        if len(got) != 1:
            sys.exit(f"{st.name}: expected 1 frame, got {len(got)}")
        c, f, px = got[0]

        # Keep a pristine copy next to the generated one.
        orig = Image.new("P", (st.width, st.height))
        orig.putpalette(pal)
        orig.frombytes(px)
        name = blsprite.frame_png_name(sp, st, c, f)
        if not a.dry_run:
            orig.save(os.path.join(ORIG_DIR, name), transparency=0)

        if axis == "film":
            out, nw, nh = extend_film(px, st.width, st.height, target)
        else:
            out, nw, nh = extend_grain(px, st.width, st.height, axis, target)

        im = Image.new("P", (nw, nh))
        im.putpalette(pal)
        im.frombytes(out)
        if not a.dry_run:
            im.save(os.path.join(NEW_DIR, name), transparency=0)

        # The indices that survive must be the source's own, unchanged.
        assert set(out) <= set(px), "extension invented a palette index"
        print(f"  {st.name:24} {st.width}x{st.height} -> {nw}x{nh}   {name}")

    if a.dry_run:
        print("\n(dry run - no PNGs written)")
        return 0

    print(f"\nWrote {NEW_DIR} (and pristine copies in {ORIG_DIR})")
    print("\nNext, write them into the archive:")
    for name in STRIPS:
        print(f"  python scripts/blsprite.py --import {name} --indir {NEW_DIR} --resize")
    return 0


if __name__ == "__main__":
    sys.exit(main())
