#!/usr/bin/env python3
"""
gen_fonts.py -- regenerate Beach Life's bitmap fonts at higher resolution.

The in-game HUD renders at native resolution 1:1, so text authored for 800x600
is tiny at 1440p. Each font is three files in Data/Fonts:

  <name>.tiff            glyph atlas. See "Atlas format" below -- this is NOT a
                         plain greyscale image and writing one WILL corrupt
                         text rendering and crash the game.
  <name>TexCoord.dat     (u32 pointSize, u32 boldFlag) then 256 entries of
                         (u16 left, top, right, bottom), one per codepoint
                         0..255, in atlas pixels. Empty rect (right<=left)
                         means "no glyph".
  <name>.dat             65536 bytes of signed-byte kerning, indexed
                         [first*255 + second] -- STRIDE 255, see below.
                         GuiFont12b.dat ships as ALL ZEROS, so an empty
                         kerning table is valid data, not a broken file.

Codepoints are CP1252 -- except the GuiFontPol* set, which is CP1250 -- and
the shipped atlases cover 32..255 (223 glyphs).

--------------------------------------------------------------------------
How the engine lays out text -- READ FROM THE BINARY, NOT INFERRED

Font::Font is 0x0049EB70 and the object is:

    +0x00004  the 256 rects, exactly as they sit in <name>TexCoord.Dat
    +0x00804  the 65536 kerning bytes, copied verbatim from <name>.dat
    +0x10804  pointSize      +0x10808  boldFlag

The glyph loop is 0x004A0010 (called three times from the wrapper 0x0049F780).
Its pen advance, at 0x004A037B, and the identical measuring pass at 0x004A005C:

    pen += rect[c].right - rect[c].left
    if next != 0:
        pen += (int8) kerning[c * 255 + next]

Three consequences, each of which cost a launch to learn the hard way:

  1. THE ADVANCE IS THE RECT WIDTH. There is no separate advance table.

  2. KERNING PARTICIPATES, at stride 255 -- `shl edx,8; sub edx,eax` is
     c*256 - c. So the table is 256 rows of 255, not 256x256, and codepoint
     255 can never receive a kerning adjustment. The shipped GuiFont7/GuiFont8
     tables were authored at that same stride (every one of their 115/178
     non-zero bytes lands on a printable pair when read this way), so this is
     self-consistent, not a bug. Writing all zeros is neutral and is what this
     tool does; a future non-zero table MUST use stride 255.

  3. CODEPOINT 32 IS NOT SPECIAL. Nothing in the draw loop compares against
     0x20 -- only the word-wrapper at 0x0049F877 does. Word spacing is
     entirely the space glyph's own rect width.

--------------------------------------------------------------------------
Cell width -- the mistake that broke three launches

The rect width is the TYPOGRAPHIC ADVANCE. It is *not* the extent of the ink.
Measured across all six shipped fonts:

  * cells are packed with a 2px gutter and rows with NO vertical gap
    (row pitch == rect height, exactly)
  * the fill+outline routinely spills 1-2px past rect.right, into that gutter,
    on 25-61 glyphs per font -- and the engine simply clips it, because it
    blits the rect and nothing more
  * shipped GuiFont8 (pointSize 8, em = 8*4/3 = 11px) has space=3, A=7, W=10,
    i=2, l=2; Arial at 11px measures 3.0, 7.0, 10.0, 2.0, 2.0

An earlier version of this tool cropped each cell to its ink extent instead.
That inflates every inked glyph by the 1px outline on each side while leaving
SPACE at its true advance -- so letters grow and word gaps do not, and in-game
the words visibly run together. It also discarded each glyph's left side
bearing. Both are fixed by sizing the cell from font.getlength() and letting
the outline spill into the gutter, which is exactly what the originals do.

The first attempt DID size from getlength() and still failed -- but that was
because it packed cells with no gutter, so the spill landed inside the
neighbour's rect. The gutter is what makes the advance-sized cell correct.

--------------------------------------------------------------------------
Atlas format -- the part that matters

The TIFF is 8bpp PALETTE colour (Photometric=3) with a 768-entry ColorMap, and
the pixel value is a SEMANTIC INDEX, not an intensity:

    0  transparent / background
    1  glyph fill      -- drawn in the text colour
    2  glyph outline   -- 1px surround, drawn in a contrasting colour

That outline is why HUD text stays readable over arbitrary backgrounds, and
why index 2 covers more pixels than index 1. There is no antialiasing; only
these three values ever appear.

The palette itself is nearly all black (only indices 1 and 255 are white), so
the engine is not using it for rendering -- it colours by index. The ColorMap
is copied verbatim from the original file rather than synthesised.

The engine's TIFF reader is minimal, so this writes an IFD that matches the
original's tag set, types and ordering exactly, including SubFileType,
SamplesPerPixel, ResUnit, DateTime, LONG-typed ImageWidth/ImageLength, and each
font's own RowsPerStrip (4 for the 512x512 atlases, 8 for the 256x256 ones).

Pillow's own TIFF output differs on every one of those -- Photometric=1, no
ColorMap, no SamplesPerPixel, RowsPerStrip=128, SHORT dimensions -- which is
what corrupted text rendering and crashed the game on the first attempt.
Run --verify after generating; it compares the IFD against the pristine backup.

--------------------------------------------------------------------------
    python scripts/gen_fonts.py --list
    python scripts/gen_fonts.py --scale 2 --dry-run
    python scripts/gen_fonts.py --scale 2
    python scripts/gen_fonts.py --only GuiFont12b --scale 2 --font C:/Windows/Fonts/tahomabd.ttf
    python scripts/gen_fonts.py --verify
    python scripts/gen_fonts.py --restore

Text boxes in Data/Script/GUI/GUI.ble are sized for the ORIGINAL glyph metrics.
Larger fonts will overflow them; widen the Text()/Variable() bounds to match.
"""
import argparse
import math
import os
import shutil
import struct
import sys

try:
    from PIL import Image, ImageChops, ImageFont, ImageDraw
except ImportError:
    sys.exit("Pillow is required:  pip install Pillow")

