#!/usr/bin/env python3
"""Regenerate the shipped `.ble` diffs from the live install.

AUTHORING TOOL -- run on a development machine after any hand edit to a
front-end script, then commit the result:

    python tools/make_ble_diffs.py

It writes `installer/data/ble/<name>.diff`, each carrying only our changed
lines plus three lines of context, and an `index.json` recording the pristine
md5 each diff is valid against.

WHY THIS OUTPUT IS COMMITTED RATHER THAN BUILT
----------------------------------------------
Everything else in the payload can be rebuilt on the player's machine from
their own game data. These diffs cannot: producing one needs the PRISTINE
script, which is game content and is not in the repository. So the diffs are
a source, not a build artefact, and `tools/build_payload.py` copies them into
`payload/` rather than regenerating them.

Shipping the diff is what keeps the installer clean: three lines of context
travel with each change, and none of the rest of the game's script does.

The file list is DERIVED by comparing pristine against live, not hardcoded.
A future edit to a script nobody expected to change would otherwise be
silently left out of the payload.

THE LOCALISED MENUS
-------------------
    python tools/make_ble_diffs.py --localised <folder>

writes `installer/data/ble/localised/MainMenu_<lang>.ble.diff` for every real
localised menu in `<folder>` (a game folder, or its `Data/Script/GUI`), which
must be v1.1: a European copy after the official 1.1 patch. Run it again
after every change to the English `MainMenu.ble.diff`
(tests/test_editions.py fails until it is). Each result is the English
remaster carried onto the localised file:

  - the localised file is mapped to English names (editions.py) and aligned
    with the pristine English one, line for line, its extra lines (the
    `/// <LANGUAGE>` banner) kept where they are;
  - each English hunk replaces the aligned lines, which must equal the
    English ones but for whitespace, or be the `SANDBOX_TITLE` box;
  - the sandbox label gets a 1080p box for the localised sprites (up to
    265x60, wider than English's 232x64): the localised box's size, on the
    English remaster box's centre and top;
  - the result is mapped back to the edition's names.

Anything else that differs is an error: a new difference needs a decision,
not a guess.
"""
import difflib
import hashlib
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from installer import ble_diff, editions                          # noqa: E402

# Run from the installer root. The game itself is NOT part of this repo, so
# the pristine scripts are looked for in a development install -- by default
# the parent folder, which is where this repo lives during development.
GAME_DIR = os.path.dirname(ROOT)
LIVE = os.path.join(GAME_DIR, "Data", "Script", "GUI")
PRISTINE = os.path.join(GAME_DIR, "modding", "backup", "Script", "GUI")
OUT = os.path.join(ROOT, "installer", "data", "ble")
LOCALISED_OUT = os.path.join(OUT, editions.LOCALISED_DIR)

SANDBOX = re.compile(r"^(\s*)VariableImage\((\d+), (\d+), (\d+), (\d+), "
                     r"SANDBOX_TITLE\)$")


def _lines(text):
    return text[:-len(ble_diff.EOL)].split(ble_diff.EOL) if text else []


def _box(line):
    m = SANDBOX.match(line)
    if not m:
        raise ValueError(f"not a SANDBOX_TITLE box: {line!r}")
    return m.group(1), tuple(int(g) for g in m.groups()[1:])


