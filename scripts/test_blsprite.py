#!/usr/bin/env python3
"""Exercise blsprite.py's writer against a synthetic archive.

Run this after ANY change to the codec or the .hdr writer. It touches no
game data -- it builds its own tiny BLSprite.hdr/.dat in a temp directory.

    python scripts/test_blsprite.py     # must end with "WRITER OK"


Builds a small BLSprite.hdr/.dat pair from scratch, then runs the real
Archive/cmd_import code over it and checks the result re-parses, re-decodes
and matches the pixels that were imported.
"""
import os
import random
import struct
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import blsprite as B                                    # noqa: E402

random.seed(7)


def make_pixels(w, h, mask):
    px = bytearray(w * h)
    for y in range(h):
        for x in range(w):
            if (x - w / 2) ** 2 + (y - h / 2) ** 2 < (min(w, h) / 2.4) ** 2:
                px[y * w + x] = 1 if mask else random.randrange(1, 256)
    return bytes(px)


SPEC = [
    # name, type, streams: (name, w, h, frames, chunks)
    ("ui3_test_panel", 1, [("image", 37, 21, 1, 1)]),
    ("ui2_test_multi", 1, [("image", 16, 9, 3, 2)]),
    ("bld_test", 5, [("image", 40, 25, 2, 4), ("pick", 40, 25, 1, 4),
                     ("shadow", 33, 12, 1, 2)]),
]


def build(root):
    os.makedirs(os.path.join(root, "Data", "Sprites"))
    hdr = os.path.join(root, "Data", "Sprites", "BLSprite.hdr")
    dat = os.path.join(root, "Data", "Sprites", "BLSprite.dat")
    sprites = []
    datbuf = bytearray(b"\xAA" * 64)          # junk prefix, offsets are absolute
    truth = {}
    for nm, ty, streams in SPEC:
        sp = B.Sprite()
        sp.name, sp.type = nm, ty
        sp.extra = -1 if ty == 5 else None
        sp.palettes = [bytes(random.randrange(256) for _ in range(768))]
        sp.streams = []
        for sn, w, h, nf, nc in streams:
            st = B.Stream()
            st.sprite = sp
            st.name, st.width, st.height = sn, w, h
            st.frames, st.chunks = nf, nc
            st.ox, st.oy = -3, 7
            mask = st.is_mask
            payload = bytearray()
            offs, seen, index = [], {}, []
            for c in range(nc):
                for f in range(nf):
                    px = make_pixels(w, h, mask) if (c + f) % 2 == 0 else \
                         make_pixels(w, h, mask)
                    truth[(nm, sn, c, f)] = px
                    blob = B.encode_frame(px, w, h, mask)
                    if blob not in seen:
                        seen[blob] = len(offs)
                        offs.append(len(payload))
                        payload += blob
                    index.append(seen[blob])
            tables = (struct.pack(f"<{len(index)}H", *index)
                      + struct.pack(f"<{len(offs)}I", *offs))
            st.off = len(datbuf)          # block starts at the index tables
            datbuf += tables
            st.size = len(payload)
            st.noffsets = len(offs)
            datbuf += payload
            datbuf += b"\xBB" * 3             # junk between blocks is legal
            sp.streams.append(st)
        sprites.append(sp)
    open(hdr, "wb").write(B.build_hdr("2002:08:20 14:19:21", 4, sprites))
    open(dat, "wb").write(bytes(datbuf))
    return hdr, dat, truth


def check(ar, truth, tag):
    n = 0
    for sp in ar.sprites:
        for st in sp.streams:
            for c, f, px in ar.frames(st):
                want = truth[(sp.name, st.name, c, f)]
                if st.is_mask:
                    want = bytes(1 if v else 0 for v in want)
                assert px == want, f"{tag}: {sp.name}/{st.name} c{c}f{f} differs"
                n += 1
    print(f"  {tag}: {n} frames match the source pixels")


def main():
    root = tempfile.mkdtemp(prefix="blsprite_test_")
    hdr, dat, truth = build(root)
    print(f"synthetic archive in {root}")
    print(f"  hdr {os.path.getsize(hdr)} B   dat {os.path.getsize(dat)} B")

    cwd = os.getcwd()
    os.chdir(root)
    try:
        ar = B.Archive()
        assert ar.consumed == ar.total, "hdr parse did not land on EOF"
        assert B.build_hdr(ar.stamp, ar.version, ar.sprites) == \
            open(hdr, "rb").read(), "hdr re-serialise differs"
        print("  hdr parse+reserialise: OK")
        assert B.cmd_roundtrip(ar, "") == 0, "roundtrip gate failed"
        check(ar, truth, "as built")

        # export -> import unchanged -> must still decode to the same pixels
        out = os.path.join(root, "png")
        for sp in ar.sprites:
            B.cmd_export(ar, sp, out)
        before = os.path.getsize(dat)
        for sp in ar.sprites:
            B.cmd_import(ar, sp, out, dry=False)
        print(f"  dat grew {before} -> {os.path.getsize(dat)} B")

        ar2 = B.Archive()
        assert ar2.consumed == ar2.total, "rewritten hdr does not land on EOF"
        check(ar2, truth, "after import")
        assert B.cmd_roundtrip(ar2, "") == 0, "roundtrip after import failed"

        # every stream must still satisfy the block-layout invariant
        flat = sorted((st for sp in ar2.sprites for st in sp.streams),
                      key=lambda s: s.off)
        for cur, nxt in zip(flat, flat[1:]):
            gap = nxt.off - (cur.off + cur.size)
            need = cur.frames * cur.chunks * 2 + cur.noffsets * 4
            assert gap >= need, f"{cur.name}: gap {gap} < tables {need}"
        print("  block-layout invariant holds after append")

        # modify one frame and confirm the change survives a rebuild
        from PIL import Image
        p = os.path.join(out, "ui3_test_panel__image__c0_f0.png")
        im = Image.open(p)
        px = bytearray(im.tobytes())
        px[0] = 0
        px[5] = 200
        im.frombytes(bytes(px))
        im.save(p)
        ared = B.Archive()
        B.cmd_import(ared, ared.find("ui3_test_panel"), out, dry=False)
        ar3 = B.Archive()
        st = ar3.find("ui3_test_panel").streams[0]
        got = next(pxx for _, _, pxx in ar3.frames(st))
        assert got[0] == 0 and got[5] == 200, "edited pixels did not survive"
        print("  edited pixel survived export -> import -> reparse")
        print("\nWRITER OK")
    finally:
        os.chdir(cwd)


main()
