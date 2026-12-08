#!/usr/bin/env python3
"""Pack a release: the app folder, the README and the licences.

Windows writes dist/Beach-Life-Remaster-Windows.zip, Linux writes
dist/Beach-Life-Remaster-Linux.tar.gz. The names are stable so the site's
releases/latest/download/ links survive every release (the Windows name
changed once, from Beach-Life-Remaster-Installer.zip, with 1.3 and the
repo's rename to BeachLife-Remaster); the version is the
folder inside (BeachLifeRemaster-<version>/).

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
import sys
import tarfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The one version constant: the same number the main-menu badge shows and the
# install manifest records. Read as text so this needs no import of the
# installer package.
with open(os.path.join(ROOT, "installer", "steps.py"), encoding="utf-8") as _f:
    VERSION = next(line.split('"')[1] for line in _f
                   if line.startswith("REMASTER_VERSION = "))
DIST = "dist"
APP = "BeachLifeRemaster"
WINDOWS_ZIP = "Beach-Life-Remaster-Windows.zip"
LINUX_TAR = "Beach-Life-Remaster-Linux.tar.gz"

# (source, name in the archive), under the installer folder.
WINDOWS_EXTRAS = [
    ("README.md", "README.md"),
    ("LICENSE", "LICENSE.txt"),
    ("NOTICE.txt", "NOTICE.txt"),
    (os.path.join("installer", "data", "wrapper", "LICENSE.txt"),
     "DDrawCompat-LICENSE.txt"),
]
# The stand-in fonts' licences travel with the Linux build, which ships them.
LINUX_EXTRAS = [
    ("README.md", "README.md"),
    ("LICENSE", "LICENSE.txt"),
    ("NOTICE.txt", "NOTICE.txt"),
    (os.path.join("payload", "fonts", "LICENSE-Liberation.txt"),
     "LICENSE-Liberation.txt"),
    (os.path.join("payload", "fonts", "COPYING.LIB-Wine.txt"),
     "COPYING.LIB-Wine.txt"),
]


def exe_name(platform):
    """The app's binary for `platform` ("win32" or a Linux one)."""
    return APP if platform.startswith("linux") else APP + ".exe"


def die(msg):
    sys.exit(msg)


def md5_of(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _inputs(root, exe_name, extras):
    app_dir = os.path.join(root, DIST, "BeachLifeRemaster")
    if not os.path.isdir(app_dir):
        die(f"{app_dir} not found -- run pyinstaller first.\n"
            f"If it vanished after a successful build, your anti-virus "
            f"removed it; exclude this folder and build again.")
    if not os.path.isfile(os.path.join(app_dir, exe_name)):
        die(f"{exe_name} is missing from an otherwise complete build -- "
            f"almost certainly quarantined by anti-virus.")
    for src, _ in extras:
        if not os.path.isfile(os.path.join(root, src)):
            die(f"missing {src}")
    return app_dir


def _app_files(app_dir, version):
    """(full path, archive name) for the app folder, renamed with the version."""
    for dirpath, dirs, names in os.walk(app_dir):
        dirs.sort()
        for name in sorted(names):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, app_dir).replace(os.sep, "/")
            yield full, f"BeachLifeRemaster-{version}/{rel}"


def build(platform, root, version):
    """Write the archive for `platform` ("win32" or a Linux one) under
    root/dist and return its path."""
    if platform.startswith("linux"):
        return _build_linux(root, version)
    return _build_windows(root, version)


def _build_windows(root, version):
    app_dir = _inputs(root, exe_name("win32"), WINDOWS_EXTRAS)
    out = os.path.join(root, DIST, WINDOWS_ZIP)
    if os.path.isfile(out):
        os.remove(out)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for full, arc in _app_files(app_dir, version):
            z.write(full, arc)
        for src, arc in WINDOWS_EXTRAS:
            z.write(os.path.join(root, src), arc)
    return out


def tidy(info, main_binary):
    """The tar filter: owner root, no names, and every mode set outright
    (folders and the binary 0755, every other file 0644). The build's own
    modes are not kept: on drvfs every file is 0777."""
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mode = 0o755 if info.isdir() or info.name == main_binary else 0o644
    return info


def _build_linux(root, version):
    exe = exe_name("linux")
    app_dir = _inputs(root, exe, LINUX_EXTRAS)
    out = os.path.join(root, DIST, LINUX_TAR)
    if os.path.isfile(out):
        os.remove(out)
    main_binary = f"BeachLifeRemaster-{version}/{exe}"

    def _tidy(info):
        return tidy(info, main_binary)

    with tarfile.open(out, "w:gz") as t:
        for full, arc in _app_files(app_dir, version):
            t.add(full, arc, recursive=False, filter=_tidy)
        for src, arc in LINUX_EXTRAS:
            t.add(os.path.join(root, src), arc, filter=_tidy)
    return out


def main():
    os.chdir(ROOT)
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", default=VERSION)
    a = ap.parse_args()

    out = build(sys.platform, ROOT, a.version)
    exe = exe_name(sys.platform)
    exe_path = os.path.join(ROOT, DIST, "BeachLifeRemaster", exe)
    print(f"wrote {out}  ({os.path.getsize(out) / 1e6:.1f} MB)")
    print()
    print(f"  {exe:<22} md5 {md5_of(exe_path)}  {os.path.getsize(exe_path)} bytes")
    print(f"  {os.path.basename(out):<22} md5 {md5_of(out)}  {os.path.getsize(out)} bytes")
    print()
    print("Publish the md5 in the README so players can check their download.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
