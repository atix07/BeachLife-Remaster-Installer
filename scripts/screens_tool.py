#!/usr/bin/env python3
"""
screens_tool.py -- export/import Beach Life's Data/Screens/*.tga as PNG.

    python scripts/screens_tool.py --check
    python scripts/screens_tool.py --export                 # -> modding/screens_png/
    python scripts/screens_tool.py --import                 # PNG -> TGA, size preserved
    python scripts/screens_tool.py --import --only mainmenu.tga
    python scripts/screens_tool.py --verify                 # decode what was written
    python scripts/screens_tool.py --restore

Unlike upscale_screens.py this does NOT resize on import. Whatever size the
PNG is, that is what gets written -- which is the point when the PNGs have
been outpainted to a wider aspect somewhere else.

==========================================================================
The format, and what the engine actually accepts
==========================================================================

All 17 shipped screens are identical in shape:

    800x600, type 9 (RLE colour-mapped), 8bpp, 256-entry 24-bit colourmap,
    idLength 0, x/y origin 0, descriptor 0x00 (bottom-left origin)

The loader's header gate is at 0x004EA6C0, and it is more permissive than the
shipped data suggests:

    pixelDepth 8    -> colourMapType 0, or colourMapType 1 with 24-bit entries
    pixelDepth 24   -> colourMapType must be 0
    pixelDepth 32   -> colourMapType must be 0
    anything else   -> rejected (returns NULL)

    x/y origin must be 0                      (0x004EA793)
    descriptor & 0x30 must be 0               (0x004EA7B0)
        i.e. bottom-left origin, no interleave

So **24- and 32-bit truecolour pass the header gate** and the 256-colour
ceiling is not inherent. That is not the same as proving the pixel decoder
handles them, which happens further along and has never been tested -- hence
--truecolour is marked experimental and 8bpp stays the default.

This writer emits the shipped shape byte for byte: same header fields, BGR
colourmap, RLE packets that never cross a scanline, rows written bottom-up,
and **no TGA 2.0 footer**. Pillow's own TGA writer appends a 26-byte
"TRUEVISION-XFILE." footer that the originals do not have; it is very
probably harmless, but this project has already been bitten once by a
"perfectly valid" file that a 2002 loader choked on, so it is omitted.
"""
import argparse
import os
import shutil
import struct
import sys

try:
    from PIL import Image
except ImportError:
    sys.exit("Pillow is required:  pip install Pillow")

SCREENS = os.path.join("Data", "Screens")
BACKUP = os.path.join("modding", "backup", "Screens")
EXPORT = os.path.join("modding", "screens_png")
FINAL = os.path.join("modding", "screens_1080p_final")
IMPORT = os.path.join("modding", "screens_1080p_import")

# A file whose stem ends in one of SPARE_SUFFIXES is not a screen the game
# loads -- either somebody's kept-aside copy of the previous art, or a working
# master that feeds something else (see NORMALISE_ALIAS below).
SPARE_SUFFIXES = ("_backup", "_old", "_orig", "_prev", "_lit", "_faded")
SKIP_NORMALISE = {}

# Some screens are built from a differently-named master. scenarioscreen is:
# the island sprites are cut from a LIT master and the backdrop is the FADED
# chart, because frame 3 of every island sprite has to equal the backdrop
# exactly (see make_islands.py). So the shipping backdrop comes from
# scenarioscreen_faded.png, and scenarioscreen_lit.png is a sprite source that
# the game never loads.
NORMALISE_ALIAS = {
    "scenarioscreen": "scenarioscreen_faded",
}


def read_header(path):
    with open(path, "rb") as f:
        h = f.read(18)
    idlen, cmaptype, imgtype = h[0], h[1], h[2]
    cm_first, cm_len, cm_bpp = struct.unpack_from("<HHB", h, 3)
    x, y, w, hh, bpp, desc = struct.unpack_from("<HHHHBB", h, 8)
    return dict(idlen=idlen, cmaptype=cmaptype, imgtype=imgtype,
                cm_first=cm_first, cm_len=cm_len, cm_bpp=cm_bpp,
                x=x, y=y, w=w, h=hh, bpp=bpp, desc=desc)


def _rle_row(row):
    """One scanline -> TGA RLE packets. Packets never cross a scanline."""
    out = bytearray()
    i, n = 0, len(row)
    while i < n:
        run = 1
        while run < 128 and i + run < n and row[i + run] == row[i]:
            run += 1
        if run >= 2:
            out.append(0x80 | (run - 1))
            out.append(row[i])
            i += run
            continue
        # literal packet: gather until a run of >= 2 starts
        j = i
        lit = bytearray()
        while j < n and len(lit) < 128:
            if (j + 1 < n and row[j] == row[j + 1]
                    and j + 2 < n and row[j] == row[j + 2]):
                break
            lit.append(row[j])
            j += 1
        out.append(len(lit) - 1)
        out += lit
        i = j
    return bytes(out)