FONTS = os.path.join("Data", "Fonts")
BACKUP = os.path.join("modding", "backup", "Fonts")

IDX_BG, IDX_FILL, IDX_OUTLINE = 0, 1, 2
PAD = 2                       # gutter between glyphs, as in the originals

# RowsPerStrip is NOT constant across the shipped fonts: the 512x512 atlases
# use 4, the 256x256 ones use 8. Whatever the engine's reader assumes, the
# safest move is to reproduce each font's own value, so it is read from the
# original rather than hardcoded.

def windows_font(name):
    """A font in the Windows font folder, which follows %WINDIR% (Windows
    may be installed on another drive), as make_hud_tier.BOLD_TTF does."""
    return os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", name)


DEFAULT_TTF = {
    False: windows_font("arial.ttf"),
    True:  windows_font("arialbd.ttf"),
}


# --------------------------------------------------------------------------
# TIFF

def read_ifd(path):
    t = open(path, "rb").read()
    off = struct.unpack_from("<I", t, 4)[0]
    n = struct.unpack_from("<H", t, off)[0]
    entries = {}
    for i in range(n):
        tag, typ, cnt = struct.unpack_from("<HHI", t, off + 2 + i * 12)
        val = struct.unpack_from("<I", t, off + 2 + i * 12 + 8)[0]
        entries[tag] = (typ, cnt, val)
    return t, entries


STRIP_BYTES = 2048          # see rows_per_strip()


