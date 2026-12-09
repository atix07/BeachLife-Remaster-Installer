"""The install sequence, as a flat list of labelled, runnable steps.

Order matters, and most of it is forced rather than chosen:

* the loader goes in first: `BeachLife.exe` itself is never written (the
  loader patches the game in memory), so step 1 only puts the original exe
  back over an older install's patched one, then installs the loader and the
  patch file for the chosen options
* fonts and cursors are GENERATED from the player's own game files, so they
  need the originals still in place
* the island sprites are re-cut from art that has to be on disk first, and
  `make_islands.py` reads the ORIGINAL frames as reference masks -- so the
  export has to happen before any sprite import changes the archive
* every sprite import goes last, because `--import` appends to the 467 MB
  `.dat` and rewrites the header; anything that reads the archive afterwards
  sees the new art

`make_scenario_pics.py`, `make_camera_frame.py` and `make_fe_buttons.py`
export their own source frames -- the latter two prefer the pristine backup
archive specifically so re-running cannot compound a scale -- so they need no
separate export step. `make_islands.py` does not, and says so, which is why
there is one export step and not four.

WHAT IS *NOT* HERE
------------------
`make_loading_screens.py` is not run. The extra `LoadingScreen3..6` dialogs
already arrive with the `MainMenu.ble` patch, so cloning them again would
duplicate them. All six `loading_*.tga` files ship as finished art instead.

`screens_tool.py --normalise/--import` is not run either. Finished TGAs are
25 MB against 42 MB of source PNGs, and `--import` writes into an EXISTING
file -- it reads the target's header first -- so `loading_3..6.tga` would
have to be seeded before it could work at all. Copying finished files is
smaller, faster and has fewer ways to go wrong. The two `scenarioscreen`
PNGs still ship, because `make_islands.py` cuts the island frames from them.
"""
import errno
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from installer import backup, blp, editions, manifest
from installer.editions import ENGLISH
from installer.preflight import (BACKUP_NAME, EXE_NAME, LEGACY_BACKUP_NAME,
                                 is_v11_build)

SLOTS = ["1280x720", "1366x768", "1920x1080", "2560x1440"]
FRONTEND = "1920x1080"
CURSOR_SIZE = 48
LOADING_SCREENS = 6
CREDITS_FONT = "5,6,21"
FONT_SCALE = "1.5"
REMASTER_VERSION = "2.0"

ISLAND_SPRITES = [f"ui3_fe_ss_island{i}" for i in range(1, 13)]
CAMERA_SPRITES = ["ui3_cam_c_top", "ui3_cam_c_bottom", "ui3_cam_c_left",
                  "ui3_cam_c_right", "ui3_cam_c_filmstrip"]
BUTTON_SPRITES = ["ui3_fe_ss_back_e", "ui3_fe_ss_letsgo_e", "ui3_fe_ex_back_e"]
PHOTO_SPRITE = "ui3_fe_is_pics_large"

# make_islands.py cuts every island frame out of these two, and requires them
# to be pixel-registered to each other.
ISLAND_ART = ["scenarioscreen_lit.png", "scenarioscreen_faded.png"]
ISLAND_ART_DIR = Path("modding") / "screens_1080p_final"


@dataclass
class Options:
    resolution: str = "1920x1080"
    controls: bool = True
    cursors: bool = True
    wrapper: bool = True
    # BeachLife.ini [Video] HudScale: a HUD_SCALES key, or None to keep the
    # player's value (adding `auto` when there is none).
    hud_scale: str | None = None
    # DDrawCompat's DisplayFilter: a DISPLAY_FILTERS key.
    display_filter: str = "smooth"
    # BeachLifeRender.dll (the multi-core software renderer) and DDrawCompat's
    # `CpuAffinity = app`. Off is exactly the single-core setup the remaster
    # shipped before.
    multicore: bool = True
    # "wine" installs no DDrawCompat (it crashes under Wine, whose own
    # DirectDraw works); `wrapper` and `display_filter` are ignored then.
    target: str = "windows"
    # BeachLife.ini [Language] Language=, by edition name ("German"): one of
    # the languages the install remastered (Options -> Language, a disc's
    # chosen language). "" keeps the folder's own.
    language: str = ""


TARGETS = ("windows", "wine")
DDRAWCOMPAT_FILES = ("ddraw.dll", "DDrawCompat-LICENSE.txt",
                     "DDrawCompat-BeachLife.ini")


# HudScale is a CEILING on the tier the resolution picks (1x below 1920x1080,
# 1.25x from it, 1.75x from 2560x1440; docs hud.md), never a floor. So 1.75
# would behave exactly like auto and is not offered. Value -> label.
HUD_SCALES = {"auto": "Auto", "1.25": "Up to 1.25x", "1": "Classic (1x)"}

# DDrawCompat's upscale shader; "smooth" is the shipped value.
DISPLAY_FILTERS = {"smooth": "bilinear(50)", "sharp": "bicubic",
                   "pixel": "integer"}
