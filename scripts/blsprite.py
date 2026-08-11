#!/usr/bin/env python3
"""
blsprite.py -- reader/writer for Beach Life's sprite archive
               (Data/Sprites/BLSprite.hdr + BLSprite.dat).

STATUS: FORMAT FULLY CRACKED. Every one of the 584,564 frames in the shipped
archive decodes exactly and re-encodes byte-for-byte identically
(`--roundtrip` is the gate; it must print 0 mismatches).

    python scripts/blsprite.py --check                  # parse .hdr, must land on EOF
    python scripts/blsprite.py --roundtrip [--filter ui]  # THE correctness gate
    python scripts/blsprite.py --list [--filter ui]
    python scripts/blsprite.py --info ui3_bi_panel
    python scripts/blsprite.py --export ui3_bi_panel [--outdir DIR]
    python scripts/blsprite.py --export-all --filter ui3_  --outdir modding/sprites
    python scripts/blsprite.py --import ui3_bi_panel --indir modding/sprites
    python scripts/blsprite.py --restore                # undo all imports

==========================================================================
BLSprite.hdr
==========================================================================

Confirmed against the loader (sprite reader VA 0x00417260, stream reader
0x00416e60), and by the parse landing exactly on EOF (1,303,369 bytes).

    char[20]  build stamp  "2002:08:20 14:19:21\\0"
    u32       version      (4)
    u32       spriteCount  (838)
    sprite[spriteCount]:
      u8      nameLen              (INCLUDES the trailing NUL)
      char[]  name
      u32     type                 1, 2, 3, 5 or 6
      i32     extra                ONLY WHEN type == 5
      u32     paletteCount
      u8[768 * paletteCount]       256 x RGB per palette
      u32     streamCount
      stream[streamCount]:
        u8    nameLen (incl NUL), char[] name
        u16   frameCount     A   frames per chunk
        u8    chunkCount     B   1..8  (directions / rotations / variants)
        u16   width          C
        u16   height         D
        i16   originX        E
        i16   originY        F
        u32   datOffset          absolute byte offset into BLSprite.dat
        u32   size               payload length in bytes
        u16   offsetCount    G   number of DISTINCT frame offsets

CORRECTION to earlier notes in this file. The first three fields used to be
read as `u8 f0, u16 f1`. That is wrong -- the loader reads a u16 then a u8
(0x00416ea3 reads u16 into [esi+0xa], 0x00416ead reads u8 into [esi+0xc]).
The record length is 21 bytes either way, which is why the old layout still
landed on EOF. It is now pinned down properly: see the invariant below.

==========================================================================
BLSprite.dat -- block layout
==========================================================================

At each stream's datOffset, the loader (0x00416f10 whole / 0x00416fe0
per-chunk) reads exactly three things back to back:

    u16[A * B]      frameIndex   -- indexed [chunk * A + frame]
    u32[G]          frameOffset  -- byte offset of a frame inside the payload
    u8[size]        payload

so the gap between one stream's payload end and the next stream's datOffset
is A*B*2 + G*4. THAT IS AN EXACT INVARIANT: it holds for all 2919 gaps in
the shipped file, with zero exceptions. `--check` asserts it.

Frame lookup (GetFrameData, 0x00416db0):

    frame = min(frame, A-1);  chunk = min(chunk, B-1)
    ptr   = payload + frameOffset[ frameIndex[chunk*A + frame] ]

The indirection is a dedupe: identical frames share one offset, which is why
G is usually smaller than A*B. A frame runs to the next distinct offset, or
to `size` for the last one.

Streams under 128000 bytes (0x1F400) are loaded whole; larger ones are
loaded one chunk at a time, which is what the 8 chunk slots in the stream
object are for -- hence B <= 8.

==========================================================================
The pixel codec -- RLE, per row, top to bottom
==========================================================================

Read from the blitter at 0x00407740 and the hit-test walker at 0x00413e5c.
Each row is coded independently and ends when exactly `width` pixels have
been produced:

    c = (int8) *src++
    c > 0   ->  c literal palette indices follow, one byte each
    c < 0   ->  -c transparent pixels, no bytes follow
    c == 0  ->  no-op (never occurs in the shipped data)

Runs never straddle a row and are capped at 127 in both directions -- 0x80
(a -128 run) never appears in the whole archive.

ONE EXCEPTION, and it is a real one: on type-5 sprites the `pick` and
`shadow` streams are 1-bit masks. Their branch of the walker (0x00413eb7)
has no `add eax, ecx`, i.e. a positive run consumes NO literal bytes -- it is
a pure alternating run-length mask. Decoding those two stream names with the
normal rule desynchronises immediately; that is what the 147 unexplained
streams in the previous version of this file were.

Palettes are stored as 24-bit RGB in the .hdr and converted to 16-bit at
load time (0x004173ad packs RGB565, 0x0041740e packs RGB555, chosen by a
flag). Types 3 and 6 keep only the FIRST 64 entries (0x00417449); types 1,
2 and 5 keep all 256.

Index 0 is transparent -- the encoder relies on that when it decides between
a literal run and a skip run.
"""
import argparse
import os
import shutil
import struct
import sys
from collections import Counter

