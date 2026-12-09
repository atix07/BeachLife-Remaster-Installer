#!/usr/bin/env python3
"""Assemble `payload/` — everything the frozen installer carries.

Run from the installer root (the folder this repo's `.git` lives in):

    python tools/make_ble_diffs.py      # dev only, if a .ble changed
    python tools/build_payload.py

`payload/` is what gets bundled into the exe:

    scripts/        the toolchain, copied verbatim
    ble/            the forward-only script patches (installer/data/ble)
    disc/           english.json, the manifest of a clean English install
                    (paths, sizes and md5 sums only; no game data)
    screens/        the finished 1920x1080 TGAs
    islands/        scenarioscreen_lit.png and _faded.png, which
                    make_islands.py cuts the twelve island frames out of
    wrapper/        ddraw.dll and DDrawCompat's ISC licence
    config/         both .ini files
    render/         BeachLifeRender.dll and its ini (refused when stale)
    loader/         the loader (ijl15.dll), the four patch files, and their
                    records LOADER.json and PATCH.json (refused when stale)
    launcher/       the launcher's art and its font (assets/launcher, whole)

Everything comes from `assets/` and `installer/data/`, both committed, so
this repo builds a release **without a copy of the game present**. That is
what makes it publishable on its own.

NOTHING GAME-DERIVED SHIPS HERE, and that is the point:

* the screens are our own remasters, not the game's art
* the island PNGs are the two source charts we produced
* the `.ble` patches carry only our own lines (see installer/ble_diff.py)
* fonts, cursors, sprites and the exe are all GENERATED on the player's
  machine from their own copy of the game

`--refresh-assets DIR` re-copies `assets/` from a development install before
building, so the art cannot drift from what the game folder actually has.
`--check` reports what is missing and writes nothing.
"""
import argparse
import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PAYLOAD = "payload"
SCRIPTS_SRC = "scripts"
BLE_SRC = os.path.join("installer", "data", "ble")
LICENCE_SRC = os.path.join("installer", "data", "wrapper", "LICENSE.txt")
DISC_SRC = os.path.join("installer", "data", "disc", "english.json")
WINE_SRC = os.path.join("installer", "data", "wine.json")
PATCHES_SRC = os.path.join("installer", "data", "patches.json")

ASSETS = "assets"
SCREEN_SRC = os.path.join(ASSETS, "screens")
ISLAND_SRC = os.path.join(ASSETS, "islands")
CONFIG_SRC = os.path.join(ASSETS, "config")
WRAPPER_DLL = os.path.join(ASSETS, "ddraw.dll")

RENDER_SRC = os.path.join(ASSETS, "render")
RENDER_FILES = ["BeachLifeRender.dll", "BeachLifeRender.ini"]

# The runtime loader (tools/build_render_dll.py --loader, recorded in
# LOADER.json) and the patch files (tools/build_patch_file.py), one per
# cursors / controls combination, recorded in PATCH.json.
LOADER_SRC = os.path.join(ASSETS, "loader")
LOADER_FILES = ["ijl15.dll", "LOADER.json"] \
    + [f"BeachLifeRemaster-c{c}k{k}.blp" for c in (0, 1) for k in (0, 1)] \
    + ["PATCH.json"]

FONT_SRC = os.path.join(ASSETS, "fonts")
# Free stand-ins for the Windows fonts the font tools read from
# %WINDIR%\Fonts. Key: the Windows file name. Value: the file in assets/fonts.
FONT_STAND_INS = {
    "arial.ttf": "LiberationSans-Regular.ttf",
    "arialbd.ttf": "LiberationSans-Bold.ttf",
    "tahomabd.ttf": "tahomabd.ttf",
}
FONT_EXTRAS = ["LICENSE-Liberation.txt", "COPYING.LIB-Wine.txt", "README.md"]

LAUNCHER_SRC = os.path.join(ASSETS, "launcher")
# What the launcher window draws with; the folder ships whole (licences and
# READMEs included), these are the files a build refuses to go without.
LAUNCHER_FILES = ["sky.jpg", "figure.png", "logo.png", "logomark.png",
                  *(f"loading_{i}.jpg" for i in range(1, 7)),
                  "fonts/Nunito-Regular.ttf", "fonts/Nunito-Bold.ttf",
                  "fonts/Nunito-ExtraBold.ttf", "fonts/OFL.txt"]

ISLAND_ART = ["scenarioscreen_lit.png", "scenarioscreen_faded.png"]
CONFIG_FILES = ["DDrawCompat-BeachLife.ini", "BeachLife.ini"]

