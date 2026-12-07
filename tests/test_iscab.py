"""The InstallShield 6 cabinet reader, on synthetic cabinets (and the real disc)."""
import collections
import hashlib
import struct

import pytest

from discfix import build_cabinet
from paths import DISC_IMAGE, have_disc

from installer.iscab import Cabinet, CabError
from installer.iso9660 import IsoImage

BIG = bytes(range(256)) * 400                      # 102,400 bytes: four chunks
GROUPS = [("UK Comp", [("Data", "text_uk.ble", b"hello", "cab"),
                       ("Data\\Sprites", "BLSprite.dat", BIG, "cab"),
                       ("Data\\Temp","\x89", None, "placeholder")]),
          ("UK Uncomp", [("", "BeachLife.exe", b"MZexe", "loose")])]


def cab():
    hdr, vols = build_cabinet(GROUPS)
    return Cabinet(hdr), (lambda v, off, n: vols[v][off:off + n])


def test_groups_files_and_paths():
    c, _ = cab()
    assert c.version == 6 and list(c.groups) == ["UK Comp", "UK Uncomp"]
    f = c.groups["UK Comp"][1]
    assert (f.path, f.size, f.compressed) == ("Data/Sprites/BLSprite.dat", 102400, True)
    assert f.md5 == hashlib.md5(BIG).hexdigest()
    assert c.groups["UK Comp"][2].placeholder
    assert not c.groups["UK Uncomp"][0].compressed
    assert c.groups["UK Uncomp"][0].path == "BeachLife.exe"
    assert c.groups["UK Comp"][0].offset == 0


def test_an_empty_group_in_the_first_position():
    hdr, _ = build_cabinet([("Empty", [])] + GROUPS)
    c = Cabinet(hdr)
    assert c.groups["Empty"] == []
    assert [f.name for f in c.groups["UK Comp"]][:2] == ["text_uk.ble", "BLSprite.dat"]
    assert c.groups["UK Uncomp"][0].path == "BeachLife.exe"


def test_an_empty_group_in_the_middle():
    hdr, _ = build_cabinet([GROUPS[0], ("Empty", []), GROUPS[1]])
    c = Cabinet(hdr)
    assert c.groups["Empty"] == []
    assert [f.name for f in c.groups["UK Comp"]][:2] == ["text_uk.ble", "BLSprite.dat"]
    assert c.groups["UK Uncomp"][0].path == "BeachLife.exe"


def test_expand_gives_the_original_bytes_in_pieces():
    c, read = cab()
    pieces = list(c.expand(c.groups["UK Comp"][1], read))
    assert b"".join(pieces) == BIG and len(pieces) > 1


def test_expand_refuses_what_it_cannot_do():
    hdr, vols = build_cabinet(GROUPS, flags_override={"text_uk.ble": 5})   # split
    c = Cabinet(hdr)
    with pytest.raises(CabError, match="split"):
        list(c.expand(c.groups["UK Comp"][0], lambda *a: b""))
    hdr, vols = build_cabinet(GROUPS, flags_override={"text_uk.ble": 6})   # obfuscated
    with pytest.raises(CabError, match="obfuscated"):
        list(Cabinet(hdr).expand(Cabinet(hdr).groups["UK Comp"][0], lambda *a: b""))


def test_files_outside_the_cabinet_are_not_expanded():
    c, read = cab()
    for f in (c.groups["UK Comp"][2], c.groups["UK Uncomp"][0]):
        with pytest.raises(CabError, match="not stored"):
            list(c.expand(f, read))


def test_a_short_volume_read_is_an_error():
    c, _ = cab()
    with pytest.raises(CabError, match="ends before"):
        list(c.expand(c.groups["UK Comp"][1], lambda v, off, n: b""))


def test_a_chunk_that_runs_past_the_file_is_an_error():
    hdr, vols = build_cabinet(GROUPS)
    c = Cabinet(hdr)
    f = c.groups["UK Comp"][1]
    bad = bytearray(vols[1])
    bad[f.offset:f.offset + 2] = b"\xff\xff"
    with pytest.raises(CabError, match="damaged"):
        list(c.expand(f, lambda v, off, n: bytes(bad[off:off + n])))