HDR = os.path.join("Data", "Sprites", "BLSprite.hdr")
DAT = os.path.join("Data", "Sprites", "BLSprite.dat")
BAK = os.path.join("modding", "backup", "Sprites")

STREAM_REC = "<HBHHhhIIH"
STREAM_REC_LEN = struct.calcsize(STREAM_REC)          # 21

# Types whose palette the engine truncates to 64 entries.
PAL64_TYPES = (3, 6)
# Stream names that are 1-bit masks rather than palette-indexed images.
MASK_STREAMS = ("pick", "shadow")


class Stream:
    __slots__ = ("name", "frames", "chunks", "width", "height", "ox", "oy",
                 "off", "size", "noffsets", "sprite")

    @property
    def is_mask(self):
        return self.sprite.type == 5 and self.name in MASK_STREAMS

    def __str__(self):
        return (f"{self.name:28} {self.width:>5}x{self.height:<5} "
                f"org=({self.ox:>5},{self.oy:>5}) frames={self.frames:>4} "
                f"chunks={self.chunks} offsets={self.noffsets:>4} "
                f"off={self.off:>10} size={self.size:>8}"
                f"{'  [mask]' if self.is_mask else ''}")


class Sprite:
    __slots__ = ("name", "type", "extra", "palettes", "streams")

    @property
    def palette(self):
        return self.palettes[0] if self.palettes else b"\0" * 768


def _cstr(d, o):
    n = d[o]
    return d[o + 1:o + n].decode("latin-1"), o + 1 + n


def parse(path=HDR):
    d = open(path, "rb").read()
    stamp = d[:20].rstrip(b"\0").decode("latin-1")
    version, count = struct.unpack_from("<II", d, 20)
    o = 28
    out = []
    for _ in range(count):
        s = Sprite()
        s.name, o = _cstr(d, o)
        s.type = struct.unpack_from("<I", d, o)[0]
        o += 4
        s.extra = None
        if s.type == 5:                    # only type 5 carries this field
            s.extra = struct.unpack_from("<i", d, o)[0]
            o += 4
        npal = struct.unpack_from("<I", d, o)[0]
        o += 4
        s.palettes = [d[o + i * 768:o + (i + 1) * 768] for i in range(npal)]
        o += 768 * npal
        nstr = struct.unpack_from("<I", d, o)[0]
        o += 4
        s.streams = []
        for _ in range(nstr):
            st = Stream()
            st.sprite = s
            st.name, o = _cstr(d, o)
            (st.frames, st.chunks, st.width, st.height, st.ox, st.oy,
             st.off, st.size, st.noffsets) = struct.unpack_from(STREAM_REC, d, o)
            o += STREAM_REC_LEN
            s.streams.append(st)
        out.append(s)
    return stamp, version, out, o, len(d)


def build_hdr(stamp, version, sprites):
    """Serialise back to .hdr bytes. parse(build_hdr(...)) is the identity."""
    out = bytearray(stamp.encode("latin-1").ljust(20, b"\0")[:20])
    out += struct.pack("<II", version, len(sprites))
    for s in sprites:
        nm = s.name.encode("latin-1")
        out.append(len(nm) + 1)
        out += nm + bytes(1)
        out += struct.pack("<I", s.type)
        if s.type == 5:
            out += struct.pack("<i", s.extra)
        out += struct.pack("<I", len(s.palettes))
        for p in s.palettes:
            assert len(p) == 768
            out += p
        out += struct.pack("<I", len(s.streams))
        for st in s.streams:
            nm = st.name.encode("latin-1")
            out.append(len(nm) + 1)
            out += nm + bytes(1)
            out += struct.pack(STREAM_REC, st.frames, st.chunks, st.width,
                               st.height, st.ox, st.oy, st.off, st.size,
                               st.noffsets)
    return bytes(out)