def write_tga8(path, im):
    """Write an indexed image as TGA type 9, matching the shipped shape."""
    assert im.mode == "P", im.mode
    w, h = im.size
    pal = im.getpalette() or []
    pal = (pal + [0] * 768)[:768]
    out = bytearray()
    out += struct.pack("<BBB", 0, 1, 9)              # idlen, cmaptype, type 9
    out += struct.pack("<HHB", 0, 256, 24)           # cmap first/len/bpp
    out += struct.pack("<HHHHBB", 0, 0, w, h, 8, 0)  # x,y,w,h,bpp,desc
    for i in range(256):                             # colourmap is BGR
        r, g, b = pal[i * 3:i * 3 + 3]
        out += bytes((b, g, r))
    px = im.tobytes()
    for y in range(h - 1, -1, -1):                   # bottom-up
        out += _rle_row(px[y * w:(y + 1) * w])
    with open(path, "wb") as f:
        f.write(out)
    return len(out)


def write_tga24(path, im):
    """EXPERIMENTAL: type 10, 24bpp truecolour. Passes the header gate at
    0x004EA6C0; the pixel decoder has never been tested with it."""
    rgb = im.convert("RGB")
    w, h = rgb.size
    out = bytearray()
    out += struct.pack("<BBB", 0, 0, 10)
    out += struct.pack("<HHB", 0, 0, 0)
    out += struct.pack("<HHHHBB", 0, 0, w, h, 24, 0)
    data = rgb.tobytes()
    for y in range(h - 1, -1, -1):
        row = data[y * w * 3:(y + 1) * w * 3]
        px = [row[i * 3:i * 3 + 3] for i in range(w)]
        i = 0
        while i < w:
            run = 1
            while run < 128 and i + run < w and px[i + run] == px[i]:
                run += 1
            if run >= 2:
                out.append(0x80 | (run - 1))
                out += bytes((px[i][2], px[i][1], px[i][0]))
                i += run
            else:
                j, lit = i, []
                while j < w and len(lit) < 128:
                    if (j + 1 < w and px[j] == px[j + 1]
                            and j + 2 < w and px[j] == px[j + 2]):
                        break
                    lit.append(px[j])
                    j += 1
                out.append(len(lit) - 1)
                for p in lit:
                    out += bytes((p[2], p[1], p[0]))
                i = j
    with open(path, "wb") as f:
        f.write(out)
    return len(out)


def targets(only):
    files = sorted(f for f in os.listdir(SCREENS) if f.lower().endswith(".tga"))
    if only:
        files = [f for f in files if f.lower() == only.lower()]
        if not files:
            sys.exit(f"no such screen: {only}")
    return files


def cmd_normalise(only, srcdir, dstdir, size, dry):
    """Resize the finished source art to the canvas --import expects.

    The source remasters are whatever size they arrived at (1672x941 for this
    set) and --import deliberately never resizes, so this is the step between
    them. It was previously done by hand and left no record, which meant edits
    to the source art silently never reached the game.

    Lanczos, matching the existing import set to ~1.1/255 mean channel error.
    """
    if not os.path.isdir(srcdir):
        sys.exit(f"no such folder: {srcdir}")
    have = sorted(f for f in os.listdir(srcdir) if f.lower().endswith(".png"))
    # An aliased screen is written under its canonical name from a differently
    # named master, so present it as (source_file, output_name) pairs.
    names = []
    for f in have:
        stem = os.path.splitext(f)[0].lower()
        if stem in NORMALISE_ALIAS:
            # this screen is built from its alias, so the file sitting under
            # the canonical name is stale/unused -- skip it rather than let
            # file order decide which one wins
            print(f"  skip {f:24} superseded by "
                  f"{NORMALISE_ALIAS[stem]}.png")
            continue
        canon = next((c for c, a in NORMALISE_ALIAS.items() if a == stem), None)
        names.append((f, (canon or stem) + ".png"))
    for canon, alias in NORMALISE_ALIAS.items():
        if not any(o == canon + ".png" for _, o in names):
            print(f"  NOTE: {canon} expects {alias}.png in {srcdir}; not found")
    if only:
        stem = os.path.splitext(only)[0].lower()
        names = [p for p in names if os.path.splitext(p[1])[0].lower() == stem]
        if not names:
            sys.exit(f"no such source art: {only}")
    else:
        # Not art bugs -- deliberate. Named explicitly with --only if you really
        # mean it.
        for stem, why in SKIP_NORMALISE.items():
            for p in [p for p in names
                      if os.path.splitext(p[1])[0].lower() == stem]:
                names.remove(p)
                print(f"  skip {p[0]:24} {why}")
        names = [p for p in names
                 if not os.path.splitext(p[0])[0].lower().endswith(SPARE_SUFFIXES)
                 or os.path.splitext(p[1])[0].lower() in NORMALISE_ALIAS]
    if not dry:
        os.makedirs(dstdir, exist_ok=True)
    n = 0
    for f, out in names:
        src = os.path.join(srcdir, f)
        dst = os.path.join(dstdir, out)
        im = Image.open(src).convert("RGB")
        verb = "keep" if im.size == size else "resize"
        via = f" (from {f})" if out != f else ""
        if dry:
            print(f"  would {verb} {out:24} {im.size[0]}x{im.size[1]} -> "
                  f"{size[0]}x{size[1]}{via}")
            continue
        if im.size != size:
            im = im.resize(size, Image.LANCZOS)
        im.save(dst)
        print(f"  {out:24} {verb:6} -> {size[0]}x{size[1]}{via}")
        n += 1
    if dry:
        print("\n(dry run - nothing written)")
    else:
        print(f"\n{n} written to {dstdir}")
        print("\nNext:")
        print("  python scripts/loading_frame.py        # repaint the bar trough")
        print(f"  python scripts/screens_tool.py --import --dir {dstdir}")
    return 0