FILTER_LABELS = {"smooth": "Smooth", "sharp": "Sharp",
                 "pixel": "Pixel-perfect"}


@dataclass
class Step:
    label: str
    run: Callable[[], None]
    # The tool this step invokes, when it invokes one. Recorded rather than
    # discovered: tools/build_payload.py needs the list of scripts the
    # sequence depends on, and used to get it by RUNNING every step with
    # exceptions swallowed. Several steps create directories before they
    # fail, so that probe quietly left empty Data/ and modding/ trees in the
    # repository. Naming the tool costs one field and executes nothing.
    tool: str | None = None


def _wxh(text: str) -> tuple[int, int]:
    w, h = text.lower().split("x")
    return int(w), int(h)


def patch_kwargs(cursors: bool, controls: bool) -> dict:
    """The patcher's arguments for an install, as keyword arguments for
    patch_beachlife.patch_image, from the constants above. No install step
    runs the patcher: tools/build_patch_file.py builds the four patch files
    the loader step installs with exactly these."""
    return {
        "targets": {i: _wxh(r) for i, r in enumerate(SLOTS)},
        "zoom_fix": 0,
        "camera_fix": True,
        "frontend": _wxh(FRONTEND),
        "loading_bar": _wxh(FRONTEND),
        "loading_screens": LOADING_SCREENS,
        "photo_mode": True,
        "credits_font": tuple(int(v) for v in CREDITS_FONT.split(",")),
        "cursors": CURSOR_SIZE if cursors else None,
        "controls": bool(controls),
        "wide_zoom": True,
        "hud_scale": True,
        "fast_render": True,
    }


def _remastered(edition, languages) -> list:
    """The languages to remaster, in `EDITIONS` order: `languages`, or the
    current `edition` alone. The current one must be among them."""
    chosen = [edition] if languages is None else list(languages)
    if edition not in chosen:
        raise ValueError(f"the current language {edition.name} is not among "
                         f"the languages to remaster "
                         f"({', '.join(e.name for e in chosen)})")
    return [e for e in editions.EDITIONS if e in chosen]


def _skipped(langs, left_out) -> tuple[list[str], list[str]]:
    """(HUD scripts, GUI scripts) of the left-out languages that no
    remastered language loads: make_hud_tier builds no tier from those, and
    check_gui leaves them alone. A HUD script no held language loads at all
    (GUI_Polish.ble in an English folder) is still built, as it always was."""
    keep = {n for e in langs for n in (e.main_menu, e.gamewon, e.hud)}
    out = [e for e in left_out if e not in langs]
    huds = sorted({e.hud for e in out} - keep)
    scripts = sorted({n for e in out for n in (e.main_menu, e.gamewon, e.hud)}
                     - keep)
    return huds, scripts