# ---------------------------------------------------------------- the codec

def decode_frame(body, pos, w, h, mask=False):
    """RLE -> w*h palette indices. Returns (pixels, position after)."""
    out = bytearray()
    for y in range(h):
        x = 0
        while x < w:
            c = body[pos]
            pos += 1
            if c == 0:                       # no-op; never seen in shipped data
                continue
            if c < 0x80:
                if mask:
                    out += b"\x01" * c
                else:
                    out += body[pos:pos + c]
                    pos += c
                x += c
            else:
                n = 256 - c
                out += b"\0" * n
                x += n
        if x != w:                           # runs never straddle a row
            raise ValueError(f"row {y} produced {x} of {w} pixels")
    return bytes(out), pos


def encode_frame(px, w, h, mask=False):
    """w*h palette indices -> RLE. Inverse of decode_frame, byte-exact.

    The two variants cap runs differently and it matters for byte equality:
    image streams split at 127, mask streams at 126. Measured over the whole
    archive -- 127 never appears in a mask, 126 is its most common run by far.
    """
    cap = 126 if mask else 127
    out = bytearray()
    for y in range(h):
        row = px[y * w:(y + 1) * w]
        x = 0
        while x < w:
            clear = row[x] == 0
            n = 1
            while x + n < w and (row[x + n] == 0) == clear:
                n += 1
            while n:
                k = min(n, cap)
                if clear:
                    out.append(256 - k)
                else:
                    out.append(k)
                    if not mask:
                        out += row[x:x + k]
                x += k
                n -= k
    return bytes(out)


class Archive:
    def __init__(self, hdr=HDR, dat=DAT):
        self.hdr_path, self.dat_path = hdr, dat
        (self.stamp, self.version, self.sprites,
         self.consumed, self.total) = parse(hdr)
        self.by_name = {s.name.lower(): s for s in self.sprites}
        self._dat = None

    @property
    def dat(self):
        if self._dat is None:
            self._dat = open(self.dat_path, "rb")
        return self._dat

    def block(self, st):
        """(frameIndex, frameOffset, payload) for one stream."""
        self.dat.seek(st.off)
        n1 = st.frames * st.chunks
        t1 = struct.unpack(f"<{n1}H", self.dat.read(n1 * 2)) if n1 else ()
        t2 = (struct.unpack(f"<{st.noffsets}I", self.dat.read(st.noffsets * 4))
              if st.noffsets else ())
        return t1, t2, self.dat.read(st.size)

    def frame_bounds(self, st, t2):
        """Sorted distinct frame offsets plus the end sentinel."""
        return sorted(set(t2)) + [st.size]

    def frames(self, st):
        """Yield (chunk, frame, pixels) for every (chunk, frame) pair."""
        t1, t2, body = self.block(st)
        bounds = self.frame_bounds(st, t2)
        cache = {}
        for c in range(st.chunks):
            for f in range(st.frames):
                o0 = t2[t1[c * st.frames + f]]
                if o0 not in cache:
                    px, _ = decode_frame(body, o0, st.width, st.height,
                                         st.is_mask)
                    cache[o0] = px
                yield c, f, cache[o0]

    def find(self, name):
        s = self.by_name.get(name.lower())
        if not s:
            sys.exit(f"no sprite named {name!r}")
        return s


# ---------------------------------------------------------------- commands