def rows_per_strip(width):
    """RowsPerStrip for an atlas `width` px wide.

    This is NOT a per-font preference to be copied from the source atlas -- it
    is a function of the atlas WIDTH, and every shipped font obeys it:

        GuiFont7/8/8b    256x256   RowsPerStrip 8    256 * 8 = 2048 bytes
        GuiFont12b/14b   512x512   RowsPerStrip 4    512 * 4 = 2048 bytes
        Photo16          512x512   RowsPerStrip 4

    i.e. **every strip is exactly 2048 bytes**, which is almost certainly the
    engine's decode buffer size.

    Carrying the value over from the source font instead is what corrupted the
    first front-end build: FeFont16 is generated from the 256x256 GuiFont8 but
    lands on a 512x512 atlas, so it inherited RowsPerStrip 8 and emitted
    4096-byte strips. The file is a perfectly valid TIFF and Pillow reads it
    back correctly -- the game rendered mangled glyphs.
    """
    return max(1, STRIP_BYTES // width)


def original_colormap_and_datetime(path):
    """Pull ColorMap and DateTime out of a shipped atlas.

    The ColorMap is byte-identical across all six shipped fonts, so any of them
    is a valid donor. RowsPerStrip is deliberately NOT taken from here -- see
    rows_per_strip().
    """
    t, e = read_ifd(path)
    typ, cnt, val = e[320]
    colormap = t[val:val + cnt * 2]            # 768 SHORTs
    dt = b"2002:08:06 21:18:15\x00"
    if 306 in e:
        _, dcnt, dval = e[306]
        dt = t[dval:dval + dcnt]
    return colormap, dt, e[278][2] if 278 in e else None


def packbits_row_crossings(path):
    """Count PackBits packets that straddle a scanline in a written TIFF.

    The shipped atlases have exactly zero. See write_tiff().
    """
    d, e = read_ifd(path)
    w, h, rps = e[256][2], e[257][2], e[278][2]

    def arr(tag):
        ty, cnt, val = e[tag]
        return [val] if cnt == 1 else list(struct.unpack_from(f"<{cnt}I", d, val))

    crossings = 0
    for si, (o, c) in enumerate(zip(arr(273), arr(279))):
        buf, i, produced = d[o:o + c], 0, 0
        while i < len(buf):
            n = buf[i]
            if n < 128:
                run, i = n + 1, i + 2 + n
            elif n > 128:
                run, i = 257 - n, i + 2
            else:
                i += 1
                continue
            start, produced = produced, produced + run
            if start // w != (produced - 1) // w:
                crossings += 1
    return crossings


def packbits(data: bytes) -> bytes:
    """PackBits (TIFF compression 32773)."""
    out = bytearray()
    i, n = 0, len(data)
    while i < n:
        # look for a run of 3+ identical bytes
        run = 1
        while i + run < n and run < 128 and data[i + run] == data[i]:
            run += 1
        if run >= 3:
            out.append(257 - run)
            out.append(data[i])
            i += run
            continue
        # otherwise emit a literal block, stopping before a 3-run
        start = i
        lit = 0
        while i < n and lit < 128:
            if i + 2 < n and data[i] == data[i + 1] == data[i + 2]:
                break
            i += 1
            lit += 1
        out.append(lit - 1)
        out += data[start:start + lit]
    return bytes(out)


def write_tiff(path, pixels, width, height, colormap, datetime_blob,
               rows_per_strip):
    """Write an 8bpp palette TIFF matching the original's IFD layout.

    PACKBITS IS PACKED PER ROW, NOT PER STRIP. Measured on the shipped
    atlases: 4223 packets in GuiFont8 and 8721 in GuiFont12b, and **not one of
    them spans a row boundary**. The TIFF spec recommends it and this engine
    evidently relies on it -- the same rule the TGA writer in screens_tool.py
    already follows.

    Packing a whole strip as one stream produces a file Pillow decodes
    perfectly and the game renders as mangled glyphs: a decoder that restarts
    the packet parse at each row desyncs the moment a run straddles one.
    """
    strips = []
    for y0 in range(0, height, rows_per_strip):
        chunk = bytearray()
        for y in range(y0, min(y0 + rows_per_strip, height)):
            chunk += packbits(bytes(pixels[y * width:(y + 1) * width]))
        strips.append(bytes(chunk))
    nstrips = len(strips)

    # Layout: header(8) | IFD | out-of-line values | strip data
    tags = [254, 256, 257, 258, 259, 262, 273, 277, 278, 279, 284, 296, 306, 320]
    ifd_off = 8
    ifd_size = 2 + len(tags) * 12 + 4
    pool_off = ifd_off + ifd_size

    off_arr_off = pool_off
    cnt_arr_off = off_arr_off + nstrips * 4
    dt_off = cnt_arr_off + nstrips * 4
    cm_off = dt_off + len(datetime_blob)
    data_off = cm_off + len(colormap)

    strip_offsets, o = [], data_off
    for s in strips:
        strip_offsets.append(o)
        o += len(s)

    def entry(tag, typ, cnt, val):
        return struct.pack("<HHI", tag, typ, cnt) + struct.pack("<I", val)

    # SHORT values with count 1 sit in the high half of the value field as
    # written by struct <I on little-endian, which is what the originals do.
    ifd = struct.pack("<H", len(tags))
    ifd += entry(254, 4, 1, 0)                       # SubFileType
    ifd += entry(256, 4, 1, width)                   # ImageWidth   (LONG)
    ifd += entry(257, 4, 1, height)                  # ImageLength  (LONG)
    ifd += entry(258, 3, 1, 8)                       # BitsPerSample
    ifd += entry(259, 3, 1, 32773)                   # Compression = PackBits
    ifd += entry(262, 3, 1, 3)                       # Photometric = palette
    ifd += entry(273, 4, nstrips,
                 strip_offsets[0] if nstrips == 1 else off_arr_off)
    ifd += entry(277, 3, 1, 1)                       # SamplesPerPixel
    ifd += entry(278, 4, 1, rows_per_strip)          # RowsPerStrip
    ifd += entry(279, 4, nstrips,
                 len(strips[0]) if nstrips == 1 else cnt_arr_off)
    ifd += entry(284, 3, 1, 1)                       # PlanarConfig
    ifd += entry(296, 3, 1, 1)                       # ResolutionUnit
    ifd += entry(306, 2, len(datetime_blob), dt_off)  # DateTime
    ifd += entry(320, 3, 768, cm_off)                # ColorMap
    ifd += struct.pack("<I", 0)                      # next IFD = none
    assert len(ifd) == ifd_size, (len(ifd), ifd_size)

    buf = bytearray()
    buf += b"II" + struct.pack("<HI", 42, ifd_off)
    buf += ifd
    buf += b"".join(struct.pack("<I", x) for x in strip_offsets)
    buf += b"".join(struct.pack("<I", len(s)) for s in strips)
    buf += datetime_blob
    buf += colormap
    for s in strips:
        buf += s
    open(path, "wb").write(bytes(buf))


# --------------------------------------------------------------------------
# TexCoord

def read_texcoord(path):
    d = open(path, "rb").read()
    point_size, bold = struct.unpack_from("<II", d, 0)
    rects = [struct.unpack_from("<4H", d, 8 + i * 8) for i in range(256)]
    return point_size, bold, rects


def write_texcoord(path, point_size, bold, rects):
    out = bytearray(struct.pack("<II", point_size, bold))
    for r in rects:
        out += struct.pack("<4H", *r)
    assert len(out) == 8 + 256 * 8
    open(path, "wb").write(bytes(out))


# --------------------------------------------------------------------------
# Atlas construction

def glyph_mask(font, ch, box_w, box_h):
    """1-bit fill mask for one character, rendered without antialiasing."""
    im = Image.new("L", (box_w, box_h), 0)
    ImageDraw.Draw(im).text((1, 1), ch, fill=255, font=font)
    # Threshold: the format has no intermediate values.
    return im.point(lambda v: 255 if v >= 128 else 0)


def outline_of(mask):
    """8-connected 1px surround: dilate by one pixel, subtract the fill."""
    w, h = mask.size
    src = mask.load()
    out = Image.new("L", (w, h), 0)
    dst = out.load()
    for y in range(h):
        for x in range(w):
            if src[x, y]:
                continue
            hit = False
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < w and 0 <= ny < h and src[nx, ny]:
                        hit = True
                        break
                if hit:
                    break
            if hit:
                dst[x, y] = 255
    return out


def render_cell(font, ch, row_h, margin, weight=None):
    """Render one glyph and return (cell, advance, origin).

    `cell` is `advance + 2*margin` wide; `origin` is the column inside it that
    the pen sits on, so the atlas writer can place the pen at the rect's left
    edge and let anything outside spill into the gutter.

    THE CELL WIDTH IS THE TYPOGRAPHIC ADVANCE, not the extent of the ink.
    That is measured, not assumed -- see the block comment below.

    `weight` (a WeightRender) draws the ink the --match-weight way; the
    advance still comes from `font`.
    """
    try:
        adv = max(int(round(font.getlength(ch))), 0)
    except Exception:
        adv = 0
    if adv <= 0:
        adv = 1
    buf_w = adv + margin * 2
    if weight is not None and weight.k is not None:
        fill = weight.fill(ch, buf_w, row_h, margin)
    else:
        top = 1 if weight is None else weight.hinted_y
        im = Image.new("L", (buf_w, row_h), 0)
        ImageDraw.Draw(im).text((margin, top), ch, fill=255, font=font)
        fill = im.point(lambda v: 255 if v >= 128 else 0)   # no antialiasing
    if weight is not None:
        fill, adv = outline_inside(fill, adv, margin)
        buf_w = fill.size[0]
    line = outline_of(fill)

    fpx, lpx = fill.load(), line.load()
    if not any(fpx[gx, gy] or lpx[gx, gy]
               for gx in range(buf_w) for gy in range(row_h)):
        return None, adv, margin          # space: advance only, no ink

    cell = bytearray(buf_w * row_h)
    for gy in range(row_h):
        for gx in range(buf_w):
            if fpx[gx, gy]:
                cell[gy * buf_w + gx] = IDX_FILL
            elif lpx[gx, gy]:
                cell[gy * buf_w + gx] = IDX_OUTLINE
    return cell, adv, margin


# --------------------------------------------------------------------------
# --match-weight: the rendering the HUD tier fonts use (make_hud_tier.py)
#
# The default render above thresholds FreeType's antialiased glyph at the
# target size. At a FRACTIONAL scale of the stock fonts (1.25x, 1.75x) that
# lands Arial's stems on 1 px as often as not, and a 1 px fill between two
# 1 px outline pixels reads grey on screen: measured, GuiFont8 at 1.25x had
# 12.4 fill px per glyph / f^2 against the stock font's 14.2, and a fill to
# outline ratio of 0.46. See docs/reference/fonts.md "Tier fonts".
#
# This mode keeps the default's advances (+1 where the last-column rule below
# widens a glyph) and its header pointSize (the cap height); the baseline and
# row height follow the SOURCE font (below). Mostly it changes the ink. It
# takes the first of these renders whose
# fill per glyph, normalised by scale^2, is at least the SOURCE font's, so the
# tier font carries the stock font's weight, scaled:
#   1. the default hinted render, if its 'H' is exactly the cap height. A face
#      whose own hinting carries the weight (Tahoma Bold) stays exactly as
#      FreeType draws it; supersampling Tahoma merged the dot of the i into
#      its stem;
#   2. a supersampled render, k = 0, 1, 2, ...: the glyph drawn SUPERSAMPLE x
#      larger, its baseline on the pixel grid and its size solved so that the
#      cap height is exactly `cap` pixels, emboldened HORIZONTALLY by k
#      supersampled pixels (k/SUPERSAMPLE px), so stems thicken while the cap
#      and ink heights stay put, then box-filtered back down and thresholded
#      at 128, as before.
# The cap height is point_size * scale rounded half up, as hud_tier.sc().
# Indices stay 0/1/2 and the outline stays a 1 px 8-connected ring.
#
# Two more rules keep the text where and how the stock font puts it:
#   * the baseline is the SOURCE font's, scaled (rows below the cell top),
#     not the face's ascent: text is drawn top-aligned in its box, and
#     Tahoma Bold's taller ascent sat its ink 2-4 px lower than the stock
#     bold, past the bottoms of boxes the stock font fits;
#   * a glyph's last rect column holds no fill (outline_inside()): the
#     engine blits only the rect, so the outline of fill there is never drawn
#     and the letter fuses with the next one (1 pair in 6 at 1.25x, before).

SUPERSAMPLE = 4
WEIGHT_GLYPHS = range(33, 127)      # printable ASCII, what the weight is measured on
MAX_EMBOLDEN = 2 * SUPERSAMPLE      # 2 px: never needed, a bound for the search
TRIM_BAR = 2                        # see outline_inside()


def fill_per_glyph(pixels, side, rects, codepoints):
    """Mean index-1 pixels inside each glyph's rect: what the engine blits."""
    counts = []
    for cp in codepoints:
        l, t, r, b = rects[cp]
        if r <= l or b <= t:
            continue
        counts.append(sum(pixels[y * side + x] == IDX_FILL
                          for y in range(t, b) for x in range(l, r)))
    return sum(counts) / len(counts) if counts else 0.0


def source_fill_per_glyph(name):
    """fill_per_glyph() of the font a tier font is scaled from."""
    _, _, rects = read_texcoord(source_texcoord(name))
    im = Image.open(source_atlas(name))
    cps = [cp for cp in WEIGHT_GLYPHS if rects[cp][2] > rects[cp][0]]
    return fill_per_glyph(im.tobytes(), im.size[0], rects, cps)


def ss_size_for_cap(ttf_path, cap):
    """Supersampled em size whose 'H', thresholded back down, is `cap` rows.

    Among the sizes that give exactly `cap` rows, the one whose outline
    height is nearest cap * SUPERSAMPLE: both edges then sit on the grid.
    """
    best = None
    lo = max(1, (cap - 1) * SUPERSAMPLE)
    for s in range(lo, cap * SUPERSAMPLE * 3):
        font = ImageFont.truetype(ttf_path, s)
        b = font.getbbox("H", anchor="ls")
        h = b[3] - b[1]
        if h > (cap + 1) * SUPERSAMPLE:
            break
        im = Image.new("L", (b[2] + SUPERSAMPLE * 2, (cap + 3) * SUPERSAMPLE), 0)
        ImageDraw.Draw(im).text((SUPERSAMPLE, (cap + 2) * SUPERSAMPLE), "H",
                                fill=255, font=font, anchor="ls")
        small = im.reduce(SUPERSAMPLE).point(lambda v: 255 if v >= 128 else 0)
        rows = sum(1 for y in range(small.size[1])
                   if any(small.getpixel((x, y)) for x in range(small.size[0])))
        if rows != cap:
            continue
        err = abs(h - cap * SUPERSAMPLE)
        if best is None or err < best[0]:
            best = (err, s)
    if best is None:
        raise SystemExit(f"{ttf_path}: no size renders a {cap}px cap height")
    return best[1]


def embolden(im, k):
    """Grow the ink k pixels sideways: right, left, right, ... in turn."""
    if not k:
        return im
    w, h = im.size
    acc = im
    for i in range(k):
        s = i // 2 + 1
        shifted = Image.new("L", (w, h), 0)
        if i % 2 == 0:                               # right
            shifted.paste(im.crop((0, 0, w - s, h)), (s, 0))
        else:                                        # left
            shifted.paste(im.crop((s, 0, w, h)), (0, 0))
        acc = ImageChops.lighter(acc, shifted)
    return acc


class WeightRender:
    """Supersampled glyphs for --match-weight; see the block comment above."""

    def __init__(self, ttf_path, cap, baseline, ascent):
        self.font = ImageFont.truetype(ttf_path, ss_size_for_cap(ttf_path, cap))
        self.baseline = baseline        # rows from the cell top: the stock's, scaled
        self.hinted_y = baseline - ascent   # where the hinted render draws from
        self.k: int | None = None       # None: the default hinted render
        self._cache = {}

    def big(self, ch, buf_w, row_h, margin):
        key = (ch, buf_w, row_h, margin)
        if key not in self._cache:
            im = Image.new("L", (buf_w * SUPERSAMPLE, row_h * SUPERSAMPLE), 0)
            ImageDraw.Draw(im).text((margin * SUPERSAMPLE, self.baseline * SUPERSAMPLE),
                                    ch, fill=255, font=self.font, anchor="ls")
            self._cache[key] = im
        return self._cache[key]

    def fill(self, ch, buf_w, row_h, margin):
        im = embolden(self.big(ch, buf_w, row_h, margin), self.k)
        return im.reduce(SUPERSAMPLE).point(lambda v: 255 if v >= 128 else 0)

    def describe(self):
        if self.k is None:
            return "hinted, as the default"
        return f"supersampled, embolden {self.k}/{SUPERSAMPLE}px"


def outline_inside(fill, adv, margin):
    """Keep a glyph's last rect column free of fill, as the stock fonts do.

    The engine blits the rect and nothing else, so a fill pixel in the last
    column has its outline in the gutter, never drawn: on screen it touches
    the next glyph's first column and the two letters fuse. The shipped
    fonts put fill in the first column and outline in the last (1 glyph of
    62 alphanumerics breaks it). While the last column holds fill:
      * move the ink one pixel left, if the first column is free of fill;
      * else trim the column, if that loses no shape: each pixel there is
        part of a vertical stroke with fill to its left (2 px wide or more,
        so it stays at least 1), or the end of a 1 px bar that reaches at
        least TRIM_BAR px past any stroke (trimming a shorter arm, the
        crossbar of a `t` or an `f`, turns it into an `l`);
      * else widen the advance by one.
    Moving and trimming keep the advance, so line widths do not grow.
    Returns (fill, advance).
    """
    while True:
        w, h = fill.size
        px = fill.load()
        last = margin + adv - 1
        ink = [y for y in range(h) if px[last, y]]
        if not ink:
            return fill, adv

        def trimmable(y):
            if y - 1 in ink or y + 1 in ink:            # a vertical stroke
                return bool(px[last - 1, y])
            arm = 0                 # a 1 px bar's end: its length past any stroke
            while (last - arm >= 0 and px[last - arm, y]
                   and not (y > 0 and px[last - arm, y - 1])
                   and not (y + 1 < h and px[last - arm, y + 1])):
                arm += 1
            if arm >= TRIM_BAR:
                return True
            # a 1 px overshoot past a curve (the bar of an `e`): the pixel it
            # leaves is not a stem running both up and down, as a `t`'s is
            x = last - arm
            return arm == 1 and not (y > 0 and px[x, y - 1] and y + 1 < h and px[x, y + 1])

        if adv > 1 and not any(px[margin, y] for y in range(h)):
            moved = Image.new("L", (w, h), 0)
            moved.paste(fill.crop((1, 0, w, h)), (0, 0))
            fill = moved
        elif adv > 1 and all(trimmable(y) for y in ink):
            fill = fill.copy()
            for y in ink:
                fill.putpixel((last, y), 0)
        else:
            adv += 1
            wider = Image.new("L", (w + 1, h), 0)
            wider.paste(fill, (0, 0))
            fill = wider


def cap_rows(cell, row_h):
    """Rows of a rendered 'H' cell that hold fill: its cap height in the atlas."""
    if cell is None:
        return 0
    cw = len(cell) // row_h
    return sum(1 for y in range(row_h)
               if any(cell[y * cw + x] == IDX_FILL for x in range(cw)))


LINE_SPACING_FACTOR = 1.2   # from BeachLife.exe: fmul [0x4F4360] == -1.2


def header_pointsize(cap_h, ink_h):
    """Header pointSize for a generated font: the CAP HEIGHT, as shipped.

    The text layout routine at VA 0x0049F780 does:

        fild  qword [pointSize]        ; from font+0x10804
        fmul  dword [0x4F4360]         ; == -1.2

    so **line spacing = 1.2 * pointSize**, and pointSize is a spacing knob as
    far as the engine is concerned, not just a label.

    Measured on all six shipped fonts, and the rule is exact:

        font        pointSize  capHeight  inkHeight  1.2*pt  ink/spacing
        GuiFont7        7          7         12       8.4       1.43
        GuiFont8        8          8         14       9.6       1.46
        GuiFont8b       8          8         14       9.6       1.46
        GuiFont12b     12         12         20      14.4       1.39
        GuiFont14b     14         14         24      16.8       1.43
        Photo16        16         16         30      19.2       1.56

    pointSize == capHeight every time, and the ink is consistently ~1.4x the
    line spacing. **The originals deliberately overlap their lines**; ascenders
    and descenders run into the neighbouring rows and that is how the shipped
    HUD looks.

    An earlier version derived the header from the ink height instead, so that
    spacing >= ink. That inflates pointSize by ~40% (GuiFont8 at 2x became 23pt
    rather than 16), which spreads lines far wider than the original and
    overflows text boxes that are already tight. `ink_h` is kept only for the
    diagnostic the caller prints.
    """
    return max(1, int(round(cap_h)))


def cap_height(font):
    """Measured cap height of 'A' in pixels, the metric the originals key on."""
    box = font.getbbox("A")
    return box[3] - box[1] if box else 0


def px_for_cap(ttf_path, target_cap):
    """Pixel em size whose cap height matches target_cap.

    Every shipped font has capHeight numerically equal to its pointSize field
    (7pt->7px, 12pt->12px, 16pt->16px), i.e. the point size is real points at
    ~96 DPI, not pixels. Solving for the cap height directly reproduces that
    relationship without assuming a 4/3 factor or a particular cap ratio, which
    varies by typeface.
    """
    best, best_err = max(1, target_cap), None
    for px in range(max(1, target_cap), target_cap * 3 + 4):
        err = abs(cap_height(ImageFont.truetype(ttf_path, px)) - target_cap)
        if best_err is None or err < best_err:
            best, best_err = px, err
        if err == 0:
            break
    return best


def cell_fill(cell, adv, origin, row_h):
    """Index-1 pixels of a rendered cell inside its rect (pen .. pen+adv)."""
    if cell is None:
        return 0
    cw = len(cell) // row_h
    return sum(cell[y * cw + x] == IDX_FILL
               for y in range(row_h) for x in range(origin, min(origin + adv, cw)))


def build_atlas(ttf_path, px, codepoints, codepage="cp1252", weight=None):
    """`weight` = (cap, baseline, fill per glyph to reach, scale) selects
    --match-weight: the baseline is then `baseline` rows below the cell top,
    the stock font's scaled, instead of where the face's ascent puts it.

    Returns (pixels, rects, side, row_h, ink_h), plus the WeightRender used
    when `weight` is given.
    """
    font = ImageFont.truetype(ttf_path, px)
    asc, desc = font.getmetrics()
    row_h = asc + desc + 2          # +2 so the outline is not clipped
    margin = 2                      # room for the outline while rendering

    # The atlas slot is a BYTE; which character it holds depends on the font
    # family. GuiFont* are CP1252, GuiFontPol* are CP1250 (slot 0xB3 is `ł`
    # there, `³` here), so a Polish font must be rendered as such.
    chars = {cp: bytes([cp]).decode(codepage, errors="replace") for cp in codepoints}

    wr = None
    if weight is not None:
        cap, base, target, scale = weight
        # The stock baseline, scaled, not the face's: Tahoma's taller ascent
        # would sit its ink 2-4 px lower in the boxes than the stock font's.
        # The row keeps the face's descent (+1 for the outline) below it.
        row_h = base + desc + 1
        wr = WeightRender(ttf_path, cap, base, asc)
        probe = [cp for cp in WEIGHT_GLYPHS if cp in chars]
        # The hinted default first: a face whose own hinting already carries
        # the weight (Tahoma Bold) stays exactly as FreeType draws it. Then
        # the supersampled ink, heavier one step at a time.
        for wr.k in [None] + list(range(MAX_EMBOLDEN + 1)):
            if wr.k is None and cap_rows(render_cell(font, "H", row_h, margin, wr)[0],
                                         row_h) != cap:
                continue                 # the hinted cap misses: not an option
            got = [cell_fill(*render_cell(font, chars[cp], row_h, margin, wr), row_h)
                   for cp in probe]
            if sum(got) / len(got) / scale ** 2 >= target:
                break
        else:
            # Another TTF version than the one the tier fonts were built and
            # tested with. A warning, never an error: the font is still
            # usable, and an install must not roll back over it (T12-M1).
            print(f"  WARNING: the weight search ended at its maximum "
                  f"({wr.describe()}) below the stock weight; the font is lighter")
        got_cap = cap_rows(render_cell(font, "H", row_h, margin, wr)[0], row_h)
        if got_cap != cap:
            print(f"  WARNING: the chosen render's 'H' fills {got_cap} rows, not "
                  f"the cap height {cap}; the header pointSize stays {cap}")

    cells = {}
    for cp in codepoints:
        cells[cp] = render_cell(font, chars[cp], row_h, margin, wr)

    for side in (256, 512, 1024, 2048):
        x = y = 0
        ok = True
        for cp in codepoints:
            w = cells[cp][1]
            if x + w + PAD > side:
                x, y = 0, y + row_h
            if y + row_h > side:
                ok = False
                break
            x += w + PAD
        if ok:
            break
    else:
        raise SystemExit("glyphs do not fit a 2048x2048 atlas; lower --scale")

    pixels = bytearray(side * side)
    rects = [(0, 0, 0, 0)] * 256
    x = y = 0
    for cp in codepoints:
        cell, w, origin = cells[cp]
        if x + w + PAD > side:
            x, y = 0, y + row_h
        if cell is not None:
            cw = len(cell) // row_h
            for gy in range(row_h):
                base = (y + gy) * side
                row = cell[gy * cw:(gy + 1) * cw]
                for gx, v in enumerate(row):
                    if not v:
                        continue
                    ax = x + gx - origin        # pen-relative -> atlas column
                    if not 0 <= ax < side:
                        continue                # spill off the atlas edge
                    # Neighbours share the gutter; never let an outline
                    # overwrite a fill that is already there.
                    if v == IDX_OUTLINE and pixels[base + ax] == IDX_FILL:
                        continue
                    pixels[base + ax] = v
        rects[cp] = (x, y, x + w, y + row_h)
        x += w + PAD

    # Vertical extent of actually-drawn pixels within a row. The engine spaces
    # lines at 1.2 * pointSize (see ink_height_to_pointsize), so this is what
    # the header has to be derived from -- not the row height, which includes
    # empty padding.
    ink_top, ink_bot = row_h, 0
    for cp in codepoints:
        cell, w, origin = cells[cp]
        if cell is None:
            continue
        cw = len(cell) // row_h
        for gy in range(row_h):
            if any(cell[gy * cw + gx] for gx in range(cw)):
                ink_top = min(ink_top, gy)
                ink_bot = max(ink_bot, gy)
    ink_h = max(1, ink_bot - ink_top + 1)
    if wr is not None:
        return pixels, rects, side, row_h, ink_h, wr
    return pixels, rects, side, row_h, ink_h


# --------------------------------------------------------------------------

def discover(include_generated=False):
    """Fonts that SHIPPED with the game.

    A font this tool created with --as has no entry in the pristine backup.
    Those must never be picked up as sources: regenerating one would scale an
    already-scaled font again, and it has no original ColorMap to copy. Only an
    explicit --only can name one.
    """
    out = []
    for fn in sorted(os.listdir(FONTS)):
        if not fn.endswith("TexCoord.dat"):
            continue
        name = fn[: -len("TexCoord.dat")]
        if not include_generated and not os.path.exists(
                os.path.join(BACKUP, name + "TexCoord.dat")):
            continue
        ps, bold, rects = read_texcoord(os.path.join(FONTS, fn))
        covered = [i for i, r in enumerate(rects) if r[2] > r[0] and r[3] > r[1]]
        out.append((name, ps, bold, covered))
    return out


def backup_font(name):
    os.makedirs(BACKUP, exist_ok=True)
    for suffix in (".tiff", "TexCoord.dat", ".dat"):
        src = os.path.join(FONTS, name + suffix)
        dst = os.path.join(BACKUP, name + suffix)
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)


