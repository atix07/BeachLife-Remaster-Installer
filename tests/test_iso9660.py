"""The ISO 9660 reader, on synthetic images (and the real disc when present)."""
import hashlib
import os

import pytest

from discfix import build_iso
from paths import DISC_IMAGE, have_disc

from installer.iso9660 import IsoError, IsoImage

FILES = {"BeachLife.exe": b"MZ" + b"x" * 5000, "data1.hdr": b"hdr",
         "Miles/Mss32.dll": b"m" * 3000, "Miles/Mp3dec.asi": b"a"}


def image(tmp_path, **kw):
    p = tmp_path / "disc.iso"
    p.write_bytes(build_iso(FILES, **kw))
    return p


def test_lists_and_reads_joliet_names(tmp_path):
    with IsoImage(image(tmp_path)) as iso:
        assert sorted(iso.names()) == sorted(FILES)
        assert iso.read("Miles/Mss32.dll") == FILES["Miles/Mss32.dll"]
        assert iso.size("BeachLife.exe") == 5002


def test_lookup_ignores_case_and_slash_direction(tmp_path):
    with IsoImage(image(tmp_path)) as iso:
        assert iso.read("miles\\MSS32.DLL") == FILES["Miles/Mss32.dll"]


def test_partial_reads(tmp_path):
    with IsoImage(image(tmp_path)) as iso:
        assert iso.read("BeachLife.exe", 2, 10) == b"x" * 10


def test_plain_iso_names_lose_their_version_suffix(tmp_path):
    with IsoImage(image(tmp_path, joliet=False)) as iso:
        assert all(";" not in n for n in iso.names())
        assert iso.read("DATA1.HDR") == b"hdr"


def test_a_directory_longer_than_one_sector(tmp_path):
    many = {f"Data/file_with_a_long_name_{i:03d}.dat": bytes([i]) for i in range(120)}
    p = tmp_path / "big.iso"
    p.write_bytes(build_iso(many))
    with IsoImage(p) as iso:
        assert len(iso.names()) == 120 and iso.read("Data/file_with_a_long_name_119.dat") == b"\x77"


def test_unknown_name_is_a_keyerror(tmp_path):
    with IsoImage(image(tmp_path)) as iso, pytest.raises(KeyError):
        iso.read("nope.txt")


def test_a_random_file_is_refused(tmp_path):
    p = tmp_path / "x.iso"
    p.write_bytes(b"hello" * 20000)
    with pytest.raises(IsoError, match="not an ISO 9660 image"):
        IsoImage(p)


def test_raw_cd_image_is_named(tmp_path):
    raw = bytearray(0x9400)
    raw[0x9311:0x9316] = b"CD001"
    p = tmp_path / "x.bin"
    p.write_bytes(raw)
    with pytest.raises(IsoError, match=r"raw CD image"):
        IsoImage(p)


def test_a_truncated_image_fails_on_read(tmp_path):
    p = image(tmp_path)
    data = p.read_bytes()
    p.write_bytes(data[:len(data) - 4000])
    with IsoImage(p) as iso, pytest.raises(IsoError, match="ends before"):
        for n in iso.names():
            iso.read(n)


def _patched(tmp_path, edit, files=FILES, **kw):
    data = bytearray(build_iso(files, **kw))
    edit(data)
    p = tmp_path / "bad.iso"
    p.write_bytes(data)
    return p


def _root_extent(data):
    """Byte offset of the Joliet root directory and its first file record."""
    desc = 17 * 2048
    return int.from_bytes(data[desc + 158:desc + 162], "little") * 2048


def _first_file_record(data):
    # root: "." and ".." (34 bytes each), then the first entry
    return _root_extent(data) + 68


def test_a_short_directory_record_is_refused(tmp_path):
    def edit(d):
        d[_first_file_record(d)] = 20   # shorter than a record header
    with pytest.raises(IsoError, match="damaged directory record"):
        IsoImage(_patched(tmp_path, edit))


def test_a_name_running_past_its_record_is_refused(tmp_path):
    def edit(d):
        d[_first_file_record(d) + 32] = 250
    with pytest.raises(IsoError, match="damaged directory record"):
        IsoImage(_patched(tmp_path, edit))


def test_a_folder_that_contains_itself_is_refused(tmp_path):
    def edit(d):
        # the root's "." and ".." records are skipped; make the first entry a
        # directory that points back at the root extent
        r = _first_file_record(d)
        d[r + 25] = 2
        d[r + 2:r + 6] = d[_root_extent(d) + 2:_root_extent(d) + 6]
        d[r + 10:r + 14] = d[_root_extent(d) + 10:_root_extent(d) + 14]
    with IsoImage(_patched(tmp_path, edit)) as iso:     # the root reads
        first = next(iter(sorted(FILES)))
        with pytest.raises(IsoError, match="contains itself"):
            iso.read(f"{first}/{first}/x")             # a lookup through it does not
        with pytest.raises(IsoError, match="contains itself"):
            iso.names()