def cmd_check(ar):
    exact = ar.consumed == ar.total
    print(f'stamp "{ar.stamp}"  version {ar.version}  sprites {len(ar.sprites)}')
    print(f"consumed {ar.consumed} / {ar.total} bytes -> "
          f"{'EXACT' if exact else 'MISMATCH -- layout is WRONG'}")
    if build_hdr(ar.stamp, ar.version, ar.sprites) != open(ar.hdr_path, "rb").read():
        print("hdr re-serialise: MISMATCH")
        exact = False
    else:
        print("hdr re-serialise: byte-identical")
    allst = [st for s in ar.sprites for st in s.streams]
    print(f"streams: {len(allst)}")

    # A block spans [off, off + tables + payload). datOffset points at the
    # TABLES, not the payload. Two things must hold: no two blocks overlap,
    # and every block is inside the file.
    #
    # In the pristine archive the blocks are also packed tight, which is what
    # made `gap == frames*chunks*2 + offsets*4` the discovery proof. That is a
    # property of the shipped layout, NOT of the format -- --import appends, so
    # an edited archive legitimately has holes. Report packing separately.
    datlen = os.path.getsize(ar.dat_path)
    blocks = sorted(((st.off,
                      st.off + st.frames * st.chunks * 2 + st.noffsets * 4 + st.size,
                      st) for st in allst))
    overlap = past_eof = 0
    for i, (a, b, st) in enumerate(blocks):
        if b > datlen:
            past_eof += 1
        if i + 1 < len(blocks) and b > blocks[i + 1][0]:
            overlap += 1
    print(f"blocks overlapping     : {overlap or 'none'}")
    print(f"blocks past end of .dat: {past_eof or 'none'}")
    used = sum(b - a for a, b, _ in blocks)
    dead = datlen - used - blocks[0][0]
    tight = sum(1 for i in range(len(blocks) - 1)
                if blocks[i][1] != blocks[i + 1][0])
    print(f"packing                : "
          f"{'tight (pristine layout)' if not tight else f'{tight} gap(s), '
             f'{dead:,} bytes dead space -- normal after --import'}")
    bad = overlap + past_eof
    print("types      :", dict(sorted(Counter(s.type for s in ar.sprites).items())))
    print("chunks     :", dict(sorted(Counter(st.chunks for st in allst).items())))
    return 0 if exact and not bad else 1


def cmd_roundtrip(ar, filt):
    """THE GATE. Decode every frame, re-encode it, require byte equality."""
    st = Counter()
    bad = []
    for sp in ar.sprites:
        if filt and filt.lower() not in sp.name.lower():
            continue
        for s in sp.streams:
            t1, t2, body = ar.block(s)
            if not t1:
                st["empty"] += 1
                continue
            bounds = ar.frame_bounds(s, t2)
            for i, o0 in enumerate(bounds[:-1]):
                o1 = bounds[i + 1]
                try:
                    px, end = decode_frame(body, o0, s.width, s.height, s.is_mask)
                except Exception as e:
                    st["decode_fail"] += 1
                    if len(bad) < 10:
                        bad.append((sp.name, s.name, str(e)))
                    continue
                orig = body[o0:o1]
                if end != o1:
                    st["length_mismatch"] += 1
                    if len(bad) < 10:
                        bad.append((sp.name, s.name,
                                    f"consumed {end - o0} of {o1 - o0}"))
                elif encode_frame(px, s.width, s.height, s.is_mask) != orig:
                    st["reencode_diff"] += 1
                    if len(bad) < 10:
                        bad.append((sp.name, s.name, "re-encode differs"))
                else:
                    st[f"exact_type{sp.type}"] += 1
    total = sum(v for k, v in st.items() if k.startswith("exact"))
    mism = st["decode_fail"] + st["length_mismatch"] + st["reencode_diff"]
    for k, v in sorted(st.items()):
        print(f"  {k:22} {v}")
    print(f"\n{total} frames byte-exact, {mism} mismatches")
    for b in bad:
        print("   ", b)
    return 1 if mism else 0


def _pil():
    try:
        from PIL import Image
        return Image
    except ImportError:
        sys.exit("Pillow required for --export/--import")


def frame_png_name(sp, st, chunk, frame):
    safe = st.name.replace("/", "_").replace("\\", "_")
    return f"{sp.name}__{safe}__c{chunk}_f{frame}.png"