def build(game_dir, payload_dir, options, log=None,
          edition=ENGLISH, languages=None, left_out=()) -> list[Step]:
    """The whole install, as steps that can be run and counted.

    `edition` is the language the game loads (preflight detects it, or the
    player chose it). `languages` are every language to remaster
    (preflight's `Report.languages`, as editions; None: `edition` alone);
    `left_out` the ones the folder holds that the dry run left out. Each
    remastered language gets its own text (labels, badge), menu scripts (a
    script two languages share, once), buttons and menu fonts (one pair per
    font family: FeFont16/16b from GuiFont8/8b, FeFontPol16/16b from
    GuiFontPol8/8b). A left-out language gets nothing, and its HUD tiers
    are not built. With one language the plan is exactly the one-language
    install's.
    """
    from installer.runner import run_tool

    if options.target not in TARGETS:
        raise ValueError(
            f"unknown target {options.target!r}; expected one of TARGETS {TARGETS}")
    langs = _remastered(edition, languages)
    left_out = [e if isinstance(e, editions.Edition) else editions.by_name(e)
                for e in left_out]
    skip_huds, skip_scripts = _skipped(langs, left_out)
    game_dir, payload_dir = Path(game_dir), Path(payload_dir)
    scripts_dir = payload_dir / "scripts"
    plan: list[Step] = []

    def tool(label, script, argv):
        plan.append(Step(label, lambda: run_tool(
            script, argv, game_dir, scripts_dir, log), tool=script))

    def action(label, fn):
        plan.append(Step(label, fn))

    def named(label, e):
        """The label, with the language when there is more than one."""
        return f"{label} ({e.name})" if len(langs) > 1 else label

    # --- 1. the executable -------------------------------------------------
    # BeachLife.exe stays the player's original: the loader (installed as
    # ijl15.dll) patches the game in memory from BeachLifeRemaster.blp. An
    # older install's patched exe is replaced by its pristine backup first.
    action("Putting the original game executable back", _exe_restorer(game_dir))
    action("Installing the remaster loader",
           _loader_installer(game_dir, payload_dir, options, log))
    # Beside the exe; the patched game looks for it at start-up and runs
    # its original code when it is not there.
    if options.multicore:
        action("Installing the multi-core renderer",
               _renderer_installer(game_dir, payload_dir))
    else:
        # Off means no DLL beside the exe, whatever an earlier install left.
        action("Removing any old renderer files", _renderer_remover(game_dir))

    # The binary slots, these labels and DDrawCompat's SupportedResolutions
    # must all agree or a mode is listed but dead. Every language's own text.
    for e in langs:
        tool(named("Updating the resolution list", e), "relabel_resolutions.py",
             ["--slot0", SLOTS[0], "--slot1", SLOTS[1],
              "--slot2", SLOTS[2], "--slot3", SLOTS[3],
              "--text", f"Data/{e.text}"])
    # --- 2. generated from the player's own files --------------------------
    action("Preparing the toolchain's reference copies",
           _seed_tool_backups(game_dir))
    if options.cursors:
        tool(f"Generating {CURSOR_SIZE}px mouse cursors",
             "make_cursors.py", ["--size", str(CURSOR_SIZE)])
    # Polish text needs the GuiFontPol* atlases, which are CP1250; gen_fonts
    # picks the codepage from the source font's family.
    # Polish's are FeFontPol16/16b, the names its MainMenu_pol.ble declares,
    # so both families' fonts sit side by side when Polish is one of several.
    families = {}
    for e in langs:
        families.setdefault(e.font_family, e)
    for family, e in families.items():
        which = "" if len(families) == 1 or family == ENGLISH.font_family \
            else f"{e.name} "
        tool(f"Generating the {which}front-end font", "gen_fonts.py",
             ["--only", f"{family}8", "--scale", FONT_SCALE,
              "--as", e.font("FeFont16")])
        tool(f"Generating the {which}front-end font (bold)", "gen_fonts.py",
             ["--only", f"{family}8b", "--scale", FONT_SCALE,
              "--as", e.font("FeFont16b")])

    # --- 3. the script changes --------------------------------------------
    # Each language's own copy of every patched script; a script several
    # languages load (Intro.ble, gamewon.ble) once, patched as the current
    # language's when it loads it.
    for name in sorted(_ble_patches(payload_dir)):
        done = set()
        for e in langs:
            target = e.script_for(name)
            if target in done:
                continue
            done.add(target)
            owner = edition if edition.script_for(name) == target else e
            action(f"Updating {target}",
                   _ble_applier(game_dir, payload_dir, name, owner))

    # AFTER the patches and the fonts, both of which it checks against:
    # set_version_text.py measures the rendered badge against the widget box
    # in MainMenu.ble and refuses to write a string that would not fit. Run
    # earlier, it sees the stock 95x15 box built for 800x600 and fails.
    for e in langs:
        tool(named("Setting the version badge", e), "set_version_text.py",
             ["--remaster", REMASTER_VERSION, "--text", f"Data/{e.text}",
              "--menu", f"Data/Script/GUI/{e.main_menu}"])

    # --- 4. the screens ----------------------------------------------------
    action("Installing the remastered screens",
           _screen_copier(game_dir, payload_dir))
    action("Unpacking the island source art",
           _island_art_copier(game_dir, payload_dir))

    # --- 5. the sprites ----------------------------------------------------
    # Must come before any import: make_islands.py reads the ORIGINAL frames.
    tool("Exporting the original island frames", "blsprite.py",
         ["--export-all", "--filter", "ui3_fe_ss_island",
          "--outdir", "modding/islands"])

    tool("Re-cutting the island sprites", "make_islands.py", [])
    tool("Enlarging the scenario photos", "make_scenario_pics.py", [])
    tool("Resizing the photo-mode camera frame", "make_camera_frame.py",
         ["--res", FRONTEND])
    for e in langs:
        tool(named("Scaling the front-end buttons", e), "make_fe_buttons.py",
             ["--lang", e.suffix])

    # The first import copies the 467 MB archive to modding/backup/Sprites/,
    # which is why this is the slow part of the install.
    for name in ISLAND_SPRITES:
        tool(f"Installing island sprite {name}", "blsprite.py",
             ["--import", name, "--indir", "modding/islands/new", "--resize"])
    tool("Installing the scenario photos", "blsprite.py",
         ["--import", PHOTO_SPRITE, "--indir", "modding/scenario_pics_big",
          "--resize"])
    for name in CAMERA_SPRITES:
        tool(f"Installing camera sprite {name}", "blsprite.py",
             ["--import", name, "--indir", "modding/camera_frame/new",
              "--resize"])
    for name in (e.sprite(n) for e in langs for n in BUTTON_SPRITES):
        tool(f"Installing button sprite {name}", "blsprite.py",
             ["--import", name, "--indir", "modding/fe_buttons/new",
              "--resize"])

    # The HUD tiers. AFTER every step above, for three reasons: it derives
    # GUI15/GUI20 (and GUI_Polish15/20) from the finished stock scripts, so the
    # .ble patches must be in; it generates the x15/x20 fonts from the
    # backed-up stock fonts, so the toolchain's reference copies must exist;
    # and it APPENDS to the sprite archive, whose 467 MB backup the first
    # `blsprite --import` makes. Run before that import, the backup would
    # already hold the tier sprites. The verification (section 7) follows it.
    # A left-out language's own HUD script gets no tiers: the dry run left
    # it out, and its tiers might not build (`_skipped`).
    skip = [a for name in skip_huds for a in ("--skip", name)]
    tool("Building the 1.25x HUD", "make_hud_tier.py", ["--tier", "15"] + skip)
    tool("Building the 1.75x HUD", "make_hud_tier.py", ["--tier", "20"] + skip)

    # --- 6. configuration --------------------------------------------------
    action("Writing the configuration",
           _config_writer(game_dir, payload_dir, options, edition, log))

    # --- 7. verification ---------------------------------------------------
    tool("Verifying the HUD tiers", "make_hud_tier.py", ["--check"] + skip)
    tool("Verifying the GUI scripts", "check_gui.py",
         [a for name in skip_scripts for a in ("--skip", name)])
    tool("Verifying the sprite archive", "blsprite.py", ["--check"])

    return plan


