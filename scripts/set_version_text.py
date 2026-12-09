#!/usr/bin/env python3
"""
set_version_text.py -- the version badge in the main menu's top-right corner.

The badge is a script widget bound to an ENGINE variable, not a text key:

    MainMenu.pis   Variable(1615, 5, 1915, 36, MAIN_VERSION, 5, 0, 1)

`MAIN_VERSION` is resolved by a strcmp chain at VA 0x004CB7DB, which does:

    fld  dword [0x004F4D44]        ; the game version, a float -- 1.1
    push 0x005817AC                ; "MAINMENU_VERSION", a text_uk KEY
    call 0x0049F370                ; format(key_value, version)

So the whole badge is data: the shipped value of `MAINMENU_VERSION` is
`"V %.1f"` and the float is the only number the engine supplies. Anything else
in that string is literal, which is where the remaster version goes.

    "V %.1f"  ->  "Game V%.1f  -  Remaster V1.0"

EXACTLY ONE conversion spec may appear. The formatter is handed one double and
nothing else; a second `%` spec reads whatever follows it on the stack. The
tool refuses to write a template that does not hold exactly one.

Alignment, read from the widget draw at 0x004CB872 and the glyph loop's
prologue at 0x004A002B -- flag bit 1 sets align mode 1, and mode 1 is

    edx = box_width - text_width                (0x004A0123)

i.e. RIGHT-aligned. So the badge hangs off `x2`; widening the box means moving
`x1` left and leaving `x2` alone.

    python scripts/set_version_text.py --show
    python scripts/set_version_text.py --remaster 1.0
    python scripts/set_version_text.py --restore
    python scripts/set_version_text.py --text Data/text_polish.ble                                        --menu Data/Script/GUI/MainMenu_pol.ble ...

`--text` / `--menu` point it at another edition's files. MAINMENU_VERSION is
the exe's key, so it exists in every language's text.

WARNING -- `--restore` restores the WHOLE file from modding/backup/text_uk.ble,
which is pristine. Two tools write into text_uk (this one and
relabel_resolutions.py) and they share that one backup, so restoring either
also throws away the other's edits. Re-run BOTH after any restore:

    python scripts/relabel_resolutions.py --slot0 1280x720 --slot1 1366x768 \
                                  --slot2 1920x1080 --slot3 2560x1440
    python scripts/set_version_text.py --remaster 1.0
"""
import argparse
import os
import re
import shutil
import struct
import sys

TEXT_BLE = os.path.join("Data", "text_uk.ble")
BACKUP = os.path.join("modding", "backup", "text_uk.ble")
MENU_BLE = os.path.join("Data", "Script", "GUI", "MainMenu.ble")

KEY = "MAINMENU_VERSION"
DEFAULT_TEMPLATE = "Game v%.1f  -  Remaster v{remaster}"

# The game version is a static float in .text-adjacent .rdata; VA == file + 0x400000.
GAME_VERSION_OFF = 0x0F4D44
EXE_CANDIDATES = ("BeachLife-backup.exe", "BeachLife.exe",
                  "BeachLife-old.exe")   # legacy name, kept last for old folders

FONT_DIR = os.path.join("Data", "Fonts")

# printf conversion specs, ignoring "%%"
SPEC_RE = re.compile(r"%(?!%)[-+ #0]*[0-9]*(?:\.[0-9]+)?[hlL]?[a-zA-Z]")


def load(path, encoding="utf-16-le"):
    """Decode a .ble. text_uk is UTF-16LE; the GUI scripts are plain 8-bit."""
    with open(path, "rb") as f:
        return bytes(b ^ 0xFF for b in f.read()).decode(encoding)


def use_files(text_path, menu_path):
    """Retarget the tool at another edition's files, with its own backup."""
    global TEXT_BLE, BACKUP, MENU_BLE
    TEXT_BLE, MENU_BLE = text_path, menu_path
    BACKUP = os.path.join("modding", "backup", os.path.basename(text_path))


def save(path, text):
    with open(path, "wb") as f:
        f.write(bytes(b ^ 0xFF for b in text.encode("utf-16-le")))


def value_span(text, key):
    """Byte-span of the VALUE line following "key". The key must never move.
    Blank lines may sit between the two, as in the French text."""
    m = re.search(rf'"{re.escape(key)}"[ \t\r\n]*"', text)
    if m is None:
        sys.exit(f'key "{key}" not found in {TEXT_BLE}')
    start = m.end()
    end = text.find('"', start)
    if end < 0:
        sys.exit(f'unterminated value for "{key}"')
    return start, end


def game_version():
    for exe in EXE_CANDIDATES:
        if os.path.exists(exe):
            with open(exe, "rb") as f:
                f.seek(GAME_VERSION_OFF)
                return round(struct.unpack("<f", f.read(4))[0], 4), exe
    return None, None