def cmd_export(ar, sp, outdir, streams=None):
    Image = _pil()
    os.makedirs(outdir, exist_ok=True)
    pal = sp.palette
    if sp.type in PAL64_TYPES:
        pal = pal[:192] + b"\0" * 576          # engine keeps 64 entries only
    n = 0
    for st in sp.streams:
        if streams and st.name not in streams:
            continue
        if st.width == 0 or st.height == 0:
            continue
        for c, f, px in ar.frames(st):
            im = Image.new("P", (st.width, st.height))
            if st.is_mask:
                im.putpalette(b"\0\0\0" + b"\xff\xff\xff" + b"\0" * 762)
            else:
                im.putpalette(pal)
            im.frombytes(px)
            # transparency=0 keeps the file indexed (so --import reads the
            # indices back verbatim) while showing index 0 as transparent in
            # an editor instead of as whatever colour 0 happens to be.
            # ... except on masks, where index 0 is the only other value and
            # marking it transparent leaves nothing visible at all.
            kw = {} if st.is_mask else {"transparency": 0}
            im.save(os.path.join(outdir, frame_png_name(sp, st, c, f)), **kw)
            n += 1
    print(f"{sp.name}: wrote {n} PNG(s) to {outdir}")
    return n


def _to_indices(im, pal, w, h, Image):
    """Map a PIL image onto the sprite's palette. Index 0 stays transparent."""
    if im.size != (w, h):
        sys.exit(f"  size {im.size} != stream size {(w, h)}; pass --resize to "
                 f"rewrite the stream's width/height to match the PNGs")
    if im.mode == "P":
        return im.tobytes()
    im = im.convert("RGBA")
    ref = Image.new("P", (1, 1))
    ref.putpalette(pal)
    flat = im.convert("RGB").quantize(palette=ref, dither=Image.Dither.NONE)
    px = bytearray(flat.tobytes())
    alpha = im.getchannel("A").tobytes()
    for i, a in enumerate(alpha):
        if a < 128:
            px[i] = 0
    return bytes(px)


def cmd_import(ar, sp, indir, dry, resize=False):
    """Re-encode a sprite's frames from PNGs and append new blocks to the .dat.

    With resize=True the stream's width/height are rewritten from the PNGs.
    Every frame of a stream must then agree on the new size -- the record holds
    one width and one height for the whole stream, not per frame.

    originX/originY are deliberately left alone. The GUI draw path
    (0x0045F5F5) reads only width [+0xe] and height [+0x10]; and in the shipped
    data every ui2_*/ui3_* stream already has origin (0,0) -- the only type-1
    streams with a nonzero origin are world lightmaps.
    """
    Image = _pil()
    # The .hdr is rewritten from ar.sprites, so sp must belong to ar or the
    # new offsets would never reach the file.
    assert any(s is sp for s in ar.sprites), "sprite is not from this Archive"
    replaced = []
    for st in sp.streams:
        if st.width == 0 or st.height == 0:
            continue
        wanted = [(c, f) for c in range(st.chunks) for f in range(st.frames)]
        paths = {(c, f): os.path.join(indir, frame_png_name(sp, st, c, f))
                 for c, f in wanted}
        if not any(os.path.exists(p) for p in paths.values()):
            continue
        missing = [p for p in paths.values() if not os.path.exists(p)]
        if missing:
            sys.exit(f"{st.name}: {len(missing)} frame PNG(s) missing, e.g. "
                     f"{missing[0]}\nExport the stream first and edit in place.")
        pal = sp.palette
        if resize:
            sizes = {Image.open(p).size for p in paths.values()}
            if len(sizes) != 1:
                sys.exit(f"{st.name}: frames disagree on size {sorted(sizes)}; "
                         f"a stream record holds one width/height for all of them")
            w, h = sizes.pop()
            if (w, h) != (st.width, st.height):
                print(f"  {st.name:24} resize {st.width}x{st.height} -> {w}x{h}")
                st.width, st.height = w, h
        pix = {}
        for key, p in paths.items():
            im = Image.open(p)
            pix[key] = _to_indices(im, pal, st.width, st.height, Image)
        replaced.append((st, pix))
    if not replaced:
        sys.exit(f"no frame PNGs for {sp.name} found in {indir}")

    _backup()
    dat_size = os.path.getsize(ar.dat_path)
    appends = []
    for st, pix in replaced:
        # Rebuild the dedupe tables from the actual pixel content.
        payload = bytearray()
        offs = []
        seen = {}
        index = []
        for c in range(st.chunks):
            for f in range(st.frames):
                blob = encode_frame(pix[(c, f)], st.width, st.height, st.is_mask)
                if blob not in seen:
                    seen[blob] = len(offs)
                    offs.append(len(payload))
                    payload += blob
                index.append(seen[blob])
        block = (struct.pack(f"<{len(index)}H", *index)
                 + struct.pack(f"<{len(offs)}I", *offs)
                 + bytes(payload))
        appends.append((st, block, len(payload), len(offs)))
        print(f"  {st.name:24} {st.width}x{st.height} "
              f"{st.frames}f x {st.chunks}c  {st.size} -> {len(payload)} bytes "
              f"({len(offs)} distinct)")
    if dry:
        print("dry run; nothing written")
        return 0

    with open(ar.dat_path, "r+b") as f:
        f.seek(0, os.SEEK_END)
        for st, block, paylen, noffs in appends:
            # datOffset points at the START of the block, i.e. at the index
            # tables -- the loader reads tables then payload from there.
            st.off = f.tell()
            st.size = paylen
            st.noffsets = noffs
            f.write(block)
    with open(ar.hdr_path, "wb") as f:
        f.write(build_hdr(ar.stamp, ar.version, ar.sprites))
    print(f"appended {os.path.getsize(ar.dat_path) - dat_size} bytes to "
          f"{ar.dat_path}; rewrote {ar.hdr_path}")
    print("old blocks are left in place as dead space; --restore undoes this")
    return 0