# --- the steps that are not tool calls -------------------------------------

def ble_dir(payload_dir) -> Path:
    return Path(payload_dir) / "ble"


def _ble_patches(payload_dir) -> list[str]:
    """The scripts to patch, taken from the payload rather than hardcoded.

    Missing patches are a hard error, not a skip. Without them the front end
    keeps its 800x600 dialogs while the exe has been told the screen is
    1920x1080, and `MainMenu.ble` is parsed the moment the intro hands off to
    the menu -- so the failure is a crash on startup, not a cosmetic fault.
    """
    directory = ble_dir(payload_dir)
    patches = sorted(p.name[:-len(".diff")] for p in directory.glob("*.diff")) \
        if directory.is_dir() else []
    if not patches:
        raise FileNotFoundError(
            f"no .ble patches in {directory}; the payload is incomplete and "
            f"installing without them would leave the front end broken")
    return patches


def _ble_applier(game_dir, payload_dir, name, edition=ENGLISH):
    """Apply the patch for English script `name` to the edition's own copy.

    For English this is exactly `ble_diff.apply_diff`. A localised edition's
    own script takes its own patch when the payload has one (the real
    localised menus), else the English one with the script's
    language-specific names mapped to English and back around it; see
    editions.py.
    """
    def run():
        target = (Path(game_dir) / "Data" / "Script" / "GUI"
                  / edition.script_for(name))
        text = editions.diff_for(ble_dir(payload_dir), name, edition)
        # Binary throughout: .ble files are CRLF and text mode rewrites them.
        result, _ = editions.apply_patch(target.read_bytes(), text, edition)
        target.write_bytes(result)
    return run


def _seed_tool_backups(game_dir):
    """Give the tools the pristine reference they expect at modding/backup/.

    `gen_fonts.discover()` only offers fonts that have an entry there -- that
    is how a font it generated with `--as` can never be picked up as a source
    and scaled twice. On a fresh game the folder does not exist, so `--only
    GuiFont8` matches nothing and the step fails with "no font matched".

    Seeding it from the game's own `Data/Fonts` is exactly what the tool's
    `backup_font()` does on its non-`--as` path, so this adds no new
    assumption -- it just does it before the first `--as` run rather than
    never. `make_camera_frame.py` and `make_fe_buttons.py` prefer the same
    tree for the sprite archive, and fall back cleanly when it is absent.
    """
    def run():
        src = Path(game_dir) / "Data" / "Fonts"
        dst = Path(game_dir) / "modding" / "backup" / "Fonts"
        dst.mkdir(parents=True, exist_ok=True)
        for font in sorted(src.iterdir()):
            if font.is_file() and not (dst / font.name).exists():
                shutil.copy2(font, dst / font.name)
    return run


def _screen_copier(game_dir, payload_dir):
    def run():
        src = Path(payload_dir) / "screens"
        dst = Path(game_dir) / "Data" / "Screens"
        dst.mkdir(parents=True, exist_ok=True)
        found = sorted(src.glob("*.tga"))
        if not found:
            raise FileNotFoundError(f"no screens in {src}")
        for tga in found:
            shutil.copy2(tga, dst / tga.name)
    return run


def _island_art_copier(game_dir, payload_dir):
    """The lit/faded chart pair make_islands.py cuts the twelve frames from."""
    def run():
        src = Path(payload_dir) / "islands"
        dst = Path(game_dir) / ISLAND_ART_DIR
        dst.mkdir(parents=True, exist_ok=True)
        for name in ISLAND_ART:
            source = src / name
            if not source.is_file():
                raise FileNotFoundError(f"missing island art: {source}")
            shutil.copy2(source, dst / name)
    return run