# Tools the installer never calls. Development aids; a smaller payload is a
# smaller thing to audit.
#
# NOTE sim_text.py is NOT here. set_version_text.py imports it to measure the
# version badge against its widget box, inside a try/except ImportError that
# returns None -- so leaving it out does not fail, it silently SKIPS the
# check. That check caught a step-ordering bug during development; shipping
# it disabled would be worse than not having it.
SKIP_SCRIPTS = {"test_blsprite.py", "make_loading_screens.py",
                "align_menu.py", "loading_frame.py", "screens_tool.py"}

ALL_TOOL_NAMES = ({f[:-3] for f in os.listdir(os.path.join(ROOT, SCRIPTS_SRC))
                   if f.endswith(".py")}
                  if os.path.isdir(os.path.join(ROOT, SCRIPTS_SRC)) else set())


def die(msg):
    sys.exit(msg)


def copy_tree_files(src, dst, suffix, skip=()):
    os.makedirs(dst, exist_ok=True)
    n = 0
    for name in sorted(os.listdir(src)):
        if not name.lower().endswith(suffix) or name in skip:
            continue
        shutil.copy2(os.path.join(src, name), os.path.join(dst, name))
        n += 1
    return n


def refresh_assets(game_dir):
    """Re-copy the art from a development game install.

    The screens live in the game folder because that is where they are
    installed, and the island charts live in modding/ because that is where
    they are authored. `assets/` is the committed copy the build reads, so it
    has to be refreshed deliberately rather than assumed current.
    """
    game_dir = os.path.abspath(game_dir)
    screens = os.path.join(game_dir, "Data", "Screens")
    islands = os.path.join(game_dir, "modding", "screens_1080p_final")
    if not os.path.isdir(screens):
        die(f"{screens} not found -- is {game_dir} a Beach Life install?")

    n = copy_tree_files(screens, SCREEN_SRC, ".tga")
    print(f"  refreshed {n} screens from {screens}")
    for name in ISLAND_ART:
        src = os.path.join(islands, name)
        if not os.path.isfile(src):
            die(f"missing island art: {src}")
        shutil.copy2(src, os.path.join(ISLAND_SRC, name))
    print(f"  refreshed {len(ISLAND_ART)} island charts")
    for name, src in (("DDrawCompat-BeachLife.ini",
                       os.path.join(game_dir, "DDrawCompat-BeachLife.ini")),
                      ("BeachLife.ini",
                       os.path.join(game_dir, "modding", "dist",
                                    "BeachLife.ini"))):
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(CONFIG_SRC, name))
    # The shipped ini never carries `CpuAffinity`: the installer adds it for
    # the multi-core option, and a dev game root may hold it already.
    shipped_ini = os.path.join(CONFIG_SRC, "DDrawCompat-BeachLife.ini")
    if os.path.isfile(shipped_ini):
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        from installer import steps
        steps.set_cpu_affinity(shipped_ini, False)
    dll = os.path.join(game_dir, "ddraw.dll")
    if os.path.isfile(dll):
        shutil.copy2(dll, WRAPPER_DLL)
    print("  refreshed config and ddraw.dll")


def copy_fonts(payload_dir):
    """payload/fonts/Fonts/<windows name> for each stand-in, plus the licences.

    A Linux install points WINDIR at payload/fonts. Windows never reads them.
    """
    src_dir = os.path.join(ROOT, FONT_SRC)
    out = os.path.join(payload_dir, "fonts")
    os.makedirs(os.path.join(out, "Fonts"), exist_ok=True)
    for win_name, src in FONT_STAND_INS.items():
        shutil.copy2(os.path.join(src_dir, src),
                     os.path.join(out, "Fonts", win_name))
    for name in FONT_EXTRAS:
        shutil.copy2(os.path.join(src_dir, name), os.path.join(out, name))
    return len(FONT_STAND_INS)


def copy_launcher(payload_dir):
    """payload/launcher: assets/launcher as it is, replacing any old copy.

    Built by tools/make_launcher_art.py; installer/gui_art.py and
    installer/gui_fonts.py read it. The number of files copied.
    """
    out = os.path.join(payload_dir, "launcher")
    if os.path.isdir(out):
        shutil.rmtree(out)
    shutil.copytree(os.path.join(ROOT, LAUNCHER_SRC), out)
    return sum(len(files) for _, _, files in os.walk(out))


