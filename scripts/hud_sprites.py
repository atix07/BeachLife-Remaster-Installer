"""Scaled HUD sprite copies, added to the live BLSprite archive.

For each stock sprite a copy is appended under hud_tier.scaled_sprite_name
(u15_* / u20_*). Stock entries are never touched; the .dat only grows and the
.hdr gains entries. Never restore the archive from backup to undo this: use
remove_tier(), which drops the hdr entries and leaves dead .dat space.

    python installer/scripts/hud_sprites.py --tier 15 --only UI3_options_panel
"""
import argparse
import os
import struct
import sys

import blsprite as B
import hud_tier


def _pil():
    from PIL import Image
    return Image


def scale_frame(px, w, h, palette, f, mask):
    """Scale one frame of palette indices. Returns (new_w, new_h, indices).

    Every colour frame is resampled in RGBA with Lanczos, then quantised to
    `palette` with no dither and alpha < 128 -> index 0, whatever the factor
    (the tiers are 1.25x and 1.75x; no path assumes an integer factor). Mask
    streams are 0/1 hit masks, not colours: they stay nearest-neighbour on
    the indices.
    """
    Image = _pil()
    nw, nh = hud_tier.sc(w, f), hud_tier.sc(h, f)
    if w == 0 or h == 0:
        return nw, nh, b""
    if mask:
        im = Image.new("P", (w, h))
        im.putpalette(palette)
        im.frombytes(bytes(px))
        return nw, nh, im.resize((nw, nh), Image.Resampling.NEAREST).tobytes()
    pal = bytes(palette) + b"\0" * (768 - len(palette))
    rgba = bytearray()
    for i in px:
        rgba += pal[i * 3:i * 3 + 3] + (b"\0" if i == 0 else b"\xff")
    im = Image.frombytes("RGBA", (w, h), bytes(rgba))
    big = im.resize((nw, nh), Image.Resampling.LANCZOS)
    return nw, nh, _quantise(big, palette, Image)


def _quantise(im, palette, Image):
    """RGBA -> palette indices, no dither. Opaque pixels (alpha >= 128) map
    onto indices 1..N-1 only; index 0 is reserved for alpha < 128."""
    ref = Image.new("P", (1, 1))
    ref.putpalette(bytes(palette)[3:])          # entry k here is index k + 1
    flat = im.convert("RGB").quantize(palette=ref, dither=Image.Dither.NONE)
    alpha = im.getchannel("A").tobytes()
    return bytes(0 if a < 128 else p + 1
                 for p, a in zip(flat.tobytes(), alpha))


def _scaled_stream(ar, sp, st, new_sp, f, render=None):
    """(new Stream, block bytes) for one source stream. render(ar, sp, st, f),
    if given, may supply the frame itself: (w, h, indices), or None to scale
    the stock frame (radar_art renders the minimap pictures from the map)."""
    ns = B.Stream()
    ns.sprite = new_sp
    ns.name = st.name
    ns.frames, ns.chunks = st.frames, st.chunks
    ns.ox, ns.oy = hud_tier.sc(st.ox, f), hud_tier.sc(st.oy, f)
    if st.width == 0 or st.height == 0:        # copied as-is, block reused
        ns.width, ns.height = st.width, st.height
        ns.off, ns.size, ns.noffsets = st.off, st.size, st.noffsets
        return ns, None
    pal = sp.palette
    if sp.type in B.PAL64_TYPES:               # the engine keeps 64 entries
        pal = pal[:192]
    pix = {}
    own = render(ar, sp, st, f) if render else None
    if own is not None:
        nw, nh, pix[(0, 0)] = own
    else:
        for c, fr, px in ar.frames(st):
            nw, nh, pix[(c, fr)] = scale_frame(px, st.width, st.height, pal, f,
                                               st.is_mask)
    ns.width, ns.height = nw, nh
    payload = bytearray()
    offs, seen, index = [], {}, []
    for c in range(st.chunks):
        for fr in range(st.frames):
            blob = B.encode_frame(pix[(c, fr)], nw, nh, st.is_mask)
            if blob not in seen:
                seen[blob] = len(offs)
                offs.append(len(payload))
                payload += blob
            index.append(seen[blob])
    ns.size, ns.noffsets = len(payload), len(offs)
    ns.off = 0
    block = (struct.pack(f"<{len(index)}H", *index)
             + struct.pack(f"<{len(offs)}I", *offs) + bytes(payload))
    return ns, block


