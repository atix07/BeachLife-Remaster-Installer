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
"""
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from installer import ble_diff                                    # noqa: E402

# Run from the installer root. The game itself is NOT part of this repo, so
# the pristine scripts are looked for in a development install -- by default
# the parent folder, which is where this repo lives during development.
GAME_DIR = os.path.dirname(ROOT)
LIVE = os.path.join(GAME_DIR, "Data", "Script", "GUI")
PRISTINE = os.path.join(GAME_DIR, "modding", "backup", "Script", "GUI")
OUT = os.path.join(ROOT, "installer", "data", "ble")


def main():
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