def require_fresh_render():
    """Refuse to bundle a BeachLifeRender.dll that no longer matches
    native/render (build_render_dll.py --check, hashes only)."""
    if os.path.join(ROOT, "tools") not in sys.path:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
    import build_render_dll
    if build_render_dll.check() != 0:
        die("assets/render or the loader in assets/loader is stale: run "
            "python tools/build_render_dll.py (--loader for the loader)")


def require_fresh_loader():
    """Refuse to bundle assets/loader when either of its records is stale:
    LOADER.json (ijl15.dll against native/loader, as build_render_dll.py
    --check sees it) or PATCH.json (the patch files against the patcher, its
    arguments and the format, build_patch_file.py --check). Hashes only."""
    if os.path.join(ROOT, "tools") not in sys.path:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
    import build_patch_file
    import build_render_dll
    stale = build_render_dll._stale(
        build_render_dll.LOADER_JSON,
        build_render_dll.LOADER_ASSETS / build_render_dll.LOADER_NAME,
        build_render_dll.loader_sources_sha256(), "native/loader")
    for msg in stale:
        print(f"stale: {msg}", file=sys.stderr)
    if stale:
        die("assets/loader/ijl15.dll is stale: run python "
            "tools/build_render_dll.py --loader")
    if build_patch_file.check() != 0:
        die("assets/loader is stale: run python tools/build_patch_file.py "
            "(needs the pristine exe)")


def required_scripts():
    """Every tool installer/steps.py names, so the payload cannot lose one:
    the tools its steps run, and the one the loader step imports.

    Reads `Step.tool`; it does not run anything. An earlier version executed
    every step with exceptions swallowed, which was fine for the tool calls
    but not for the steps that copy files -- they create their destination
    before they fail, and left empty Data/ and modding/ trees behind in this
    repository every time a payload was built.
    """
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from installer import steps

    return {step.tool for step in steps.build(".", PAYLOAD, steps.Options())
            if step.tool} | {steps.SEA_TOOL}


