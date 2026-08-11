#!/usr/bin/env python3
"""
scale_hud.py -- scale Beach Life's in-game HUD by an integer factor.

    python scripts/scale_hud.py --scale 2            # dialogs at 2x
    python scripts/scale_hud.py --scale 2 --toolbar  # dialogs AND the main toolbar
    python scripts/scale_hud.py --restore            # back to stock
    python scripts/scale_hud.py --scale 2 --dry-run  # report, touch nothing

It does two things that must stay in step:

  1. rescales the UI3_ sprites in Data/Sprites/BLSprite.* (nearest-neighbour,
     so palette indices are preserved exactly and no requantisation happens)
  2. rescales the matching coordinates in Data/Script/GUI/GUI.ble

Both are rebuilt from the pristine backups every run, so the tool is
idempotent: --scale 3 after --scale 2 is the same as --scale 3 from stock.

==========================================================================
Why UI3_ only, and why dialogs and toolbar are separable
==========================================================================

The shipped GUI has TWO complete, parallel asset families, and the split is
exact (counted, not assumed):

    MainItem      (screen width >= 800)   39 sprites, all UI3_, zero UI2_
    MainItem640   (screen width <  800)   38 sprites, all UI2_, zero UI3_
    117 DialogItems                      163 sprites, all UI3_ but one

`MainItem` / `MainItem640` are script KEYWORDS -- entries 1 and 2 in the
parser's keyword table at 0x0057EE68 -- and the engine picks between the two
blocks with a single compare at 0x004AF3F7:

    cmp dword [eax+4], 0x320     ; screen width vs 800
    sbb ebx, ebx
    and ebx, 3                   ; variant = (width < 800) ? 3 : 0

So scaling only UI3_ leaves the entire <800 path untouched and still correct.

The toolbar's 39 sprites and the dialogs' 163 are **disjoint** (verified: zero
overlap), which is why --toolbar is a separate switch: a mistake in the
toolbar's edge-anchored coordinates cannot corrupt the dialogs and vice versa.

==========================================================================
Which numbers are coordinates
==========================================================================

Derived from the command reference at the top of GUI.pis and then checked
against every instance in the file, because several arguments are ambiguous
until you look:

  most widgets            args 0-3 are the rect
  Table / ListBox         args 0-3 rect, 4-7 SCROLL rect (real pixel rects --
                          often 0,0,0,0 but not always), 9 = row height
                          (15/20/40), 10 = max rows (a count, NOT scaled)
  ImageList               args 0-3 rect, 4-5 x/y spacing (5,5 or 6,6)
  <COLn ...>              args 3-4 are the column x-extents. Args 0 and 1 are
                          0 in all 94 instances, so scaling them is a no-op;
                          args 5-6 are a font index and a flag, never scaled.
  Bar / Slider            args 0-3 only -- the pair after the rect is a value
                          RANGE (0,1), not coordinates
  DialogItem              SIZE ONLY: x1,y1 keep their anchor and value, x2/y2
                          become x1 + scale*(x2-x1). Proven in-game: the
                          background sprite is blitted at its own size and the
                          rect only has to agree with it.

Coordinates may carry an anchor prefix -- B, R, BR, C, CY (bottom / right /
bottom-right / centred). The prefix is preserved and only the number scales.

==========================================================================
Known limitation
==========================================================================

TEXT DOES NOT SCALE. Fonts are a separate subsystem (Data/Fonts/*.tiff plus
the TexCoord tables) and are still blocked on the in-game word-spacing bug.
So a 2x HUD gives you 2x panels with unchanged text -- bigger boxes with the
same small glyphs in them. That is the intended intermediate state: the boxes
had to grow first, because 566 of 765 text boxes were 15px tall and GuiFont8
ink is already 13px. Fonts are the next step, not this one.
"""
import argparse
import os
import re
import shutil
import struct
import sys

import blsprite as B

GUI_BLE = os.path.join("Data", "Script", "GUI", "GUI.ble")
GUI_BAK = os.path.join("modding", "backup", "Script", "GUI", "GUI.ble")
SPR_BAK = os.path.join("modding", "backup", "Sprites")

# arg indices to scale, per widget keyword
COORD_ARGS = {
    "Image": (0, 1, 2, 3),
    "Text": (0, 1, 2, 3),
    "TabWindow": (0, 1, 2, 3),
    "ComboBox": (0, 1, 2, 3),
    "Variable": (0, 1, 2, 3),
    "VariableImage": (0, 1, 2, 3),
    "Slider": (0, 1, 2, 3),
    "Button": (0, 1, 2, 3),
    "Icon": (0, 1, 2, 3),
    "CheckBox": (0, 1, 2, 3),
    "RadioGroup": (0, 1, 2, 3),
    "RadioButton": (0, 1, 2, 3),
    "NumberAdjust": (0, 1, 2, 3),
    "Bar": (0, 1, 2, 3),
    "TickerText": (0, 1, 2, 3),
    "Table": (0, 1, 2, 3, 4, 5, 6, 7, 9),
    "ListBox": (0, 1, 2, 3, 4, 5, 6, 7, 9),
    "ImageList": (0, 1, 2, 3, 4, 5),
    "Font": (),
}
COORD_TAB = (0, 1, 2, 3)         # <TABSomething(...)>
COORD_COL = (3, 4)               # <COLn(...)>

