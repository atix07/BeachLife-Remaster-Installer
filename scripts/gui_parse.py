#!/usr/bin/env python3
"""gui_parse.py -- a model of the exe's own GUI script parser, for validation.

The game parses Data/Script/GUI/*.ble (decoded) with a hand-written parser.
Two of its rules can end the game with no message at all, so every generated
script must be checked against THEM, not against a looser idea of "valid":

1. The bounds check. `GUIManager::Read_in_bounds` (0x004AAD30) reads a
   widget's rect and, when the current parent's rect is not degenerate
   (x2 != x1 and y2 != y1), offsets the rect by the parent's (x1, y1) and
   requires x2 <= parent.x2 and y2 <= parent.y2 (signed). Otherwise it calls
   0x004EA170 -- vsprintf, then exit(0) -- with "Child object is not in the
   bounds of the parent object". No crash dialog, no event-log entry: the
   game just closes. In other words: a child's x2/y2 may not exceed its
   parent's width/height. x1/y1 are never checked.

2. Numbers. Each coordinate is read digit by digit, `v = v*10 + c - '0'`,
   up to a space, ',' or ')'. There is no minus sign: '-' is just a "digit"
   worth -3, so "-66" reads as -234 and "-230" as -2770.

Anchors: letters before the FIRST number only (any of T B L R S C Y) set
flags; letters anywhere else are read as digits too.

    R  x1 = W - x1, x2 = W - x2         (distances from the right edge)
    S  x2 = W - x2                      (after R; RS cancels on x2)
    B  y1 = H - y1, y2 = H - y2         (distances from the bottom edge)
    C  x centred: w = x2 - x1; x1 = W/2 - w/2; x2 = x1 + w   (unsigned shifts)
    Y  y centred, the same with H
    T, L  read, no effect

W, H are the screen size (`[0x005A88B0]+4/+8`).

Which rect is "the parent" (the parser's `[parser+0xC]`), from the parse
loop 0x004AA560 and the per-keyword parsers behind the jump table 0x004AAB0C:

- `DialogItem` and `TabWindow` read their own rect with parent 0 (never
  checked, never offset). Their `{` makes them the parent (0x004AB790).
- `RadioGroup` is checked against the current parent like any widget; its
  `{` makes it the parent with its offset (absolute) rect.
- `MainItem` (only parsed at width >= 800; skipped otherwise) and `Define`
  are parents with a zero rect: their direct children are never checked.
  A Define's body is parsed (and checked, which means: not) where it is
  defined; using the name later only links the built objects, with no check.
  `MainItem640` is only parsed at width == 640.
- `<TAB...(...)>` reads its rect with parent 0 and its `{` opens a TAB, which
  does NOT change the parent: a tab's children are checked against the
  enclosing TabWindow.
- `Table` / `ListBox` read TWO rects (args 0-3 and the scroll rect 4-7), both
  checked. Their `{` opens a column block; `<COL...>` has no rect check.
- `}` closes, in this order of precedence: an open column block, else an
  open TAB, else the current parent (pop).
- `/` starts a comment to the end of the line (a single slash is enough).

    python installer/scripts/gui_parse.py [file.ble ...] [--size 1920x1080]
"""
import os
import re
import sys

FLAGS = {"T": 1, "B": 2, "L": 4, "R": 8, "S": 0x10, "C": 0x20, "Y": 0x40}
WS = " \r\n\t"
FATAL_VA = 0x004EA170
READ_IN_BOUNDS_VA = 0x004AAD30

KEYWORDS = (
    "CheckBox", "DialogItem", "MainItem", "MainItem640", "TabWindow", "Table",
    "Define", "Button", "Slider", "Text", "Variable", "ComboBox",
    "VariableImage", "Image", "Font", "TGA", "TickerText", "ImageList", "Icon",
    "Bar", "NumberAdjust", "RadioGroup", "RadioButton", "ListBox",
    "StartDebug",
)
# keywords that call Read_in_bounds with the current parent
CHILD_RECT = {
    "CheckBox", "Button", "Slider", "Text", "Variable", "ComboBox",
    "VariableImage", "Image", "TGA", "TickerText", "ImageList", "Icon", "Bar",
    "NumberAdjust", "RadioGroup", "RadioButton", "Table", "ListBox",
}
TWO_RECTS = {"Table", "ListBox"}
ZERO = (0, 0, 0, 0)


