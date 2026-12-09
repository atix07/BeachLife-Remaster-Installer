#!/usr/bin/env python3
"""
make_cursors.py -- rebuild the seven mouse cursors as colour .cur files.

WHAT THE CURSOR ACTUALLY IS (this was the open question in TODO idea 4)
----------------------------------------------------------------------
`Data/cursor.tga` is NOT what you see on screen. The pointer is a plain Win32
cursor, loaded by `Input::SetCursorShape` at VA 0x004EB1F0:

    LoadImageA(hInstance, MAKEINTRESOURCE(id), IMAGE_CURSOR, 32, 32, LR_SHARED)

seven times, with ids 0x65, 0x66, 0x67, 0x6A, 0x6B, 0x6C, 0x6F. Those resolve
through RT_GROUP_CURSOR 101/102/103/106/107/108/111 to seven **1-bit
monochrome 32x32** cursors in `.rsrc`. Black and white, hard edges, 32px --
exactly the "small and visibly blocky" complaint.

    id     group  shape        hotspot
    0x65   101    hand           13,0
    0x66   102    bulldozer       1,19
    0x67   103    move (4-way)    0,0
    0x6A   106    arrow           2,4
    0x6B   107    walk           31,31
    0x6C   108    no-entry       16,15
    0x6F   111    grab           31,31

`patch_beachlife.py --cursors N` rewrites those seven call sites to

    LoadImageA(0, "data/cursors/<name>.cur", IMAGE_CURSOR, N, N, LR_LOADFROMFILE)

so the art becomes editable files instead of PE resources -- no .rsrc surgery,
any size, any colour depth. A missing or unreadable file makes LoadImageA
return NULL, and the site already tests for that and simply keeps the previous
cursor, so the failure mode is "the pointer does not change", never a crash.

WHAT THIS TOOL DOES
-------------------
Reads the seven shipped 1-bit masks straight out of the PRISTINE exe and
re-renders them at N pixels with proper coverage antialiasing: the fill and
the outline are supersampled x16 and area-resolved separately, so the silhouette
is the original design exactly, just smooth and larger. Nothing is redrawn and
no shape is invented.

Hotspots scale with the art, rounded to the same pixel the original picked.

    python scripts/make_cursors.py --check          # report the shipped set only
    python scripts/make_cursors.py                  # build at the default size
    python scripts/make_cursors.py --size 64
    python scripts/make_cursors.py --dry-run
    python scripts/make_cursors.py --restore        # delete the generated .cur files
"""

import argparse
import os
import struct
import sys

EXE = "BeachLife.exe"                     # the original: the loader patches in memory
OUT_DIR = os.path.join("Data", "Cursors")

DEFAULT_SIZE = 48                         # 1.5x, matching the front-end fonts

# LoadImageA resource id -> (file stem, human name). The id is what the seven
# call sites push; patch_beachlife.py maps the same ids to the same stems.
CURSORS = {
    0x65: ("hand",      "pointing hand"),
    0x66: ("bulldozer", "bulldozer"),
    0x67: ("move",      "move (4-way)"),
    0x6A: ("arrow",     "arrow"),
    0x6B: ("walk",      "walking figure"),
    0x6C: ("noentry",   "no entry"),
    0x6F: ("grab",      "grab hand"),
}

# Live regression test: the shipped hotspots, re-derived on every run.
SHIPPED_HOTSPOT = {0x65: (13, 0), 0x66: (1, 19), 0x67: (0, 0), 0x6A: (2, 4),
                   0x6B: (31, 31), 0x6C: (16, 15), 0x6F: (31, 31)}
SHIPPED_SIZE = 32

SUPERSAMPLE = 16                          # 32 -> 512 nearest, then area-resolve


def _pil():
    try:
        from PIL import Image
    except ImportError:
        sys.exit("Pillow is required: pip install Pillow")
    return Image


# --------------------------------------------------------------------------
# PE resource walk. pefile is not installed in this project, so the section
# table and the resource tree are parsed by hand -- same as everywhere else.
# --------------------------------------------------------------------------

