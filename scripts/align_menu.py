#!/usr/bin/env python3
"""
Re-align the front-end menu buttons to the rules painted in the screen art.

    python scripts/align_menu.py --check
    python scripts/align_menu.py
    python scripts/align_menu.py --dry-run

The menu items are sprites (a pill plate with a label, 232x46) placed at
absolute coordinates in MainMenu.ble. The screen art has a thin bright rule
leading in from the left for each item, and the shipped relationship is

    rule_y == button_y + 22

i.e. the rule runs through the sprite's vertical centre and visually meets the
left edge of the pill. Get it wrong and the line strikes the pill high or low.

> **Rules move whenever the art is restyled. Always re-detect, never reuse.**
> This script exists because that is easy to forget: a restyle that "looks
> basically the same" moved every rule 7-10px and nothing would have flagged it.

Detection is the method recorded in docs/reference/front-end.md 4c: a row's mean luminance minus
the mean of the rows 6px above and below, peak-picked down the left half of the
screen where the rules run and the sprites do not. It reproduces the previous
art's documented rules (596/666/739/813/889 for mainmenu) exactly, which is the
regression test -- --check reports it.

Only the Y coordinate is touched. X is a design stagger, not derived from
anything detectable, and the sprites' x2/y2 are the 0 markers meaning "use the
sprite's own size" -- never scale those (docs/reference/front-end.md 4c).
"""

import argparse
import os
import re
import shutil
import sys

import numpy as np
from PIL import Image

import ble_tool

GUI_BLE = os.path.join("Data", "Script", "GUI", "MainMenu.ble")
GUI_BAK = os.path.join("modding", "backup", "Script", "GUI", "MainMenu.ble")
FINAL = os.path.join("modding", "screens_1080p_final")
CANVAS = (1920, 1080)

# Where the lead-in rules live, and how many items each menu has. The search
# band is deliberately left of the pills so the sprites cannot be detected.
MENUS = {
    "MainMenu": dict(art="mainmenu", items=5, band=(300, 800), rows=(520, 960)),
    "ExtrasScreen": dict(art="extrascreen", items=2, band=(300, 700), rows=(600, 820)),
}

CENTRE_OFFSET = 22          # rule_y - button_y, from the shipped art


def rule_rows(path, band, rows, want):
    """The `want` strongest rule rows in `rows`, using the docs/reference/front-end.md 4c method."""
    lum = np.array(Image.open(path).convert("RGB")
                   .resize(CANVAS, Image.LANCZOS)).astype(float).mean(axis=2)
    strip = lum[:, band[0]:band[1]]
    score = np.zeros(CANVAS[1])
    for y in range(6, CANVAS[1] - 6):
        score[y] = strip[y].mean() - (strip[y - 6].mean() + strip[y + 6].mean()) / 2
    peaks = []
    for y in range(*rows):
        if score[y] > 3 and score[y] >= score[max(0, y - 5):y + 6].max():
            peaks.append((y, float(score[y])))
    merged = []
    for y, v in peaks:
        if merged and y - merged[-1][0] <= 8:
            if v > merged[-1][1]:
                merged[-1] = [y, v]
        else:
            merged.append([y, v])
    merged.sort(key=lambda p: -p[1])
    top = sorted(p[0] for p in merged[:want])
    return top, merged


def buttons(text, dialog):
    """(x, y, sprite, whole-line-span) for each Button in `dialog`, in order."""
    m = re.search(rb"^DialogItem[ \t]+" + dialog.encode() + rb"\(", text, re.MULTILINE)
    if not m:
        sys.exit(f"{GUI_BLE}: no DialogItem {dialog}")
    end = text.find(b"\r\n}\r\n", m.start())
    body = text[m.start():end]
    out = []
    for b in re.finditer(rb"Button\(\s*(\d+)\s*,\s*(\d+)\s*,\s*0\s*,\s*0\s*,\s*([A-Za-z0-9_]+)",
                         body):
        out.append(dict(x=int(b.group(1)), y=int(b.group(2)),
                        sprite=b.group(3).decode(),
                        start=m.start() + b.start(), end=m.start() + b.end(),
                        raw=body[b.start():b.end()]))
    return out


def plan(text, dialog, cfg):
    """Which buttons move, and to where. Returns (rows, entries, note)."""
    art = os.path.join(FINAL, cfg["art"] + ".png")
    if not os.path.exists(art):
        return None, None, f"no source art {art}"
    bts = buttons(text, dialog)
    # The corner-anchored 'back' button is not on a rule; it sits at a fixed
    # margin. Anything far left of the menu column is left alone.
    menu = [b for b in bts if b["x"] > 400]
    rows, _ = rule_rows(art, cfg["band"], cfg["rows"], cfg["items"])
    if len(rows) != len(menu):
        return rows, None, (f"found {len(rows)} rules but {len(menu)} menu "
                            f"buttons -- refusing to guess")
    entries = []
    for b, r in zip(menu, rows):
        entries.append(dict(b, rule=r, new_y=r - CENTRE_OFFSET))
    return rows, entries, None


def apply(text, entries):
    """Rewrite each Button's y. Done back-to-front so offsets stay valid."""
    for e in sorted(entries, key=lambda e: -e["start"]):
        if e["new_y"] == e["y"]:
            continue
        old = e["raw"]
        new = re.sub(rb"^(Button\(\s*\d+\s*,\s*)\d+",
                     lambda m: m.group(1) + str(e["new_y"]).encode(), old)
        if new == old:
            sys.exit(f"could not rewrite {old!r}")
        text = text[:e["start"]] + new + text[e["end"]:]
    return text


def read():
    with open(GUI_BLE, "rb") as f:
        return ble_tool.flip(f.read())


def cmd(check, dry_run):
    text = read()
    all_entries = []
    ok = True
    for dialog, cfg in MENUS.items():
        rows, entries, note = plan(text, dialog, cfg)
        print(f"{dialog}  ({cfg['art']}.tga)")
        if note:
            print(f"  {note}   rules found: {rows}")
            ok = False
            continue
        print(f"  rules at {rows}")
        for e in entries:
            move = e["new_y"] - e["y"]
            flag = "ok" if move == 0 else f"MOVE {move:+d}"
            print(f"    {e['sprite']:24} x={e['x']:<5} y {e['y']:>4} -> "
                  f"{e['new_y']:<4}  rule {e['rule']}   {flag}")
        all_entries += entries
    if not ok:
        return False

    moving = [e for e in all_entries if e["new_y"] != e["y"]]
    if not moving:
        print("\nAll buttons already match the art.")
        return True
    if check:
        print(f"\n{len(moving)} button(s) out of alignment. Run without "
              f"--check to fix.")
        return True

    text = apply(text, all_entries)
    if dry_run:
        print(f"\n(dry run - would move {len(moving)} button(s))")
        return True
    if not os.path.exists(GUI_BAK):
        os.makedirs(os.path.dirname(GUI_BAK), exist_ok=True)
        shutil.copy2(GUI_BLE, GUI_BAK)
        print(f"\n  backed up {GUI_BLE} -> {GUI_BAK}")
    with open(GUI_BLE, "wb") as f:
        f.write(ble_tool.flip(text))
    print(f"  wrote {GUI_BLE}: {len(moving)} button(s) moved")
    print("\nNext:")
    print("  python scripts/check_gui.py           # MUST pass")
    return True


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true",
                    help="report alignment, change nothing")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if not os.path.exists(GUI_BLE):
        sys.exit(f"run from the game root; {GUI_BLE} not found")
    return 0 if cmd(a.check, a.dry_run) else 1


if __name__ == "__main__":
    sys.exit(main())
