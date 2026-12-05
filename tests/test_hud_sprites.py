import struct

import pytest

import blsprite as B
import hud_sprites as H
import hud_tier as T


def _pal():
    p = bytearray(768)
    for i in range(1, 256):
        p[i * 3:i * 3 + 3] = bytes([i, 255 - i, (i * 7) % 256])
    return bytes(p)


def _stream(sp, name, frames, w, h, pix_frames, mask, dat):
    st = B.Stream()
    st.sprite, st.name = sp, name
    st.frames, st.chunks, st.width, st.height = frames, 1, w, h
    st.ox = st.oy = 0
    payload, offs, index = bytearray(), [], []
    for px in pix_frames:
        offs.append(len(payload))
        index.append(len(offs) - 1)
        payload += B.encode_frame(px, w, h, mask)
    st.off = len(dat)
    st.size, st.noffsets = len(payload), len(offs)
    dat += (struct.pack(f"<{len(index)}H", *index)
            + struct.pack(f"<{len(offs)}I", *offs) + bytes(payload))
    return st


@pytest.fixture
def tiny(tmp_path):
    dat = bytearray(b"\0" * 16)
    sprites = []
    box = B.Sprite()
    box.name, box.type, box.extra, box.palettes = "ui3_box", 1, None, [_pal()]
    f1 = bytes([0, 5, 9, 0, 3, 3, 3, 3, 0, 7, 7, 0])
    f2 = bytes([4, 4, 0, 0, 0, 6, 6, 0, 1, 1, 1, 1])
    box.streams = [_stream(box, "ui3_box", 2, 4, 3, [f1, f2], False, dat)]
    sprites.append(box)
    thumb = B.Sprite()
    thumb.name, thumb.type, thumb.extra = "thumb_a", 5, 0
    thumb.palettes = [_pal()]
    m = bytes([0, 1, 1, 0, 1, 1, 1, 1, 0, 0, 1, 0])
    thumb.streams = [
        _stream(thumb, "pick", 1, 4, 3, [m], True, dat),
        _stream(thumb, "base", 1, 4, 3, [f1], False, dat)]
    sprites.append(thumb)
    hdr = tmp_path / "t.hdr"
    datp = tmp_path / "t.dat"
    hdr.write_bytes(B.build_hdr("2002:08:20 14:19:21", 4, sprites))
    datp.write_bytes(bytes(dat))
    return B.Archive(str(hdr), str(datp))


def _dims(w, h, tier):
    f = T.TIERS[tier]
    return T.sc(w, f), T.sc(h, f)


def test_no_tier_factor_is_an_integer():
    """The brief's premise: both factors are fractional, so no tier copy may
    take an integer-only path (Lanczos + quantise for every colour frame)."""
    assert all(f != int(f) for f in T.TIERS.values())