def check_cross_imports(shipped):
    """No shipped tool may import one that was left out.

    Several tools import each other inside a try/except ImportError that
    degrades quietly, so a missing module turns a check off rather than
    failing -- the worst of both.
    """
    names = {f[:-3] for f in shipped if f.endswith(".py")}
    missing = []
    for name in sorted(names):
        with open(os.path.join(PAYLOAD, "scripts", name + ".py"),
                  encoding="utf-8") as f:
            source = f.read()
        for imported in re.findall(r"^\s*import\s+(\w+)", source, re.M):
            if imported in ALL_TOOL_NAMES and imported not in names:
                missing.append(f"{name}.py imports {imported}")
    if missing:
        die("the payload is missing tools that shipped tools import:\n  "
            + "\n  ".join(missing))


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true",
                    help="report what is missing, write nothing")
    ap.add_argument("--refresh-assets", metavar="GAME_DIR", default=None,
                    help="re-copy assets/ from a development game install "
                         "first (default: the parent folder, if it is one)")
    a = ap.parse_args()

    os.chdir(ROOT)

    if a.refresh_assets:
        refresh_assets(a.refresh_assets)

    if not os.path.isdir(BLE_SRC) or not os.listdir(BLE_SRC):
        die(f"{BLE_SRC} is empty -- run tools/make_ble_diffs.py first")

    missing = [p for p in (os.path.join(BLE_SRC, "localised"),
                           SCREEN_SRC, ISLAND_SRC, CONFIG_SRC, WRAPPER_DLL,
                           LICENCE_SRC, RENDER_SRC, DISC_SRC, PATCHES_SRC)
               if not os.path.exists(p)]
    missing += [os.path.join(ISLAND_SRC, n) for n in ISLAND_ART
                if not os.path.isfile(os.path.join(ISLAND_SRC, n))]
    missing += [os.path.join(CONFIG_SRC, n) for n in CONFIG_FILES
                if not os.path.isfile(os.path.join(CONFIG_SRC, n))]
    missing += [os.path.join(FONT_SRC, n)
                for n in [*FONT_STAND_INS.values(), *FONT_EXTRAS]
                if not os.path.isfile(os.path.join(FONT_SRC, n))]
    missing += [os.path.join(RENDER_SRC, n) for n in RENDER_FILES
                if not os.path.isfile(os.path.join(RENDER_SRC, n))]
    missing += [os.path.join(LAUNCHER_SRC, n) for n in LAUNCHER_FILES
                if not os.path.isfile(os.path.join(LAUNCHER_SRC, n))]
    missing += [os.path.join(LOADER_SRC, n) for n in LOADER_FILES
                if not os.path.isfile(os.path.join(LOADER_SRC, n))]
    if missing:
        die("missing inputs:\n  " + "\n  ".join(missing))
    require_fresh_render()
    require_fresh_loader()

    if a.check:
        print("all inputs present")
        return 0

    if os.path.isdir(PAYLOAD):
        shutil.rmtree(PAYLOAD)          # stale files would ship silently

    # The patches go first: steps.build() reads them to decide its plan, and
    # the scripts check below builds that plan.
    n = copy_tree_files(BLE_SRC, os.path.join(PAYLOAD, "ble"), ".diff")
    shutil.copy2(os.path.join(BLE_SRC, "index.json"),
                 os.path.join(PAYLOAD, "ble", "index.json"))
    # The real localised menus' own patches (editions.py, make_ble_diffs.py).
    k = copy_tree_files(os.path.join(BLE_SRC, "localised"),
                        os.path.join(PAYLOAD, "ble", "localised"), ".diff")
    print(f"  ble       {n} patches, {k} localised")

    os.makedirs(os.path.join(PAYLOAD, "disc"), exist_ok=True)
    shutil.copy2(DISC_SRC, os.path.join(PAYLOAD, "disc", "english.json"))
    print("  disc      english.json")
    shutil.copy2(WINE_SRC, os.path.join(PAYLOAD, "wine.json"))
    print("  wine      wine.json")
    # names, sizes, md5s and sources of the official 1.1 patches; never the
    # patches themselves
    shutil.copy2(PATCHES_SRC, os.path.join(PAYLOAD, "patches.json"))
    print("  patches   patches.json")

    n = copy_tree_files(SCRIPTS_SRC, os.path.join(PAYLOAD, "scripts"),
                        ".py", SKIP_SCRIPTS)
    print(f"  scripts   {n} tools")
    shipped = set(os.listdir(os.path.join(PAYLOAD, "scripts")))
    needed = required_scripts()
    if not needed <= shipped:
        die(f"steps.py calls tools the payload does not carry: "
            f"{sorted(needed - shipped)}")
    check_cross_imports(shipped)

    n = copy_tree_files(SCREEN_SRC, os.path.join(PAYLOAD, "screens"), ".tga")
    print(f"  screens   {n} tga")

    os.makedirs(os.path.join(PAYLOAD, "islands"), exist_ok=True)
    for name in ISLAND_ART:
        shutil.copy2(os.path.join(ISLAND_SRC, name),
                     os.path.join(PAYLOAD, "islands", name))
    print(f"  islands   {len(ISLAND_ART)} png")

    os.makedirs(os.path.join(PAYLOAD, "wrapper"), exist_ok=True)
    shutil.copy2(WRAPPER_DLL, os.path.join(PAYLOAD, "wrapper", "ddraw.dll"))
    shutil.copy2(LICENCE_SRC, os.path.join(PAYLOAD, "wrapper", "LICENSE.txt"))
    print("  wrapper   ddraw.dll + ISC licence")

    os.makedirs(os.path.join(PAYLOAD, "config"), exist_ok=True)
    for name in CONFIG_FILES:
        shutil.copy2(os.path.join(CONFIG_SRC, name),
                     os.path.join(PAYLOAD, "config", name))
    print(f"  config    {len(CONFIG_FILES)} ini")

    os.makedirs(os.path.join(PAYLOAD, "render"), exist_ok=True)
    for name in RENDER_FILES:
        shutil.copy2(os.path.join(RENDER_SRC, name),
                     os.path.join(PAYLOAD, "render", name))
    print(f"  render    {len(RENDER_FILES)} files")

    os.makedirs(os.path.join(PAYLOAD, "loader"), exist_ok=True)
    for name in LOADER_FILES:
        shutil.copy2(os.path.join(LOADER_SRC, name),
                     os.path.join(PAYLOAD, "loader", name))
    print(f"  loader    {len(LOADER_FILES)} files")

    n = copy_fonts(PAYLOAD)
    print(f"  fonts     {n} stand-ins + licences")

    n = copy_launcher(PAYLOAD)
    print(f"  launcher  {n} files (art + Nunito)")

    total = sum(os.path.getsize(os.path.join(root, f))
                for root, _, files in os.walk(PAYLOAD) for f in files)
    print(f"\npayload assembled in {PAYLOAD}/  ({total / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