def i32(v):
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


def decode(raw):
    """Encoded .ble bytes -> text (latin-1)."""
    return bytes(b ^ 0xFF for b in raw).decode("latin-1")


def _ws(s, i):
    while i < len(s) and s[i] in WS:
        i += 1
    return i


def _num(s, i):
    """One coordinate, exactly as 0x004AAD30 reads it."""
    v = 0
    if i < len(s) and s[i] == " ":
        return v, i
    while i < len(s) and s[i] not in ",)":
        v = i32(v * 10 + ord(s[i]) - 0x30)
        i += 1
        if i < len(s) and s[i] == " ":
            break
    return v, i


def read_rect(s, i, w, h):
    """Read one rect starting at s[i] (just after '(' or the previous
    rect's trailing comma). Returns (rect, flags, next index)."""
    i = _ws(s, i)
    fl = 0
    while i < len(s) and s[i] in FLAGS:
        fl |= FLAGS[s[i]]
        i += 1
    x1, i = _num(s, i)
    i = _ws(s, i)
    if fl & 8:
        x1 = i32(w - x1)
    if i < len(s) and s[i] == ",":
        i += 1
    i = _ws(s, i)
    y1, i = _num(s, i)
    i = _ws(s, i)
    if i < len(s) and s[i] == ",":
        i += 1
    if fl & 2:
        y1 = i32(h - y1)
    i = _ws(s, i)
    x2, i = _num(s, i)
    i = _ws(s, i)
    if i < len(s) and s[i] == ",":
        i += 1
    if fl & 8:
        x2 = i32(w - x2)
    if fl & 0x10:
        x2 = i32(w - x2)
    i = _ws(s, i)
    y2, i = _num(s, i)
    i = _ws(s, i)
    if i < len(s) and s[i] == ",":
        i += 1
    if fl & 2:
        y2 = i32(h - y2)
    if fl & 0x20:
        d = i32(x2 - x1)
        x1 = i32((w >> 1) - ((d & 0xFFFFFFFF) >> 1))
        x2 = i32(x1 + d)
    if fl & 0x40:
        d = i32(y2 - y1)
        y1 = i32((h >> 1) - ((d & 0xFFFFFFFF) >> 1))
        y2 = i32(y1 + d)
    return (x1, y1, x2, y2), fl, i


def in_bounds(rect, parent):
    """(absolute rect, ok) as 0x004AAD30 finishes: offset by a non-degenerate
    parent and compare the far corner."""
    if parent is None:
        return rect, True
    px1, py1, px2, py2 = parent
    if px2 == px1 or py2 == py1:
        return rect, True
    r = (i32(rect[0] + px1), i32(rect[1] + py1),
         i32(rect[2] + px1), i32(rect[3] + py1))
    return r, not (r[2] > px2 or r[3] > py2)


class Call:
    """One Read_in_bounds call: where, what, and what the exe would decide.

    chain: the open blocks around it, outermost first, as (kind, rect, name):
    kind is DialogItem, Define, MainItem, MainItem640, TabWindow or
    RadioGroup; rect the block's rect as the parser holds it (ZERO for a
    Define or MainItem); name the dialog's or Define's name, else None."""
    __slots__ = ("line", "kw", "pos", "end", "rect", "flags", "parent",
                 "abs", "ok", "parent_line", "dialog", "chain")

    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)

    def __repr__(self):
        return (f"Call(line {self.line} {self.kw} {self.rect} in "
                f"{self.parent} -> {'ok' if self.ok else 'OUT OF BOUNDS'})")