# The runtime loader's files (fixed names: the loader DLL reads them), as
# backup names them: GAME_LIBRARY is the game's own ijl15.dll, which the
# install renames RENAMED_LIBRARY; the loader takes the library's name.
GAME_LIBRARY = backup.GAME_LIBRARY
RENAMED_LIBRARY = backup.RENAMED_LIBRARY
PATCH_FILE = backup.PATCH_FILE
LOADER_NAME = GAME_LIBRARY           # the loader, in the payload and the game
LOADER_DIR = "loader"                # in the payload
# The tool the loader step imports (not runs) for the sea table; Step.tool
# names only tools a step runs, so tools/build_payload.py adds this one.
SEA_TOOL = "sea_fill.py"


def _exe_restorer(game_dir):
    """BeachLife.exe back to the original: when it is not the v1.1 build
    and a BeachLife-backup.exe (or the legacy name) that is, is beside it,
    copy that over it; otherwise nothing. The v1.1 build is the English
    original by its md5 or the wrapped European and Polish exe by its build
    hash (`is_v11_build`). Only an install made by 1.2 to 1.4 has a patched
    exe (a reinstall's restore already puts the exe back from the same file;
    this step does not depend on that)."""
    def run():
        game = Path(game_dir)
        exe = game / EXE_NAME
        if exe.is_file() and is_v11_build(exe):
            return
        for name in (BACKUP_NAME, LEGACY_BACKUP_NAME):
            pristine = game / name
            if pristine.is_file() and is_v11_build(pristine):
                shutil.copy2(pristine, exe)
                return
    return run


def _sea(game_dir, payload_dir, log) -> tuple[bytes, bytes]:
    """`--wide-zoom`'s sea table and map keys for the folder's own maps,
    from `sea_fill` (as the patcher computed them). Any failure costs only
    the table: zeros match no map, and every map takes the exe's own
    fallback -- the patcher's rule, with its words."""
    from installer.runner import load_tool
    if log:
        log("  choosing the sea blocks from the twelve maps...")
    try:
        sea_fill = load_tool(SEA_TOOL, Path(payload_dir) / "scripts")
        table = sea_fill.build_table(str(game_dir))
        keys = sea_fill.key_bytes(str(game_dir))
        if len(table) != blp.SEA_TABLE or len(keys) != blp.SEA_KEYS:
            raise ValueError(f"{len(table)} table bytes, {len(keys)} key bytes")
    except Exception as e:                           # noqa: BLE001 -- fail soft
        if log:
            log(f"  WARNING: cannot read the maps ({type(e).__name__}: {e});")
            log("  every map uses the edge fallback: its own edge blocks, mirrored")
        return bytes(blp.SEA_TABLE), bytes(blp.SEA_KEYS)
    return table, keys


# An on-access scanner holding a file just written refuses a rename for a
# moment: access denied (5) or a sharing violation (32). Tried again, as
# scripts/fs_retry.py does for removals.
REPLACE_TRIES = 20
REPLACE_DELAY = 0.1
_HELD_WINERRORS = {5, 32}
_HELD_ERRNOS = {errno.EACCES, errno.EBUSY}


def _held(exc: OSError) -> bool:
    winerror = getattr(exc, "winerror", None)
    if winerror is not None:
        return winerror in _HELD_WINERRORS
    return exc.errno in _HELD_ERRNOS


def _replace(src, dst) -> None:
    """os.replace, tried again while a scanner holds the file; the last
    failure, or any other, propagates."""
    for attempt in range(REPLACE_TRIES):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if not _held(exc) or attempt + 1 >= REPLACE_TRIES:
                raise
        time.sleep(REPLACE_DELAY)


def _tmp_prefix(path: Path) -> str:
    """The prefix of `_write_atomic`'s temporary files for `path`."""
    return f".{path.stem}-"


def _write_atomic(path: Path, data: bytes) -> None:
    """Write through a temporary file beside `path`, then os.replace: a
    reader never sees half a file, and a failure leaves the old one whole."""
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=_tmp_prefix(path),
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        _replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _loader_installer(game_dir, payload_dir, options, log=None):
    """The runtime loader in place of the game's JPEG library.

    Everything is read and checked before the folder changes: the loader,
    the patch file for the options (`blp.variant_name`), and the sea table
    of the folder's maps written into it. Then the patch file goes in, the
    game's `ijl15.dll` is renamed `ijl15_game.dll` -- only when there is no
    ijl15_game.dll yet: when there is, `ijl15.dll` is a loader (or the
    library put back beside it) and renaming it would lose the player's
    library -- and the loader takes its name. Both files are written
    atomically; temporary files an earlier, killed run left are removed
    first."""
    def run():
        game, src = Path(game_dir), Path(payload_dir) / LOADER_DIR
        loader = src / LOADER_NAME
        variant = src / blp.variant_name(options.cursors, options.controls)
        for p in (loader, variant):
            if not p.is_file():
                raise FileNotFoundError(f"missing loader file: {p}")
        loader_bytes = loader.read_bytes()
        shipped = variant.read_bytes()
        blp.load(shipped)                            # a damaged payload stops here
        data = blp.with_sea(shipped, *_sea(game, payload_dir, log))

        library, renamed = game / GAME_LIBRARY, game / RENAMED_LIBRARY
        if not renamed.exists():
            if not library.is_file():
                raise FileNotFoundError(
                    f"the game's {GAME_LIBRARY} is missing from {game}; the game "
                    f"needs it. Put it back (reinstall Beach Life), then install "
                    f"again.")
            if backup.is_a_loader(library.read_bytes()):
                raise RuntimeError(
                    f"{GAME_LIBRARY} is the remaster's loader but the game's own "
                    f"JPEG library ({RENAMED_LIBRARY}) is missing from {game}. Put "
                    f"the game's {GAME_LIBRARY} back (reinstall Beach Life), then "
                    f"install again.")

        remove_stale_temporaries(game)
        _write_atomic(game / PATCH_FILE, data)
        if not renamed.exists():
            _replace(library, renamed)
        _write_atomic(library, loader_bytes)
    return run