def _write_hdr(ar):
    """Write ar's .hdr atomically: a temp file next to it, then os.replace.
    A failure leaves the old .hdr whole and removes the temp file (T2c)."""
    tmp = ar.hdr_path + ".tmp"
    try:
        with open(tmp, "wb") as fh:
            fh.write(B.build_hdr(ar.stamp, ar.version, ar.sprites))
        os.replace(tmp, ar.hdr_path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def add_scaled_copies(ar, names, tier, render=None):
    """Append a scaled copy of each named stock sprite. Returns how many were
    newly added (a copy that already exists is replaced in place, not counted).
    render: see _scaled_stream.
    """
    f = hud_tier.TIERS[tier]
    todo = []
    for nm in dict.fromkeys(n.lower() for n in names):
        sp = ar.by_name.get(nm)
        if sp is None:
            raise KeyError(nm)
        todo.append(sp)

    added = 0
    appends = []                                # (stream, block)
    for sp in todo:
        new_name = hud_tier.scaled_sprite_name(sp.name, tier)
        existing = ar.by_name.get(new_name)
        new_sp = B.Sprite()
        new_sp.name, new_sp.type, new_sp.extra = new_name, sp.type, sp.extra
        new_sp.palettes = list(sp.palettes)
        new_sp.streams = []
        for st in sp.streams:
            ns, block = _scaled_stream(ar, sp, st, new_sp, f, render)
            new_sp.streams.append(ns)
            if block is not None:
                appends.append((ns, block))
        if existing is None:
            ar.sprites.append(new_sp)
            ar.by_name[new_name] = new_sp
            added += 1
        else:
            existing.type, existing.extra = new_sp.type, new_sp.extra
            existing.palettes = new_sp.palettes
            existing.streams = new_sp.streams
            for ns in existing.streams:
                ns.sprite = existing

    if ar._dat is not None:
        ar._dat.close()
        ar._dat = None
    with open(ar.dat_path, "r+b") as fh:
        fh.seek(0, os.SEEK_END)
        for ns, block in appends:
            ns.off = fh.tell()
            fh.write(block)
    _write_hdr(ar)
    return added


def _raw_block(ar, st):
    n = st.frames * st.chunks * 2 + st.noffsets * 4 + st.size
    ar.dat.seek(st.off)
    return ar.dat.read(n)


def stale_copies(ar, names, tier, render=None):
    """Stock names whose existing scaled copy differs from a fresh scaling
    (dims, offsets, frame layout or encoded pixels). Missing copies are not
    listed: they are not stale, they are absent. Nothing is written.
    render: see _scaled_stream (it must be the one the copies were made with)."""
    f = hud_tier.TIERS[tier]
    out = []
    for nm in dict.fromkeys(n.lower() for n in names):
        sp = ar.by_name[nm]
        cur = ar.by_name.get(hud_tier.scaled_sprite_name(sp.name, tier))
        if cur is None:
            continue
        same = (cur.type == sp.type and len(cur.streams) == len(sp.streams))
        if same:
            for st, old in zip(sp.streams, cur.streams):
                ns, block = _scaled_stream(ar, sp, st, cur, f, render)
                key = lambda x: (x.name, x.frames, x.chunks, x.width, x.height,
                                 x.ox, x.oy)
                if key(ns) != key(old) or (block is not None
                                           and block != _raw_block(ar, old)):
                    same = False
                    break
        if not same:
            out.append(nm)
    return out


def remove_tier(ar, tier):
    """Drop every u<tier>_ entry from the .hdr. Returns the number dropped."""
    prefix = f"u{tier}_"
    keep = [s for s in ar.sprites if not s.name.lower().startswith(prefix)]
    dropped = len(ar.sprites) - len(keep)
    ar.sprites[:] = keep
    ar.by_name = {s.name.lower(): s for s in ar.sprites}
    _write_hdr(ar)
    return dropped


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tier", required=True, choices=sorted(hud_tier.TIERS))
    ap.add_argument("--only", required=True, action="append",
                    help="stock sprite name (repeatable)")
    ap.add_argument("--hdr", default=B.HDR)
    ap.add_argument("--dat", default=B.DAT)
    a = ap.parse_args()
    if not os.path.exists(a.hdr):
        sys.exit(f"run from the game root; {a.hdr} not found")
    ar = B.Archive(a.hdr, a.dat)
    try:
        n = add_scaled_copies(ar, a.only, a.tier)
    except KeyError as e:
        sys.exit(f"no sprite named {e.args[0]!r}")
    print(f"added {n} sprite(s) at tier {a.tier}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
