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
  DialogItem              the SIZE becomes sc(size); a floating dialog keeps
                          x1,y1. Proven in-game: the background sprite is
                          blitted at its own size and the rect only has to
                          agree with it. Edge-anchored headers (R, B) scale
                          about their edge -- see _header_axis.
  RadioGroup, TabWindow   0-3, sized sc(x1) + sc(w) so their children fit.

Coordinates may carry an anchor prefix -- B, R, BR, C, CY (bottom / right /
bottom-right / centred), on the first argument only. The prefix is preserved
and only the number scales.

Every tier script must pass the game's own parser (gui_parse.py): a child
past its parent's width/height makes the game exit silently, and the parser
has no minus sign. make_tier_script checks both and refuses otherwise.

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
import math
import os
import re
import shutil
import struct
import sys

import blsprite as B
import gui_parse
import hud_tier as T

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
# Widgets whose `{` makes them the parser's parent for the widgets inside
# (gui_parse), and whose children must stay inside their width/height. Their
# scaled rect is sc(x1) + sc(w), like a sprite-matched rect: per-value
# sc(x2) - sc(x1) can come out 1 px smaller than sc(w), and a child that
# fills the side exactly in stock then pokes out by 1 (GUI15 TowerInfo, the
# silent exit). make_tier_script clamps whatever still does not fit.
# Anchored ones (the toolbar's B-anchored speed group) keep per-value scaling.
CONTAINERS = ("RadioGroup", "TabWindow")
SCROLL_RECT_WIDGETS = ("Table", "ListBox")   # args 4-7: the scrollbar's rect
COORD_TAB = (0, 1, 2, 3)         # <TABSomething(...)>
COORD_COL = (3, 4)               # <COLn(...)>

# Anchor prefixes, longest first so BC/BR/BS beat a bare B. This is the full
# set actually used in GUI.pis -- B, BC, BR, BS, C, CY, R.
NUM = re.compile(r"^(BC|BR|BS|CY|B|C|R)?(-?\d+)$")
# Two shipped CheckBox lines are missing a comma ("249, 134 UI3_fieldcheckbox"),
# so an argument can be a number followed by more text. Scale the number and
# leave the rest exactly as it is rather than dropping the whole argument.
NUM_LEAD = re.compile(r"^(BC|BR|BS|CY|B|C|R)?(-?\d+)(\s+\S.*)$")


def scale_token(tok, n, value=None, floor=False):
    """Scale one coordinate by n (int or float, via hud_tier.sc), preserving
    any anchor prefix. Non-numeric -> None. `value`, if given, replaces the
    scaled number (used for rects that must stay equal to their sprite)."""
    t = tok.strip()
    sc = (lambda v, f: math.floor(v * f)) if floor else T.sc
    m = NUM.match(t)
    if m:
        v = sc(int(m.group(2)), n) if value is None else value
        return f"{m.group(1) or ''}{v}"
    m = NUM_LEAD.match(t)
    if m:
        v = sc(int(m.group(2)), n) if value is None else value
        return f"{m.group(1) or ''}{v}{m.group(3)}"
    return None


def split_args(inner):
    """Split an argument list on commas, keeping the original spacing."""
    return inner.split(",")