# Anchor prefixes, longest first so BC/BR/BS beat a bare B. This is the full
# set actually used in GUI.pis -- B, BC, BR, BS, C, CY, R.
NUM = re.compile(r"^(BC|BR|BS|CY|B|C|R)?(-?\d+)$")
# Two shipped CheckBox lines are missing a comma ("249, 134 UI3_fieldcheckbox"),
# so an argument can be a number followed by more text. Scale the number and
# leave the rest exactly as it is rather than dropping the whole argument.
NUM_LEAD = re.compile(r"^(BC|BR|BS|CY|B|C|R)?(-?\d+)(\s+\S.*)$")


def scale_token(tok, n):
    """Scale one coordinate, preserving any anchor prefix. Non-numeric -> None."""
    t = tok.strip()
    m = NUM.match(t)
    if m:
        return f"{m.group(1) or ''}{int(m.group(2)) * n}"
    m = NUM_LEAD.match(t)
    if m:
        return f"{m.group(1) or ''}{int(m.group(2)) * n}{m.group(3)}"
    return None


def split_args(inner):
    """Split an argument list on commas, keeping the original spacing."""
    return inner.split(",")


def scale_line(line, n, stats):
    """Rewrite one widget line. Returns the new line."""
    m = re.match(r"^(\s*)(<?)([A-Za-z_]\w*)(\s*)\(([^()]*)\)(.*)$", line)
    if not m:
        return line
    indent, lt, kw, sp, inner, tail = m.groups()

    if kw.startswith("TAB"):
        idx = COORD_TAB
    elif re.fullmatch(r"COL\d+", kw):
        idx = COORD_COL
    elif kw in COORD_ARGS:
        idx = COORD_ARGS[kw]
    elif kw == "DialogItem":
        return line                       # handled separately (size only)
    else:
        stats.setdefault("unknown", set()).add(kw)
        return line

    args = split_args(inner)
    for i in idx:
        if i >= len(args):
            continue
        raw = args[i]
        lead = raw[:len(raw) - len(raw.lstrip())]
        trail = raw[len(raw.rstrip()):]
        new = scale_token(raw, n)
        if new is None:
            stats.setdefault("skipped", []).append((kw, i, raw.strip()))
            continue
        args[i] = f"{lead}{new}{trail}"
        stats["scaled"] = stats.get("scaled", 0) + 1
    return f"{indent}{lt}{kw}{sp}({','.join(args)}){tail}"


def scale_dialog_header(line, n, stats):
    """DialogItem: keep x1/y1 (and their anchor), scale the SIZE only."""
    m = re.match(r"^(\s*DialogItem\s+\w+\s*)\(([^()]*)\)(.*)$", line)
    if not m:
        return line
    head, inner, tail = m.groups()
    args = split_args(inner)
    if len(args) < 4:
        return line
    p = [NUM.match(a.strip()) for a in args[:4]]
    if not all(p):
        stats.setdefault("skipped", []).append(("DialogItem", -1, inner[:40]))
        return line
    x1, y1, x2, y2 = (int(q.group(2)) for q in p)
    w, h = x2 - x1, y2 - y1
    args[2] = f" {(p[2].group(1) or '')}{x1 + w * n}"
    args[3] = f" {(p[3].group(1) or '')}{y1 + h * n}"
    stats["dialogs"] = stats.get("dialogs", 0) + 1
    return f"{head}({','.join(args)}){tail}"


def find_blocks(lines):
    """{name: (start, end)} for MainItem, MainItem640, DialogItem X, Define X."""
    out = {}
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        m = re.match(r"^(MainItem640|MainItem)\b|^DialogItem\s+(\w+)|^Define\s+(\w+)", s)
        if m and not s.startswith("//"):
            name = m.group(2) or m.group(3) or m.group(1)
            depth, j, started = 0, i, False
            while j < len(lines):
                depth += lines[j].count("{") - lines[j].count("}")
                if "{" in lines[j]:
                    started = True
                if started and depth == 0:
                    break
                j += 1
            out[name] = (i, min(j, len(lines) - 1))
            i = j
        i += 1
    return out


