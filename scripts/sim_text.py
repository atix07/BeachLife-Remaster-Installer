#!/usr/bin/env python
"""Render a string exactly the way BeachLife.exe does, from the font files.

This exists so font changes can be judged WITHOUT spending a launch. Three
launches were already lost guessing at metrics; every rule below was read out
of the binary instead.

    Font::Font          0x0049EB70
        +0x00004  256 rects (u16 left, top, right, bottom)
        +0x00804  65536 kerning bytes
        +0x10804  pointSize

    glyph loop          0x004A0010, pen advance at 0x004A037B
        blit atlas[rect[c].top:bottom, rect[c].left:right] at (pen, y)
        pen += rect[c].right - rect[c].left
        if next != 0:
            pen += (int8) kerning[c * 255 + next]        <- stride 255

    line advance        0x0049F949, in the wrap routine 0x0049F780:

        fild qword [pointSize]
        fmul dword [0x4F4360]      ; == -1.2
        call _ftol                 ; TRUNCATES toward zero
        mov  ecx, 2
        sub  ecx, eax              ; ecx = 2 + trunc(1.2 * pointSize)
        add  esi, ecx              ; y += that

    so the advance is `2 + trunc(1.2 * pointSize)`, NOT `1.2 * pointSize`.
    The +2 is a constant, so line spacing does not scale linearly with the
    font: GuiFont8 (pt 8) advances 11px and a 2x font (pt 16) advances 21px,
    a ratio of 1.91 rather than 2.00.

Codepoint 32 has no special case anywhere in the draw loop -- word spacing is
just the space glyph's rect width.

Usage
-----
    python scripts/sim_text.py                       # compare shipped vs generated
    python scripts/sim_text.py --font GuiFont8 --text "Screen Resolution"
    python scripts/sim_text.py --dir Data/Fonts --out modding/fonts_preview
"""

import argparse
import os
import struct
import sys

try:
    from PIL import Image
except ImportError:
    sys.exit("Pillow is required:  pip install Pillow")

SHIPPED = os.path.join("modding", "backup", "Fonts")
LIVE = os.path.join("Data", "Fonts")
LINE_SPACING_FACTOR = 1.2

# Text colour / outline colour, roughly what the HUD uses. The engine colours
# by index, so this is only for the preview.
COL = {0: (0, 0, 0, 0), 1: (255, 255, 255, 255), 2: (20, 20, 20, 255)}


class Font:
    def __init__(self, directory, name):
        tc = open(os.path.join(directory, name + "TexCoord.dat"), "rb").read()
        self.point_size, self.bold = struct.unpack_from("<II", tc, 0)
        self.rects = [struct.unpack_from("<4H", tc, 8 + c * 8) for c in range(256)]
        self.kern = open(os.path.join(directory, name + ".dat"), "rb").read()
        self.atlas = Image.open(os.path.join(directory, name + ".tiff"))
        self.name = name
        self.dir = directory

    def kerning(self, c, nxt):
        i = c * 255 + nxt                      # STRIDE 255, not 256
        if i >= len(self.kern):
            return 0
        v = self.kern[i]
        return v - 256 if v > 127 else v

    def advance(self, c, nxt):
        l, t, r, b = self.rects[c]
        a = r - l
        if nxt:
            a += self.kerning(c, nxt)
        return a

    def measure(self, s):
        cps = [ord(ch) for ch in s]
        total = 0
        for i, c in enumerate(cps):
            nxt = cps[i + 1] if i + 1 < len(cps) else 0
            total += self.advance(c, nxt)
        return total

    @property
    def line_spacing(self):
        """y advance per line: 2 + trunc(1.2 * pointSize), from 0x0049F949.

        _ftol truncates toward zero, so this is int() on the product, not
        round(). pt 8 -> 11, pt 16 -> 21.
        """
        return 2 + int(self.point_size * LINE_SPACING_FACTOR)

    @property
    def min_wrap_height(self):
        """A box shorter than this is drawn as ONE unwrapped line (0x0049F7DE)."""
        return self.point_size + int(self.point_size * LINE_SPACING_FACTOR)


