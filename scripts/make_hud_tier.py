#!/usr/bin/env python3
"""make_hud_tier.py -- build (or check, or remove) a HUD scale tier.

A tier is the in-game HUD at 1.25x ("15") or 1.75x ("20"; hud_tier.TIERS).
For every stock HUD script present (GUI.ble, GUI_Polish.ble) this writes the
tier script (GUI15.ble ...), appends scaled u15_/u20_ copies of the sprites
it names to the sprite archive, and generates the scaled fonts its Font()
lines call for (GuiFont8x15 ...). Everything is ADDED: stock scripts, stock fonts and every
existing sprite stay byte-identical.

    python installer/scripts/make_hud_tier.py --tier 15|20 [--dry-run] [--force]
    python installer/scripts/make_hud_tier.py --check     # exit 1 if stale, missing
                                                          # or rejected by the parser
    ... --skip GUI_Polish.ble   # leave a stock script out (build and check):
                                # the installer's, for a language it left out
    python installer/scripts/make_hud_tier.py --restore   # remove what this made

Run from the game root, or pass --game-dir. --restore never restores anything
from a backup (the live sprite archive carries remaster art imports a restore
would wipe); it only deletes the tier scripts, the <font>x15/x20 font files and
the u15_/u20_ sprite entries (the .dat keeps the dead space).
"""
import argparse
import os
import re
import tempfile
import sys

import blsprite as B
import fs_retry
import gui_parse
import hud_sprites
import hud_tier as T
import radar_art
import scale_hud

STOCK_SCRIPTS = ("GUI.ble", "GUI_Polish.ble")
FONT_LINE = re.compile(r"^Font\((\w+)\)\s*$")
FONT_FILE = re.compile(r"^(?:GuiFont|GuiFontPol)\w*?x(?:15|20)"
                       r"(?:TexCoord\.dat|\.dat|\.tiff)$")

# Run-time pictures: the sprites VariableImage widgets look up by a name the
# exe holds (building thumbnails/previews are frames 0..48 of ui3_bp_thumb /
# ui3_bp_preview, indexed by each building's _ICON in BuildingList). These are
# every name the hooked lookups in patch_beachlife.HUD_PICTURE_SITES can ask
# for, plus patch_beachlife.HUD_SWAP_SPRITES (the pictures the exe swaps into
# scaled toolbar buttons and the build palette's items) and
# HUD_PROGRESS_SPRITES (the progress panel's frame and button), and
# HUD_RADAR_SPRITES (the minimap: its frame, its button, and the twelve
# scenarios' RADAR_IMAGE pictures, which radar_art renders from the maps),
# and HUD_CONTROL_SPRITES (the controls the exe builds inside widgets:
# ComboBox arrows and text-area caps, scrollbar arrows and caps, the Slider
# thumb, NumberAdjust's field and buttons, table-cell buttons, MP3 icons).
# tests/test_hud_scale.py re-derives the list from the exe.
RUNTIME_SPRITES: list[str] = [
    "scanner1", "scanner10", "scanner11", "scanner12", "scanner2", "scanner3",
    "scanner4", "scanner5", "scanner6", "scanner7", "scanner8", "scanner9",
    "ui2_bar_stars", "ui2_powerbar", "ui3_bar_blob_coach", "ui3_bar_blob_ship",
    "ui3_bar_filler", "ui3_bar_message_down", "ui3_bar_message_goto",
    "ui3_bar_message_up", "ui3_bar_stars", "ui3_bi_sideicon_female",
    "ui3_bi_sideicon_male", "ui3_bi_stars", "ui3_bp_gender_female",
    "ui3_bp_gender_male", "ui3_bp_preview", "ui3_bp_thumb",
    "ui3_bp_thumb_grey", "ui3_combobox_button", "ui3_combobox_button_b",
    "ui3_combobox_button_w", "ui3_combobox_textarea",
    "ui3_combobox_textarea_b", "ui3_combobox_textarea_w", "ui3_dec_flat",
    "ui3_fe_is_pics_small", "ui3_field_n_left", "ui3_field_n_right",
    "ui3_gp_guests", "ui3_gp_smile", "ui3_inc_flat", "ui3_mp3_icon_moon",
    "ui3_mp3_icon_repeat", "ui3_mp3_icon_sun", "ui3_mp3_pips", "ui3_ob_goto",
    "ui3_ob_listsmiles", "ui3_obj_checks", "ui3_powerbar", "ui3_pp_warnings",
    "ui3_progress_downbutton", "ui3_progress_i_tick", "ui3_progress_paneldown",
    "ui3_progress_panelup", "ui3_progress_upbutton", "ui3_sc_in", "ui3_sc_out",
    "ui3_sc_thumb_bill", "ui3_sc_thumb_flower", "ui3_sc_thumb_furn",
    "ui3_sc_thumb_grass", "ui3_sc_thumb_orn", "ui3_sc_thumb_path",
    "ui3_sc_thumb_plant", "ui3_sc_thumb_tree", "ui3_scanner_downbutton",
    "ui3_scanner_paneldown", "ui3_scanner_panelup", "ui3_scanner_upbutton",
    "ui3_scrollbar_back", "ui3_scrollbar_down", "ui3_scrollbar_slider",
    "ui3_scrollbar_up", "ui3_slider_button", "ui3_st_ph_builder",
    "ui3_st_ph_cleaner", "ui3_st_ph_handy", "ui3_st_ph_lifeg_f",
    "ui3_st_ph_lifeg_m", "ui3_st_ph_rep_f", "ui3_st_ph_rep_m",
    "ui3_st_ph_security", "ui3_stars",
]