def remove_stale_temporaries(game_dir) -> None:
    """`_write_atomic`'s temporary files for the loader and the patch file
    (`.ijl15-*.tmp`, `.BeachLifeRemaster-*.tmp`), left by a run killed
    between writing one and renaming it. One that cannot be removed now is
    left for the next run."""
    game = Path(game_dir)
    for name in (GAME_LIBRARY, PATCH_FILE):
        for p in game.glob(_tmp_prefix(Path(name)) + "*.tmp"):
            try:
                p.unlink()
            except OSError:
                pass


RENDERER_FILES = ("BeachLifeRender.dll", "BeachLifeRender.ini")


def reconfigure_plan(game_dir, payload_dir, options, log=None,
                     edition=ENGLISH) -> list[Step]:
    """The two steps of a quick apply (resolution, HUD size, picture scaling,
    multi-core), built by the same functions `build` uses so the result
    equals a full install's for the files they touch."""
    if options.target not in TARGETS:
        raise ValueError(
            f"unknown target {options.target!r}; expected one of TARGETS {TARGETS}")
    if options.multicore:
        renderer = Step("Installing the multi-core renderer",
                        _renderer_installer(game_dir, payload_dir))
    else:
        renderer = Step("Removing any old renderer files",
                        _renderer_remover(game_dir))
    return [renderer,
            Step("Writing the configuration",
                 _config_writer(game_dir, payload_dir, options, edition, log))]


def _renderer_installer(game_dir, payload_dir):
    """BeachLifeRender.dll always; its INI only when absent. The step itself
    never overwrites an INI already in the folder. A full (re)install
    restores the backup first, which removes the INI, and then puts back the
    one the player had (runner._carry_back); the shipped default is written
    only when there was none. With multicore off this step is not built and
    _renderer_remover deletes a carried BeachLifeRender.ini."""
    def run():
        src = Path(payload_dir) / "render"
        dst = Path(game_dir)
        for name in RENDERER_FILES:
            if not (src / name).is_file():
                raise FileNotFoundError(f"missing renderer file: {src / name}")
        shutil.copy2(src / "BeachLifeRender.dll", dst / "BeachLifeRender.dll")
        if not (dst / "BeachLifeRender.ini").exists():
            shutil.copy2(src / "BeachLifeRender.ini",
                         dst / "BeachLifeRender.ini")
    return run


def _renderer_remover(game_dir):
    """Delete a renderer DLL and INI left in the folder (missing is fine).
    With multicore off a carried BeachLifeRender.ini is not kept: off means
    no renderer files beside the exe."""
    def run():
        for name in RENDERER_FILES:
            (Path(game_dir) / name).unlink(missing_ok=True)
    return run


def read_multicore(game_dir) -> bool:
    """The multi-core tick box's starting state for this game folder.

    Ticked when BeachLifeRender.dll is beside the exe; else the install
    record's choice; else (a stock game, an unreadable record) ticked. The
    exe says nothing: the loader patches it in memory, so on disk it is
    always the original.
    """
    game_dir = Path(game_dir)
    if (game_dir / "BeachLifeRender.dll").exists():
        return True
    try:
        made = manifest.read(game_dir)
    except manifest.ManifestError:
        return True
    if made is None:
        return True
    return bool((made.options or {}).get("multicore", True))


