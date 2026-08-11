#!/usr/bin/env python3
"""
Re-cut the twelve scenario-select island sprites from the remastered map.

    python scripts/make_islands.py --check          # report, write nothing
    python scripts/make_islands.py                  # write PNGs + a preview
    python scripts/make_islands.py --preview-only

Inputs, both 1672x941 and pixel-registered to each other:

    modding/screens_1080p_final/scenarioscreen_lit.png     full saturation
    modding/screens_1080p_final/scenarioscreen_faded.png   the chart, = backdrop

Outputs PNGs under modding/islands/new/, named the way blsprite.py --import
expects, plus modding/islands/new/_preview.png and the RadioButton lines for
MainMenu.ble.

--------------------------------------------------------------------------
WHY IT WORKS THIS WAY -- all of it measured, none of it assumed.

1. Frame 3 IS the map. On the shipped art, f3 matches the backdrop underneath
   to 0.0-0.2/255 across all twelve. So f3 is a crop of the faded chart and
   nothing else; at rest the screen is just the chart.

2. The remaster is a uniform scale of the original arrangement:

       remaster_x = 1.4644 * original_x + 290.22    residual 2.7px
       remaster_y = 1.4649 * original_y -  11.90    residual 2.1px

   Two axes agreeing to four decimals means the coastlines were redrawn
   faithfully (IoU 0.716 after alignment). Chained with the 1672->1920
   normalise step everything scales by SCALE below.

3. The original masks still fit. Scaled by SCALE and placed at the carried
   rect, they contain 100% of the remaster's land for all seven shaped
   islands -- 0 stray pixels. So the silhouettes are reused rather than
   re-derived, which also keeps the design identical.

4. f0 is not "unfaded everywhere". Measured inward from the mask edge, the
   difference from the map ramps 3 / 13 / 33 / 50 / 54 over about four pixels
   and then plateaus. A hard edge would seam, because the fade is global -- the
   open sea differs between lit and faded as much as the islands do. So f0
   blends lit over faded with a weight that feathers to zero at the mask edge.

5. f1 is carried as a DELTA. The hover halo is spatially varying (bright at the
   coast, fading outward) and a global fit leaves a residual of 25-40, so no
   simple rule reproduces it; upscaling f1-f0 preserves it exactly.

6. f2 is NOT a delta and not a copy -- see sun_stamp(). One shared stamp, at
   1:1, with continuous coverage: the logo's white is painted white, its
   outline darkens what is underneath, and the gradient between them is the
   original's own antialiasing.

7. Five of the twelve are framed boxes, not islands. Scenarios 2, 3, 4, 11 and
   12 sit on the two big central landmasses where there is nothing to outline,
   so their sprite is a fully opaque rectangle with a 1px (4,4,4) border on
   f0/f1/f2 and no border on f3. No feather -- the border is the edge.
"""

import argparse
import os
import sys

import numpy as np
from PIL import Image

FINAL = os.path.join("modding", "screens_1080p_final")
ORIG = os.path.join("modding", "islands")
OUTDIR = os.path.join("modding", "islands", "new")

LIT = os.path.join(FINAL, "scenarioscreen_lit.png")
FADED = os.path.join(FINAL, "scenarioscreen_faded.png")

CANVAS = (1920, 1080)

# original 800x600 map -> remaster 1672x941, fitted per axis on nine landmasses
FIT = dict(sx=1.4644, tx=290.22, sy=1.4649, ty=-11.90)
# remaster -> the 1920x1080 import canvas
KX, KY = CANVAS[0] / 1672, CANVAS[1] / 941
SCALE = (FIT["sx"] * KX + FIT["sy"] * KY) / 2          # 1.6814

FEATHER = 7          # px at 1080p; ~4px at 800x600 * SCALE
BOX_BORDER = (4, 4, 4)
BOXED = {2, 3, 4, 11, 12}