def rsrc_section(data):
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    opt = struct.unpack_from("<H", data, pe + 20)[0]
    for i in range(nsec):
        o = pe + 24 + opt + i * 40
        if data[o:o + 5] == b".rsrc":
            rva = struct.unpack_from("<I", data, o + 12)[0]
            raw = struct.unpack_from("<I", data, o + 20)[0]
            return rva, raw
    sys.exit("no .rsrc section")


def resources(data):
    """[(type, id, lang), file_offset, size] for every leaf."""
    rva, raw = rsrc_section(data)
    out = []

    def walk(off, path=()):
        named, ids = struct.unpack_from("<HH", data, off + 12)
        for i in range(named + ids):
            e = off + 16 + i * 8
            nid, sub = struct.unpack_from("<II", data, e)
            key = nid & 0x7FFFFFFF
            if sub & 0x80000000:
                walk(raw + (sub & 0x7FFFFFFF), path + (key,))
            else:
                dva, size = struct.unpack_from("<II", data, raw + sub)
                out.append((path + (key,), raw + (dva - rva), size))

    walk(raw)
    return out


def group_map(data):
    """RT_GROUP_CURSOR id -> RT_CURSOR id, from the group directory."""
    m = {}
    for path, off, _size in resources(data):
        if path[0] != 12:                      # RT_GROUP_CURSOR
            continue
        count = struct.unpack_from("<H", data, off + 4)[0]
        if count != 1:
            sys.exit(f"group cursor {path[1]} has {count} entries, expected 1")
        m[path[1]] = struct.unpack_from("<H", data, off + 6 + 12)[0]
    return m


