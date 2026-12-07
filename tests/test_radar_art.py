"""radar_art: the minimap pictures' tier copies, rendered from the maps.

scannerN is scenarioN.biz averaged down to 128 x 128; its tier copy is the
map averaged down to sc(128, f), in the picture's own palette. Decoding a
map takes about 5 s; each is decoded once and its reduction cached on disk
under the map's SHA-256 (radar_art.CACHE_DIR).
"""
import pytest

from paths import GAME_ROOT, have_game

import blsprite as B
import hud_sprites
import hud_tier
import radar_art

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")


@pytest.fixture(scope="module")
def live():
    live = GAME_ROOT / "Data" / "Sprites"
    return B.Archive(str(live / "BLSprite.hdr"), str(live / "BLSprite.dat"))


def _rgb(px, palette, n):
    import numpy as np
    pal = np.frombuffer(bytes(palette).ljust(768, b"\0"), np.uint8).reshape(256, 3)
    return pal[np.frombuffer(bytes(px), np.uint8)].reshape(n, n, 3).astype(float)


@needs_game
@pytest.mark.parametrize("tier", sorted(hud_tier.TIERS))
def test_tier_copy_is_the_map_at_the_tier_size(live, tier):
    import numpy as np
    sp = live.find("scanner1")
    st = sp.streams[0]
    f = hud_tier.TIERS[tier]
    w, h, px = radar_art.render(str(GAME_ROOT), live, sp, st, f)
    n = hud_tier.sc(128, f)
    assert (w, h, len(px)) == (n, n, n * n)
    assert 0 not in px                               # index 0 is transparency
    got = _rgb(px, sp.palette, n)
    red = radar_art.reduced_map(str(GAME_ROOT), "scanner1")
    from PIL import Image
    want = np.asarray(Image.fromarray(red.astype(np.uint8)).resize((n, n), Image.Resampling.BOX),
                      float)
    assert np.abs(got - want).mean() < radar_art.MATCH_LEVELS
    # sharper than the 128-pixel picture stretched: closer to the map
    _, _, stock = next(live.frames(st))
    sw, sh, stretched = hud_sprites.scale_frame(stock, 128, 128, sp.palette, f, False)
    assert np.abs(got - want).mean() < np.abs(_rgb(stretched, sp.palette, n) - want).mean()


@needs_game
def test_each_picture_is_its_own_map(live):
    sp1, sp2 = live.find("scanner1"), live.find("scanner2")
    _, _, px1 = next(live.frames(sp1.streams[0]))
    red1 = radar_art.reduced_map(str(GAME_ROOT), "scanner1")
    red2 = radar_art.reduced_map(str(GAME_ROOT), "scanner2")
    assert radar_art.matches(red1, px1, sp1.palette)
    assert not radar_art.matches(red2, px1, sp1.palette)


@needs_game
def test_declines_what_it_cannot_render(live, tmp_path):
    sp = live.find("scanner1")
    st = sp.streams[0]
    assert radar_art.render(str(tmp_path), live, sp, st, 1.5) is None     # no map
    other = live.find("ui3_scanner_paneldown")
    assert radar_art.render(str(GAME_ROOT), live, other, other.streams[0], 1.5) is None
    assert radar_art.reduced_map(str(GAME_ROOT), "ui3_gp_smile") is None


@needs_game
def test_hud_sprites_use_the_render(live, tmp_path):
    """A copy made with the renderer is current for it, and stale for plain
    scaling (so --check and the build agree only when both use it)."""
    from test_make_hud_tier import reduced_archive
    hdr, dat = tmp_path / "t.hdr", tmp_path / "t.dat"
    reduced_archive(live.hdr_path, live.dat_path, ["scanner1"], str(hdr), str(dat))
    ar = B.Archive(str(hdr), str(dat))
    render = radar_art.renderer(str(GAME_ROOT))
    for tier in hud_tier.TIERS:
        assert hud_sprites.add_scaled_copies(ar, ["scanner1"], tier, render) == 1
        ar = B.Archive(str(hdr), str(dat))
        assert hud_sprites.stale_copies(ar, ["scanner1"], tier, render) == []
        assert hud_sprites.stale_copies(ar, ["scanner1"], tier) == ["scanner1"]
        cp = ar.find(hud_tier.scaled_sprite_name("scanner1", tier))
        n = hud_tier.sc(128, hud_tier.TIERS[tier])
        assert (cp.streams[0].width, cp.streams[0].height) == (n, n)
    _, _, a = next(ar.frames(ar.find("scanner1").streams[0]))
    _, _, b = next(live.frames(live.find("scanner1").streams[0]))
    assert a == b                                    # the stock picture is untouched


