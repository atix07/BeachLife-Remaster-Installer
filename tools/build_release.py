#!/usr/bin/env python3
"""Zip a release: the installer folder, the README and both licences.

    python tools/make_ble_diffs.py
    python tools/build_payload.py
    pyinstaller --clean --noconfirm BeachLifeRemaster.spec
    python tools/build_release.py

The build is ONEDIR, not onefile, so the release is a folder inside a zip
rather than a bare exe. That is an anti-virus decision: a onefile build
unpacks itself into a temp directory and runs from there, which is what a
dropper does, and Kaspersky deleted the first onefile build of this installer
seconds after it was written. See BeachLifeRemaster.spec.

The md5 this prints goes in the README, so a player can check that the file
they downloaded is the file that was built.
"""
import argparse
import hashlib
import os
import shutil
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The one version constant: the same number the main-menu badge shows and the
# install manifest records. Read as text so this needs no import of the
# installer package.
with open(os.path.join(ROOT, "installer", "steps.py"), encoding="utf-8") as _f:
    VERSION = next(line.split('"')[1] for line in _f
                   if line.startswith("REMASTER_VERSION = "))
DIST = "dist"
APP_DIR = os.path.join(DIST, "BeachLifeRemaster")
APP_EXE = os.path.join(APP_DIR, "BeachLifeRemaster.exe")
OUT = os.path.join(DIST, f"BeachLifeRemaster-{VERSION}.zip")

# (source, name inside the zip). The app folder is added recursively.
EXTRA_FILES = [
    ("README.md", "README.md"),
    ("LICENSE", "LICENSE.txt"),
    (os.path.join("installer", "data", "wrapper", "LICENSE.txt"),
     "DDrawCompat-LICENSE.txt"),
]


def die(msg):
    sys.exit(msg)


def md5_of(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    os.chdir(ROOT)
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", default=VERSION)
    a = ap.parse_args()

    out = os.path.join(DIST, f"BeachLifeRemaster-{a.version}.zip")

    if not os.path.isdir(APP_DIR):
        die(f"{APP_DIR} not found -- run pyinstaller first.\n"
            f"If it vanished after a successful build, your anti-virus "
            f"removed it; exclude this folder and build again.")
    if not os.path.isfile(APP_EXE):
        die(f"{APP_EXE} is missing from an otherwise complete build -- "
            f"almost certainly quarantined by anti-virus.")
    for src, _ in EXTRA_FILES:
        if not os.path.isfile(src):
            die(f"missing {src}")

    if os.path.isfile(out):
        os.remove(out)

    files = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for root, _dirs, names in os.walk(APP_DIR):
            for name in sorted(names):
                full = os.path.join(root, name)
                arc = os.path.join(
                    "BeachLifeRemaster",
                    os.path.relpath(full, APP_DIR))
                z.write(full, arc)
                files += 1
        for src, arc in EXTRA_FILES:
            z.write(src, arc)
            files += 1

    size = os.path.getsize(out)
    print(f"wrote {out}  ({files} files, {size / 1e6:.1f} MB)")
    print()
    print(f"  installer md5  {md5_of(APP_EXE)}")
    print(f"  zip md5        {md5_of(out)}")
    print()
    print("Publish the installer md5 in the README so players can check "
          "their download.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