class Use:
    """A Define's name used inside a block: its objects are linked there,
    with no bounds check. chain: the open blocks at the use, as Call.chain."""
    __slots__ = ("name", "line", "chain")

    def __init__(self, name, line, chain):
        self.name, self.line, self.chain = name, line, chain

    def __repr__(self):
        return f"Use({self.name} at line {self.line})"


class Parse:
    def __init__(self):
        self.calls = []          # every Read_in_bounds call, in order
        self.dialogs = []        # (name, rect, line)
        self.errors = []         # anything the exe would refuse besides bounds
        self.uses = []           # every Define used (Use), in order


def parse(text, w, h):
    """Walk a decoded script the way the parse loop does. Unlike the exe, it
    keeps going after a bounds failure so every violation is reported."""
    s = text
    starts = [0] + [m.end() for m in re.finditer("\n", s)]

    def line_of(i):
        lo, hi = 0, len(starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if starts[mid] <= i:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    out = Parse()
    stack = []               # [(rect or None, line)] -- the parent chain
    kinds = []               # [(kind, name)], parallel to stack
    tab_open = col_open = False
    defines = set()
    dialog = None

    def parent():
        return stack[-1] if stack else (None, 0)

    def push(rect, line, kind, name=None):
        stack.append((rect, line))
        kinds.append((kind, name))

    def chain():
        return tuple((k, r, nm) for (r, _), (k, nm) in zip(stack, kinds))

    def rib(i, kw, line, checked=True):
        rect, fl, j = read_rect(s, i, w, h)
        prect, pline = parent() if checked else (None, 0)
        ab, ok = in_bounds(rect, prect)
        out.calls.append(Call(line=line, kw=kw, pos=i, end=j, rect=rect,
                              flags=fl, parent=prect, abs=ab, ok=ok,
                              parent_line=pline, dialog=dialog, chain=chain()))
        return ab, j

    def skip_to(i, ch):
        k = s.find(ch, i)
        return len(s) if k < 0 else k + 1

    def brace(i):
        """Index past a following '{', or None if the next token is not one."""
        j = _ws(s, i)
        return j + 1 if j < len(s) and s[j] == "{" else None

    def skip_block(i):
        """MainItem/MainItem640 at the wrong width: brace-counted skip."""
        j = _ws(s, i)
        if j >= len(s) or s[j] != "{":
            out.errors.append(f"line {line_of(i)}: no '{{' after block")
            return i
        depth, j = 1, j + 1
        while j < len(s) and depth:
            depth += (s[j] == "{") - (s[j] == "}")
            j += 1
        return j

    i = 0
    n = len(s)
    while i < n:
        i = _ws(s, i)
        if i >= n:
            break
        c = s[i]
        line = line_of(i)
        if c == "<":
            j = _ws(s, i + 1)
            k = j
            while k < n and s[k] not in " (\r\n" and k - j < 32:
                k += 1
            tag = s[j:k]
            if tag[:3] == "TAB":
                if tab_open:
                    out.errors.append(f"line {line}: TAB inside an open TAB")
                p = _ws(s, k)
                if p < n and s[p] == "(":
                    rib(p + 1, "TAB", line, checked=False)
                i = skip_to(k, ">")
                b = brace(i)
                if b is None:
                    out.errors.append(f"line {line}: no '{{' after a TAB")
                else:
                    tab_open, i = True, b
            elif tag[:3] == "COL":
                i = skip_to(k, ">")
            else:
                out.errors.append(f"line {line}: unknown tag <{tag}")
                i = skip_to(k, ">")
            continue
        if c == "}":
            if col_open:
                col_open = False
            elif tab_open:
                tab_open = False
            elif stack:
                stack.pop()
                kinds.pop()
                if not stack:
                    dialog = None
            else:
                out.errors.append(f"line {line}: '}}' with no open block")
            i += 1
            continue
        if c == "/":
            k = s.find("\n", i)
            i = n if k < 0 else k + 1
            continue
        if c in " (\r\n":
            i += 1
            continue
        k = i
        while k < n and s[k] not in "(\r" and s[k] != " " and k - i < 32:
            k += 1
        word = s[i:k]
        i = k
        if word not in KEYWORDS:
            if word in defines and stack:
                out.uses.append(Use(word, line, chain()))
                continue                    # a Define used: linked, no check
            out.errors.append(f"line {line}: unknown keyword {word!r}")
            continue
        if word in ("MainItem", "MainItem640"):
            if (word == "MainItem" and w >= 800) or (word == "MainItem640" and w == 640):
                b = brace(i)
                if b is None:
                    out.errors.append(f"line {line}: no '{{' after {word}")
                else:
                    push(ZERO, line, word)
                    i = b
            else:
                i = skip_block(i)
            continue
        if word == "Define":
            m = re.compile(r"[ \t]*(\w+)").match(s, i)
            name = m.group(1) if m else ""
            defines.add(name)
            i = m.end() if m else i
            b = brace(i)
            if b is None:
                out.errors.append(f"line {line}: no '{{' after Define {name}")
            else:
                push(ZERO, line, "Define", name)
                i = b
            continue
        if word == "DialogItem":
            m = re.compile(r"[ \t]*(\w+)[ \t]*\(").match(s, i)
            if not m:
                out.errors.append(f"line {line}: malformed DialogItem")
                continue
            dialog = m.group(1)
            rect, j = rib(m.end(), word, line, checked=False)
            out.dialogs.append((dialog, rect, line))
            i = skip_to(j, ")")
            b = brace(i)
            if b is None:
                out.errors.append(f"line {line}: no '{{' after DialogItem {dialog}")
            else:
                push(rect, line, "DialogItem", dialog)
                i = b
            continue
        p = _ws(s, i)
        if p >= n or s[p] != "(":
            continue
        if word == "TabWindow":
            rect, j = rib(p + 1, word, line, checked=False)
            i = skip_to(j, ")")
            b = brace(i)
            if b is not None:
                push(rect, line, "TabWindow")
                i = b
            continue
        if word in CHILD_RECT:
            rect, j = rib(p + 1, word, line)
            if word in TWO_RECTS:
                _, j = rib(j, word + ".scroll", line)
            i = skip_to(j, ")")
            if word == "RadioGroup":
                b = brace(i)
                if b is not None:
                    push(rect, line, "RadioGroup")
                    i = b
            elif word in TWO_RECTS:
                b = brace(i)
                if b is not None:
                    col_open, i = True, b
            continue
        i = skip_to(p, ")")                 # Font, StartDebug: no rect
    if stack:
        out.errors.append(f"{len(stack)} block(s) left open at end of file")
    return out


def dialog_frames(res, chain, local=False, _depth=0):
    """Where a block chain (Call.chain or Use.chain) lands in dialogs.

    Returns [(dialog name, dialog rect, (dx, dy))], one entry for every
    dialog the chain reaches. A Define reaches every dialog that uses it,
    directly or through another Define. A MainItem reaches none, because it
    is drawn into the toolbar surface, not into a dialog.

    Adding (dx, dy) to a coordinate gives it relative to the dialog's
    top-left corner. The dialog's surface is (x2 - x1) x (y2 - y1), created
    at 0x004B151D. Which coordinate the offset is for:
    - local=False: a call's `abs` rect, made inside the chain's innermost
      block.
    - local=True: a rect as written inside that block, before the parser
      offsets it. A Define's body is written that way where it is used, so
      its children land as if written inline at the use.

    The frames, from the parser's rules:
    - A DialogItem's children are written relative to it and offset to the
      screen.
    - A TabWindow's rect is read unoffset, in its parent's written frame;
      its children are offset by its (x1, y1).
    - A RadioGroup's rect is offset like any child's, and its children are
      offset by it.
    - A Define's children are not offset at all.
    """
    if not chain or _depth > 16:
        return []
    kind, rect, name = chain[0]
    if kind == "DialogItem":
        states = [(name, rect, (0, 0), (-rect[0], -rect[1]))]
    elif kind == "Define":
        states = []
        for u in res.uses:
            if u.name == name:
                for dn, dr, off in dialog_frames(res, u.chain, True, _depth + 1):
                    states.append((dn, dr, off, off))
    else:
        return []                            # MainItem / MainItem640: no dialog
    out = []
    for dn, dr, lo, ab in states:
        for kind, rect, _ in chain[1:]:
            if kind == "TabWindow":
                lo, ab = (rect[0] + lo[0], rect[1] + lo[1]), lo
            elif kind == "RadioGroup":
                lo = (rect[0] + ab[0], rect[1] + ab[1])
            else:
                raise ValueError(f"{kind} nested inside a block")
        out.append((dn, dr, lo if local else ab))
    return out


NEG = re.compile(r"-\s*\d")


def negatives(text):
    """Line numbers with a '-' before a digit inside a widget's argument list
    (the parser has no minus sign)."""
    out = []
    for k, ln in enumerate(text.split("\r\n")):
        if ln.lstrip().startswith("/"):
            continue                        # a comment line
        m = re.search(r"\(([^()]*)\)?", ln.split("//", 1)[0])
        if m and NEG.search(m.group(1)):
            out.append(k + 1)
    return out


def violations(text, w, h):
    """Every rule a script must meet at screen size w x h, as readable strings.

    - the parser's bounds check (0x004AAD30) for every widget;
    - no negative number anywhere in an argument list;
    - every DialogItem fully on screen: 0 <= x1 <= x2 <= w, 0 <= y1 <= y2 <= h;
    - the structure parses (braces, keywords, tags).
    """
    res = parse(text, w, h)
    bad = []
    for c in res.calls:
        if not c.ok:
            bad.append(f"line {c.line}: {c.kw} {c.abs} is outside its parent "
                       f"{c.parent} (line {c.parent_line}, dialog {c.dialog}) "
                       f"at {w}x{h}: the game exits")
    for k in negatives(text):
        bad.append(f"line {k}: negative number (the parser has no minus sign)")
    for name, (x1, y1, x2, y2), line in res.dialogs:
        if not (0 <= x1 <= x2 <= w and 0 <= y1 <= y2 <= h):
            bad.append(f"line {line}: DialogItem {name} at ({x1},{y1})-({x2},{y2}) "
                       f"is not fully on a {w}x{h} screen")
    bad += res.errors
    return bad


def screens_for(name):
    """Screen sizes a script in Data/Script/GUI is checked at, by file name.

    The HUD tier scripts at their tier's resolution; the stock HUD scripts at
    1920x1080 and 1280x720 (both in the slots); every other (front-end)
    script at 1920x1080, the front end's native canvas."""
    low = name.lower()
    if low.endswith("20.ble"):
        return [(2560, 1440)]
    if low.endswith("15.ble"):
        return [(1920, 1080)]
    if low in ("gui.ble", "gui_polish.ble"):
        return [(1920, 1080), (1280, 720)]
    return [(1920, 1080)]


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*")
    ap.add_argument("--size", help="WxH (default: by file name)")
    a = ap.parse_args(argv)
    files = a.files or sorted(
        os.path.join("Data", "Script", "GUI", f)
        for f in os.listdir(os.path.join("Data", "Script", "GUI"))
        if f.lower().endswith(".ble"))
    rc = 0
    for f in files:
        text = decode(open(f, "rb").read())
        sizes = ([tuple(int(v) for v in a.size.lower().split("x"))] if a.size
                 else screens_for(os.path.basename(f)))
        for w, h in sizes:
            bad = violations(text, w, h)
            print(f"{os.path.basename(f)} at {w}x{h}: "
                  f"{len(bad)} violation(s)")
            for b in bad[:20]:
                print("   " + b)
            rc |= bool(bad)
    return rc


if __name__ == "__main__":
    sys.exit(main())