def menu_widget():
    """The MAIN_VERSION Variable line, and the font names MainMenu declares.

    Returns (x1, y1, x2, y2, font_index, font_name) or None.
    """
    if not os.path.exists(MENU_BLE):
        return None
    src = load(MENU_BLE, "latin-1")
    fonts = re.findall(r"^\s*Font\(([A-Za-z0-9_]+)\)", src, re.M)
    m = re.search(r"Variable\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,"
                  r"\s*MAIN_VERSION\s*,\s*(\d+)\s*,", src)
    if not m:
        return None
    x1, y1, x2, y2, fi = (int(g) for g in m.groups())
    name = fonts[fi] if fi < len(fonts) else None
    return x1, y1, x2, y2, fi, name


def fits(rendered, box):
    """Measure the rendered badge with the engine's own metrics."""
    if box is None or box[5] is None:
        return None
    try:
        import sim_text
    except ImportError:
        return None
    x1, y1, x2, y2, fi, name = box
    try:
        font = sim_text.Font(FONT_DIR, name)
    except OSError:
        return None
    w = font.measure(rendered)
    ink = max(b - t for l, t, r, b in font.rects if r > l)
    return {"font": name, "pt": font.point_size, "text_w": w, "ink_h": ink,
            "box_w": x2 - x1, "box_h": y2 - y1,
            "min_wrap_h": font.min_wrap_height,
            "index": fi}


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--remaster", default="1.0",
                    help="the remaster version to show (default 1.0)")
    ap.add_argument("--template", default=DEFAULT_TEMPLATE,
                    help="raw value string; {remaster} is substituted and "
                         "exactly one printf spec must remain")
    ap.add_argument("--show", action="store_true", help="print the current value and exit")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--text", default=TEXT_BLE,
                    help=f"the edition's text file (default {TEXT_BLE})")
    ap.add_argument("--menu", default=MENU_BLE,
                    help=f"the edition's main-menu script (default {MENU_BLE})")
    a = ap.parse_args()
    use_files(a.text, a.menu)

    if not os.path.exists(TEXT_BLE):
        sys.exit(f"run this from the game root; {TEXT_BLE} not found")

    if a.restore:
        if not os.path.exists(BACKUP):
            sys.exit(f"no backup at {BACKUP}")
        shutil.copy2(BACKUP, TEXT_BLE)
        print(f"restored {TEXT_BLE}")
        return 0

    text = load(TEXT_BLE)
    start, end = value_span(text, KEY)
    old = text[start:end]

    gv, exe = game_version()
    box = menu_widget()

    if a.show:
        print(f'{KEY} = "{old}"')
        if gv is not None:
            print(f"game version float = {gv}  (from {exe})")
            print(f'renders as "{old % gv}"')
        if box:
            print(f"widget: Variable({box[0]}, {box[1]}, {box[2]}, {box[3]}, "
                  f"MAIN_VERSION, {box[4]}={box[5]}, ...)")
            f = fits(old % gv if gv is not None else old, box)
            if f:
                print(f"  {f['font']} pt{f['pt']}: text {f['text_w']}x{f['ink_h']} "
                      f"in a {f['box_w']}x{f['box_h']} box")
        return 0

    new = a.template.replace("{remaster}", a.remaster)
    specs = SPEC_RE.findall(new)
    if len(specs) != 1:
        sys.exit(f"template must hold exactly one printf spec, found {specs}.\n"
                 "The formatter is given one double and nothing else -- a second\n"
                 "spec reads whatever happens to follow it on the stack.")
    if specs[0] not in ("%.1f", "%f", "%.2f", "%g"):
        print(f"warning: spec {specs[0]} is unusual for a float version")

    rendered = new % gv if gv is not None else new
    print(f'{KEY}: "{old}" -> "{new}"')
    if gv is not None:
        print(f'renders as "{rendered}"   (game version {gv} from {exe})')

    f = fits(rendered, box)
    if f:
        print(f"\nwidget: Variable({box[0]}, {box[1]}, {box[2]}, {box[3]}, "
              f"MAIN_VERSION, {f['index']}={f['font']}, ...)   right-aligned on x2")
        print(f"  text {f['text_w']}x{f['ink_h']}px in a {f['box_w']}x{f['box_h']}px box")
        bad = []
        if f["text_w"] > f["box_w"]:
            bad.append(f"text is {f['text_w'] - f['box_w']}px wider than the box")
        if f["ink_h"] > f["box_h"]:
            bad.append(f"ink is {f['ink_h'] - f['box_h']}px taller than the box")
        if f["box_h"] < f["min_wrap_h"]:
            # not fatal: a short box just takes the single-unwrapped-line path
            print(f"  note: box is under min_wrap_height ({f['min_wrap_h']}px), so "
                  f"the text is drawn as ONE line and clipped rather than wrapped")
        if bad:
            print("\nFAILS:")
            for b in bad:
                print("  " + b)
            print(f"widen the box in {MENU_BLE} (move x1 left; x2 is the anchor)")
            return 1
        print("  fits")

    if a.dry_run:
        print("\n(dry run - nothing written)")
        return 0

    os.makedirs(os.path.dirname(BACKUP), exist_ok=True)
    if not os.path.exists(BACKUP):
        shutil.copy2(TEXT_BLE, BACKUP)
        print(f"backed up -> {BACKUP}")

    save(TEXT_BLE, text[:start] + new + text[end:])
    print(f"\nwrote {TEXT_BLE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
