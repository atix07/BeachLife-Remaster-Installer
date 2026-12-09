#!/usr/bin/env python3
"""
check_gui.py -- check every Data/Script/GUI/*.ble against the game's parser.

Run this after ANY edit to Data/Script/GUI/*.ble and before launching. Two
mistakes in a GUI script end the game with no message at all, and both have
happened:

  - a child widget reaching past its parent (a dialog shrunk without its
    TGA backdrop; the 1.5x HUD's TowerInfo radio button, 1 px too low):
    GUIManager::Read_in_bounds (0x004AAD30) calls exit(0);
  - a negative number: the parser has no minus sign and reads "-66" as -234.

    python installer/scripts/check_gui.py
    python installer/scripts/check_gui.py --skip MainMenu_ita.ble   # leave one out

The rules are modelled in gui_parse.py (anchors, Define bodies, tabs, tables'
scroll rects), and tests/test_gui_parse.py runs the real 0x004AAD30 on every
rect to keep the model honest. Each file is checked at the screen size(s) it
is used at (gui_parse.screens_for): the HUD tier scripts GUI15/GUI20 at
1920x1080 / 2560x1440, the stock HUD scripts at 1920x1080 and 1280x720, and
the front-end scripts at 1920x1080. Every DialogItem must also be fully on
that screen. Plus the CRLF rule and brace balance.
"""
import argparse
import glob
import os
import sys

import gui_parse

GUI_DIR = os.path.join("Data", "Script", "GUI")


def check_file(path):
    """Problems in one script, as printable lines."""
    raw = open(path, "rb").read()
    text = gui_parse.decode(raw)
    name = os.path.basename(path)
    out = []
    bare = text.count("\n") - text.count("\r\n")
    if bare:
        out.append(f"{name}: {bare} bare LF line ending(s) -- edit in BINARY mode")
    if text.count("{") != text.count("}"):
        out.append(f"{name}: unbalanced braces {text.count('{')}/{text.count('}')}")
    for w, h in gui_parse.screens_for(name):
        out += [f"{name} at {w}x{h}: {v}" for v in gui_parse.violations(text, w, h)]
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skip", action="append", default=[], metavar="SCRIPT",
                    help="a script to leave unchecked (repeatable): the "
                         "installer's, for a language it did not remaster")
    a = ap.parse_args()
    skip = {n.lower() for n in a.skip}
    problems = 0
    for path in sorted(glob.glob(os.path.join(GUI_DIR, "*.ble"))):
        if os.path.basename(path).lower() in skip:
            continue
        for p in check_file(path):
            print("  " + p)
            problems += 1
    if problems:
        print(f"\n{problems} problem(s) found -- do NOT launch")
        return 1
    print("GUI scripts OK: the parser accepts every widget at each file's "
          "screen size, no negative numbers, every dialog on screen, CRLF "
          "intact, braces balanced")
    return 0


if __name__ == "__main__":
    sys.exit(main())