# The frame-2 sun logo is a 45x39 pixel-art stamp of triangular rays around a
# half-disc, scaled to 70x60.
#
# It survives that scale only because coverage stays CONTINUOUS. An earlier
# version resampled a binary mask and re-thresholded it, which rounded the 3px
# ray triangles off, rang around them and then bit chunks out of what was left
# -- on screen, "muffled". Scaling the coverage itself, via a nearest-neighbour
# supersample and an area downscale, is just an antialiased render of the same
# geometry and stays crisp at any factor.
# 1.55 rather than the island's 1.6814: 70x60 instead of 76x66, six pixels off
# each way. Purely a judgement call about weight -- change this one number.
SUN_SCALE = 1.55
SUN_SUPERSAMPLE = 8      # NEAREST blow-up before the downscale; 1 disables

# Isolating the logo. `changed` at a low threshold drags in scattered pixels
# that have nothing to do with the sun (1508 px for island 12, against ~1000 of
# actual logo), and feeding those in put dark speckle all round it. A higher
# threshold plus dropping tiny connected components leaves the logo alone.
SUN_DIFF_MIN = 60        # |f2 - f0| summed over RGB
SUN_MIN_BLOB = 6         # drop connected components smaller than this
SUN_SOURCE = 1           # island 1 yields the logo as ONE clean blob, 100% of it

# Inside the stamp the original is not two-valued. Its min-channel runs 51..255
# with a real gradient -- that is the logo's antialiasing. Splitting it into
# "white" and "outline" at a threshold turned that gradient into a dither and
# put a grainy ring round the sun. Coverage is therefore continuous:
#   t = 0 at SUN_DARK (solid outline), t = 1 at 255 (solid white).
SUN_DARK = 65
SUN_OUTLINE_K = 0.45     # the outline darkens what is under it to ~45%


