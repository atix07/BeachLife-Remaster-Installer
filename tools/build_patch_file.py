#!/usr/bin/env python3
"""Build the remaster's four patch files (`assets/loader/*.blp`) from the
patcher's own output.

Run from the installer root, on the development machine (the pristine exe
is needed; the release build is not):

    python tools/build_patch_file.py           # the four files and PATCH.json
    python tools/build_patch_file.py --check   # exit 1 when they are stale
    python tools/build_patch_file.py --dev-install ..   # the development folder

`--dev-install GAME_DIR` switches a development game folder to the loader,
as the launcher's install step would with the default options: the current
`BeachLife.exe` is kept as `modding/render_ab/BeachLife-abi8-disk.exe`
(when it is not the original), `BeachLife-backup.exe` is copied over it,
the game's `ijl15.dll` becomes `ijl15_game.dll` (unless that is already
there), and the loader and the `c1k1` patch file, with the folder's own sea
table, go in. It refuses while the game runs or while either record of
`assets/loader` is stale (PATCH.json, and LOADER.json for the DLL), and
checks everything before it changes anything. Every file it writes goes
through a temporary file and a rename; a write that fails prints a
`refused:` line, and running it again finishes the switch.

For each option variant (cursors, controls) the patcher runs in memory on
the pristine exe (`patch_image`, with exactly the install's arguments and a
zero sea table) and the result is compared with the original:

* Sites are the runs of bytes that differ in `.text`, `.rdata` and the
  file-backed `.data`, each widened to the whole of every relocated field it
  touches and merged when they touch. The four runs at the import slots
  (`0x004FB6B0`) are imports, resolved by the loader, not sites.
* The block is `.wzoom` + `.hudsc` + `.fastr` as one image, as built for
  `0x0060E000`, with `.fastr`'s copy of the pristine import directory (its
  first 180 bytes) left zero and a zero sea slot.
* Relocations are found by building again behind a dummy section, which
  moves the block: a 4-byte field that moves by exactly the shift, either
  way, is a relocation, and any other difference is an error. Shifts
  0x1000 and 0x10000 must agree, and must predict a build at 0x25000
  exactly; the build fails otherwise.

No 24-byte run of the pristine exe may appear in a block (original bytes
are present only as hashes). PATCH.json records `inputs_sha256` (the
patcher's sources, its arguments for the four variants, `installer/blp.py`
and this file) and each file's sha256; `build_payload.py` refuses stale files.
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _p in (ROOT, SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from installer import blp, steps                         # noqa: E402
from installer.blp import variant_name                   # noqa: E402,F401

ASSETS = ROOT / "assets" / "loader"
PATCH_JSON = "PATCH.json"
BLP_SOURCE = ROOT / "installer" / "blp.py"
GENERATOR_SOURCE = Path(__file__).resolve()
GAME_ROOT = Path(os.environ.get("BEACHLIFE_DIR", ROOT.parent))

# The scripts/ modules the patched image depends on: the patcher and what it
# imports while it builds (hud_tier for the HUD tiers). sea_fill is not one:
# the committed files are built with a zero sea.
PATCHER_SOURCES = ("patch_beachlife.py", "hud_tier.py")

PRISTINE_MD5 = "e1ba27d63a379b83093abc1c67a31bea"
VARIANTS = ((False, False), (False, True), (True, False), (True, True))
ZERO_SEA = (bytes(blp.SEA_TABLE), bytes(blp.SEA_KEYS))

IMAGE_BASE = 0x00400000
RAW_LO, RAW_HI = 0x00401000, 0x00589000     # .text, .rdata, file-backed .data
BLOCK_VA, BLOCK_SIZE = 0x0060E000, 0x6000
BLOCK_SECTIONS = (b".wzoom", b".hudsc", b".fastr")
SEA = (0, blp.SEA_TABLE + blp.SEA_KEYS)
FASTR = 0x5000                              # .fastr's offset in the block
COPIED_DIR = (FASTR, FASTR + 0xB4)          # its copy of the pristine import directory
NEW_DESCRIPTOR = FASTR + 0xB4               # the remaster's KERNEL32 descriptor
PRISTINE_IMPORT_DIR = 0x004FA618            # data directory 1 of the pristine exe
SLOTS_VA, N_SLOTS = 0x004FB6B0, 4           # the import slots; 0x004FB6C0 stays 0
GAME_IAT = (0x004F3000, 0x004F3314)         # filled by Windows: no site, not hashed
BUILD_RANGES = ((0x004F3314, 0x004FB6B0 - 0x004F3314),
                (0x004FB6C4, 0x004FC000 - 0x004FB6C4),
                (0x004FC000, 0x00589000 - 0x004FC000))
ZERO_RANGES = ((0x0060B344, 0x0060C000 - 0x0060B344),)
TRIGGER_RET = 0x004EE959
STATUS_VA = 0x0060BFF8
SHIFTS = (0x1000, 0x10000)
PROOF_SHIFT = 0x25000
GUARD = 24
_M32 = 0xFFFFFFFF


def build_image(pristine: bytes, cursors: bool, controls: bool, dummy: int = 0) -> bytes:
    """The patcher's image for a variant, behind a dummy section of `dummy`
    bytes when `dummy` is non-zero (which moves the three added sections)."""
    import patch_beachlife as pb
    src = pristine
    if dummy:
        d = bytearray(pristine)
        pb.add_section(d, b".dummy", dummy)
        src = bytes(d)
    printed = io.StringIO()
    try:
        with contextlib.redirect_stdout(printed):
            return pb.patch_image(src, check_md5=not dummy, sea=ZERO_SEA,
                                  **steps.patch_kwargs(cursors, controls))
    except pb.PatchError as exc:
        # a failing step prints its own reason and raises "step failed"
        said = printed.getvalue().strip()
        raise ValueError(f"{exc}: {said}" if said else str(exc)) from exc


def _sections(img: bytes) -> dict:
    """name -> (va, virtual size, raw offset, raw size)."""
    pe = struct.unpack_from("<I", img, 0x3C)[0]
    n = struct.unpack_from("<H", img, pe + 6)[0]
    table = pe + 24 + struct.unpack_from("<H", img, pe + 20)[0]
    out = {}
    for i in range(n):
        o = table + 40 * i
        vs, rva, rs, rp = struct.unpack_from("<4I", img, o + 8)
        out[bytes(img[o:o + 8]).rstrip(b"\0")] = (IMAGE_BASE + rva, vs, rp, rs)
    return out


def layout(img: bytes):
    """(the raw ranges' bytes, the block's VA, the block) of a built image.
    The raw ranges sit at file offset == VA - ImageBase; the block's three
    sections are found by name."""
    s = _sections(img)
    for name in (b".text", b".rdata", b".data"):
        va, _, rp, _ = s[name]
        if rp != va - IMAGE_BASE:
            raise ValueError(f"{name.decode()} is not at file offset == RVA")
    first = s[BLOCK_SECTIONS[0]][0]
    block = bytearray(BLOCK_SIZE)
    for name in BLOCK_SECTIONS:
        va, vs, rp, rs = s[name]
        if va + vs > first + BLOCK_SIZE:
            raise ValueError(f"{name.decode()} runs past the block")
        n = min(vs, rs)
        block[va - first:va - first + n] = img[rp:rp + n]
    raw = bytes(img[RAW_LO - IMAGE_BASE:RAW_HI - IMAGE_BASE])
    return raw, first, bytes(block)


def relocations(base: bytes, other: bytes, shift: int) -> dict:
    """{va: sign} of every 4-byte field that moves by `shift` between the
    build `base` and the build `other` (the block `shift` higher), in the
    base build's coordinates. ValueError on any other difference."""
    a_raw, a_va, a_blk = layout(base)
    b_raw, b_va, b_blk = layout(other)
    if b_va != a_va + shift:
        raise ValueError(f"the block moved by {b_va - a_va:#x}, not {shift:#x}")
    low = next(i for i in range(4) if (shift >> (8 * i)) & 0xFF)
    fields = {}
    for a, b, va0 in ((a_raw, b_raw, RAW_LO), (a_blk, b_blk, a_va)):
        covered = 0
        for p in [i for i in range(len(a)) if a[i] != b[i]]:
            if p < covered:
                continue
            f = p - low
            if f < covered or f + 4 > len(a):
                raise ValueError(f"0x{va0 + p:08X} differs, and is no relocated field")
            d = (struct.unpack_from("<I", b, f)[0] - struct.unpack_from("<I", a, f)[0]) & _M32
            if d == shift:
                fields[va0 + f] = 1
            elif d == -shift & _M32:
                fields[va0 + f] = -1
            else:
                raise ValueError(f"the field at 0x{va0 + f:08X} moved by {d:#x}, "
                                 f"not +-{shift:#x}")
            covered = f + 4
    return fields