def _config_writer(game_dir, payload_dir, options, edition=ENGLISH, log=None):
    def run():
        game_dir_p, payload = Path(game_dir), Path(payload_dir)
        config = payload / "config"
        wine = options.target == "wine"
        if wine:
            removed = [name for name in DDRAWCOMPAT_FILES
                       if (game_dir_p / name).exists()]
            for name in DDRAWCOMPAT_FILES:
                (game_dir_p / name).unlink(missing_ok=True)
            if removed and log:
                log("Removed DDrawCompat from this folder (" + ", ".join(removed)
                    + "): it crashes the game under Wine. A Windows install "
                    "needs the installer run again on it.")
        else:
            shutil.copy2(config / "DDrawCompat-BeachLife.ini",
                         game_dir_p / "DDrawCompat-BeachLife.ini")
        if options.wrapper and not wine:
            wrapper = payload / "wrapper"
            shutil.copy2(wrapper / "ddraw.dll", game_dir_p / "ddraw.dll")
            licence = wrapper / "LICENSE.txt"
            if licence.is_file():
                shutil.copy2(licence, game_dir_p / "DDrawCompat-LICENSE.txt")

        ini = game_dir_p / "BeachLife.ini"
        if not ini.is_file():
            shutil.copy2(config / "BeachLife.ini", ini)
            # The shipped default says Language=0. A localised game with no
            # INI of its own was detected from its text file, and Language=0
            # would point it at a text_uk.ble it does not have.
            set_language(ini, edition.index)
        if options.language:
            # The player's choice (Options -> Language, a disc's language):
            # the runner has checked it is one the install remastered.
            set_language(ini, language_index(options.language))
        set_resolution(ini, options.resolution)
        set_hud_scale(ini, options.hud_scale)
        if not wine:
            if options.display_filter != "smooth":
                set_display_filter(game_dir_p / "DDrawCompat-BeachLife.ini",
                                   options.display_filter)
            set_cpu_affinity(game_dir_p / "DDrawCompat-BeachLife.ini",
                             options.multicore)
    return run


def set_resolution(ini_path, resolution) -> None:
    """Rewrite ResWidth/ResHeight in [Video], leaving everything else alone.

    The INI is what actually drives the resolution -- the loader reads it with
    no validation and no clamp -- so this is the setting that matters, not the
    dropdown.
    """
    width, height = resolution.lower().split("x")
    path = Path(ini_path)
    # Binary in, binary out. Text mode translates newlines on Windows, which
    # would turn every CRLF into CRCRLF -- the same trap the .ble rule exists
    # for, and it bites here just as easily.
    text = path.read_bytes().decode("latin-1")
    out, in_video, seen = [], False, {"reswidth": False, "resheight": False}

    for line in text.splitlines():
        stripped = line.strip().lower()
        if stripped.startswith("["):
            if in_video:
                out.extend(_missing_keys(seen, width, height))
                seen = {"reswidth": False, "resheight": False}
            in_video = stripped == "[video]"
        elif in_video and stripped.startswith("reswidth="):
            line, seen["reswidth"] = f"ResWidth={width}", True
        elif in_video and stripped.startswith("resheight="):
            line, seen["resheight"] = f"ResHeight={height}", True
        out.append(line)

    if in_video:
        out.extend(_missing_keys(seen, width, height))
    elif not any(l.strip().lower() == "[video]" for l in out):
        out += ["[Video]", f"ResWidth={width}", f"ResHeight={height}"]

    path.write_bytes(("\r\n".join(out) + "\r\n").encode("latin-1"))


def set_hud_scale(ini_path, value: str | None = None) -> None:
    """Write `HudScale` in [Video].

    With no value: add `HudScale=auto` when the key is absent, and never
    touch a value the player set. With a value (a HUD_SCALES key, the
    player's choice in the installer): replace the key, or add it. Same
    binary / CRLF handling as `set_resolution`.
    """
    if value is not None and value not in HUD_SCALES:
        raise ValueError(f"unknown HUD scale {value!r}")
    path = Path(ini_path)
    lines = path.read_bytes().decode("latin-1").splitlines()
    section, last_video = None, None
    for i, line in enumerate(lines):
        stripped = line.strip().lower()
        if stripped.startswith("["):
            section = stripped
            if section == "[video]":
                last_video = i
        elif section == "[video]":
            if stripped.startswith("hudscale"):
                if value is None:
                    return
                lines[i] = f"HudScale={value}"
                path.write_bytes(("\r\n".join(lines) + "\r\n").encode("latin-1"))
                return
            if stripped:
                last_video = i
    entry = f"HudScale={value or 'auto'}"
    if last_video is None:
        lines += ["[Video]", entry]
    else:
        lines.insert(last_video + 1, entry)
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("latin-1"))


def read_hud_scale(ini_path) -> str | None:
    """The HUD_SCALES key the game would act on for this INI's [Video]
    HudScale, or None when the key (or the file) is absent.

    Mirrors the exe's exact match (docs hud.md): after Windows' own trimming,
    `1` is classic, `1.25` and the first build's `1.5` cap at 1.25x, and
    everything else -- `1.75`, `2`, `auto`, `1.250`, `1.50` -- is auto.
    """
    try:
        lines = Path(ini_path).read_bytes().decode("latin-1").splitlines()
    except OSError:
        return None
    section = None
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped.lower()
        elif section == "[video]" and "=" in stripped:
            key, val = stripped.split("=", 1)
            if key.strip().lower() == "hudscale":
                val = val.strip().strip('"').strip("'")
                return {"1": "1", "1.25": "1.25", "1.5": "1.25"}.get(val, "auto")
    return None


