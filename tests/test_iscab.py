"""The InstallShield 6 cabinet reader, on synthetic cabinets (and the real disc)."""
import collections
import dataclasses
import hashlib
import struct
import time

import pytest

from discfix import build_cabinet
from paths import DISC_IMAGE, have_disc

from installer.iscab import MAX_HEADER, Cabinet, CabError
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


def test_an_oversized_header_is_refused_before_parsing():
    with pytest.raises(CabError, match="larger than 8 MiB"):
        Cabinet(bytes(MAX_HEADER + 1))


def _chained(nodes, first, last, slots):
    """The good header with a list of `nodes` nodes appended, each naming one
    new group descriptor (`first`..`last`), and that list put in `slots`."""
    hdr, _ = build_cabinet(GROUPS)
    h, cd = bytearray(hdr), 0x200
    node0 = struct.unpack_from("<I", h, cd + 0x3E)[0]
    name = struct.unpack_from("<I", h, cd + struct.unpack_from("<I", h, cd + node0 + 4)[0])[0]
    gd = len(h) - cd
    g = bytearray(0x1E)
    struct.pack_into("<I", g, 0, name)
    struct.pack_into("<I", g, 0x16, first)
    struct.pack_into("<I", g, 0x1A, last)
    h += g
    base = len(h) - cd
    for i in range(nodes):
        h += struct.pack("<III", 0, gd, base + 12 * (i + 1) if i + 1 < nodes else 0)
    for s in slots:
        struct.pack_into("<I", h, cd + 0x3E + 4 * s, base)
    return bytes(h)


def test_a_list_shared_between_slots_is_refused_quickly():
    # before: every slot walked the whole chain again (71 x nodes x files)
    hdr = _chained(3000, 1, 0, range(71))            # empty groups: only the walk costs
    t = time.perf_counter()
    with pytest.raises(CabError, match="loops or is shared"):
        Cabinet(hdr)
    assert time.perf_counter() - t < 2


def test_groups_naming_more_files_than_the_table_are_refused_quickly():
    hdr = _chained(3000, 0, 3, [0])                  # every node names all four files
    t = time.perf_counter()
    with pytest.raises(CabError, match="more files than it holds"):
        Cabinet(hdr)
    assert time.perf_counter() - t < 2


def test_one_long_list_of_empty_groups_still_parses():
    c = Cabinet(_chained(3000, 1, 0, [0]))
    assert list(c.groups) == ["UK Comp"] and c.groups["UK Comp"] == []


# Damaged chunks: the paths a scratched disc takes.

def test_a_cut_off_chunk_header_is_an_error():
    c, read = cab()
    f = c.groups["UK Comp"][0]
    f = dataclasses.replace(f, stored_size=f.stored_size + 1)    # one byte of a next header
    with pytest.raises(CabError, match="chunk header is cut off"):
        list(c.expand(f, read))


def test_a_chunk_that_inflates_past_the_file_is_an_error():
    c, read = cab()
    f = c.groups["UK Comp"][0]                                   # b"hello", one chunk
    with pytest.raises(CabError, match="does not inflate to its size"):
        list(c.expand(dataclasses.replace(f, size=f.size - 1), read))


def test_chunks_that_fall_short_of_the_size_are_an_error():
    c, read = cab()
    f = c.groups["UK Comp"][0]
    with pytest.raises(CabError, match="expanded to 5 bytes, expected 15"):
        list(c.expand(dataclasses.replace(f, size=f.size + 10), read))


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