def test_a_corrupt_chunk_is_an_error():
    hdr, vols = build_cabinet(GROUPS)
    c = Cabinet(hdr)
    f = c.groups["UK Comp"][1]
    bad = bytearray(vols[1])
    bad[f.offset + 2:f.offset + 12] = b"\xff" * 10
    with pytest.raises(CabError, match="damaged"):
        list(c.expand(f, lambda v, off, n: bytes(bad[off:off + n])))


@pytest.mark.parametrize("header, message", [
    (b"\0" * 600, "not an InstallShield cabinet"),
    (b"", "not an InstallShield cabinet"),
    (struct.pack("<5I", 0x28635349, 0x01005000, 0, 0x200, 0) + b"\0" * 600, "version 5"),
])
def test_other_headers_are_refused(header, message):
    with pytest.raises(CabError, match=message):
        Cabinet(header)


def _patched(offset, value, fmt="<I"):
    """The good header with one cabinet-descriptor value overwritten."""
    hdr, _ = build_cabinet(GROUPS)
    h = bytearray(hdr)
    struct.pack_into(fmt, h, 0x200 + offset, value)
    return bytes(h)


@pytest.mark.parametrize("hdr", [
    _patched(0x0C, 0xFFFFFFF0),             # file table far outside
    _patched(0x1C, 0x7FFFFFFF),             # absurd directory count
    _patched(0x28, 0x7FFFFFFF),             # absurd file count
    _patched(0x2C, 0xFFFFFFF0),             # file descriptors outside
    _patched(0x3E, 0xFFFFFFF0),             # group list outside
    _patched(0x0C, 5),
    _patched(0x0C, 0x200 - 2),
    build_cabinet(GROUPS)[0][:0x300],       # truncated
    _patched(0x0C, 0x7FFFFFFF),
    _patched(0x0C, 0x80000000),
])
def test_header_values_that_point_outside_are_refused(hdr):
    with pytest.raises(CabError):
        Cabinet(hdr)


def test_inner_offsets_that_point_outside_are_refused():
    hdr, _ = build_cabinet(GROUPS)
    cd = 0x200
    ft = cd + struct.unpack_from("<I", hdr, cd + 0x0C)[0]
    fd0 = ft + struct.unpack_from("<I", hdr, cd + 0x2C)[0]
    rec = cd + struct.unpack_from("<I", hdr, cd + 0x3E)[0]
    gd = cd + struct.unpack_from("<I", hdr, rec + 4)[0]
    cases = [(ft, "<I", 0xFFFFFF00),             # directory name offset
             (fd0 + 0x3A, "<I", 0xFFFFFF00),     # file name offset
             (fd0 + 0x3E, "<H", 999),            # directory index
             (fd0 + 0x06, "<I", 1),              # size above 4 GiB
             (rec + 4, "<I", 0xFFFFFF00),        # group descriptor
             (rec + 8, "<I", rec - cd),          # list that loops
             (gd, "<I", 0xFFFFFF00),             # group name offset
             (gd + 0x1A, "<I", 9999)]            # last file past the table
    for off, fmt, value in cases:
        h = bytearray(hdr)
        struct.pack_into(fmt, h, off, value)
        with pytest.raises(CabError):
            Cabinet(bytes(h))


def test_an_unterminated_name_is_refused():
    hdr, _ = build_cabinet(GROUPS)
    with pytest.raises(CabError):
        Cabinet(hdr.rstrip(b"\0") + b"x" * 2000)


@pytest.mark.skipif(not have_disc(), reason="no Beach Life disc image")
def test_the_real_header():
    with IsoImage(DISC_IMAGE) as iso:
        c = Cabinet(iso.read("data1.hdr"))
        files = [f for g in c.groups.values() for f in g]
        assert len(c.groups) == 41 and len(files) == 344
        assert collections.Counter(f.flags for f in files) == {4: 305, 0: 27, 12: 12}
        uk = c.groups["UK Comp"]
        assert (uk[0].index, uk[-1].index) == (130, 323)
        ini = c.groups["Ess_English"][0]
        assert (ini.path, ini.size) == ("BeachLife.ini", 109)
        data = b"".join(c.expand(ini, lambda v, off, n: iso.read(f"data{v}.cab", off, n)))
        assert hashlib.md5(data).hexdigest() == ini.md5
        assert {f.directory for f in c.groups["Blanks"]} == {"Music", "SaveGames", "Photos"}