def scale_line(line, n, stats, matched=False, controls=False):
    """Rewrite one widget line. Returns the new line.

    matched: the widget's stock rect equals its sprite size, so x2/y2 are
    written as sc(x1)+sc(w) / sc(y1)+sc(h), which keeps the rect equal to the
    scaled sprite when n is not an integer.
    controls: the HUD tiers, whose exe draws the controls it builds inside
    widgets at the tier (patch_beachlife.apply_hud_controls): a Table /
    ListBox scroll rect keeps its inclusive width scaled, and a ComboBox its
    inclusive height, so the scaled arrows fit them."""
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
    over = {}
    if (matched or kw in CONTAINERS) and len(args) >= 4:
        p = [NUM.match(a.strip()) or NUM_LEAD.match(a.strip()) for a in args[:4]]
        if all(p) and not (kw in CONTAINERS and not matched
                           and any(q.group(1) for q in p)):
            x1, y1, x2, y2 = (int(q.group(2)) for q in p)
            over = {2: T.sc(x1, n) + T.sc(x2 - x1, n),
                    3: T.sc(y1, n) + T.sc(y2 - y1, n)}
    if controls and kw in SCROLL_RECT_WIDGETS and len(args) >= 8:
        # The scrollbar (0x004B4EE0) draws its arrows, track and thumb
        # sc(14) px wide from x1 (patch_beachlife.apply_hud_controls); the
        # stock scroll rects are 14-17 px wide counting both edges. So the
        # scaled rect keeps that inclusive width: x2 = sc(x1) + sc(w + 1) - 1
        # (per-value sc(x2) can come out 1-2 px narrower than the arrows).
        p = [NUM.match(a.strip()) for a in args[4:8]]
        if all(p) and not any(q.group(1) for q in p):
            sx1, _, sx2, _ = (int(q.group(2)) for q in p)
            if sx2 > sx1:
                over[6] = T.sc(sx1, n) + T.sc(sx2 - sx1 + 1, n) - 1
    if controls and kw == "ComboBox" and len(args) >= 4:
        # Its arrow and text area are 16 px high, the stock rect 15 (both
        # edges counted, 16): the scaled rect keeps that inclusive height,
        # y2 = sc(y1) + sc(h + 1) - 1, or the sc(16) arrow pokes out by 1.
        p = [NUM.match(a.strip()) for a in args[:4]]
        if all(p) and not any(q.group(1) for q in p):
            _, cy1, _, cy2 = (int(q.group(2)) for q in p)
            if cy2 > cy1:
                over[3] = T.sc(cy1, n) + T.sc(cy2 - cy1 + 1, n) - 1
    for i in idx:
        if i >= len(args):
            continue
        raw = args[i]
        lead = raw[:len(raw) - len(raw.lstrip())]
        trail = raw[len(raw.rstrip()):]
        # row height (Table/ListBox arg 9) rounds DOWN so rows never
        # overflow the rect: 15 -> 22 at 1.5x.
        new = scale_token(raw, n, over.get(i),
                          floor=(i == 9 and kw in ("Table", "ListBox")))
        if new is None:
            stats.setdefault("skipped", []).append((kw, i, raw.strip()))
            continue
        args[i] = f"{lead}{new}{trail}"
        stats["scaled"] = stats.get("scaled", 0) + 1
    return f"{indent}{lt}{kw}{sp}({','.join(args)}){tail}"


def _header_axis(v1, v2, n, edge, centred, framed):
    """Scale one axis of a DialogItem header to its scaled SIZE.

    edge     the axis is anchored to the far screen edge (R for x, B for y):
             both values are distances from that edge (v1 the far side, v2
             the near one). The dialog is scaled about the edge: the gap
             becomes sc(v2) and the size sc(v1 - v2), the way the tier
             toolbar's edge-anchored widgets scale, so a dialog that sits
             over (or on) the toolbar stays where stock puts it relative to
             the scaled toolbar.
    centred  C for x, Y for y: the parser recentres, so v1 is irrelevant;
             it is kept and only the size scales.
    framed   another axis is edge-anchored: the dialog belongs to the screen
             frame (the toolbar), so a plain axis scales its position too.
    Otherwise (a floating dialog) v1 keeps its value and the size scales."""
    if edge:
        n2 = T.sc(v2, n)
        return n2 + T.sc(v1 - v2, n), n2
    if framed and not centred:
        n1 = T.sc(v1, n)
        return n1, n1 + T.sc(v2 - v1, n)
    return v1, v1 + T.sc(v2 - v1, n)


def scale_dialog_header(line, n, stats):
    """DialogItem: scale the SIZE; where it sits follows its anchors.

    The parser (gui_parse.read_rect, 0x004AAD30) reads anchor letters on the
    first argument only: R/B make both x / both y distances from the right /
    bottom edge, C/Y centre. See _header_axis for how each axis scales. The
    result never holds a negative number (the parser has no minus sign)."""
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
    if any(q.group(1) for q in p[1:]):
        raise ValueError(f"anchor letters after the first argument are read "
                         f"as digits by the parser: {line.strip()}")
    flags = p[0].group(1) or ""
    if "S" in flags:
        raise ValueError(f"S anchor on a DialogItem is not supported: {line.strip()}")
    x1, y1, x2, y2 = (int(q.group(2)) for q in p)
    framed = "R" in flags or "B" in flags
    nx1, nx2 = _header_axis(x1, x2, n, "R" in flags, "C" in flags, framed)
    ny1, ny2 = _header_axis(y1, y2, n, "B" in flags, "Y" in flags, framed)
    for i, v in enumerate((nx1, ny1)):
        raw = args[i]
        lead = raw[:len(raw) - len(raw.lstrip())]
        trail = raw[len(raw.rstrip()):]
        args[i] = f"{lead}{flags if i == 0 else ''}{v}{trail}"
    args[2] = f" {nx2}"
    args[3] = f" {ny2}"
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