def predict(base: bytes, relocs: dict, shift: int):
    """layout() of a build with the block `shift` higher, from `base` and
    its relocations."""
    raw, va, block = layout(base)
    raw, block = bytearray(raw), bytearray(block)
    for at, sign in relocs.items():
        buf, off = (block, at - va) if va <= at < va + BLOCK_SIZE else (raw, at - RAW_LO)
        v = struct.unpack_from("<I", buf, off)[0]
        struct.pack_into("<I", buf, off, (v + sign * shift) & _M32)
    return bytes(raw), va + shift, bytes(block)


def prove(base: bytes, relocs: dict, other: bytes, shift: int) -> None:
    """The generator's own proof: the relocations predict `other`, a build
    with the block `shift` higher, exactly. ValueError otherwise."""
    want = layout(other)
    got = predict(base, relocs, shift)
    if got == want:
        return
    if got[1] != want[1]:
        raise ValueError(f"the block is at 0x{want[1]:08X}, predicted 0x{got[1]:08X}")
    for (g, w, va0) in ((got[0], want[0], RAW_LO), (got[2], want[2], want[1])):
        bad = next((i for i in range(len(g)) if g[i] != w[i]), None)
        if bad is not None:
            raise ValueError(f"the build at +{shift:#x} differs from the prediction "
                             f"at 0x{va0 + bad:08X}")
    raise ValueError("the prediction does not hold")