def cmd_check(only):
    print(f"{'file':24} {'size':12} {'type':>4} {'bpp':>4} {'cmap':>10} desc")
    bad = 0
    for f in targets(only):
        h = read_header(os.path.join(SCREENS, f))
        note = ""
        if h["bpp"] not in (8, 24, 32):
            note = "  <-- loader rejects this bpp"
            bad += 1
        if h["desc"] & 0x30:
            note += "  <-- origin bits set, loader rejects"
            bad += 1
        print(f"{f:24} {f'{h['w']}x{h['h']}':12} {h['imgtype']:>4} "
              f"{h['bpp']:>4} {f'{h['cm_len']}@{h['cm_bpp']}':>10} "
              f"0x{h['desc']:02x}{note}")
    return 1 if bad else 0


def cmd_export(only, outdir):
    os.makedirs(outdir, exist_ok=True)
    for f in targets(only):
        im = Image.open(os.path.join(SCREENS, f)).convert("RGB")
        dst = os.path.join(outdir, os.path.splitext(f)[0] + ".png")
        im.save(dst)
        print(f"  {f:24} -> {dst}  ({im.size[0]}x{im.size[1]})")
    print(f"\n{len(targets(only))} PNG(s) in {outdir}")
    return 0


def cmd_outpaint(only, outdir, size):
    """Emit an outpainting work set at the target canvas size.

    The shipped screens are 4:3. Going to 16:9 is not a rescale, it is new
    artwork at the sides: 800x600 scaled to 1080 tall is 1440x1080, so a
    1920x1080 canvas needs 240px of invented content on each side.

    For each screen this writes:
      <name>.png       the target canvas, original centred, sides TRANSPARENT
      <name>_mask.png  white = generate this, black = keep this

    which is the usual input pair for an outpainting / inpainting model.
    Whatever comes back, drop it in this folder as <name>.png and run
    --import; nothing is resized on the way in.
    """
    os.makedirs(outdir, exist_ok=True)
    tw, th = size
    for f in targets(only):
        im = Image.open(os.path.join(SCREENS, f)).convert("RGB")
        sw, sh = im.size
        scale = min(tw / sw, th / sh)
        nw, nh = round(sw * scale), round(sh * scale)
        scaled = im.resize((nw, nh), Image.Resampling.LANCZOS)
        ox, oy = (tw - nw) // 2, (th - nh) // 2

        canvas = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
        canvas.paste(scaled.convert("RGBA"), (ox, oy))
        base = os.path.splitext(f)[0]
        canvas.save(os.path.join(outdir, base + ".png"))

        mask = Image.new("L", (tw, th), 255)          # white = generate
        mask.paste(0, (ox, oy, ox + nw, oy + nh))     # black = keep
        mask.save(os.path.join(outdir, base + "_mask.png"))
        print(f"  {f:24} -> {tw}x{th}, keep {nw}x{nh} at ({ox},{oy}), "
              f"generate {ox}px each side")
    print(f"\nwork set in {outdir}")
    print(f"Outpaint the transparent sides, keep the filenames, then:")
    print(f"  python scripts/screens_tool.py --import --dir {outdir}")
    return 0


def backup(files):
    os.makedirs(BACKUP, exist_ok=True)
    for f in files:
        dst = os.path.join(BACKUP, f)
        if not os.path.exists(dst):
            shutil.copy2(os.path.join(SCREENS, f), dst)
            print(f"  backed up {f}")


