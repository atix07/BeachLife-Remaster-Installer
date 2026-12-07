#!/usr/bin/env python3
"""Write, or check, the manifest of a clean English Beach Life install.

Run from the installer root:

    python tools/make_disc_manifest.py --disc ../Beachlife.iso
    python tools/make_disc_manifest.py --disc ../Beachlife.iso --check

The manifest (`installer/data/disc/english.json`) is read from the disc's
`data1.hdr` and holds paths, sizes and md5 sums only: no game data. It is the
one thing derived from the disc that may be committed. `--check` compares
instead of writing and exits 1 on any difference.
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from installer import disc  # noqa: E402

TITLE = "Beach Life, English disc"
MANIFEST = os.path.join(ROOT, "installer", "data", "disc", "english.json")


def render(m):
    """The manifest as bytes: stable, UTF-8, LF, one file per line."""
    lines = ["{",
             f'  "title": {json.dumps(m.title, ensure_ascii=False)},',
             f'  "exe_md5": {json.dumps(m.exe_md5)},',
             '  "files": [']
    last = len(m.files) - 1
    for i, (path, size, md5) in enumerate(m.files):
        lines.append(f"    {json.dumps([path, size, md5], ensure_ascii=False)}"
                     + ("," if i < last else ""))
    lines.append("  ],")
    lines.append(f'  "dirs": {json.dumps(list(m.dirs), ensure_ascii=False)}')
    lines.append("}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def summary(m):
    return (f"{len(m.files)} files, {m.total_bytes:,} bytes, "
            f"{len(m.dirs)} empty folders")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--disc", required=True, metavar="ISO_OR_FOLDER")
    ap.add_argument("--check", action="store_true",
                    help="compare with the committed manifest, write nothing")
    a = ap.parse_args()

    try:
        with disc.open_source(a.disc) as src:
            found = disc.layout(src)
    except Exception as e:       # DiscError, KeyError (no header), CabError
        print(f"cannot read the disc: {e!r}", file=sys.stderr)
        return 1
    found = disc.Manifest(TITLE, found.exe_md5, found.files, found.dirs)

    if a.check:
        try:
            have = disc.load_manifest(MANIFEST)
        except disc.DiscError as e:
            print(f"cannot read the manifest: {e}")
            return 1
        problems = []
        for what in ("title", "exe_md5"):
            if getattr(have, what) != getattr(found, what):
                problems.append(f"{what}: manifest {getattr(have, what)!r}, "
                                f"disc {getattr(found, what)!r}")
        mine, theirs = {f[0]: f for f in have.files}, {f[0]: f for f in found.files}
        problems += [f"only in the manifest: {p}" for p in sorted(mine.keys() - theirs.keys())]
        problems += [f"only on the disc: {p}" for p in sorted(theirs.keys() - mine.keys())]
        problems += [f"differs: {p}: manifest {mine[p][1:]}, disc {theirs[p][1:]}"
                     for p in sorted(mine.keys() & theirs.keys()) if mine[p] != theirs[p]]
        if have.dirs != found.dirs:
            problems.append(f"dirs: manifest {list(have.dirs)}, disc {list(found.dirs)}")
        try:
            with open(MANIFEST, "rb") as f:
                if f.read() != render(found) and not problems:
                    problems.append("the file is not in the tool's format: "
                                    "regenerate it")
        except OSError:
            pass
        if problems:
            print("\n".join(problems))
            return 1
        print("manifest matches the disc")
        return 0

    os.makedirs(os.path.dirname(MANIFEST), exist_ok=True)
    with open(MANIFEST, "wb") as f:
        f.write(render(found))
    print(f"wrote {os.path.relpath(MANIFEST, ROOT)}")
    print(summary(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