def game_bytes(data: bytes, pristine: bytes, n: int = GUARD) -> list:
    """Offsets in `data` of every n-byte run that also appears in the
    pristine exe's .text, .rdata or file-backed .data. Padding does not
    count: a run that is one repeated byte value, all but at most one byte
    (the last byte of a function or a table, then zeros: 16 such runs of the
    block match the pristine exe's own ends-and-zeros)."""
    windows = {}
    for i in range(len(data) - n + 1):
        w = data[i:i + n]
        if max(w.count(w[0]), w.count(w[1])) < n - 1:
            windows.setdefault(w, []).append(i)
    raw = pristine[RAW_LO - IMAGE_BASE:RAW_HI - IMAGE_BASE]
    hits = set()
    for i in range(len(raw) - n + 1):
        offs = windows.get(raw[i:i + n])
        if offs:
            hits.update(offs)
    return sorted(hits)


def _runs(a: bytes, b: bytes, va0: int) -> list:
    """[start, end) VAs of the runs where `a` and `b` differ."""
    out = []
    for j in [j for j in range(len(a)) if a[j] != b[j]]:
        if out and out[-1][1] == va0 + j:
            out[-1][1] += 1
        else:
            out.append([va0 + j, va0 + j + 1])
    return [tuple(r) for r in out]


def _cstring(buf: bytes, off: int) -> str:
    end = buf.index(b"\0", off)
    return buf[off:end].decode("ascii")