def read_mono_cursor(data, off):
    """A 1bpp RT_CURSOR -> (hotspot, size, fill_mask, shape_mask).

    fill  = the white pixels (XOR bit set, AND clear)
    shape = every opaque pixel (AND clear); the rest of it is the outline
    """
    hx, hy = struct.unpack_from("<HH", data, off)
    bi = off + 4
    w, h2, planes, bpp = struct.unpack_from("<iiHH", data, bi + 4)
    if bpp != 1 or planes != 1:
        sys.exit(f"cursor at 0x{off:X} is {bpp}bpp/{planes} planes, expected 1bpp")
    h = h2 // 2
    po = bi + 40 + 8                            # skip the 2-entry palette
    stride = ((w * bpp + 31) // 32) * 4
    xor = data[po:po + stride * h]
    andm = data[po + stride * h:po + stride * h * 2]

    fill = bytearray(w * h)
    shape = bytearray(w * h)
    for y in range(h):
        row = h - 1 - y                         # DIB rows are bottom-up
        for x in range(w):
            bi_ = y * stride + x // 8
            bit = 7 - (x % 8)
            cv = (xor[bi_] >> bit) & 1
            av = (andm[bi_] >> bit) & 1
            if av == 0:
                shape[row * w + x] = 255
                if cv:
                    fill[row * w + x] = 255
    return (hx, hy), (w, h), bytes(fill), bytes(shape)


def load_shipped():
    """[(resource_id, stem, label, hotspot, size, fill, shape)] for all seven."""
    if not os.path.exists(EXE):
        sys.exit(f"run from the game root; {EXE} not found")
    data = open(EXE, "rb").read()
    groups = group_map(data)
    by_id = {p[1]: (off, size) for p, off, size in resources(data) if p[0] == 1}

    out = []
    for res_id, (stem, label) in sorted(CURSORS.items()):
        if res_id not in groups:
            sys.exit(f"no RT_GROUP_CURSOR {res_id:#x} in {EXE}")
        cur_id = groups[res_id]
        off, _size = by_id[cur_id]
        hot, size, fill, shape = read_mono_cursor(data, off)
        out.append((res_id, stem, label, hot, size, fill, shape))
    return out


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def resolve(mask, w, h, size, Image):
    """Binary mask -> float coverage at `size`, via exact supersampling.

    Nearest to w*SUPERSAMPLE (exact, no interpolation), then a Lanczos
    downscale, which resolves the coverage of each output pixel. This is the
    "do not resample pixel art as a binary mask" rule the sun-logo work
    learned: the antialiasing has to come out of the COVERAGE, never out of a
    threshold.
    """
    im = Image.frombytes("L", (w, h), mask)
    im = im.resize((w * SUPERSAMPLE, h * SUPERSAMPLE), Image.NEAREST)
    im = im.resize((size, size), Image.LANCZOS)
    return im


def render(fill, shape, w, h, size, Image):
    import numpy as np
    cf = np.asarray(resolve(fill, w, h, size, Image), dtype=float) / 255.0
    cs = np.asarray(resolve(shape, w, h, size, Image), dtype=float) / 255.0
    cf = cf.clip(0, 1)
    cs = cs.clip(0, 1)
    # Inside the silhouette, the white/black split is the fill's share of it.
    lum = np.divide(cf, cs, out=np.zeros_like(cf), where=cs > 1e-3).clip(0, 1)
    rgb = (lum * 255.0).round().astype("uint8")
    alpha = (cs * 255.0).round().astype("uint8")
    out = np.zeros((size, size, 4), dtype="uint8")
    for c in range(3):
        out[:, :, c] = rgb
    out[:, :, 3] = alpha
    out[alpha == 0] = 0                          # keep transparent pixels black
    return out


def write_cur(path, rgba, hotspot, size):
    """A single-image 32bpp .cur.

    The AND mask is still written -- Windows requires it -- and is set only
    where alpha is exactly 0, so the cursor degrades to a hard-edged stencil
    rather than a black box if anything ignores the alpha channel.
    """
    hx, hy = hotspot
    stride = ((size + 31) // 32) * 4
    xor = bytearray()
    for y in range(size - 1, -1, -1):            # DIB rows are bottom-up
        for x in range(size):
            r, g, b, a = rgba[y, x]
            xor += bytes((int(b), int(g), int(r), int(a)))
    andm = bytearray(stride * size)
    for y in range(size):
        row = size - 1 - y
        for x in range(size):
            if rgba[row, x][3] == 0:
                andm[y * stride + x // 8] |= 0x80 >> (x % 8)

    bih = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    image = bih + bytes(xor) + bytes(andm)
    hdr = struct.pack("<HHH", 0, 2, 1)
    entry = struct.pack("<BBBBHHII", size & 0xFF, size & 0xFF, 0, 0,
                        hx, hy, len(image), 22)
    with open(path, "wb") as f:
        f.write(hdr + entry + image)
    return len(hdr) + len(entry) + len(image)


def verify_loadimage(path, size):
    """Hand the file to LoadImageA exactly the way the patched exe will.

    This is the check that matters: the engine calls
    LoadImageA(0, "data/cursors/<name>.cur", IMAGE_CURSOR, N, N, LR_LOADFROMFILE)
    and a NULL return means the pointer silently stops changing shape. Doing
    the identical call here turns that into a build-time error instead of a
    "why did nothing happen" launch.

    Returns None if it loaded, a message if it did not, and None on any
    platform without user32 (nothing to prove there).
    """
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None
    if not hasattr(ctypes, "WinDLL"):
        return None
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
    except Exception:
        return None

    class ICONINFO(ctypes.Structure):
        _fields_ = [("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD),
                    ("yHotspot", wintypes.DWORD), ("hbmMask", wintypes.HBITMAP),
                    ("hbmColor", wintypes.HBITMAP)]

    u32.LoadImageA.restype = wintypes.HANDLE
    u32.LoadImageA.argtypes = [wintypes.HINSTANCE, wintypes.LPCSTR, wintypes.UINT,
                               ctypes.c_int, ctypes.c_int, wintypes.UINT]
    h = u32.LoadImageA(None, path.replace("\\", "/").encode("ascii"),
                       2, size, size, 0x0010)      # IMAGE_CURSOR, LR_LOADFROMFILE
    if not h:
        return f"LoadImageA returned NULL (GetLastError {ctypes.get_last_error()})"
    ii = ICONINFO()
    if u32.GetIconInfo(h, ctypes.byref(ii)) and ii.fIcon:
        return "loaded as an ICON, not a CURSOR"
    return None


def verify_cur(path, size, hotspot):
    """Re-read what was just written and check it parses as a 32bpp cursor."""
    d = open(path, "rb").read()
    res, typ, count = struct.unpack_from("<HHH", d, 0)
    if (res, typ, count) != (0, 2, 1):
        return f"header is {res},{typ},{count}, expected 0,2,1"
    w, h, _cc, _r, hx, hy, nbytes, off = struct.unpack_from("<BBBBHHII", d, 6)
    if (w, h) != (size & 0xFF, size & 0xFF):
        return f"directory says {w}x{h}, expected {size}x{size}"
    if (hx, hy) != hotspot:
        return f"hotspot is {hx},{hy}, expected {hotspot}"
    bw, bh, planes, bpp = struct.unpack_from("<iiHH", d, off + 4)
    if (bw, bh, planes, bpp) != (size, size * 2, 1, 32):
        return f"DIB is {bw}x{bh} {planes}p {bpp}bpp, expected {size}x{size*2} 1p 32bpp"
    if off + nbytes != len(d):
        return f"image ends at {off + nbytes}, file is {len(d)} bytes"
    return None


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--size", type=int, default=DEFAULT_SIZE,
                    help=f"cursor size in pixels (default {DEFAULT_SIZE})")
    ap.add_argument("--outdir", default=OUT_DIR)
    ap.add_argument("--check", action="store_true",
                    help="report the shipped set and the resulting geometry only")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--restore", action="store_true",
                    help="delete the generated .cur files (the exe patch is "
                         "reverted by rebuilding without --cursors)")
    a = ap.parse_args()

    if a.restore:
        n = 0
        for _, stem, _, _, _, _, _ in load_shipped():
            p = os.path.join(a.outdir, stem + ".cur")
            if os.path.exists(p):
                os.remove(p)
                n += 1
        print(f"removed {n} .cur files from {a.outdir}")
        print("the exe still points at them -- rebuild without --cursors, or "
              "LoadImageA returns NULL and the pointer simply stops changing")
        return 0

    if not 16 <= a.size <= 127:
        sys.exit("--size wants 16..127 (the exe patch pushes it as an imm8)")

    Image = _pil()
    shipped = load_shipped()

    # Live regression test of the extraction, in the same spirit as
    # make_fe_buttons.py re-deriving its shipped anchors.
    bad = []
    for res_id, stem, _label, hot, size, _f, _s in shipped:
        if size != (SHIPPED_SIZE, SHIPPED_SIZE):
            bad.append(f"{stem}: shipped size {size}, expected 32x32")
        if hot != SHIPPED_HOTSPOT[res_id]:
            bad.append(f"{stem}: shipped hotspot {hot}, expected "
                       f"{SHIPPED_HOTSPOT[res_id]}")
    if bad:
        print("SHIPPED-SET CHECK FAILED:")
        for b in bad:
            print("  " + b)
        return 1
    print(f"shipped set: all {len(shipped)} cursors re-derived exactly "
          f"(32x32, 1bpp, hotspots match)\n")

    scale = a.size / SHIPPED_SIZE
    plan = []
    for res_id, stem, label, hot, size, fill, shape in shipped:
        nh = (min(int(round(hot[0] * scale)), a.size - 1),
              min(int(round(hot[1] * scale)), a.size - 1))
        ink = sum(1 for v in shape if v)
        plan.append((res_id, stem, label, hot, nh, fill, shape, ink))
        print(f"  {stem:10} id 0x{res_id:02X}  32x32 -> {a.size}x{a.size}   "
              f"hotspot {hot} -> {nh}   {ink} opaque px   {label}")

    if a.check:
        print(f"\nscale {scale:g}; nothing written")
        return 0

    if not a.dry_run:
        os.makedirs(a.outdir, exist_ok=True)

    print()
    for res_id, stem, label, _hot, nh, fill, shape, _ink in plan:
        rgba = render(fill, shape, SHIPPED_SIZE, SHIPPED_SIZE, a.size, Image)
        path = os.path.join(a.outdir, stem + ".cur")
        if a.dry_run:
            print(f"  {stem:10} would write {path}")
            continue
        n = write_cur(path, rgba, nh, a.size)
        err = verify_cur(path, a.size, nh) or verify_loadimage(path, a.size)
        if err:
            print(f"  {stem:10} VERIFY FAILED: {err}")
            return 1
        print(f"  {stem:10} {path}  {n} bytes  verified (structure + LoadImageA)")

    if a.dry_run:
        print("\n(dry run - nothing written)")
        return 0

    print(f"\nWrote {len(plan)} cursors to {a.outdir}")
    print(f"\nNext: point the exe at them --")
    print(f"  python scripts/patch_beachlife.py ... --cursors {a.size}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