def read_resolution(ini_path) -> str | None:
    """"WxH" from the INI's [Video] ResWidth / ResHeight, or None when
    either is absent, not a number, or the file is unreadable."""
    try:
        lines = Path(ini_path).read_bytes().decode("latin-1").splitlines()
    except OSError:
        return None
    section = None
    found = {}
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped.lower()
        elif section == "[video]" and "=" in stripped:
            key, val = stripped.split("=", 1)
            key = key.strip().lower()
            if key in ("reswidth", "resheight"):
                val = val.strip().strip('"').strip("'")
                if not val.isdigit():
                    return None
                found[key] = int(val)
    if "reswidth" in found and "resheight" in found:
        return f"{found['reswidth']}x{found['resheight']}"
    return None


def read_display_filter(ini_path) -> str | None:
    """The DISPLAY_FILTERS key the DDrawCompat ini's uncommented
    `DisplayFilter` line names, or None (no file, no line, another value)."""
    try:
        lines = Path(ini_path).read_bytes().decode("latin-1").splitlines()
    except OSError:
        return None
    keys = {v: k for k, v in DISPLAY_FILTERS.items()}
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("DisplayFilter") and "=" in stripped:
            return keys.get(stripped.split("=", 1)[1].strip())
    return None


def set_display_filter(ini_path, key: str) -> None:
    """Rewrite the DDrawCompat ini's one uncommented `DisplayFilter =` line
    to the DISPLAY_FILTERS value for `key`. Every other byte is kept."""
    value = DISPLAY_FILTERS[key]
    path = Path(ini_path)
    data = path.read_bytes()
    lines = data.split(b"\n")
    hits = [i for i, ln in enumerate(lines)
            if ln.lstrip().startswith(b"DisplayFilter")]
    if len(hits) != 1:
        raise ValueError(f"{path.name}: expected one DisplayFilter line, "
                         f"found {len(hits)}")
    i = hits[0]
    cr = b"\r" if lines[i].endswith(b"\r") else b""
    lines[i] = f"DisplayFilter = {value}".encode("ascii") + cr
    path.write_bytes(b"\n".join(lines))


def set_cpu_affinity(ini_path, multicore: bool) -> None:
    """Make the DDrawCompat ini's uncommented `CpuAffinity` lines exactly
    one `CpuAffinity = app` (multicore) or none. DDrawCompat's default pins
    every thread of the process to one core, the renderer's workers too;
    `app` leaves that to the game, which pins its own main thread. Comments
    and every other byte are kept, line endings included."""
    path = Path(ini_path)
    lines = path.read_bytes().split(b"\n")
    cr = b"\r" if any(ln.endswith(b"\r") for ln in lines) else b""
    kept, placed = [], False
    for ln in lines:
        # The key exactly: not `CpuAffinityRotation = ...`.
        if re.match(rb"[ \t]*CpuAffinity[ \t]*=", ln):
            if multicore and not placed:
                kept.append(b"CpuAffinity = app" + cr)
                placed = True
            continue
        kept.append(ln)
    if multicore and not placed:
        if kept and kept[-1] == b"":
            kept[-1:] = [b"CpuAffinity = app" + cr, b""]
        else:
            kept.append(b"CpuAffinity = app" + cr)
    path.write_bytes(b"\n".join(kept))


def language_index(name: str) -> int:
    """`Language=` for an edition's name; ValueError for a name that is not
    one (editions.by_name would quietly give English)."""
    for e in editions.EDITIONS:
        if e.name == name:
            return e.index
    raise ValueError(f"unknown language {name!r}; expected one of "
                     f"{', '.join(e.name for e in editions.EDITIONS)}")


def set_language(ini_path, index) -> None:
    """Set `[Language] Language=`, every other line kept; the key (and its
    section) is added when the INI lacks it. Same binary / CRLF handling as
    `set_resolution`."""
    path = Path(ini_path)
    lines = path.read_bytes().decode("latin-1").splitlines()
    section, found, last = None, False, None
    for i, line in enumerate(lines):
        stripped = line.strip().lower()
        if stripped.startswith("["):
            section = stripped
            if section == "[language]":
                last = i
        elif section == "[language]":
            if stripped.replace(" ", "").startswith("language="):
                lines[i] = f"Language={index}"
                found = True
            elif stripped:
                last = i
    if not found:
        if last is None:
            lines += ["[Language]", f"Language={index}"]
        else:
            lines.insert(last + 1, f"Language={index}")
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("latin-1"))


def _missing_keys(seen, width, height) -> list[str]:
    """A [Video] section without the keys still has to get them."""
    extra = []
    if not seen["reswidth"]:
        extra.append(f"ResWidth={width}")
    if not seen["resheight"]:
        extra.append(f"ResHeight={height}")
    return extra