def build(pristine: bytes, cursors: bool, controls: bool) -> blp.PatchFile:
    """The patch file for a variant, from the pristine exe."""
    if hashlib.md5(pristine).hexdigest() != PRISTINE_MD5:
        raise ValueError("not the pristine exe")
    base = build_image(pristine, cursors, controls)
    found = [relocations(base, build_image(pristine, cursors, controls, s), s)
             for s in SHIFTS]
    if any(f != found[0] for f in found[1:]):
        raise ValueError(f"the relocations at shifts {SHIFTS} disagree")
    relocs = dict(found[0])
    prove(base, relocs, build_image(pristine, cursors, controls, PROOF_SHIFT), PROOF_SHIFT)

    raw, block_va, block = layout(base)
    if block_va != BLOCK_VA:
        raise ValueError(f"the block is at 0x{block_va:08X}")
    p_secs, b_secs = _sections(pristine), _sections(base)
    if set(b_secs) != set(p_secs) | set(BLOCK_SECTIONS) or len(b_secs) != len(p_secs) + 3:
        raise ValueError(f"unexpected sections {sorted(b_secs)}")
    for name, sec in p_secs.items():
        va, _, rp, rs = sec
        if b_secs[name] != sec:
            raise ValueError(f"the patcher moved {name.decode()}")
        if va >= RAW_HI and base[rp:rp + rs] != pristine[rp:rp + rs]:
            # .rsrc: no site may lie past the raw ranges
            raise ValueError(f"the patcher changed {name.decode()}")

    # The imports: the slots hold the RVAs of the hint/name entries in the
    # block on disk; the loader resolves them in memory.
    slots_hi = SLOTS_VA + 4 * N_SLOTS
    _, _, _, dll_rva, first_thunk = struct.unpack_from("<5I", block, NEW_DESCRIPTOR)
    if first_thunk != SLOTS_VA - IMAGE_BASE:
        raise ValueError("the remaster's import descriptor does not name the slots")
    dll = _cstring(block, dll_rva + IMAGE_BASE - BLOCK_VA)
    imports = []
    for i in range(N_SLOTS):
        slot = SLOTS_VA + 4 * i
        if relocs.pop(slot, None) != 1:
            raise ValueError(f"the import slot 0x{slot:08X} is not a relocated field")
        rva = struct.unpack_from("<I", raw, slot - RAW_LO)[0]
        imports.append(blp.Import(slot, dll, _cstring(block, rva + 2 + IMAGE_BASE - BLOCK_VA)))
    if raw[slots_hi - RAW_LO:slots_hi + 4 - RAW_LO] != bytes(4):
        raise ValueError("the import slots' terminator is not zero")

    # Sites: the differing runs, widened to whole relocated fields, merged
    # when they touch. A relocated field that differs in no byte at this
    # address still moves elsewhere, so it is a site of its own.
    p_raw = pristine[RAW_LO - IMAGE_BASE:RAW_HI - IMAGE_BASE]
    spans = []
    for lo, hi in _runs(p_raw, raw, RAW_LO):
        if lo < slots_hi + 4 and hi > SLOTS_VA:
            if not (SLOTS_VA <= lo and hi <= slots_hi):
                raise ValueError(f"a run at 0x{lo:08X} crosses the import slots")
            continue
        spans.append((lo, hi))
    spans += [(va, va + 4) for va in relocs if va < RAW_HI]
    sites = []
    for lo, hi in sorted(spans):
        if sites and lo <= sites[-1][1]:
            sites[-1][1] = max(sites[-1][1], hi)
        else:
            sites.append([lo, hi])
    for lo, hi in sites:
        if lo < slots_hi + 4 and hi > SLOTS_VA:
            raise ValueError(f"the site at 0x{lo:08X} reaches the import slots")
        if lo < GAME_IAT[1] and hi > GAME_IAT[0]:
            raise ValueError(f"the site at 0x{lo:08X} is in the game's import table")

    # The block: no game bytes, a zero sea slot.
    copied = pristine[PRISTINE_IMPORT_DIR - IMAGE_BASE:
                      PRISTINE_IMPORT_DIR - IMAGE_BASE + COPIED_DIR[1] - COPIED_DIR[0]]
    if block[COPIED_DIR[0]:COPIED_DIR[1]] != copied:
        raise ValueError(".fastr does not start with the pristine import directory")
    block = block[:COPIED_DIR[0]] + bytes(len(copied)) + block[COPIED_DIR[1]:]
    if any(block[SEA[0]:SEA[0] + SEA[1]]):
        raise ValueError("the sea slot is not zero")
    for va in relocs:
        if va >= BLOCK_VA:
            off = va - BLOCK_VA
            if off < SEA[0] + SEA[1] or (off < COPIED_DIR[1] and off + 4 > COPIED_DIR[0]):
                raise ValueError(f"a relocation at block offset {off:#x}")
    hits = game_bytes(block, pristine)
    if hits:
        raise ValueError(f"the block holds game bytes at offsets {[hex(h) for h in hits[:8]]}")

    def pristine_at(va, n):
        return pristine[va - IMAGE_BASE:va - IMAGE_BASE + n]

    build_hash = blp.FNV_BASIS
    for va, n in BUILD_RANGES:
        build_hash = blp.fnv64(pristine_at(va, n), build_hash)
    return blp.PatchFile(
        flags=(1 if cursors else 0) | (2 if controls else 0),
        build_hash=build_hash,
        build_ranges=BUILD_RANGES,
        block_va=BLOCK_VA,
        block=block,
        sea=SEA,
        sites=tuple(blp.Site(lo, blp.fnv64(pristine_at(lo, hi - lo)),
                             raw[lo - RAW_LO:hi - RAW_LO]) for lo, hi in sites),
        relocs=tuple(blp.Reloc(va, sign) for va, sign in sorted(relocs.items())),
        imports=tuple(imports),
        zero_ranges=ZERO_RANGES,
        trigger_ret=TRIGGER_RET,
        status_va=STATUS_VA)