def rescale_script(data, n, do_toolbar, stats):
    lines = data.decode("latin-1").split("\r\n")
    blocks = find_blocks(lines)
    targets = []
    for name, (a, b) in blocks.items():
        if name == "MainItem640":
            continue                       # the <800 path stays at 1x
        if name == "MainItem" and not do_toolbar:
            continue
        targets.append((a, b))
    touched = set()
    for a, b in targets:
        for k in range(a, b + 1):
            touched.add(k)
    for k in sorted(touched):
        s = lines[k].lstrip()
        if s.startswith("DialogItem"):
            lines[k] = scale_dialog_header(lines[k], n, stats)
        else:
            lines[k] = scale_line(lines[k], n, stats)
    stats["blocks"] = len(targets)
    return "\r\n".join(lines).encode("latin-1")


def script_sprites(data, do_toolbar):
    """Sprite names referenced by the blocks we are going to rescale."""
    lines = data.decode("latin-1").split("\r\n")
    blocks = find_blocks(lines)
    names = set()
    for name, (a, b) in blocks.items():
        if name == "MainItem640":
            continue
        if name == "MainItem" and not do_toolbar:
            continue
        chunk = "\n".join(lines[a:b + 1])
        for s in re.findall(r"\b(UI3_\w+)", chunk, re.I):
            names.add(s.lower())
    return names


def restore():
    n = 0
    for src, dst in ((os.path.join(SPR_BAK, "BLSprite.hdr"), B.HDR),
                     (os.path.join(SPR_BAK, "BLSprite.dat"), B.DAT),
                     (GUI_BAK, GUI_BLE)):
        if os.path.exists(src):
            shutil.copy2(src, dst)
            print(f"  restored {dst}")
            n += 1
        else:
            print(f"  MISSING backup {src}")
    return n


def rescale_sprites(names, n, dry):
    """Nearest-neighbour scale every named sprite, then one archive write."""
    from PIL import Image
    ar = B.Archive()
    todo = []
    missing = []
    for nm in sorted(names):
        sp = ar.by_name.get(nm)
        if sp is None:
            missing.append(nm)
            continue
        todo.append(sp)
    if missing:
        print(f"  {len(missing)} name(s) in the script have no sprite: "
              f"{missing[:5]}")

    appends = []
    total_before = total_after = 0
    for sp in todo:
        for st in sp.streams:
            if st.width == 0 or st.height == 0:
                continue
            pal = sp.palette
            pix = {}
            for c, f, px in ar.frames(st):
                im = Image.new("P", (st.width, st.height))
                im.putpalette(pal)
                im.frombytes(px)
                big = im.resize((st.width * n, st.height * n),
                                Image.Resampling.NEAREST)
                pix[(c, f)] = big.tobytes()
            total_before += st.size
            st.width *= n
            st.height *= n
            payload = bytearray()
            offs, seen, index = [], {}, []
            for c in range(st.chunks):
                for f in range(st.frames):
                    blob = B.encode_frame(pix[(c, f)], st.width, st.height,
                                          st.is_mask)
                    if blob not in seen:
                        seen[blob] = len(offs)
                        offs.append(len(payload))
                        payload += blob
                    index.append(seen[blob])
            block = (struct.pack(f"<{len(index)}H", *index)
                     + struct.pack(f"<{len(offs)}I", *offs) + bytes(payload))
            appends.append((st, block, len(payload), len(offs)))
            total_after += len(payload)
    print(f"  {len(todo)} sprites, {len(appends)} streams: "
          f"{total_before:,} -> {total_after:,} bytes of pixel data")
    if dry:
        return ar, 0
    with open(B.DAT, "r+b") as f:
        f.seek(0, os.SEEK_END)
        for st, block, paylen, noffs in appends:
            st.off = f.tell()
            st.size = paylen
            st.noffsets = noffs
            f.write(block)
        grew = f.tell()
    with open(B.HDR, "wb") as f:
        f.write(B.build_hdr(ar.stamp, ar.version, ar.sprites))
    return ar, grew


def _rects(data):
    """[(line_no, keyword, sprite_name, w, h)] for widgets that name a sprite."""
    out = []
    for i, ln in enumerate(data.decode("latin-1").split("\r\n")):
        m = re.match(r"^\s*<?([A-Za-z_]\w*)\s*\(([^()]*)\)", ln)
        if not m:
            continue
        kw, inner = m.groups()
        args = [a.strip() for a in inner.split(",")]
        if len(args) < 5:
            continue
        spname = next((a.lower() for a in args[4:6]
                       if re.fullmatch(r"(?i)ui[23]_\w+", a)), None)
        if not spname:
            continue
        p = [NUM.match(a) or NUM_LEAD.match(a) for a in args[:4]]
        if not all(p):
            continue
        x1, y1, x2, y2 = (int(q.group(2)) for q in p)
        out.append((i, kw, spname, x2 - x1, y2 - y1))
    return out