def test_a_directory_past_the_end_of_the_image_is_refused(tmp_path):
    def edit(d):
        desc = 17 * 2048
        d[desc + 166:desc + 170] = (0xFFFFFFF0).to_bytes(4, "little")
    with pytest.raises(IsoError, match="past the end"):
        IsoImage(_patched(tmp_path, edit))


def test_duplicate_names_are_refused_when_looked_up(tmp_path):
    """Two names that differ only in case: the one asked for in its own case
    is read; asked for in another case, the image is refused (ambiguous)."""
    p = tmp_path / "dup.iso"
    p.write_bytes(build_iso({"Data.bin": b"a", "DATA.BIN": b"b", "other.bin": b"o"}))
    with IsoImage(p) as iso:
        assert iso.read("Data.bin") == b"a" and iso.read("DATA.BIN") == b"b"
        assert iso.read("OTHER.BIN") == b"o"
        with pytest.raises(IsoError, match="twice"):
            iso.read("data.bin")
        with pytest.raises(IsoError, match="twice"):
            iso.names()


def _nested(depth):
    return {"/".join(["d"] * depth + ["f.txt"]): b"deep"}


def test_folders_nested_64_deep_read(tmp_path):
    p = tmp_path / "deep.iso"
    p.write_bytes(build_iso(_nested(64)))
    with IsoImage(p) as iso:
        assert iso.read("/".join(["d"] * 64 + ["f.txt"])) == b"deep"


def test_folders_nested_deeper_are_refused_not_a_recursion_error(tmp_path):
    p = tmp_path / "deeper.iso"
    p.write_bytes(build_iso(_nested(200)))
    with IsoImage(p) as iso:
        with pytest.raises(IsoError, match="nested more than 64 deep"):
            iso.read("/".join(["d"] * 200 + ["f.txt"]))
        with pytest.raises(IsoError, match="nested more than 64 deep"):
            iso.names()


def test_a_directory_claiming_megabytes_is_refused(tmp_path):
    def edit(d):
        desc = 17 * 2048
        d[desc + 166:desc + 170] = (5 << 20).to_bytes(4, "little")
    big = {**FILES, "big.bin": bytes(6 << 20)}      # so 5 MiB still lies inside
    with pytest.raises(IsoError, match=r"damaged directory \(it claims 5242880 bytes\)"):
        IsoImage(_patched(tmp_path, edit, files=big))


def test_the_size_comes_from_seeking_not_fstat(tmp_path, monkeypatch):
    # a Linux block device (/dev/sr0) has size 0 to fstat
    p = image(tmp_path)
    monkeypatch.setattr(os, "fstat", lambda fd: os.stat_result((0,) * 10))
    with IsoImage(p) as iso:
        assert iso.read("Miles/Mss32.dll") == FILES["Miles/Mss32.dll"]


@pytest.mark.skipif(not have_disc(), reason="no Beach Life disc image")
def test_the_real_disc():
    with IsoImage(DISC_IMAGE) as iso:
        names = {n.lower() for n in iso.names()}
        assert {"data1.hdr", "data1.cab", "data2.cab", "beachlife.exe", "miles/mss32.dll"} <= names
        assert iso.size("data2.cab") == 587_697_292
        assert hashlib.md5(iso.read("BeachLife.exe")).hexdigest() == "e1ba27d63a379b83093abc1c67a31bea"


def test_a_folder_no_lookup_names_is_never_read(tmp_path):
    """Only the root and the folders on a looked-up path are read: a folder
    whose records are damaged, with names differing only in case and
    nesting past the limit, fails nothing until something walks into it."""
    from test_disc import joliet_root_folder
    files = {**FILES, "poisoned/A.txt": b"1", "poisoned/a.TXT": b"2",
             "poisoned/" + "d/" * 80 + "f.txt": b"deep", "poisoned/z.txt": b"z"}
    data = bytearray(build_iso(files))
    (extent, _), _ = joliet_root_folder(data, "poisoned")
    data[extent * 2048 + 68] = 20               # its first record, damaged
    p = tmp_path / "poisoned.iso"
    p.write_bytes(bytes(data))
    with IsoImage(p) as iso:
        for name, content in FILES.items():
            assert iso.read(name) == content
        with pytest.raises(IsoError, match="poisoned/: damaged directory record"):
            iso.read("poisoned/z.txt")
        with pytest.raises(IsoError):
            iso.names()
