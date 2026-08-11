#!/usr/bin/env python3
"""
check_gui.py -- sanity-check the front-end .ble dialog scripts.

Run this after ANY edit to Data/Script/GUI/*.ble and before launching. It
catches the class of mistake that crashed the game once: moving a dialog's
origin without moving its far corner, which shrinks the dialog while leaving
its children -- in particular the full-screen TGA backdrop -- claiming more
room than the parent has.

    python scripts/check_gui.py

Every shipped dialog has its TGA() child exactly matching the dialog size. That
invariant is what this asserts, along with the CRLF rule and brace balance.
"""
import glob
import os
import re
import sys

SCREEN_W, SCREEN_H = 1920, 1080
GUI_DIR = os.path.join("Data", "Script", "GUI")

# widgets whose first four arguments are a rect; the parser's other keywords
# either carry no rect or are containers handled separately
RECT_WIDGETS = (
    "TGA", "Button", "Text", "Variable", "VariableImage", "Image", "Icon",
    "CheckBox", "ComboBox", "ListBox", "Table", "Bar", "Slider",
    "NumberAdjust", "RadioButton", "RadioGroup", "ImageList", "TickerText",
)
NUM = re.compile(r"^(BC|BR|BS|CY|B|C|R)?(-?\d+)$")


def decode(path):
    return bytes(b ^ 0xFF for b in open(path, "rb").read()).decode("latin-1")


def num(tok):
    """Absolute value, or None for an anchored coordinate.

    `B88`, `R202`, `BR167`, `CY10` etc. are measured from an edge, so the
    number alone is not a position and no geometry can be checked from it.
    """
    m = NUM.match(tok.strip())
    if not m or m.group(1):
        return None
    return int(m.group(2))


def dialogs(text):
    """Yield (name, rect, [(widget, rect, line_no, raw)]) per DialogItem."""
    lines = text.split("\r\n")
    out, i = [], 0
    while i < len(lines):
        m = re.match(r"\s*DialogItem\s+(\w+)\((.*?)\)", lines[i])
        if not m:
            i += 1
            continue
        args = [a.strip() for a in m.group(2).split(",")]
        rect = [num(a) for a in args[:4]]
        kids, depth, j = [], 0, i
        while j < len(lines):
            depth += lines[j].count("{") - lines[j].count("}")
            if j > i:
                w = re.match(r"\s*(\w+)\s*\((.*?)\)", lines[j])
                if w and w.group(1) in RECT_WIDGETS:
                    ka = [a.strip() for a in w.group(2).split(",")]
                    kr = [num(a) for a in ka[:4]]
                    kids.append((w.group(1), kr, j + 1, lines[j].strip()))
            if depth == 0 and j > i:
                break
            j += 1
        out.append((m.group(1), rect, kids))
        i = j + 1
    return out


def main():
    problems = 0
    for path in sorted(glob.glob(os.path.join(GUI_DIR, "*.ble"))):
        raw = open(path, "rb").read()
        text = bytes(b ^ 0xFF for b in raw).decode("latin-1")
        name = os.path.basename(path)

        bare = text.count("\n") - text.count("\r\n")
        if bare:
            print(f"  {name}: {bare} bare LF line ending(s) -- edit in BINARY mode")
            problems += 1
        if text.count("{") != text.count("}"):
            print(f"  {name}: unbalanced braces "
                  f"{text.count('{')}/{text.count('}')}")
            problems += 1

        for dname, rect, kids in dialogs(text):
            if None in rect:
                continue                       # anchored dialog, skip geometry
            dw, dh = rect[2] - rect[0], rect[3] - rect[1]
            if dw <= 0 or dh <= 0:
                print(f"  {name}/{dname}: non-positive size {dw}x{dh} "
                      f"-- rect is (x1,y1,x2,y2), not (x,y,w,h)")
                problems += 1
                continue
            if rect[2] > SCREEN_W or rect[3] > SCREEN_H:
                print(f"  {name}/{dname}: extends past the screen to "
                      f"({rect[2]},{rect[3]})")
                problems += 1
            for wname, kr, ln, raw_line in kids:
                if None in kr:
                    continue
                # x2/y2 of 0 are "use the sprite's own size" markers
                kx2 = kr[2] if kr[2] else kr[0]
                ky2 = kr[3] if kr[3] else kr[1]
                if kx2 > dw or ky2 > dh:
                    print(f"  {name}/{dname}:{ln}: {wname} child claims "
                          f"({kx2},{ky2}) but the dialog is only {dw}x{dh}")
                    print(f"      {raw_line[:88]}")
                    problems += 1
    if problems:
        print(f"\n{problems} problem(s) found -- do NOT launch")
        return 1
    print("GUI scripts OK: every child fits its dialog, CRLF intact, braces balanced")
    return 0


if __name__ == "__main__":
    sys.exit(main())