def paths(game_dir):
    return {
        "gui": os.path.join(game_dir, "Data", "Script", "GUI"),
        "fonts": os.path.join(game_dir, "Data", "Fonts"),
        "hdr": os.path.join(game_dir, "Data", "Sprites", "BLSprite.hdr"),
        "dat": os.path.join(game_dir, "Data", "Sprites", "BLSprite.dat"),
    }


def stock_scripts(p, skip=()):
    """The stock HUD scripts present, less those in `skip` (any case)."""
    skip = {n.lower() for n in skip}
    return [n for n in STOCK_SCRIPTS if os.path.isfile(os.path.join(p["gui"], n))
            and n.lower() not in skip]


def sprite_dims(ar):
    out = {}
    for sp in ar.sprites:
        for st in sp.streams:
            if st.width and st.height:
                out[sp.name.lower()] = (st.width, st.height)
                break
    return out


def font_names(stock):
    """Fonts a stock script declares, in order, without Photo16 (never scaled)."""
    text = bytes(x ^ 0xFF for x in stock).decode("latin-1")
    names = []
    for ln in text.split("\r\n"):
        m = FONT_LINE.match(ln)
        if m and m.group(1) != "Photo16" and m.group(1) not in names:
            names.append(m.group(1))
    return names


def sprite_names(tier_script, tier):
    """Stock sprite names whose scaled copies the tier script refers to."""
    text = bytes(x ^ 0xFF for x in tier_script).decode("latin-1")
    found = {m.lower() for m in re.findall(rf"(?i)\bu{tier}_\w+", text)}
    return sorted("ui3_" + n[len(f"u{tier}_"):] for n in found)


def split_known(ar, names):
    """(in the archive, not in it). The stock script names a few sprites the
    archive does not hold (UI3_PANEL_REPEAT); the 1x HUD lives with that, so
    the tier does too: they are reported, not scaled."""
    names = sorted(set(n.lower() for n in names))
    return ([n for n in names if n in ar.by_name],
            [n for n in names if n not in ar.by_name])


def plan(game_dir, tier, skip=()):
    """{stock script: (tier script bytes, sprite names, font names)}."""
    p = paths(game_dir)
    ar = B.Archive(p["hdr"], p["dat"])
    dims = sprite_dims(ar)
    out = {}
    for name in stock_scripts(p, skip):
        stock = open(os.path.join(p["gui"], name), "rb").read()
        data, _stats = scale_hud.make_tier_script(stock, tier, dims)
        out[name] = (data, sprite_names(data, tier), font_names(stock))
    return out, ar


def font_files(p, name):
    return [os.path.join(p["fonts"], name + s) for s in (".tiff", ".dat", "TexCoord.dat")]


