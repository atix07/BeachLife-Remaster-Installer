"""patch_beachlife.add_section: new PE sections for --wide-zoom's code (.wzoom)
and --hud-scale's (.hudsc), stacked after whatever section is last."""
import ctypes
import struct
import sys

import pytest

from paths import PRISTINE_EXE, have_game

import patch_beachlife as pb

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")


def headers(data):
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    size_of_image = struct.unpack_from("<I", data, pe + 24 + 56)[0]
    return pe, nsec, size_of_image


@pytest.fixture
def pristine():
    if not have_game():
        pytest.skip("no development Beach Life install")
    return bytearray(PRISTINE_EXE.read_bytes())


@needs_game
def test_adds_one_section_and_changes_nothing_else(pristine):
    before = bytes(pristine)
    name, want_off, want_va, raw = pb.WIDE_SECTION
    off, va = pb.add_section(pristine, name, raw)
    assert (off, va) == (want_off, want_va) == (0x18B000, 0x0060E000)
    pe, nsec, soi = headers(pristine)
    assert nsec == 5
    assert soi == 0x20F000
    assert len(pristine) == 0x18C000
    assert not any(pristine[0x18B000:])                     # the new raw data is zeros
    hdr = pristine[0x2C0:0x2E8]                             # the new section header
    assert hdr[:8] == b".wzoom\0\0"
    _, rva, rs, rp = struct.unpack_from("<4I", hdr, 8)
    assert (rva, rs, rp) == (0x20E000, 0x1000, 0x18B000)
    assert struct.unpack_from("<I", hdr, 36)[0] == 0x60000020
    # Everything else is byte-identical except NumberOfSections and SizeOfImage.
    diff = [i for i in range(0x18B000) if pristine[i] != before[i]]
    allowed = set(range(pe + 6, pe + 8)) | set(range(pe + 24 + 56, pe + 24 + 60)) \
        | set(range(0x2C0, 0x2E8))
    assert set(diff) <= allowed


def _image_loads(path):
    """Map `path` as an image the way the Windows loader lays sections out.

    LOAD_LIBRARY_AS_IMAGE_RESOURCE (0x20), because this Python is 64-bit and
    no 64-bit process can load a 32-bit image normally (error 193, pristine
    included). 0x20 still validates the section table against SizeOfImage
    and the raw data: a header with SizeOfImage not grown, an overlapping
    RVA or missing raw data all fail it.
    """
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.LoadLibraryExW.restype = ctypes.c_void_p
    k32.LoadLibraryExW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32]
    k32.FreeLibrary.argtypes = [ctypes.c_void_p]
    h = k32.LoadLibraryExW(str(path), None, 0x20)
    if h:
        k32.FreeLibrary(h)
    return bool(h)


@needs_game
@pytest.mark.skipif(sys.platform != "win32", reason="Windows loader")
def test_windows_loader_maps_it(pristine, tmp_path):
    name, _, _, raw = pb.WIDE_SECTION
    pb.add_section(pristine, name, raw)
    path = tmp_path / "BeachLife.exe"
    path.write_bytes(pristine)
    assert _image_loads(path)


@needs_game
@pytest.mark.skipif(sys.platform != "win32", reason="Windows loader")
def test_windows_loader_rejects_an_ungrown_image(pristine, tmp_path):
    """The loader check has teeth: forgetting SizeOfImage is caught."""
    name, _, _, raw = pb.WIDE_SECTION
    pb.add_section(pristine, name, raw)
    pe = struct.unpack_from("<I", pristine, 0x3C)[0]
    struct.pack_into("<I", pristine, pe + 24 + 56, 0x20E000)
    path = tmp_path / "BeachLife.exe"
    path.write_bytes(pristine)
    assert not _image_loads(path)


@needs_game
def test_refuses_a_second_call(pristine):
    name, _, _, raw = pb.WIDE_SECTION
    pb.add_section(pristine, name, raw)
    with pytest.raises(ValueError):
        pb.add_section(pristine, name, raw)


@needs_game
def test_refuses_a_file_with_an_overlay(pristine):
    pristine += b"\0" * 16
    with pytest.raises(ValueError):
        pb.add_section(pristine, b".hudsc", 0x1000)


@needs_game
def test_hudsc_alone_takes_the_fifth_slot(pristine):
    off, va, size = pb.hud_section(pristine)
    assert (off, va, size) == (0x18B000, 0x0060E000, pb.HUDSC_SIZE)
    assert pb.hud_section(pristine) == (off, va, size)      # found, not added again
    _, nsec, soi = headers(pristine)
    assert (nsec, soi, len(pristine)) == (5, 0x20E000 + pb.HUDSC_SIZE,
                                         0x18B000 + pb.HUDSC_SIZE)


@needs_game
def test_hudsc_stacks_after_wzoom(pristine):
    before = bytes(pristine)
    name, _, _, raw = pb.WIDE_SECTION
    assert pb.add_section(pristine, name, raw) == (0x18B000, 0x0060E000)
    off, va, size = pb.hud_section(pristine)
    assert (off, va) == (0x18C000, 0x0060F000)
    pe, nsec, soi = headers(pristine)
    assert (nsec, soi, len(pristine)) == (6, 0x20F000 + pb.HUDSC_SIZE,
                                         0x18C000 + pb.HUDSC_SIZE)
    hdr = pristine[0x2E8:0x310]
    assert hdr[:8] == b".hudsc\0\0"
    vs, rva, rs, rp = struct.unpack_from("<4I", hdr, 8)
    assert (vs, rva, rs, rp) == (pb.HUDSC_SIZE, 0x20F000, pb.HUDSC_SIZE, 0x18C000)
    assert struct.unpack_from("<I", hdr, 36)[0] == 0x60000020
    assert not any(pristine[0x18B000:])
    diff = [i for i in range(0x18B000) if pristine[i] != before[i]]
    allowed = set(range(pe + 6, pe + 8)) | set(range(pe + 24 + 56, pe + 24 + 60))         | set(range(0x2C0, 0x310))
    assert set(diff) <= allowed


@needs_game
@pytest.mark.skipif(sys.platform != "win32", reason="Windows loader")
def test_windows_loader_maps_both_sections(pristine, tmp_path):
    name, _, _, raw = pb.WIDE_SECTION
    pb.add_section(pristine, name, raw)
    pb.hud_section(pristine)
    path = tmp_path / "BeachLife.exe"
    path.write_bytes(pristine)
    assert _image_loads(path)