def source_atlas(name):
    """Prefer the pristine backup as the ColorMap donor."""
    b = os.path.join(BACKUP, name + ".tiff")
    return b if os.path.exists(b) else os.path.join(FONTS, name + ".tiff")


def source_baseline(name):
    """Rows from the rect top to the baseline (below the 'H') in the source."""
    _, _, rects = read_texcoord(source_texcoord(name))
    im = Image.open(source_atlas(name))
    l, t, r, b = rects[ord("H")]
    rows = [y for y in range(t, b)
            if any(im.getpixel((x, y)) == IDX_FILL for x in range(l, r))]
    return rows[-1] + 1 - t


def source_texcoord(name):
    """The source font's rects, from the same place as source_atlas()."""
    b = os.path.join(BACKUP, name + "TexCoord.dat")
    return b if os.path.exists(b) else os.path.join(FONTS, name + "TexCoord.dat")


def generate(name, point_size, bold, covered, scale, ttf, keep_kerning, dry_run,
             max_atlas=512, emit_as=None, outdir=None, codepage="cp1252",
             match_weight=False):
    """Rebuild font `name`, or emit it under a NEW name with --as.

    `emit_as` writes to Data/Fonts/<emit_as>.* and leaves <name> untouched. It
    exists so the FRONT END can be given larger fonts while the HUD keeps the
    stock ones: the engine's font table is a single global array indexed by the
    position of the Font() line in each script, so a new file name is the only
    way for two scripts to draw at different sizes. See docs/reference/fonts.md.

    `outdir` sends the three output files somewhere other than Data/Fonts,
    which is how a test can generate a font without touching the install. The
    SOURCE atlas is still read from the real font directory either way -- the
    ColorMap and DateTime have to come from a shipped file.

    `match_weight` selects the tier-font rendering (see "--match-weight"
    above): the cap height is `point_size * scale` rounded half up, as
    hud_tier.sc() rounds, and the ink is emboldened until the fill per glyph,
    over scale^2, reaches the source font's.
    """
    ttf_path = ttf or DEFAULT_TTF[bool(bold)]
    if not os.path.exists(ttf_path):
        sys.exit(f"font file not found: {ttf_path}")

    colormap, dt, src_rps = original_colormap_and_datetime(source_atlas(name))
    target = source_fill_per_glyph(name) if match_weight else None
    src_base = source_baseline(name) if match_weight else None

    # Only 256x256 and 512x512 atlases appear in the shipped data, so those are
    # the only dimensions the engine's loader is known to accept. Rather than
    # risk an untested 1024x1024, back the scale off per font until it fits.
    # Arial is wider than the original condensed face, so the larger fonts hit
    # this before the small ones do.
    limit = max_atlas or 512
    attempt, note = scale, ""
    while True:
        # The shipped fonts have capHeight == pointSize, so scaling the cap
        # height is what actually scales the text. Passing point_size*scale as
        # a PIXEL em size (the first attempt) under-scales by ~4/3.
        if match_weight:
            new_pt = max(1, math.floor(point_size * attempt + 0.5))
        else:
            new_pt = max(1, int(round(point_size * attempt)))
        px = px_for_cap(ttf_path, new_pt)
        if match_weight:
            pixels, rects, side, row_h, ink_h, wr = build_atlas(
                ttf_path, px, covered, codepage,
                (new_pt, max(new_pt + 1, math.floor(src_base * attempt + 0.5)),
                 target, attempt))
        else:
            pixels, rects, side, row_h, ink_h = build_atlas(ttf_path, px, covered, codepage)
        if side <= limit or attempt <= 1.0:
            if attempt < scale:
                note = f"  [scale {scale:g} -> {attempt:.2f} to fit {limit}px]"
            break
        attempt -= 0.05
    got_cap = cap_height(ImageFont.truetype(ttf_path, px))
    if match_weight:
        # either render's 'H' is exactly new_pt rows (build_atlas checks)
        got_cap = new_pt
        fill = fill_per_glyph(pixels, side, rects,
                              [cp for cp in WEIGHT_GLYPHS if cp in covered])
        note += (f"  [weight: {wr.describe()}, fill/glyph/f^2 "
                 f"{fill / attempt ** 2:.1f} (source {target:.1f})]")
    # pointSize is the engine's line-spacing knob (spacing = 1.2 * pointSize)
    # AND, in every shipped font, exactly the cap height. Keep both true.
    hdr_pt = header_pointsize(got_cap, ink_h)
    ratio = ink_h / (hdr_pt * LINE_SPACING_FACTOR)
    # Derived from the OUTPUT width, never inherited: a font scaled from a
    # 256x256 source onto a 512x512 atlas must switch 8 -> 4.
    rps = rows_per_strip(side)
    if src_rps is not None and rps != src_rps:
        note += f"  [RowsPerStrip {src_rps} -> {rps} for a {side}px atlas]"

    out = emit_as or name
    label = name if not emit_as else f"{name} -> {emit_as}"
    print(f"{label:26} cap {got_cap}px (was {point_size})  ink {ink_h}px  "
          f"header {hdr_pt}pt -> spacing {hdr_pt * LINE_SPACING_FACTOR:.1f}px"
          f"  ink/spacing {ratio:.2f} (shipped 1.39-1.56)"
          f"  atlas {side}x{side}  {os.path.basename(ttf_path)}{note}")
    if dry_run:
        return

    dst = outdir or FONTS
    if not emit_as and dst == FONTS:
        # A new name has no pristine original, so there is nothing to back up
        # and --restore must not be able to resurrect one. Nor is there
        # anything to back up when writing outside the install.
        backup_font(name)
    if dst != FONTS:
        os.makedirs(dst, exist_ok=True)
    tiff_path = os.path.join(dst, out + ".tiff")
    write_tiff(tiff_path, pixels, side, side, colormap, dt, rps)
    # Re-read what was just written. A wrong RowsPerStrip still produces a
    # valid TIFF that Pillow reads back perfectly and the GAME renders as
    # garbage, so this has to be asserted rather than eyeballed.
    _, e = read_ifd(tiff_path)
    got = e[278][2]
    strip = e[256][2] * got
    if got != rows_per_strip(side) or strip != STRIP_BYTES:
        sys.exit(f"{out}: wrote RowsPerStrip {got} ({strip} bytes/strip); "
                 f"a {side}px atlas needs {rows_per_strip(side)} "
                 f"({STRIP_BYTES} bytes/strip)")
    bad = packbits_row_crossings(tiff_path)
    if bad:
        sys.exit(f"{out}: {bad} PackBits packet(s) span a row boundary; the "
                 f"shipped atlases have none and the engine's decoder desyncs "
                 f"on them (the file still reads fine in Pillow)")
    write_texcoord(os.path.join(dst, out + "TexCoord.dat"), hdr_pt, bold, rects)
    if not keep_kerning or emit_as:
        open(os.path.join(dst, out + ".dat"), "wb").write(b"\0" * 65536)