def _blobs(m, minsize):
    """Drop connected components smaller than `minsize` (8-connected)."""
    h, w = m.shape
    seen = np.zeros((h, w), bool)
    keep = np.zeros((h, w), bool)
    ys, xs = np.where(m)
    for sy, sx in zip(ys, xs):
        if seen[sy, sx]:
            continue
        stack, px = [(sy, sx)], []
        seen[sy, sx] = True
        while stack:
            y, x = stack.pop()
            px.append((y, x))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < h and 0 <= nx < w and m[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
        if len(px) >= minsize:
            for y, x in px:
                keep[y, x] = True
    return keep


_SUN = None


def sun_stamp():
    """The logo, extracted ONCE, as (mask, coverage) crops.

    The logo is identical on all twelve islands -- only its position differs --
    so extracting it per island just imports each island's own noise. Island 1
    gives it as a single connected blob containing 100% of the stamp pixels,
    where the others break into 3-6 blobs, so it is the source for all twelve.

    `coverage` is continuous: 0 where the logo is solid outline, 1 where it is
    solid white, smoothly between. That is the original's own antialiasing, and
    reproducing it is what stops the sun looking grainy.
    """
    global _SUN
    if _SUN is None:
        o0 = np.array(orig_frame(SUN_SOURCE, 0).convert("RGB")).astype(np.float32)
        o2 = np.array(orig_frame(SUN_SOURCE, 2).convert("RGB")).astype(np.float32)
        stamp = _blobs(np.abs(o2 - o0).sum(axis=2) > SUN_DIFF_MIN, SUN_MIN_BLOB)
        ys, xs = np.where(stamp)
        y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        m = stamp[y0:y1, x0:x1]
        t = np.clip((o2.min(axis=2)[y0:y1, x0:x1] - SUN_DARK) / (255.0 - SUN_DARK), 0, 1)
        _SUN = (m, np.where(m, t, 0.0))
    return _SUN


def sun_place(n, sw, sh):
    """Where this island's sun goes, and the stamp to put there.

    Position comes from the island's OWN frame 2 -- the artist placed the logo
    by hand on each one -- scaled by SCALE like everything else. Only the
    graphic is shared.
    """
    o0 = np.array(orig_frame(n, 0).convert("RGB")).astype(np.float32)
    o2 = np.array(orig_frame(n, 2).convert("RGB")).astype(np.float32)
    own = _blobs(np.abs(o2 - o0).sum(axis=2) > SUN_DIFF_MIN, SUN_MIN_BLOB)
    ys, xs = np.where(own)
    if not len(ys):
        return None
    cx = (xs.min() + xs.max()) / 2 * SCALE
    cy = (ys.min() + ys.max()) / 2 * SCALE

    mask, cov = sun_stamp()
    mask = mask.astype(np.float32)
    nh, nw = mask.shape
    if SUN_SCALE != 1.0:
        nw = max(1, round(nw * SUN_SCALE))
        nh = max(1, round(nh * SUN_SCALE))
        S = max(1, int(SUN_SUPERSAMPLE))

        def rescale(a):
            im = Image.fromarray(np.clip(a * 255, 0, 255).astype(np.uint8))
            if S > 1:                          # exact geometry, then area filter
                im = im.resize((a.shape[1] * S, a.shape[0] * S), Image.NEAREST)
            return np.array(im.resize((nw, nh), Image.LANCZOS)).astype(np.float32) / 255.0

        # Both stay continuous. Thresholding either one back to 0/1 is what
        # wrecked the shape last time; a soft outer edge is correct antialiasing.
        mask, cov = np.clip(rescale(mask), 0, 1), np.clip(rescale(cov), 0, 1)

    px, py = int(round(cx - nw / 2)), int(round(cy - nh / 2))
    sx0, sy0 = max(px, 0), max(py, 0)
    sx1, sy1 = min(px + nw, sw), min(py + nh, sh)
    if sx1 <= sx0 or sy1 <= sy0:
        return None
    M = np.zeros((sh, sw, 1), np.float32)
    T = np.zeros((sh, sw, 1), np.float32)
    M[sy0:sy1, sx0:sx1, 0] = mask[sy0 - py:sy1 - py, sx0 - px:sx1 - px]
    T[sy0:sy1, sx0:sx1, 0] = cov[sy0 - py:sy1 - py, sx0 - px:sx1 - px]
    return M, T


# original sprite rects in 800x600 map space: (x, y, w, h)
ORIG_RECTS = {
    1:  (168, 408, 76, 64),   2:  (241, 349, 64, 63),  3:  (292, 250, 48, 51),
    4:  (303, 164, 64, 63),   5:  (39, 49, 73, 52),    6:  (182, 224, 84, 70),
    7:  (104, 93, 107, 83),   8:  (217, 112, 74, 68),  9:  (296, 67, 90, 88),
    10: (430, 265, 99, 67),   11: (323, 326, 64, 63),  12: (364, 228, 64, 63),
}


def sprite_name(n):
    return f"ui3_fe_ss_island{n}"


def orig_frame(n, f):
    p = os.path.join(ORIG, f"{sprite_name(n)}__UI3_fe_ss_island{n}__c0_f{f}.png")
    if not os.path.exists(p):
        sys.exit(f"missing {p}\n  run: python scripts/blsprite.py --export {sprite_name(n)} "
                 f"--outdir {ORIG}")
    return Image.open(p)


def new_rect(n):
    """The original rect carried onto the 1920x1080 canvas."""
    x, y, w, h = ORIG_RECTS[n]
    nx = (FIT["sx"] * x + FIT["tx"]) * KX
    ny = (FIT["sy"] * y + FIT["ty"]) * KY
    return round(nx), round(ny), round(w * SCALE), round(h * SCALE)


def edge_weight(mask, feather):
    """1 deep inside the mask, smoothly 0 at its boundary."""
    d = np.zeros(mask.shape, np.float32)
    cur = mask.copy()
    step = 0
    while cur.any() and step <= feather:
        step += 1
        sh = np.ones_like(cur)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                sh &= np.roll(np.roll(cur, dy, 0), dx, 1)
        sh[0, :] = sh[-1, :] = sh[:, 0] = sh[:, -1] = False
        d[cur & ~sh] = step
        cur = sh
    d[cur] = feather + 1
    t = np.clip(d / (feather + 1), 0, 1)
    return (t * t * (3 - 2 * t))[..., None]           # smoothstep


def build(n, lit, faded):
    x, y, w, h = new_rect(n)
    if x < 0 or y < 0 or x + w > CANVAS[0] or y + h > CANVAS[1]:
        sys.exit(f"island{n}: rect ({x},{y}) {w}x{h} falls outside {CANVAS}")

    f3 = faded[y:y + h, x:x + w].astype(np.float32)
    lt = lit[y:y + h, x:x + w].astype(np.float32)

    om = np.array(orig_frame(n, 0)) != 0
    mask = np.array(Image.fromarray((om * 255).astype(np.uint8))
                    .resize((w, h), Image.NEAREST)) > 127

    if n in BOXED:
        mask[:] = True
        weight = np.ones((h, w, 1), np.float32)
    else:
        weight = edge_weight(mask, FEATHER)

    f0 = f3 + (lt - f3) * weight

    # f1 and f2 as deltas lifted from the shipped sprites, upscaled
    o0 = np.array(orig_frame(n, 0).convert("RGB")).astype(np.float32)
    def delta(f):
        d = np.array(orig_frame(n, f).convert("RGB")).astype(np.float32) - o0
        im = Image.fromarray(np.clip(d + 128, 0, 255).astype(np.uint8))
        return np.array(im.resize((w, h), Image.LANCZOS)).astype(np.float32) - 128
    f1 = f0 + delta(1)                                 # hover halo, spatially varying
    f2 = f0.copy()
    sp = sun_place(n, w, h)                            # selected: one shared stamp
    if sp is not None:
        sm, cov = sp
        lit_sun = f2 * SUN_OUTLINE_K * (1 - cov) + 255.0 * cov
        f2 = f2 * (1 - sm) + lit_sun * sm

    frames = [f0, f1, f2, f3]
    if n in BOXED:
        for fr in frames[:3]:                          # border on f0/f1/f2 only
            fr[0, :] = fr[-1, :] = BOX_BORDER
            fr[:, 0] = fr[:, -1] = BOX_BORDER

    out = []
    alpha = (mask * 255).astype(np.uint8)
    for fr in frames:
        rgb = np.clip(fr, 0, 255).astype(np.uint8)
        out.append(Image.fromarray(np.dstack([rgb, alpha]), "RGBA"))
    return (x, y, w, h), out, mask


def load_inputs():
    for p in (LIT, FADED):
        if not os.path.exists(p):
            sys.exit(f"missing {p}")
    lit = Image.open(LIT).convert("RGB")
    faded = Image.open(FADED).convert("RGB")
    if lit.size != faded.size:
        sys.exit(f"lit is {lit.size} but faded is {faded.size} -- they must match")
    # Registration is checked at NATIVE size. Resampling both to the canvas
    # first shifts the edge maps by up to a pixel and the check reports a
    # phantom offset.
    native = (np.array(lit), np.array(faded))
    a = np.array(lit.resize(CANVAS, Image.LANCZOS))
    b = np.array(faded.resize(CANVAS, Image.LANCZOS))
    return a, b, native


def check_registration(lit, faded):
    """Both must be the same picture; a shift would misalign f0 against f3."""
    def edges(m):
        g = m.astype(np.float32).mean(axis=2)
        return np.abs(np.diff(g, axis=0)[:, :-1]) + np.abs(np.diff(g, axis=1)[:-1, :])
    h, w, _ = lit.shape
    Y = slice(int(h * .07), int(h * .75))
    X = slice(int(w * .20), int(w * .66))
    a, b = edges(lit[Y, X]), edges(faded[Y, X])
    a = (a - a.mean()) / (a.std() + 1e-6)
    b = (b - b.mean()) / (b.std() + 1e-6)
    best = None
    for dy in range(-4, 5):
        for dx in range(-4, 5):
            p = a[8:-8, 8:-8]
            q = b[8 + dy:b.shape[0] - 8 + dy, 8 + dx:b.shape[1] - 8 + dx]
            s = float((p * q).mean())
            if best is None or s > best[0]:
                best = (s, dx, dy)
    return best[1], best[2]


def radiobutton_lines():
    tips = "MAINMENU_TIPTEXT_SCENARIO"
    out = []
    for n in range(1, 13):
        x, y, _, _ = new_rect(n)
        out.append(f"        RadioButton({x}, {y}, 0, 0, UI3_fe_ss_island{n}, 0, "
                   f"{n - 1}, None, {tips}{n})")
    return out


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true",
                    help="validate the inputs and report the geometry")
    ap.add_argument("--outdir", default=OUTDIR)
    ap.add_argument("--preview-only", action="store_true")
    a = ap.parse_args()

    if not os.path.isdir(FINAL):
        sys.exit(f"run from the game root; {FINAL} not found")
    lit, faded, native = load_inputs()
    dx, dy = check_registration(*native)
    print(f"inputs: {native[0].shape[1]}x{native[0].shape[0]} -> "
          f"{CANVAS[0]}x{CANVAS[1]}, registration offset dx={dx} dy={dy}"
          f"{'  OK' if (dx, dy) == (0, 0) else '  <-- NOT REGISTERED'}")
    if (dx, dy) != (0, 0):
        sys.exit("  the two source images are not pixel-aligned; f0 would not "
                 "line up with f3. Re-export them from one master.")
    print(f"scale from the original 800x600 map: {SCALE:.4f}x   feather {FEATHER}px")
    print()

    litland = None
    if a.check:
        b = lit.astype(int)
        litland = (b[..., 0] > b[..., 2] + 8) | ((b[..., 1] > b[..., 2] + 8) & (b[..., 0] > 120))

    print(f'{"#":>2} {"kind":>7} {"rect on the 1920x1080 canvas":>32} {"opaque":>7}'
          + ("  land outside mask" if a.check else ""))
    results = []
    for n in range(1, 13):
        rect, frames, mask = build(n, lit, faded)
        x, y, w, h = rect
        extra = ""
        if a.check:
            sub = litland[y:y + h, x:x + w]
            stray = int((sub & ~mask).sum())
            extra = f"{stray:>19}"
        kind = "box" if n in BOXED else "island"
        print(f'{n:>2} {kind:>7} {f"({x},{y}) {w}x{h}":>32} {mask.mean()*100:6.0f}%{extra}')
        results.append((n, rect, frames))

    if a.check:
        print("\nRadioButton lines for the ScenarioScreen dialog "
              "(dialog must become 0,0,1920,1080):")
        for line in radiobutton_lines():
            print("  " + line)
        return 0

    os.makedirs(a.outdir, exist_ok=True)
    if not a.preview_only:
        for n, _, frames in results:
            for f, im in enumerate(frames):
                im.save(os.path.join(
                    a.outdir,
                    f"{sprite_name(n)}__UI3_fe_ss_island{n}__c0_f{f}.png"))
        print(f"\nwrote {len(results) * 4} PNGs to {a.outdir}")

    # preview: the chart with every island in f0, and again in f3
    for tag, fi in (("f0_lit", 0), ("f3_idle", 3)):
        base = Image.fromarray(faded).convert("RGBA")
        for n, (x, y, w, h), frames in results:
            base.alpha_composite(frames[fi], (x, y))
        base.convert("RGB").save(os.path.join(a.outdir, f"_preview_{tag}.png"))
    print(f"preview: {a.outdir}/_preview_f0_lit.png and _preview_f3_idle.png")

    print("\nNext:")
    print(f"  python scripts/blsprite.py --import {sprite_name(7)} --indir {a.outdir} --resize")
    print("  python scripts/blsprite.py --check")
    print("  ...then launch. One island first -- the archive writer has never "
          "been launched in-game.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