def localised_result(english, english_diff, local, edition, name):
    """The remastered localised script: see the module's docstring."""
    local_text = ble_diff.decode(local)
    pairs = editions._pairs(edition, local_text)               # noqa: SLF001
    for loc, eng in pairs:
        if editions._token(eng).search(local_text):            # noqa: SLF001
            raise ValueError(f"{name}: {eng} already appears beside {loc}")
    e = _lines(ble_diff.decode(english))
    m = _lines(editions._swap(local_text, pairs, forward=True))  # noqa: SLF001

    where = {}
    sm = difflib.SequenceMatcher(None, e, m, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
            where.update({i1 + k: j1 + k for k in range(i2 - i1)})
        elif tag != "insert":
            raise ValueError(f"{name}: English lines {i1 + 1}-{i2} have no "
                             f"counterpart (is this file v1.1?)")
    where[len(e)] = len(m)

    _, hunks = ble_diff._parse(english_diff)                   # noqa: SLF001
    out, pos = [], 0
    for start, count, _digest, new in hunks:
        j = where[start]
        if any(where[start + k] != j + k for k in range(count)):
            raise ValueError(f"{name}: lines the remaster replaces at English "
                             f"line {start + 1} are not together here")
        new = list(new)
        for k in range(count):
            a, b = e[start + k], m[j + k]
            if a == b or a.split() == b.split():
                continue
            if "SANDBOX_TITLE" not in a or "SANDBOX_TITLE" not in b:
                raise ValueError(f"{name} line {j + k + 1} differs from "
                                 f"English line {start + k + 1}: {b!r}")
            new = _sandbox(new, _box(b)[1])
        out += m[pos:j] + new
        pos = j + count
    out += m[pos:]
    text = editions._swap("".join(ln + ble_diff.EOL for ln in out), pairs,
                          forward=False)                       # noqa: SLF001
    return ble_diff.encode(text)


def _sandbox(new, local_box):
    """The remaster's English sandbox lines, for the localised sprites."""
    at = next(i for i, ln in enumerate(new) if "SANDBOX_TITLE" in ln)
    indent, (x1, y1, x2, y2) = _box(new[at])
    w, h = local_box[2] - local_box[0], local_box[3] - local_box[1]
    left = (x1 + x2) // 2 - w // 2
    new[at] = (f"{indent}VariableImage({left}, {y1}, {left + w}, {y1 + h}, "
               f"SANDBOX_TITLE)")
    if at and new[at - 1].strip().startswith("//"):
        new[at - 1] = (f"{indent}// sprite saying if in sandbox mode or not -- "
                       f"the localised ones are up to {w}x{h}, so a box that "
                       f"size on the English one's centre and top")
    return new


def localised(folder):
    """Write the localised menus' patches from the real files in `folder`."""
    gui = os.path.join(folder, "Data", "Script", "GUI")
    if not os.path.isdir(gui):
        gui = folder
    with open(os.path.join(PRISTINE, "MainMenu.ble"), "rb") as f:
        english = f.read()
    with open(os.path.join(OUT, "MainMenu.ble.diff"), encoding="latin-1",
              newline="") as f:
        english_diff = f.read()
    os.makedirs(LOCALISED_OUT, exist_ok=True)
    written = 0
    for edition in editions.EDITIONS[1:]:
        name = edition.main_menu
        path = os.path.join(gui, name)
        if not os.path.isfile(path):
            print(f"  {name:<18} not in {gui}; its patch is left as it is")
            continue
        with open(path, "rb") as f:
            local = f.read()
        try:
            result = localised_result(english, english_diff, local, edition,
                                      name)
        except ValueError as exc:
            sys.exit(str(exc))
        diff = ble_diff.make_diff(local, result, name)
        if ble_diff.apply_diff(local, diff) != result:
            sys.exit(f"{name}: the diff does not reproduce the result")
        with open(os.path.join(LOCALISED_OUT, name + ".diff"), "w",
                  encoding="latin-1", newline="") as f:
            f.write(diff)
        written += 1
        print(f"  {name:<18} {len(diff):>6} bytes of diff, "
              f"{len(_lines(ble_diff.decode(result)))} lines")
    print(f"wrote {written} localised diff(s) to {LOCALISED_OUT}")
    return 0


def main():
    if "--localised" in sys.argv[1:]:
        args = sys.argv[1:]
        at = args.index("--localised")
        if at + 1 >= len(args):
            sys.exit("--localised needs the folder of the real localised menus")
        if not os.path.isdir(PRISTINE):
            sys.exit(f"{PRISTINE} not found: the English pristine MainMenu.ble "
                     f"is needed to align the localised ones with it")
        return localised(args[at + 1])
    if not os.path.isdir(PRISTINE):
        sys.exit(f"{PRISTINE} not found. This is an authoring tool and needs "
                 f"the pristine scripts, which are game content and are not "
                 f"in the repository.")

    names = sorted(n for n in os.listdir(PRISTINE) if n.lower().endswith(".ble"))
    if not names:
        sys.exit(f"no .ble files in {PRISTINE}")

    os.makedirs(OUT, exist_ok=True)
    index, written, unchanged = {}, [], []

    for name in names:
        live_path = os.path.join(LIVE, name)
        if not os.path.exists(live_path):
            sys.exit(f"{name} is in {PRISTINE} but not in {LIVE}")
        with open(os.path.join(PRISTINE, name), "rb") as f:
            original = f.read()
        with open(live_path, "rb") as f:
            modified = f.read()

        if original == modified:
            unchanged.append(name)
            continue

        diff = ble_diff.make_diff(original, modified, name)

        # Prove the diff reproduces the live file before writing it. A diff
        # that does not is worse than no diff at all -- it would apply
        # cleanly on the player's machine and produce a script neither we nor
        # they have ever seen.
        got = ble_diff.apply_diff(original, diff)
        if got != modified:
            sys.exit(f"{name}: the diff does not reproduce the live file")

        with open(os.path.join(OUT, name + ".diff"), "w",
                  encoding="latin-1", newline="") as f:
            f.write(diff)

        index[name] = {
            "pristine_md5": hashlib.md5(original).hexdigest(),
            "result_md5": hashlib.md5(modified).hexdigest(),
            "pristine_size": len(original),
            "result_size": len(modified),
        }
        written.append(name)
        pct = 100.0 * len(diff) / len(modified)
        print(f"  {name:<16} {len(diff):>6} bytes of diff for a "
              f"{len(modified):>6} byte file  ({pct:.0f}%)")

    # Drop diffs for files that no longer differ, or a stale one would keep
    # being applied after the change it encoded was reverted.
    for stale in sorted(os.listdir(OUT)):
        if stale.endswith(".diff") and stale[:-5] not in written:
            os.remove(os.path.join(OUT, stale))
            print(f"  removed stale {stale}")

    with open(os.path.join(OUT, "index.json"), "w", encoding="utf-8",
              newline="\n") as f:
        json.dump(index, f, indent=2, sort_keys=True)
        f.write("\n")

    if unchanged:
        print(f"\nunchanged, no diff needed: {', '.join(unchanged)}")
    print(f"wrote {len(written)} diff(s) + index.json to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