def verify():
    """Compare each atlas against the pristine backup structurally."""
    if not os.path.isdir(BACKUP):
        sys.exit("nothing to verify against; no backup exists yet")
    KEYS = [254, 256, 257, 258, 259, 262, 277, 278, 284, 296, 320]
    bad = 0
    for fn in sorted(os.listdir(BACKUP)):
        if not fn.endswith(".tiff"):
            continue
        cur = os.path.join(FONTS, fn)
        _, eo = read_ifd(os.path.join(BACKUP, fn))
        t, en = read_ifd(cur)
        diffs, notes = [], []
        for k in KEYS:
            a = eo.get(k, (None, None, None))
            b = en.get(k, (None, None, None))
            if a[0] != b[0]:
                diffs.append(f"tag{k} type {a[0]}->{b[0]}")
                continue
            if k in (273, 279, 320):
                continue                      # array offsets legitimately move
            if a[2] != b[2]:
                if k in (256, 257):
                    # A larger atlas is expected at higher --scale. 512x512 is
                    # proven good (GuiFont12b ships that way), so this is a note.
                    notes.append(f"atlas {a[2]}->{b[2]}")
                else:
                    diffs.append(f"tag{k} {a[2]}->{b[2]}")
        im = Image.open(cur)
        idx = set(im.get_flattened_data())
        if not idx <= {0, 1, 2}:
            diffs.append(f"unexpected pixel indices {sorted(idx)[:6]}")
        status = "OK" if not diffs else "MISMATCH"
        if diffs:
            bad += 1
        detail = "; ".join(diffs + notes)
        print(f"  {fn:26} {status}  {detail}")
    print("\nall atlases structurally match the originals" if not bad
          else f"\n{bad} file(s) differ -- do NOT run the game with these")
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scale", type=float, default=2.0)
    ap.add_argument("--font", help="TTF for every font (default Arial/Arial Bold)")
    ap.add_argument("--only", action="append")
    ap.add_argument("--as", dest="emit_as", metavar="NAME",
                    help="write the result as Data/Fonts/NAME.* and leave the "
                         "source font untouched. Use with a single --only. "
                         "This is how the front end gets larger fonts without "
                         "changing the HUD -- see docs/reference/fonts.md.")
    ap.add_argument("--keep-kerning", action="store_true")
    ap.add_argument("--include-polish", action="store_true")
    ap.add_argument("--codepage", default=None,
                    help="what the atlas slots mean (default: cp1250 for "
                         "GuiFontPol* sources, cp1252 for everything else)")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--max-atlas", type=int, default=512,
                    help="largest atlas dimension to allow (default 512; only "
                         "256 and 512 appear in the shipped data, so larger is "
                         "untested against the engine's loader)")
    ap.add_argument("--outdir",
                    help="write the three output files here instead of "
                         f"{FONTS}. The source atlas is still read from the "
                         "install, and nothing is backed up, so this cannot "
                         "disturb the fonts the game loads")
    ap.add_argument("--match-weight", action="store_true",
                    help="the HUD tier fonts' rendering: the cap height rounded "
                         "half up, and the hinted render or a supersampled, "
                         "emboldened one, whichever first gives the source "
                         "font's ink per glyph at this scale. Off, the output "
                         "is byte-identical to before")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if not os.path.isdir(FONTS):
        sys.exit(f"run this from the game root; {FONTS} not found")

    if a.restore:
        if not os.path.isdir(BACKUP):
            sys.exit(f"no backup at {BACKUP}")
        for fn in os.listdir(BACKUP):
            shutil.copy2(os.path.join(BACKUP, fn), os.path.join(FONTS, fn))
            print(f"  restored {fn}")
        return 0

    if a.verify:
        return verify()

    fonts = discover(include_generated=bool(a.list))
    if a.list:
        print(f"{'name':14} {'pt':>3} {'bold':>4} {'glyphs':>6}  atlas       indices")
        for name, ps, bold, covered in fonts:
            im = Image.open(os.path.join(FONTS, name + ".tiff"))
            idx = sorted(set(im.get_flattened_data()))
            print(f"{name:14} {ps:>3} {bold:>4} {len(covered):>6}  "
                  f"{im.size[0]}x{im.size[1]}   {idx}")
        return 0

    if a.only:
        wanted = {w.lower() for w in a.only}
        fonts = [f for f in fonts if f[0].lower() in wanted]
        if not fonts:
            sys.exit(f"no font matched {a.only}")
    elif not a.include_polish:
        skipped = [f for f in fonts if f[0].startswith("GuiFontPol")]
        fonts = [f for f in fonts if not f[0].startswith("GuiFontPol")]
        if skipped:
            print(f"skipping {len(skipped)} unused Polish fonts "
                  f"(--include-polish to override)\n")

    if a.emit_as and len(fonts) != 1:
        sys.exit("--as renames a single output; pair it with exactly one --only")

    for name, ps, bold, covered in fonts:
        codepage = a.codepage or (
            "cp1250" if name.lower().startswith("guifontpol") else "cp1252")
        generate(name, ps, bold, covered, a.scale, a.font, a.keep_kerning,
                 a.dry_run, a.max_atlas, a.emit_as, a.outdir, codepage,
                 a.match_weight)

    if not a.dry_run:
        if a.outdir:
            print(f"\nWrote to {a.outdir}; the install is untouched.")
        elif a.emit_as:
            print(f"\nWrote {a.emit_as}.* -- the stock fonts are untouched, so "
                  f"--verify and --restore do not apply to it.")
            print("Declare it with a Font() line and reference it by that "
                  "line's 0-based index. See docs/reference/fonts.md.")
        else:
            print("\nRun  python scripts/gen_fonts.py --verify  before launching the game.")
            print("Revert with:  python scripts/gen_fonts.py --restore")
    return 0


if __name__ == "__main__":
    sys.exit(main())