def render(font, lines, scale=1):
    """Blit a list of lines, following the engine's loop."""
    width = max(font.measure(s) for s in lines) + 4
    spacing = font.line_spacing
    row_h = font.rects[65][3] - font.rects[65][1]
    height = int(spacing * (len(lines) - 1)) + row_h + 4

    # Mode "P" indexes give the SEMANTIC index (0 bg / 1 fill / 2 outline).
    # Converting to "L" would push them through the palette, which is nearly
    # all black, and lose the outline entirely.
    if font.atlas.mode != "P":
        raise SystemExit(f"{font.name}: atlas is mode {font.atlas.mode}, expected P")
    atlas = font.atlas.load()
    out = Image.new("RGBA", (width, height), (60, 90, 130, 255))
    px = out.load()

    for li, s in enumerate(lines):
        y0 = int(round(li * spacing))
        cps = [ord(ch) for ch in s]
        pen = 0
        for i, c in enumerate(cps):
            l, t, r, b = font.rects[c]
            for gy in range(b - t):
                for gx in range(r - l):
                    v = atlas[l + gx, t + gy]
                    if not v:
                        continue
                    X, Y = pen + gx, y0 + gy
                    if 0 <= X < width and 0 <= Y < height:
                        px[X, Y] = COL.get(v, (255, 0, 255, 255))
            nxt = cps[i + 1] if i + 1 < len(cps) else 0
            pen += font.advance(c, nxt)
    if scale != 1:
        out = out.resize((out.width * scale, out.height * scale), Image.NEAREST)
    return out


DEFAULT_LINES = [
    "Screen Resolution",
    "The quick brown fox jumps over the lazy dog",
    "Sunbeds  Parasols  Ice Cream  Bar",
    "Wave AVATAR To, Yo. 1234567890",
]


def report(font, lines):
    sp = font.rects[32]
    print(f"  {font.name:12} dir={font.dir}")
    print(f"    pointSize {font.point_size}  line spacing {font.line_spacing:.1f}px"
          f"  row height {font.rects[65][3] - font.rects[65][1]}")
    print(f"    space width {sp[2] - sp[0]}   'A' {font.advance(65, 0)}   "
          f"'W' {font.advance(87, 0)}   'i' {font.advance(105, 0)}")
    nz = sum(1 for b in font.kern if b)
    print(f"    kerning bytes non-zero: {nz}")
    for s in lines:
        w = font.measure(s)
        words = s.split()
        ink = sum(font.measure(w_) for w_ in words)
        gaps = w - ink
        print(f"    {w:5}px  ink {ink:5}px  gaps {gaps:4}px  "
              f"gap/total {gaps / w:.3f}   {s[:34]!r}")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--font", default="GuiFont8")
    ap.add_argument("--dir", action="append",
                    help="font directory; repeat to compare. Default: the "
                         "pristine backup and Data/Fonts")
    ap.add_argument("--text", action="append", help="line to render; repeatable")
    ap.add_argument("--out", default=os.path.join("modding", "fonts_preview"))
    ap.add_argument("--zoom", type=int, default=2)
    a = ap.parse_args()

    dirs = a.dir or [SHIPPED, LIVE]
    lines = a.text or DEFAULT_LINES
    os.makedirs(a.out, exist_ok=True)

    for d in dirs:
        try:
            f = Font(d, a.font)
        except FileNotFoundError as e:
            print(f"  {d}: {e}")
            continue
        report(f, lines)
        im = render(f, lines, a.zoom)
        tag = "shipped" if d == SHIPPED else os.path.basename(d.rstrip("/\\"))
        p = os.path.join(a.out, f"{a.font}__{tag}.png")
        im.save(p)
        print(f"    -> {p}  ({im.width}x{im.height})\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