PHOTO_SPRITE = re.compile(r"ui3_cam_", re.I)
FONT_LINE = re.compile(r"^Font\((\w+)\)\s*$")


def _table_geom(line):
    """(rect height, row height, max rows) of a Table/ListBox line, or None."""
    m = re.match(r"^\s*<?(Table|ListBox)\s*\(([^()]*)\)", line)
    if not m:
        return None
    a = [x.strip() for x in m.group(2).split(",")]
    if len(a) < 11:
        return None
    p = [NUM.match(x) or NUM_LEAD.match(x) for x in (a[1], a[3], a[9], a[10])]
    if not all(p):
        return None
    y1, y2, rh, rows = (int(q.group(2)) for q in p)
    return y2 - y1, rh, rows


def _row_fits(old, new):
    """Table/ListBox lines whose stock rows fit the rect but scaled rows do not."""
    out = []
    ol = old.decode("latin-1").split("\r\n")
    nl = new.decode("latin-1").split("\r\n")
    for i, (o, n) in enumerate(zip(ol, nl)):
        g, h = _table_geom(o), _table_geom(n)
        if g and h and g[2] * g[1] <= g[0] and h[2] * h[1] > h[0]:
            out.append((i, (h[2] * h[1], h[0])))
    return out


def make_tier_script(stock, tier, sprite_dims):
    """Scale the stock (encoded) GUI.ble for a HUD tier ("15" or "20").

    sprite_dims: {lower-case stock sprite name: (w, h)}. Returns
    (encoded .ble bytes, stats). Photo-mode blocks (CameraControls and any
    block naming a ui3_cam_ sprite) and MainItem640 are left byte-identical.
    Raises ValueError if a rect that matched its sprite no longer does.
    """
    f = T.TIERS[tier]
    data = bytes(x ^ 0xFF for x in stock)
    lines = data.decode("latin-1").split("\r\n")
    blocks = find_blocks(lines)
    stats = {"scaled": 0, "renamed": 0, "fonts": 0, "kept": [], "broken": []}

    touched = set()
    for name, (a, b) in blocks.items():
        if name == "MainItem640":
            continue
        chunk = "\n".join(lines[a:b + 1])
        if name == "CameraControls" or PHOTO_SPRITE.search(chunk):
            stats["kept"].append(name)
            continue
        touched.update(range(a, b + 1))

    rects = [r for r in _rects(data) if r[0] in touched]
    matched = {i: sp for i, kw, sp, w, h in rects if sprite_dims.get(sp) == (w, h)}

    def rename(m):
        stats["renamed"] += 1
        return T.scaled_sprite_name(m.group(0), tier)

    for k in sorted(touched):
        if lines[k].lstrip().startswith("DialogItem"):
            new = scale_dialog_header(lines[k], f, stats)
        else:
            new = scale_line(lines[k], f, stats, matched=k in matched, controls=True)
        # A VariableImage names a VARIABLE the exe strcmps (UI3_PANEL_REPEAT
        # is one), never a sprite: renaming it blanks the widget.
        if not lines[k].lstrip().startswith("VariableImage"):
            new = re.sub(r"(?i)\bUI3_\w+", rename, new)
        lines[k] = new

    for k, ln in enumerate(lines):
        m = FONT_LINE.match(ln)
        if m and m.group(1) != "Photo16":
            lines[k] = f"Font({T.scaled_font_name(m.group(1), tier)})"
            stats["fonts"] += 1

    sw, sh = T.TIER_SCREENS[tier]
    stats["clamped"] = fit_children(lines, sw, sh)
    out = "\r\n".join(lines).encode("latin-1")

    after = {i: (w, h) for i, kw, sp, w, h in _rects(out)}
    for i in sorted({r[0] for r in rects} - set(after)):
        stats["broken"].append(f"line {i+1}: stopped parsing after rewrite")
    clamped = {}
    for line, _kw, dx, dy in stats["clamped"]:
        cx, cy = clamped.get(line - 1, (0, 0))
        clamped[line - 1] = (cx + dx, cy + dy)
    stats["clamped_matched"] = []
    for i, sp in sorted(matched.items()):
        if i not in after:
            continue
        want = tuple(T.sc(v, f) for v in sprite_dims[sp])
        if after[i] != want:
            dx, dy = clamped.get(i, (0, 0))
            if (dx or dy) and (after[i][0] + dx, after[i][1] + dy) == want \
                    and max(dx, dy) <= 1:
                stats["clamped_matched"].append(f"line {i+1} {sp}")
                continue                    # fitting the parent wins, by 1 px
            stats["broken"].append(f"line {i+1} {sp}: rect {after[i]} != sprite {want}")
    stats["matched"] = len(matched)
    for i, (ow, nw) in _row_fits(data, out):
        stats["broken"].append(f"line {i+1}: rows no longer fit their rect: {nw}")
    text = out.decode("latin-1")
    stats["broken"] += gui_parse.violations(text, sw, sh)
    if stats["broken"]:
        raise ValueError("tier script validation failed: "
                         + "; ".join(stats["broken"][:8]))
    return bytes(x ^ 0xFF for x in out), stats


