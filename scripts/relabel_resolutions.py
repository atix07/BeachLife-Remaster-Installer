#!/usr/bin/env python3
"""
relabel_resolutions.py -- fix the resolution labels in the Video options list.

patch_beachlife.py retargets slots 2 and 3, but the combobox labels come from
Data/text_uk.ble, which is UTF-16LE text under the same NOT cipher as the .ble
scripts. Entries look like:

    "1024_768"
    "1024x768"

The first line is the lookup KEY the engine asks for -- it must not change.
Only the second line, the displayed string, is rewritten.

    python scripts/relabel_resolutions.py --slot2 1920x1080 --slot3 2560x1440
    python scripts/relabel_resolutions.py --restore
    python scripts/relabel_resolutions.py --text Data/text_german.ble ...

`--text` points it at another edition's text file. The keys are the exe's, so
they are the same in every language; each file gets its own backup.
"""
import argparse
import os
import re
import shutil
import sys

TEXT_BLE = os.path.join("Data", "text_uk.ble")
BACKUP = os.path.join("modding", "backup", "text_uk.ble")

# slot -> the lookup key the engine asks for. These keys are baked into the
# combobox table in the exe and must never change; only the value line does.
KEYS = {0: "640_480", 1: "800_600", 2: "1024_768", 3: "1280_960"}


def use_text_file(path):
    """Retarget the tool at another edition's text file, with its own backup."""
    global TEXT_BLE, BACKUP
    TEXT_BLE = path
    BACKUP = os.path.join("modding", "backup", os.path.basename(path))


def load():
    with open(TEXT_BLE, "rb") as f:
        return bytes(b ^ 0xFF for b in f.read()).decode("utf-16-le")


def save(text):
    data = text.encode("utf-16-le")
    with open(TEXT_BLE, "wb") as f:
        f.write(bytes(b ^ 0xFF for b in data))


def relabel(text, key, new_label):
    """Replace only the value line following "key". Blank lines may sit
    between the two (the French text has them on two of the four keys); they
    are kept."""
    m = re.search(rf'"{re.escape(key)}"[ \t\r\n]*"', text)
    if m is None:
        raise SystemExit(f'key "{key}" not found in {TEXT_BLE}')
    start = m.end()
    end = text.find('"', start)
    if end < 0:
        raise SystemExit(f'unterminated value for "{key}"')
    old = text[start:end]
    return text[:start] + new_label + text[end:], old


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--slot0", help="new label for the old 640x480 entry")
    ap.add_argument("--slot1", help="new label for the old 800x600 entry")
    ap.add_argument("--slot2", help="new label for the old 1024x768 entry")
    ap.add_argument("--slot3", help="new label for the old 1280x960 entry")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--text", default=TEXT_BLE,
                    help=f"the edition's text file (default {TEXT_BLE})")
    ap.add_argument("--show", action="store_true", help="print current labels and exit")
    a = ap.parse_args()
    use_text_file(a.text)

    if not os.path.exists(TEXT_BLE):
        sys.exit(f"run this from the game root; {TEXT_BLE} not found")

    if a.restore:
        if not os.path.exists(BACKUP):
            sys.exit(f"no backup at {BACKUP}")
        shutil.copy2(BACKUP, TEXT_BLE)
        print(f"restored {TEXT_BLE}")
        return

    text = load()
    wanted = {s: getattr(a, f"slot{s}") for s in KEYS}

    if a.show or not any(wanted.values()):
        for slot, key in sorted(KEYS.items()):
            _, cur = relabel(text, key, "")
            print(f'slot {slot}  key "{key}"  currently displays "{cur}"')
        return

    os.makedirs(os.path.dirname(BACKUP), exist_ok=True)
    if not os.path.exists(BACKUP):
        shutil.copy2(TEXT_BLE, BACKUP)
        print(f"backed up -> {BACKUP}")

    for slot in sorted(KEYS):
        new = wanted[slot]
        if not new:
            continue
        text, old = relabel(text, KEYS[slot], new)
        print(f'slot {slot}  "{old}" -> "{new}"')

    save(text)
    print(f"wrote {TEXT_BLE}")


if __name__ == "__main__":
    main()