# The bold tier fonts' face. The regular ones stay Arial, the stock face.
# Arial Bold cannot reach the stock bold's width: GDI's hinting made the 2002
# GuiFont8b wide, and Arial Bold at the tier cap heights runs 12% (1.25x) and
# 7% (1.75x) narrower than f x stock on the sample lines. Tahoma Bold is within
# 2.4% for GuiFont8b and GuiFont14b at both tiers, ships with every Windows,
# covers CP1250 for the Polish set, and its own hinting already carries the
# stock weight, so --match-weight keeps its hinted render.
# See docs/reference/fonts.md "Tier fonts".
BOLD_TTF = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "tahomabd.ttf")


def font_is_bold(game_dir, src):
    import gen_fonts
    tc = os.path.join(paths(game_dir)["fonts"], src + "TexCoord.dat")
    return bool(gen_fonts.read_texcoord(tc)[1])


def make_font(game_dir, src, tier, outdir=None):
    """Run gen_fonts.py for one font.

    In-process, not `sys.executable gen_fonts.py`: the installer is a frozen
    exe, where sys.executable is the installer itself and a subprocess would
    launch a second installer instead of the tool. gen_fonts reads sys.argv
    and works on paths relative to the game root, so both are set around it.

    Tier fonts use gen_fonts' --match-weight rendering (crisp at a
    fractional scale; docs/reference/fonts.md "Tier fonts") and, for the
    bold ones, BOLD_TTF.
    """
    import contextlib
    import io
    import gen_fonts
    argv = ["gen_fonts.py", "--only", src, "--scale", str(T.TIERS[tier]),
            "--as", T.scaled_font_name(src, tier), "--match-weight"]
    if font_is_bold(game_dir, src):
        argv += ["--font", BOLD_TTF]
    if T.TIERS[tier] > 1.5:             # the big fonts outgrow 512 x 512
        argv += ["--max-atlas", "1024"]
    if outdir:
        argv += ["--outdir", outdir]
    game_dir = os.path.abspath(game_dir)
    prev_argv, prev_cwd, sink = sys.argv, os.getcwd(), io.StringIO()
    try:
        os.chdir(game_dir)
        sys.argv = argv
        with contextlib.redirect_stdout(sink):
            try:
                rc = gen_fonts.main()
            except SystemExit as exc:
                rc = exc.code
    finally:
        sys.argv = prev_argv
        os.chdir(prev_cwd)
    if rc not in (0, None):
        raise RuntimeError(f"gen_fonts failed for {src} ({rc}):\n"
                           + sink.getvalue())
    return sink.getvalue()


def forward_warnings(name, output):
    """Print gen_fonts' WARNING lines, which make_font captures with the rest
    of its output, so they reach this tool's output (the installer's log)."""
    for line in output.splitlines():
        if "WARNING" in line:
            print(f"  font {name}: {line}")


def font_current(game_dir, src, tier):
    """True if Data/Fonts holds exactly what gen_fonts produces now."""
    p = paths(game_dir)
    new = T.scaled_font_name(src, tier)
    live = font_files(p, new)
    if not all(os.path.isfile(x) for x in live):
        return False
    tmp = tempfile.mkdtemp()
    try:
        make_font(game_dir, src, tier, outdir=tmp)
        for x in live:
            with open(x, "rb") as a, open(os.path.join(tmp, os.path.basename(x)), "rb") as b:
                if a.read() != b.read():
                    return False
        return True
    finally:
        # An antivirus can hold a just-written file; if the folder will not go,
        # leave the few KB rather than fail the comparison or the install.
        fs_retry.remove_tree(tmp)


def build(game_dir, tier, dry_run=False, force=False, skip=()):
    p = paths(game_dir)
    scripts, ar = plan(game_dir, tier, skip)
    for name, (data, sprites, fonts) in scripts.items():
        sprites, absent = split_known(ar, set(sprites) | set(RUNTIME_SPRITES))
        for n in absent:
            print(f"  note: {n} is not in the archive (a stock script or the exe names it); skipped")
        out = os.path.join(p["gui"], T.tier_script_name(name, tier))
        old = open(out, "rb").read() if os.path.isfile(out) else None
        print(f"{os.path.basename(out)}: "
              f"{'unchanged' if old == data else 'write'} ({len(data)} bytes)")
        if not dry_run and old != data:
            with open(out, "wb") as fh:
                fh.write(data)

        missing = [s for s in sprites
                   if T.scaled_sprite_name(s, tier) not in ar.by_name]
        render = radar_art.renderer(game_dir)
        stale = hud_sprites.stale_copies(ar, sprites, tier, render)
        todo = missing + stale
        print(f"  sprites: {len(sprites)} named, {len(missing)} to add, "
              f"{len(stale)} stale to refresh")
        if todo and not dry_run:
            hud_sprites.add_scaled_copies(ar, todo, tier, render)

        for f in fonts:
            new = T.scaled_font_name(f, tier)
            have = not force and font_current(game_dir, f, tier)
            print(f"  font {new}: {'current' if have else 'generate'}")
            if not dry_run and not have:
                forward_warnings(new, make_font(game_dir, f, tier))
    return 0