# --- freshness ---------------------------------------------------------------

def _source(h, name: str, path: Path) -> None:
    """A file's name then its bytes, CRLF read as LF (a Windows checkout with
    autocrlf hashes the same as the committed text)."""
    h.update(name.encode("ascii") + b"\0")
    h.update(path.read_bytes().replace(b"\r\n", b"\n"))
    h.update(b"\0")


def inputs_sha256() -> str:
    """sha256 over everything the patch files depend on: the pristine exe's
    md5, the patcher's sources, blp.py, this generator, and the patcher's
    arguments for the four variants (steps.py's constants change the image
    without touching the patcher). Hashes only: no game needed."""
    h = hashlib.sha256()
    h.update(f"blp {blp.VERSION}\0pristine {PRISTINE_MD5}\0".encode("ascii"))
    for name in PATCHER_SOURCES:
        _source(h, "scripts/" + name, SCRIPTS / name)
    _source(h, "installer/blp.py", BLP_SOURCE)
    _source(h, "tools/build_patch_file.py", GENERATOR_SOURCE)
    for cursors, controls in VARIANTS:
        kw = steps.patch_kwargs(cursors, controls)
        h.update(repr((cursors, controls, sorted(kw.items()))).encode("ascii") + b"\0")
    return h.hexdigest()


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check() -> int:
    """0 when PATCH.json matches the inputs and the committed files. Hashes
    only: needs no game."""
    try:
        rec = json.loads((ASSETS / PATCH_JSON).read_text(encoding="ascii"))
        files = {variant_name(c, k): _file_sha256(ASSETS / variant_name(c, k))
                 for c, k in VARIANTS}
    except (OSError, ValueError) as exc:
        print(f"stale: {exc}; run python tools/build_patch_file.py", file=sys.stderr)
        return 1
    bad = []
    if rec.get("inputs_sha256") != inputs_sha256():
        bad.append("the patcher, its arguments, blp.py or the generator changed "
                   "since the patch files were built")
    if rec.get("files") != files:
        bad.append("the patch files do not match PATCH.json")
    for msg in bad:
        print(f"stale: {msg}; run python tools/build_patch_file.py", file=sys.stderr)
    return 1 if bad else 0


def write_assets(pristine: bytes, out: Path = None) -> dict:
    """Build the four files and PATCH.json into `out` (assets/loader)."""
    out = Path(out or ASSETS)
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    for cursors, controls in VARIANTS:
        pf = build(pristine, cursors, controls)
        data = blp.dump(pf)
        assert blp.load(data) == pf
        name = variant_name(cursors, controls)
        (out / name).write_bytes(data)
        files[name] = hashlib.sha256(data).hexdigest()
        in_block = sum(1 for r in pf.relocs if r.va >= pf.block_va)
        print(f"  {name}: {len(data)} bytes, {len(pf.sites)} sites, "
              f"{len(pf.relocs)} relocations ({len(pf.relocs) - in_block} in sites, "
              f"{in_block} in the block), {len(pf.imports)} imports")
    rec = {"format": blp.VERSION, "pristine_md5": PRISTINE_MD5,
           "inputs_sha256": inputs_sha256(), "files": files}
    (out / PATCH_JSON).write_text(json.dumps(rec, indent=2) + "\n", encoding="ascii",
                                  newline="\n")
    return rec


# --- the development folder ----------------------------------------------------