def _set_rect_arg(line, idx, delta):
    """Subtract delta from argument idx of a widget line, keeping its spacing
    and any text after the number."""
    m = re.match(r"^(\s*<?[A-Za-z_]\w*\s*\()([^()]*)(\).*)$", line)
    args = split_args(m.group(2))
    raw = args[idx]
    lead = raw[:len(raw) - len(raw.lstrip())]
    q = NUM.match(raw.strip()) or NUM_LEAD.match(raw.strip())
    rest = q.group(3) if q.re is NUM_LEAD else raw[len(raw.rstrip()):]
    args[idx] = f"{lead}{q.group(1) or ''}{int(q.group(2)) - delta}{rest}"
    return f"{m.group(1)}{','.join(args)}{m.group(3)}"


# Widgets the exe builds controls on, placed from the rect (hud.md, "Exe-built
# controls"): a ComboBox's arrow at x2, a scroll rect's arrows and thumb, a
# Slider's thumb, NumberAdjust's pill and buttons. Pulling such a rect in
# leaves its controls where they were, past the parent: never clamped.
CONTROL_BEARING = {"ComboBox", "Slider", "NumberAdjust", "Table.scroll", "ListBox.scroll"}


def fit_children(lines, w, h, rounds=8):
    """Clamp every child whose rect the parser's bounds check (gui_parse,
    0x004AAD30) would reject at w x h: its x2 / y2 come in to the parent's
    width / height. Lines are edited in place. Returns [(line, kw, dx, dy)].

    Only plain (un-anchored) coordinates are clamped: the overflow comes from
    per-value rounding, which only moves a value by a pixel or two. A child
    that needs an anchored value moved, or more than a few pixels, is a real
    layout problem and raises. So does any overflow of a CONTROL_BEARING
    widget (T11-M5): its controls would not move with the clamp."""
    done = []
    for _ in range(rounds):
        res = gui_parse.parse("\r\n".join(lines), w, h)
        bad = [c for c in res.calls if not c.ok]
        if not bad:
            return done
        for c in bad:
            dx = max(0, c.abs[2] - c.parent[2])
            dy = max(0, c.abs[3] - c.parent[3])
            if c.flags or max(dx, dy) > 3:
                raise ValueError(f"line {c.line}: {c.kw} is {dx}x{dy} px outside "
                                 f"its parent (line {c.parent_line}); not a "
                                 f"rounding overflow, fix the layout")
            if c.kw in CONTROL_BEARING:
                raise ValueError(f"line {c.line}: {c.kw} is {dx}x{dy} px outside "
                                 f"its parent (line {c.parent_line}) and the exe "
                                 f"builds controls on its rect; a clamp would "
                                 f"leave them outside, fix the layout")
            base = 4 if c.kw.endswith(".scroll") else 0
            k = c.line - 1
            if dx:
                lines[k] = _set_rect_arg(lines[k], base + 2, dx)
            if dy:
                lines[k] = _set_rect_arg(lines[k], base + 3, dy)
            done.append((c.line, c.kw, dx, dy))
    raise ValueError("children still outside their parents after "
                     f"{rounds} rounds of clamping")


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
                       if re.fullmatch(r"(?i)(?:ui[23]|u15|u20)_\w+", a)), None)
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
