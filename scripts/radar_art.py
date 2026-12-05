"""Native-resolution minimap pictures for the HUD scale tiers.

The minimap (radar) shows `scannerN`, a 128x128 type-1 sprite that is
scenario N's map, `Data/Scenario/ScenarioN/scenarioN.biz` (4096x4096 pixels),
averaged down 32:1: for all twelve maps the averaged map lies within 3.5 grey
levels of the picture, which is the 256-colour palette's quantisation. So the
tier copies (u15_scannerN, u20_scannerN) are not the 128-pixel picture
stretched: they are the map itself, averaged down to sc(128, f) pixels and
quantised to the picture's own palette (no dither, index 0 kept for
transparency, as hud_sprites does for every tier copy).

hud_sprites calls render() for every stream it scales; it answers None for
anything that is not a stock scanner picture, for a missing or unreadable
map, and for a picture that is not that map (a mod): those are scaled from
the picture as usual.

Decoding a map takes about 5 s (1024 RefPack blocks), so each map is reduced
once to a 512x512 average and kept: in memory for the process, and on disk
in CACHE_DIR (the temp folder) under the SHA-256 of the map's bytes, so the
next make_hud_tier run (the installer runs it three times) reads 6 MB instead
of decoding 252. The key is the map's content and a digest of the decoder
(biz.py), so a changed map or a changed decoder is decoded again; the cache
holds only the reduced map, so every tier copy is still rendered and compared
in full (`--check` still sees a stale copy). Each file carries a SHA-256 of
its content: an unreadable or altered cache file is ignored and rewritten.
The installer removes the cache when it finishes (clear_cache(), about 75 MB).
"""
import functools
import hashlib
import io
import os
import shutil
import tempfile

import hud_tier

STOCK_PX = 128
REDUCED_PX = 512                      # 8x8 map pixels each; any tier <= 4x
MATCH_LEVELS = 8.0                    # mean |map - picture|, 0..255, to accept
CACHE_DIR = os.path.join(tempfile.gettempdir(), "BeachLifeRadarCache")
CACHE_FORMAT = 2                      # bump when _decode's output or the file format changes
SCANNERS = {f"scanner{n}": os.path.join("Data", "Scenario", f"Scenario{n}",
                                         f"scenario{n}.biz")
            for n in range(1, 13)}


@functools.lru_cache(maxsize=1)
def _decoder_digest():
    """The first 12 hex digits of the SHA-256 of biz.py, the map decoder, or
    None if its source cannot be read (then nothing is cached)."""
    import biz
    try:
        with open(biz.__file__, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()[:12]
    except (OSError, TypeError):
        return None


def _cache_path(digest):
    dec = _decoder_digest()
    if dec is None:
        return None
    return os.path.join(CACHE_DIR, f"{digest}-{REDUCED_PX}-v{CACHE_FORMAT}-{dec}.npy")


def _cache_load(digest):
    """The cached reduced map for these map bytes, or None. A file is the
    SHA-256 of its payload, then the payload (an .npy)."""
    import numpy as np
    path = _cache_path(digest)
    if path is None:
        return None
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    if hashlib.sha256(raw[32:]).digest() != raw[:32]:
        return None
    try:
        red = np.load(io.BytesIO(raw[32:]), allow_pickle=False)
    except (OSError, ValueError, EOFError):
        return None
    if red.shape != (REDUCED_PX, REDUCED_PX, 3) or red.dtype != np.float64:
        return None
    return red


def _cache_save(digest, red):
    """Write atomically (a temp file, then rename); a failure only costs time
    and leaves no temp file."""
    import numpy as np
    path = _cache_path(digest)
    if path is None:
        return
    buf = io.BytesIO()
    np.save(buf, red, allow_pickle=False)
    payload = buf.getvalue()
    tmp = None
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=CACHE_DIR, suffix=".tmp")
        with os.fdopen(fd, "wb") as fh:
            fh.write(hashlib.sha256(payload).digest() + payload)
        os.replace(tmp, path)
        tmp = None
    except OSError:
        pass
    finally:
        if tmp is not None:
            try:
                os.remove(tmp)
            except OSError:
                pass