def validate(old_data, new_data, old_dims, new_dims):
    """The meaningful test is BEFORE vs AFTER, not absolute.

    Whatever relationship a widget's rect had to its sprite in the stock
    script -- exact match, deliberately larger, or one of the shipped quirks
    like the negative-width UI3_scroll_left buttons -- must survive scaling.
    An absolute "rect == sprite" check would just re-report those quirks.
    """
    before = {(i, k, s): (w, h) for i, k, s, w, h in _rects(old_data)}
    after = {(i, k, s): (w, h) for i, k, s, w, h in _rects(new_data)}
    matched_before = kept = broke = 0
    problems = []
    for key, (w, h) in before.items():
        sp_old = old_dims.get(key[2])
        sp_new = new_dims.get(key[2])
        if not sp_old or not sp_new or key not in after:
            continue
        if (w, h) != sp_old:
            continue                      # did not match before; nothing to keep
        matched_before += 1
        if after[key] == sp_new:
            kept += 1
        else:
            broke += 1
            if len(problems) < 8:
                problems.append(f"line {key[0]+1} {key[1]} / {key[2]}: "
                                f"rect {after[key][0]}x{after[key][1]} but "
                                f"sprite {sp_new[0]}x{sp_new[1]}")
    lost = set(before) - set(after)
    return matched_before, kept, broke, problems, len(lost)


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scale", type=int, default=None,
                    help="integer scale factor; 1 is the same as --restore")
    ap.add_argument("--toolbar", action="store_true",
                    help="also scale the main toolbar (MainItem). Off by "
                         "default: its coordinates are edge-anchored and less "
                         "well understood than the dialogs'.")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if not os.path.exists(B.HDR):
        sys.exit(f"run from the game root; {B.HDR} not found")
    if a.restore or a.scale == 1:
        print("restoring stock HUD:")
        return 0 if restore() else 1
    if a.scale is None or a.scale < 1:
        ap.error("give --scale N (N >= 1) or --restore")

    for p in (os.path.join(SPR_BAK, "BLSprite.hdr"), GUI_BAK):
        if not os.path.exists(p):
            sys.exit(f"missing pristine backup {p}; cannot rebuild from stock")

    print(f"rebuilding from pristine backups, scale {a.scale}x"
          f"{', including the toolbar' if a.toolbar else ', dialogs only'}")
    if a.dry_run:
        # Read the pristine copies directly, so a dry run reports what a real
        # run would do rather than what a second pass over already-scaled
        # files would do.
        B.HDR = os.path.join(SPR_BAK, "BLSprite.hdr")
        B.DAT = os.path.join(SPR_BAK, "BLSprite.dat")
        gui_src = GUI_BAK
    else:
        restore()
        gui_src = GUI_BLE

    data = bytes(x ^ 0xFF for x in open(gui_src, "rb").read())
    names = script_sprites(data, a.toolbar)
    print(f"script references {len(names)} UI3_ sprites in scope")

    old_dims = {sp.name.lower(): (sp.streams[0].width, sp.streams[0].height)
                for sp in B.Archive().sprites if sp.streams}

    print("sprites:")
    ar, grew = rescale_sprites(names, a.scale, a.dry_run)
    new_dims = {sp.name.lower(): (sp.streams[0].width, sp.streams[0].height)
                for sp in ar.sprites if sp.streams}

    print("script:")
    stats = {}
    newdata = rescale_script(data, a.scale, a.toolbar, stats)
    print(f"  {stats.get('blocks',0)} blocks, {stats.get('dialogs',0)} dialog "
          f"headers, {stats.get('scaled',0)} coordinates scaled")
    if stats.get("unknown"):
        print(f"  UNKNOWN keywords left alone: {sorted(stats['unknown'])}")
    if stats.get("skipped"):
        sk = stats["skipped"]
        print(f"  {len(sk)} non-numeric args skipped, e.g. {sk[:3]}")

    n_before, kept, broke, problems, lost = validate(data, newdata,
                                                     old_dims, new_dims)
    print(f"validation: {n_before} widget rects matched their sprite exactly "
          f"in the stock script; {kept} still match after scaling, {broke} broke")
    if lost:
        print(f"  WARNING: {lost} widget line(s) stopped parsing after rewrite")
    for p in problems:
        print(f"    {p}")
    if broke or lost:
        print("  refusing to write; fix the coordinate spec first")
        return 1

    if a.dry_run:
        print("\n(dry run - nothing written)")
        return 0
    open(GUI_BLE, "wb").write(bytes(x ^ 0xFF for x in newdata))
    print(f"\nwrote {GUI_BLE} and the sprite archive "
          f"({os.path.getsize(B.DAT):,} bytes)")
    print("run `python scripts/scale_hud.py --restore` to go back to stock")
    return 0


if __name__ == "__main__":
    sys.exit(main())