# ---------------------------------------------------------------------------
# The reduced-map cache (make_hud_tier's install time: 12 maps, ~60 s a run)


@pytest.fixture
def fake_maps(tmp_path, monkeypatch):
    """radar_art with a temporary cache, a counting fake decoder (the reduced
    map is a function of the bytes), and an empty in-process cache."""
    import numpy as np
    calls = []

    def decode(data):
        calls.append(bytes(data[:4]))
        return np.full((radar_art.REDUCED_PX, radar_art.REDUCED_PX, 3), float(data[0]))
    monkeypatch.setattr(radar_art, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(radar_art, "_decode", decode)
    radar_art._reduced.cache_clear()
    yield tmp_path, calls
    radar_art._reduced.cache_clear()


def _reduce(path):
    import os
    radar_art._reduced.cache_clear()                 # a new process
    st = os.stat(path)
    return radar_art._reduced(str(path), st.st_size, st.st_mtime_ns)


def test_cache_skips_the_decode_next_run(fake_maps):
    tmp, calls = fake_maps
    m = tmp / "scenario1.biz"
    m.write_bytes(b"abc" * 100)
    a = _reduce(m)
    assert len(calls) == 1 and (tmp / "cache").is_dir()
    b = _reduce(m)
    assert len(calls) == 1                           # read back, not decoded
    assert b.dtype == a.dtype and (b == a).all()


def test_cache_is_keyed_on_the_map_bytes(fake_maps):
    """A changed map is decoded again, even with the same size and mtime."""
    import os
    tmp, calls = fake_maps
    m = tmp / "scenario1.biz"
    m.write_bytes(b"abc" * 100)
    st = os.stat(m)
    assert _reduce(m)[0, 0, 0] == 7
    m.write_bytes(b"	abc" * 100)
    os.utime(m, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert _reduce(m)[0, 0, 0] == 9 and len(calls) == 2
    m.write_bytes(b"abc" * 100)                  # the first map again: cached
    assert _reduce(m)[0, 0, 0] == 7 and len(calls) == 2


@pytest.mark.parametrize("damage", ["truncate", "garbage", "shape"])
def test_a_bad_cache_file_is_decoded_again(fake_maps, damage):
    import numpy as np
    tmp, calls = fake_maps
    m = tmp / "scenario1.biz"
    m.write_bytes(b"abc" * 100)
    _reduce(m)
    (f,) = (tmp / "cache").glob("*.npy")
    if damage == "truncate":
        f.write_bytes(f.read_bytes()[:200])
    elif damage == "garbage":
        f.write_bytes(b"not a numpy file")
    else:
        np.save(f, np.zeros((4, 4, 3)))
    assert _reduce(m)[0, 0, 0] == 5 and len(calls) == 2
    assert _reduce(m)[0, 0, 0] == 5 and len(calls) == 2       # rewritten


def test_a_cache_file_with_changed_values_is_decoded_again(fake_maps):
    """A cache file that still loads as a 512x512x3 float array, but whose
    values changed on disk, is not trusted: the file carries a digest of its
    content (T10e)."""
    tmp, calls = fake_maps
    m = tmp / "scenario1.biz"
    m.write_bytes(b"abc" * 100)
    _reduce(m)
    (f,) = (tmp / "cache").glob("*.npy")
    raw = bytearray(f.read_bytes())
    raw[-1] ^= 0x40                                  # the last value's top byte
    f.write_bytes(bytes(raw))
    red = _reduce(m)
    assert len(calls) == 2 and (red == ord("a")).all()


def test_cache_is_keyed_on_the_decoder(fake_maps, monkeypatch):
    """A changed map decoder (biz.py) never reuses a reduction made by the
    old one: its digest is in the key (m4 / T10e)."""
    tmp, calls = fake_maps
    m = tmp / "scenario1.biz"
    m.write_bytes(b"abc" * 100)
    _reduce(m)
    _reduce(m)
    assert len(calls) == 1
    monkeypatch.setattr(radar_art, "_decoder_digest", lambda: "0123456789ab")
    _reduce(m)
    assert len(calls) == 2


def test_a_failed_cache_write_leaves_no_temp_file(fake_maps, monkeypatch):
    import os
    tmp, calls = fake_maps

    def boom(*a):
        raise OSError("no")
    monkeypatch.setattr(os, "replace", boom)
    m = tmp / "scenario1.biz"
    m.write_bytes(b"abc" * 100)
    _reduce(m)
    assert list((tmp / "cache").iterdir()) == []


def test_clear_cache_removes_it(fake_maps):
    tmp, _ = fake_maps
    m = tmp / "scenario1.biz"
    m.write_bytes(b"abc" * 100)
    _reduce(m)
    size = sum(f.stat().st_size for f in (tmp / "cache").iterdir())
    assert radar_art.clear_cache() == size > 0
    assert not (tmp / "cache").exists()
    assert radar_art.clear_cache() == 0              # nothing there: fine


def test_an_unwritable_cache_only_costs_time(fake_maps, monkeypatch):
    tmp, calls = fake_maps
    blocker = tmp / "file"
    blocker.write_bytes(b"")
    monkeypatch.setattr(radar_art, "CACHE_DIR", str(blocker / "cache"))
    m = tmp / "scenario1.biz"
    m.write_bytes(b"abc" * 100)
    assert _reduce(m)[0, 0, 0] == 3
    assert _reduce(m)[0, 0, 0] == 3 and len(calls) == 2


@needs_game
def test_cached_map_is_the_decoded_map(tmp_path, monkeypatch):
    """The real decoder: the cache round-trips the reduction bit for bit."""
    import os
    rel = radar_art.SCANNERS["scanner2"]
    path = os.path.join(str(GAME_ROOT), rel)
    monkeypatch.setattr(radar_art, "CACHE_DIR", str(tmp_path))
    a = _reduce(path)
    monkeypatch.setattr(radar_art, "_decode", lambda data: pytest.fail("decoded again"))
    b = _reduce(path)
    radar_art._reduced.cache_clear()
    assert b.dtype == a.dtype and (a == b).all()


@needs_game
def test_check_sees_a_stale_scanner_copy_with_a_warm_cache(live, tmp_path):
    """The cache holds the map, not the copy: a damaged tier copy is still
    stale, and the copy rendered from a cached map is current."""
    from test_make_hud_tier import reduced_archive
    hdr, dat = tmp_path / "t.hdr", tmp_path / "t.dat"
    reduced_archive(live.hdr_path, live.dat_path, ["scanner1"], str(hdr), str(dat))
    render = radar_art.renderer(str(GAME_ROOT))
    radar_art.reduced_map(str(GAME_ROOT), "scanner1")     # warm
    for tier in sorted(hud_tier.TIERS):
        ar = B.Archive(str(hdr), str(dat))
        hud_sprites.add_scaled_copies(ar, ["scanner1"], tier, render)
        radar_art._reduced.cache_clear()                 # a new run: from disk
        ar = B.Archive(str(hdr), str(dat))
        assert hud_sprites.stale_copies(ar, ["scanner1"], tier, render) == []
        st = ar.find(hud_tier.scaled_sprite_name("scanner1", tier)).streams[0]
        end = st.off + st.frames * st.chunks * 2 + st.noffsets * 4 + st.size - 1
        if ar._dat is not None:
            ar._dat.close()
            ar._dat = None
        with open(dat, "r+b") as fh:
            fh.seek(end)
            b = fh.read(1)
            fh.seek(end)
            fh.write(bytes([b[0] ^ 1]))
        ar = B.Archive(str(hdr), str(dat))
        assert hud_sprites.stale_copies(ar, ["scanner1"], tier, render) == ["scanner1"]


def test_clear_cache_goes_through_remove_tree(fake_maps, monkeypatch):
    import fs_retry
    tmp, _ = fake_maps
    m = tmp / "scenario1.biz"
    m.write_bytes(b"abc" * 100)
    _reduce(m)
    seen = []
    real = fs_retry.remove_tree
    monkeypatch.setattr(fs_retry, "remove_tree",
                        lambda p, *a, **k: seen.append(str(p)) or real(p, *a, **k))
    radar_art.clear_cache()
    assert seen == [str(radar_art.CACHE_DIR)]