@pytest.mark.parametrize("f", [2.0, 3.0])
def test_integer_factor_is_resampled_too(f):
    """No nearest-neighbour shortcut at an integer factor: a colour frame is
    Lanczos-resampled whatever f is. A one-pixel-wide colour stripe between
    transparent columns gets blended rows/columns at its edges that nearest
    would not make; at least the result is never just index duplication."""
    px = bytes([0, 5, 9, 0, 3, 3, 3, 3, 0, 7, 7, 0])
    w, h, out = H.scale_frame(px, 4, 3, _pal(), f, False)
    n = int(f)
    assert (w, h) == (4 * n, 3 * n) and len(out) == w * h
    nearest = bytes(px[(y // n) * 4 + x // n] for y in range(h) for x in range(w))
    assert out != nearest


def test_mask_stays_nearest_at_any_factor():
    m = bytes([0, 1, 1, 0, 1, 1, 1, 1, 0, 0, 1, 0])
    for f in [*T.TIERS.values(), 2.0]:
        w, h, out = H.scale_frame(m, 4, 3, _pal(), f, True)
        assert (w, h) == (T.sc(4, f), T.sc(3, f))
        assert set(out) <= {0, 1}
        # nearest: every output pixel is some source pixel of its area
        assert out[0] == m[0] and out[-1] == m[-1]


@pytest.mark.parametrize("tier", sorted(T.TIERS))
def test_tier_size_and_palette(tier):
    px = bytes([0, 5, 9, 0, 3, 3, 3, 3, 0, 7, 7, 0])
    w, h, out = H.scale_frame(px, 4, 3, _pal(), T.TIERS[tier], False)
    assert (w, h) == _dims(4, 3, tier) and len(out) == w * h
    assert all(0 <= i < 256 for i in out)
    assert out[0] == 0          # top-left corner was fully transparent


def test_add_is_idempotent(tiny):
    n = len(tiny.sprites)
    assert H.add_scaled_copies(tiny, ["UI3_box"], "15") == 1
    assert len(tiny.sprites) == n + 1
    assert H.add_scaled_copies(tiny, ["ui3_box"], "15") == 0
    assert len(tiny.sprites) == n + 1
    ar = B.Archive(tiny.hdr_path, tiny.dat_path)
    sp = ar.by_name["u15_box"]
    w, h = _dims(4, 3, "15")
    assert (sp.streams[0].width, sp.streams[0].height) == (w, h)
    frames = list(ar.frames(sp.streams[0]))
    assert len(frames) == 2 and all(len(p) == w * h for _, _, p in frames)


def test_missing_name_raises(tiny):
    with pytest.raises(KeyError):
        H.add_scaled_copies(tiny, ["nope"], "20")


def test_stock_entries_untouched(tiny):
    stock = list(tiny.sprites)
    before = B.build_hdr(tiny.stamp, tiny.version, stock)
    H.add_scaled_copies(tiny, ["ui3_box", "thumb_a"], "20")
    ar = B.Archive(tiny.hdr_path, tiny.dat_path)
    after = B.build_hdr(ar.stamp, ar.version, ar.sprites[:len(stock)])
    assert before == after
    assert ar.by_name["u20_thumb_a"].streams[0].width == _dims(4, 3, "20")[0]


def test_remove_tier(tiny):
    before = B.build_hdr(tiny.stamp, tiny.version, tiny.sprites)
    H.add_scaled_copies(tiny, ["ui3_box"], "15")
    H.add_scaled_copies(tiny, ["ui3_box"], "20")
    assert H.remove_tier(tiny, "15") == 1
    ar = B.Archive(tiny.hdr_path, tiny.dat_path)
    assert "u15_box" not in ar.by_name and "u20_box" in ar.by_name
    H.remove_tier(ar, "20")
    assert open(tiny.hdr_path, "rb").read() == before


@pytest.mark.parametrize("fail", ["build", "replace"])
@pytest.mark.parametrize("op", ["add", "remove"])
def test_hdr_write_is_atomic(tiny, monkeypatch, fail, op):
    """A failure while the .hdr is written (here: building it, or the final
    rename) leaves the old .hdr whole and no temp file behind (T2c / F5). The
    installer's rollback restores the .hdr anyway; a hand run has no
    rollback."""
    import os
    H.add_scaled_copies(tiny, ["ui3_box"], "15")
    before = open(tiny.hdr_path, "rb").read()
    ar = B.Archive(tiny.hdr_path, tiny.dat_path)

    def boom(*a, **k):
        raise OSError("disk full")
    if fail == "build":
        monkeypatch.setattr(B, "build_hdr", boom)
    else:
        monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        if op == "add":
            H.add_scaled_copies(ar, ["thumb_a"], "20")
        else:
            H.remove_tier(ar, "15")
    assert open(tiny.hdr_path, "rb").read() == before
    assert sorted(os.listdir(os.path.dirname(tiny.hdr_path))) == ["t.dat", "t.hdr"]


def test_mask_streams_stay_masks(tiny):
    H.add_scaled_copies(tiny, ["thumb_a"], "15")
    ar = B.Archive(tiny.hdr_path, tiny.dat_path)
    sp = ar.by_name["u15_thumb_a"]
    pick = sp.streams[0]
    assert pick.is_mask and (pick.width, pick.height) == _dims(4, 3, "15")
    (_, _, px), = ar.frames(pick)
    assert set(px) <= {0, 1}


def test_opaque_never_becomes_index0():
    from PIL import Image
    pal = bytearray(_pal())
    pal[0:3] = b" 0"                 # palette[0] distinct
    pal = bytes(pal)
    opaque = Image.new("RGBA", (4, 4), (0x10, 0x20, 0x30, 255))
    out = H._quantise(opaque, pal, Image)
    assert 0 not in out
    clear = Image.new("RGBA", (4, 4), (0x10, 0x20, 0x30, 0))
    assert set(H._quantise(clear, pal, Image)) == {0}


def test_duplicate_names_add_once(tiny):
    assert H.add_scaled_copies(tiny, ["ui3_box", "UI3_BOX"], "15") == 1