def cmd_import(only, indir, truecolour, dry):
    files = targets(only)
    if not dry:
        backup(files)
    for f in files:
        src = os.path.join(indir, os.path.splitext(f)[0] + ".png")
        if not os.path.exists(src):
            print(f"  skip {f} (no {os.path.basename(src)})")
            continue
        im = Image.open(src)
        dst = os.path.join(SCREENS, f)
        old = read_header(dst)
        if dry:
            print(f"  would write {f}: {old['w']}x{old['h']} -> "
                  f"{im.size[0]}x{im.size[1]} "
                  f"{'24bpp type 10' if truecolour else '8bpp type 9'}")
            continue
        if truecolour:
            n = write_tga24(dst, im)
        else:
            if im.mode != "P":
                im = im.convert("RGB").quantize(
                    colors=256, method=Image.Quantize.MEDIANCUT,
                    dither=Image.Dither.FLOYDSTEINBERG)
            n = write_tga8(dst, im)
        h = read_header(dst)
        print(f"  {f:24} {old['w']}x{old['h']} -> {h['w']}x{h['h']} "
              f"type={h['imgtype']} {h['bpp']}bpp  {n:,} bytes")
    return 0


def cmd_verify(only, indir):
    """Re-read every written TGA and compare it to the PNG it came from."""
    worst = 0
    for f in targets(only):
        p = os.path.join(SCREENS, f)
        src = os.path.join(indir, os.path.splitext(f)[0] + ".png")
        try:
            got = Image.open(p).convert("RGB")
        except Exception as e:
            print(f"  {f:24} UNREADABLE: {e}")
            worst = 255
            continue
        h = read_header(p)
        line = (f"  {f:24} {h['w']}x{h['h']} type={h['imgtype']} "
                f"{h['bpp']}bpp")
        if os.path.exists(src):
            want = Image.open(src).convert("RGB")
            if want.size != got.size:
                print(line + f"  SIZE MISMATCH vs PNG {want.size}")
                worst = 255
                continue
            a, b = want.tobytes(), got.tobytes()
            diff = sum(abs(x - y) for x, y in zip(a, b)) / len(a)
            worst = max(worst, diff)
            line += f"  mean channel error vs PNG: {diff:.2f}/255"
        print(line)
    print(f"\nworst mean channel error: {worst:.2f}/255 "
          f"(quantisation to 256 colours; 0 would mean lossless)")
    return 0


def cmd_restore():
    if not os.path.isdir(BACKUP) or not os.listdir(BACKUP):
        sys.exit(f"no backup at {BACKUP}")
    for name in sorted(os.listdir(BACKUP)):
        shutil.copy2(os.path.join(BACKUP, name), os.path.join(SCREENS, name))
        print(f"  restored {name}")
    return 0


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--export", action="store_true")
    ap.add_argument("--import", dest="do_import", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--outpaint", metavar="WxH",
                    help="emit an outpainting work set at this canvas size, "
                         "e.g. 1920x1080: original centred, sides transparent, "
                         "plus a _mask.png per screen")
    ap.add_argument("--normalise", action="store_true",
                    help="resize the finished source art in --src to the "
                         "--canvas size, into --dir. This is the step between "
                         "modding/screens_1080p_final and _import; --import "
                         "itself never resizes.")
    ap.add_argument("--src", default=FINAL, help="source art folder")
    ap.add_argument("--canvas", default="1920x1080", metavar="WxH")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--only", help="one file, e.g. mainmenu.tga")
    ap.add_argument("--dir", default=EXPORT, help="PNG folder")
    ap.add_argument("--truecolour", action="store_true",
                    help="EXPERIMENTAL: write 24bpp type 10 instead of 8bpp "
                         "type 9. Passes the loader's header gate but the "
                         "pixel decoder is untested with it.")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if not os.path.isdir(SCREENS):
        sys.exit(f"run from the game root; {SCREENS} not found")
    if a.restore:
        return cmd_restore()
    if a.normalise:
        try:
            w, h = (int(v) for v in a.canvas.lower().split("x"))
        except ValueError:
            sys.exit("--canvas wants WxH, e.g. 1920x1080")
        dstdir = a.dir if a.dir != EXPORT else IMPORT
        return cmd_normalise(a.only, a.src, dstdir, (w, h), a.dry_run)
    if a.check:
        return cmd_check(a.only)
    if a.export:
        return cmd_export(a.only, a.dir)
    if a.outpaint:
        try:
            w, h = (int(v) for v in a.outpaint.lower().split("x"))
        except ValueError:
            sys.exit("--outpaint wants WxH, e.g. 1920x1080")
        return cmd_outpaint(a.only, a.dir, (w, h))
    if a.do_import:
        return cmd_import(a.only, a.dir, a.truecolour, a.dry_run)
    if a.verify:
        return cmd_verify(a.only, a.dir)
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