def _backup():
    os.makedirs(BAK, exist_ok=True)
    for p in (HDR, DAT):
        b = os.path.join(BAK, os.path.basename(p))
        if not os.path.exists(b):
            print(f"backing up {p} -> {b} (one time; this is 467 MB, be patient)")
            shutil.copy2(p, b)


def cmd_restore():
    n = 0
    for p in (HDR, DAT):
        b = os.path.join(BAK, os.path.basename(p))
        if os.path.exists(b):
            shutil.copy2(b, p)
            print(f"restored {p}")
            n += 1
    if not n:
        print(f"nothing to restore; no backup in {BAK}")
    return 0


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--roundtrip", action="store_true",
                    help="decode+re-encode every frame; the correctness gate")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--filter", default="")
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--info")
    ap.add_argument("--streams", action="store_true")
    ap.add_argument("--export")
    ap.add_argument("--export-all", action="store_true")
    ap.add_argument("--stream", action="append",
                    help="restrict --export to these stream names")
    ap.add_argument("--outdir", default=os.path.join("modding", "sprites"))
    ap.add_argument("--import", dest="imp")
    ap.add_argument("--indir", default=os.path.join("modding", "sprites"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--resize", action="store_true",
                    help="let --import change a stream's width/height to the "
                         "PNG size (off by default; resizing is a real "
                         "semantic change, not a typo you want applied silently)")
    ap.add_argument("--restore", action="store_true")
    a = ap.parse_args()

    if a.restore:
        return cmd_restore()
    if not os.path.exists(HDR):
        sys.exit(f"run from the game root; {HDR} not found")
    ar = Archive()

    if a.check:
        return cmd_check(ar)
    if a.roundtrip:
        return cmd_roundtrip(ar, a.filter)
    if a.streams:
        c = Counter(st.name for s in ar.sprites for st in s.streams)
        for n, k in c.most_common(40):
            print(f"  {n:32} {k}")
        return 0
    if a.info:
        s = ar.find(a.info)
        print(f"{s.name}  type={s.type} extra={s.extra} "
              f"palettes={len(s.palettes)} streams={len(s.streams)}")
        for st in s.streams:
            print("   ", st)
        return 0
    if a.export:
        cmd_export(ar, ar.find(a.export), a.outdir, a.stream)
        return 0
    if a.export_all:
        if not a.filter:
            sys.exit("--export-all needs --filter; exporting all 584k frames "
                     "is almost certainly not what you want")
        n = 0
        for sp in ar.sprites:
            if a.filter.lower() in sp.name.lower():
                n += cmd_export(ar, sp, a.outdir, a.stream)
        print(f"total {n} PNG(s)")
        return 0
    if a.imp:
        return cmd_import(ar, ar.find(a.imp), a.indir, a.dry_run, a.resize)

    q = a.filter.lower()
    shown = 0
    for s in ar.sprites:
        if q and q not in s.name.lower():
            continue
        st = s.streams[0] if s.streams else None
        dims = f"{st.width}x{st.height}" if st else "-"
        print(f"  {s.name:30} type={s.type} pals={len(s.palettes):>3} "
              f"streams={len(s.streams):>3}  {dims}")
        shown += 1
        if shown >= a.limit:
            print(f"  ... ({a.limit} shown; raise --limit)")
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