DEV_DISK_BUILD = Path("modding") / "render_ab" / "BeachLife-abi8-disk.exe"


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def dev_install(game_dir, log=print) -> int:
    """Switch a development game folder to the loader (see the module's
    docstring). 0 when done; 1, with nothing changed, when refused."""
    from installer import backup, platforms

    game = Path(game_dir).resolve()     # `..` as documented; processes have full paths
    exe, pristine_exe = game / "BeachLife.exe", game / "BeachLife-backup.exe"
    library, renamed = game / steps.GAME_LIBRARY, game / steps.RENAMED_LIBRARY
    kept = game / DEV_DISK_BUILD

    def refuse(why: str) -> int:
        log(f"refused: {why}; nothing was changed")
        return 1

    if platforms.current().game_running(game):
        return refuse(f"the game is running from {game}; close it first")
    if check() != 0:
        return refuse("assets/loader is stale")
    stale = _stale_loader_dll()
    if stale:
        return refuse(f"assets/loader/{steps.LOADER_NAME} is stale ({'; '.join(stale)}): "
                      f"run python tools/build_render_dll.py --loader")
    try:
        if not pristine_exe.is_file() or _md5(pristine_exe.read_bytes()) != PRISTINE_MD5:
            return refuse(f"{pristine_exe} is not the original exe")
        current = exe.read_bytes() if exe.is_file() else None
        keep = current is not None and _md5(current) != PRISTINE_MD5
        if keep and kept.exists() and kept.read_bytes() != current:
            return refuse(f"{kept} holds another build; move it, then run this again")
        loader = (ASSETS / steps.LOADER_NAME).read_bytes()
        shipped = (ASSETS / variant_name(True, True)).read_bytes()
        blp.load(shipped)
        if not renamed.exists():
            if not library.is_file():
                return refuse(f"the game's {steps.GAME_LIBRARY} is missing from {game}")
            if backup.is_a_loader(library.read_bytes()):
                return refuse(f"{steps.GAME_LIBRARY} is the loader and the game's "
                              f"{steps.RENAMED_LIBRARY} is missing from {game}")
        data = blp.with_sea(shipped, *steps._sea(game, ROOT, log))
    except (OSError, ValueError) as exc:
        return refuse(str(exc))

    # Every write goes through a temporary file and a rename, so each file
    # is the old one or the new one, whole; a run that stops part way is
    # finished by running it again.
    try:
        if keep and not kept.exists():
            kept.parent.mkdir(parents=True, exist_ok=True)
            steps._write_atomic(kept, current)
            log(f"kept the on-disk build as {kept}")
        if keep or current is None:
            steps._write_atomic(exe, pristine_exe.read_bytes())
            log(f"{exe.name}: the original, from {pristine_exe.name}")
        steps.remove_stale_temporaries(game)
        steps._write_atomic(game / steps.PATCH_FILE, data)
        if not renamed.exists():
            steps._replace(library, renamed)
            log(f"{steps.GAME_LIBRARY} -> {steps.RENAMED_LIBRARY}")
        steps._write_atomic(library, loader)
    except OSError as exc:
        log(f"refused: {exc}; the switch stopped part way (every file is whole): "
            f"run this again once that is fixed")
        return 1
    log(f"the loader and {steps.PATCH_FILE} ({variant_name(True, True)}) are in {game}")
    return 0


def _stale_loader_dll() -> list:
    """Why assets/loader/ijl15.dll does not match LOADER.json and
    native/loader, or [] (build_payload.require_fresh_loader's check)."""
    tools = str(Path(__file__).resolve().parent)
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import build_render_dll as brd
    return brd._stale(brd.LOADER_JSON, brd.LOADER_ASSETS / brd.LOADER_NAME,
                      brd.loader_sources_sha256(), "native/loader")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true",
                    help="exit 1 if assets/loader/ is stale (hashes only)")
    ap.add_argument("--exe", type=Path, default=GAME_ROOT / "BeachLife-backup.exe",
                    help="the pristine exe (default: the game root's BeachLife-backup.exe)")
    ap.add_argument("--dev-install", type=Path, metavar="GAME_DIR",
                    help="switch a development game folder to the loader "
                         "(the c1k1 patch file); refuses while the game runs")
    args = ap.parse_args(argv)
    if args.check:
        return check()
    if args.dev_install is not None:
        return dev_install(args.dev_install)
    try:
        pristine = args.exe.read_bytes()
        write_assets(pristine)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {ASSETS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
