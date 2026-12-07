"""The ISO 9660 reader, on synthetic images (and the real disc when present)."""
import hashlib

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
        assert iso.read("miles\MSS32.DLL") == FILES["Miles/Mss32.dll"]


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


@pytest.mark.skipif(not have_disc(), reason="no Beach Life disc image")
def test_the_real_disc():
    with IsoImage(DISC_IMAGE) as iso:
        names = {n.lower() for n in iso.names()}
        assert {"data1.hdr", "data1.cab", "data2.cab", "beachlife.exe", "miles/mss32.dll"} <= names
        assert iso.size("data2.cab") == 587_697_292
        assert hashlib.md5(iso.read("BeachLife.exe")).hexdigest() == "e1ba27d63a379b83093abc1c67a31bea"