def clear_cache():
    """Remove CACHE_DIR. Returns the bytes it held (0 if there was none).
    The installer calls this when it finishes: the cache only speeds up the
    make_hud_tier runs of one install."""
    if not os.path.isdir(CACHE_DIR):
        return 0
    size = 0
    for root, _, files in os.walk(CACHE_DIR):
        for f in files:
            try:
                size += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    shutil.rmtree(CACHE_DIR, ignore_errors=True)
    return size


@functools.lru_cache(maxsize=16)
def _reduced(path, size, mtime):
    """The map averaged to REDUCED_PX square, float RGB (size/mtime: the
    in-process key; the disk cache is keyed on the bytes themselves)."""
    import biz
    data = biz.load(path)
    digest = hashlib.sha256(data).hexdigest()
    red = _cache_load(digest)
    if red is None:
        red = _decode(data)
        _cache_save(digest, red)
    return red


def _decode(data):
    """Decode a map's 1024 blocks, each averaged down to REDUCED_PX / 32."""
    import numpy as np
    import biz
    blk = REDUCED_PX // biz.BLOCKS
    step = biz.BLOCK_PX // blk
    out = np.zeros((REDUCED_PX, REDUCED_PX, 3))
    for by in range(biz.BLOCKS):
        for bx in range(biz.BLOCKS):
            rgb, _ = biz.decode_block(data, bx, by)
            out[by * blk:(by + 1) * blk, bx * blk:(bx + 1) * blk] = \
                rgb.reshape(blk, step, blk, step, 3).mean((1, 3))
    return out


def reduced_map(game_dir, name):
    """The scanner's map reduced to REDUCED_PX, or None if it cannot be read."""
    rel = SCANNERS.get(name.lower())
    if rel is None:
        return None
    path = os.path.join(game_dir, rel)
    try:
        st = os.stat(path)
        return _reduced(os.path.abspath(path), st.st_size, st.st_mtime_ns)
    except (OSError, ValueError):
        return None


def matches(red, px, palette):
    """True if the stock 128x128 picture (indices px) is this map."""
    import numpy as np
    pal = np.frombuffer(bytes(palette).ljust(768, b"\0"), np.uint8)
    pal = pal.reshape(256, 3).astype(float)
    pic = pal[np.frombuffer(bytes(px), np.uint8)].reshape(STOCK_PX, STOCK_PX, 3)
    k = REDUCED_PX // STOCK_PX
    small = red.reshape(STOCK_PX, k, STOCK_PX, k, 3).mean((1, 3))
    return float(np.abs(small - pic).mean()) <= MATCH_LEVELS


def render(game_dir, ar, sp, st, f):
    """(w, h, indices) of the tier copy of a stock scanner picture, rendered
    from its map, or None to scale the picture itself."""
    if (sp.name.lower() not in SCANNERS or sp.type != 1 or st.frames != 1
            or st.chunks != 1 or (st.width, st.height) != (STOCK_PX, STOCK_PX)
            or st.is_mask):
        return None
    red = reduced_map(game_dir, sp.name)
    if red is None:
        return None
    _, _, px = next(ar.frames(st))
    if not matches(red, px, sp.palette):
        return None
    import numpy as np
    from PIL import Image
    import hud_sprites
    n = hud_tier.sc(STOCK_PX, f)
    im = Image.fromarray(np.clip(red + 0.5, 0, 255).astype(np.uint8), "RGB")
    im = im.resize((n, n), Image.Resampling.LANCZOS).convert("RGBA")
    return n, n, hud_sprites._quantise(im, sp.palette, Image)


def renderer(game_dir):
    """render() bound to a game tree, in hud_sprites' render(ar, sp, st, f) form."""
    return functools.partial(render, game_dir)