def check(game_dir, skip=()):
    p = paths(game_dir)
    if not os.path.isfile(p["hdr"]):
        print(f"{p['hdr']} not found: run from the game root or pass --game-dir")
        return 1
    bad = []
    for tier in T.TIERS:
        w, h = T.TIER_SCREENS[tier]
        try:
            scripts, ar = plan(game_dir, tier, skip)
        except ValueError as exc:          # the generator's own validation
            bad.append(f"tier {tier}: cannot generate: {exc}")
            continue
        for name, (data, sprites, fonts) in scripts.items():
            out = os.path.join(p["gui"], T.tier_script_name(name, tier))
            if not os.path.isfile(out):
                bad.append(f"{os.path.basename(out)}: missing")
            else:
                live = open(out, "rb").read()
                if live != data:
                    bad.append(f"{os.path.basename(out)}: stale")
                # the installed file itself must load: the parser's bounds
                # check, no negative numbers, every dialog on screen
                for v in gui_parse.violations(gui_parse.decode(live), w, h):
                    bad.append(f"{os.path.basename(out)} at {w}x{h}: {v}")
            known, _ = split_known(ar, set(sprites) | set(RUNTIME_SPRITES))
            for s in known:
                if T.scaled_sprite_name(s, tier) not in ar.by_name:
                    bad.append(f"sprite {T.scaled_sprite_name(s, tier)}: missing")
            for s in hud_sprites.stale_copies(ar, known, tier,
                                              radar_art.renderer(game_dir)):
                bad.append(f"sprite {T.scaled_sprite_name(s, tier)}: stale")
            for f in fonts:
                new = T.scaled_font_name(f, tier)
                if not font_current(game_dir, f, tier):
                    miss = [os.path.basename(x) for x in font_files(p, new)
                            if not os.path.isfile(x)]
                    bad.append(f"font {new}: " + (f"missing {', '.join(miss)}"
                                                  if miss else "stale"))
    for b in bad:
        print("  " + b)
    print(f"{len(bad)} problem(s)" if bad else "HUD tiers up to date")
    return 1 if bad else 0


def restore(game_dir, tiers):
    p = paths(game_dir)
    for tier in tiers:
        for stock in STOCK_SCRIPTS:
            f = os.path.join(p["gui"], T.tier_script_name(stock, tier))
            if os.path.isfile(f):
                os.remove(f)
                print(f"  removed {os.path.basename(f)}")
        if os.path.isdir(p["fonts"]):
            for fn in sorted(os.listdir(p["fonts"])):
                if FONT_FILE.match(fn) and re.search(rf"x{tier}(?!\d)", fn):
                    os.remove(os.path.join(p["fonts"], fn))
                    print(f"  removed {fn}")
        if os.path.isfile(p["hdr"]):
            ar = B.Archive(p["hdr"], p["dat"])
            n = hud_sprites.remove_tier(ar, tier)
            print(f"  removed {n} u{tier}_ sprite entries")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tier", choices=sorted(T.TIERS))
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="regenerate the fonts")
    ap.add_argument("--game-dir", default=os.getcwd())
    ap.add_argument("--skip", action="append", default=[], metavar="SCRIPT",
                    help="a stock script to leave out (repeatable)")
    a = ap.parse_args(argv)
    if a.check:
        return check(a.game_dir, a.skip)
    if a.restore:
        return restore(a.game_dir, [a.tier] if a.tier else sorted(T.TIERS))
    if not a.tier:
        ap.error("--tier is required (or --check / --restore)")
    return build(a.game_dir, a.tier, a.dry_run, a.force, a.skip)


if __name__ == "__main__":
    sys.exit(main())
