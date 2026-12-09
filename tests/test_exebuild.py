"""The build hash read through the PE section headers: the wrapped v1.1 exe
and the English original are the same build, the wrapped v1.0 exe is not."""
import hashlib
import struct
import sys

import pytest

from installer import blp, exebuild
from paths import PRISTINE_EXE, ROOT, V10_DIR, have_v10

LOADER_DIR = ROOT / "assets" / "loader"
V11_EXE_MD5 = "0a79e6487d1a564fc40b60bc5161b049"

needs_pristine = pytest.mark.skipif(not PRISTINE_EXE.is_file(),
                                    reason=f"needs {PRISTINE_EXE}")
needs_v10 = pytest.mark.skipif(not have_v10(), reason=f"needs {V10_DIR}")


@pytest.fixture(scope="module")
def pf():
    return blp.load(sorted(LOADER_DIR.glob("*.blp"))[0].read_bytes())


@needs_pristine
def test_the_english_exe_hashes_to_the_patch_files_build_hash(pf):
    assert exebuild.build_hash(PRISTINE_EXE, pf.build_ranges) == pf.build_hash
    assert exebuild.is_v11(PRISTINE_EXE)


def test_the_wrapped_v11_exe_hashes_the_same(pf, wrapped_v11_exe):
    assert hashlib.md5(wrapped_v11_exe.read_bytes()).hexdigest() == V11_EXE_MD5
    assert exebuild.build_hash(wrapped_v11_exe, pf.build_ranges) == pf.build_hash
    assert exebuild.is_v11(wrapped_v11_exe)


@needs_v10
def test_the_wrapped_v10_exe_does_not(pf):
    exe = V10_DIR / "BeachLife.exe"
    assert exebuild.build_hash(exe, pf.build_ranges) != pf.build_hash
    assert not exebuild.is_v11(exe)


def test_make_cursors_finds_rsrc_in_the_wrapped_exe(wrapped_v11_exe):
    # Already true of the unchanged tool: kept as a pin.
    sys.path.insert(0, str(ROOT / "scripts"))
    import make_cursors
    rva, raw = make_cursors.rsrc_section(wrapped_v11_exe.read_bytes())
    assert (rva, raw) == (0x2AB000, 0x228000)


def _pe(sections, image_base=0x400000):
    """A tiny PE: sections = [(name, rva, vsize, raw_size, data)]."""
    pe = 0x80
    head = bytearray(0x400)
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, pe)
    head[pe:pe + 4] = b"PE\0\0"
    struct.pack_into("<H", head, pe + 6, len(sections))
    struct.pack_into("<H", head, pe + 20, 224)
    struct.pack_into("<I", head, pe + 24 + 28, image_base)
    body = bytearray()
    for i, (name, rva, vsize, raw_size, data) in enumerate(sections):
        o = pe + 24 + 224 + 40 * i
        head[o:o + 8] = name.ljust(8, b"\0")
        raw = 0x400 + len(body)
        struct.pack_into("<IIII", head, o + 8, vsize, rva, raw_size, raw)
        body += data.ljust(raw_size, b"\0")
    return bytes(head) + bytes(body)


def test_a_range_is_found_through_the_section_headers(tmp_path):
    exe = tmp_path / "a.exe"
    exe.write_bytes(_pe([(b".text", 0x1000, 0x20, 0x20, bytes(range(32)))]))
    want = blp.fnv64(bytes(range(4, 12)))
    assert exebuild.build_hash(exe, [(0x401004, 8)]) == want


def test_a_range_in_the_zero_filled_tail_hashes_zeros(tmp_path):
    exe = tmp_path / "a.exe"
    exe.write_bytes(_pe([(b".data", 0x1000, 0x100, 0x10, b"\x07" * 16)]))
    want = blp.fnv64(b"\x07" * 4 + bytes(12))
    assert exebuild.build_hash(exe, [(0x401000 + 12, 16)]) == want


def test_a_range_outside_every_section_is_none(tmp_path):
    exe = tmp_path / "a.exe"
    exe.write_bytes(_pe([(b".text", 0x1000, 0x20, 0x20, b"x" * 32)]))
    assert exebuild.build_hash(exe, [(0x405000, 4)]) is None
    assert exebuild.build_hash(exe, [(0x401018, 16)]) is None   # runs off the end


def test_no_pe_is_none(tmp_path):
    f = tmp_path / "x.exe"
    f.write_bytes(b"not a pe" * 100)
    assert exebuild.build_hash(f, [(0x401000, 4)]) is None
    assert exebuild.build_hash(tmp_path / "missing.exe", [(0x401000, 4)]) is None
    assert not exebuild.is_v11(f)


def test_without_a_patch_file_is_v11_is_false_and_does_not_raise(tmp_path, monkeypatch):
    monkeypatch.setattr(exebuild, "_loader_dirs", lambda: [tmp_path])
    exebuild._build.cache_clear()
    try:
        assert not exebuild.is_v11(PRISTINE_EXE)
        assert not exebuild.is_v11_bytes(b"MZ")
    finally:
        exebuild._build.cache_clear()


# --- the hash of bytes in memory (C1's guard in runner.update_to_v11) --------

def test_the_bytes_hash_is_the_files(tmp_path):
    data = _pe([(b".text", 0x1000, 0x20, 0x20, bytes(range(32)))])
    exe = tmp_path / "a.exe"
    exe.write_bytes(data)
    for ranges in ([(0x401004, 8)], [(0x405000, 4)]):
        assert exebuild.build_hash_bytes(data, ranges) == \
            exebuild.build_hash(exe, ranges)
    assert exebuild.build_hash_bytes(b"not a pe", [(0x401000, 4)]) is None


@needs_pristine
def test_is_v11_bytes_takes_the_build_and_nothing_else():
    data = PRISTINE_EXE.read_bytes()
    assert exebuild.is_v11_bytes(data)
    changed = bytearray(data)
    changed[0xF3314] ^= 0x01                   # inside the first hash range
    assert not exebuild.is_v11_bytes(bytes(changed))
    assert not exebuild.is_v11_bytes(b"")


# --- the European and UK patches make another build ---------------------------
#
# Eidos' European and UK 1.1 patches (eubeachlifep1.zip, ukbeachlifep1.zip)
# are not candidates: the exe they write is not the build the patch file is
# made for. Shown from the zips alone, without those pressings' v1.0 exe: a
# delta's literal bytes (the ones it inserts) do not depend on the old file,
# so the delta is applied to two made-up old files (all 0x00, all 0xFF) and
# the bytes both outputs share are the literals. Limit: the literals are
# compared at the supported build's file offsets, and the section table
# that places them partly comes from the old file; the Polish patch, the
# control, passes the same comparison.

def _exe_literals(zip_name):
    from installer import v11patch
    from paths import PATCH_ZIPS, have_patch
    if not have_patch(zip_name):
        pytest.skip(f"needs {zip_name} in {PATCH_ZIPS}")
    patch = v11patch.read_zip(PATCH_ZIPS / zip_name)
    entry = next(e for e in patch.entries if e.name.lower() == "beachlife.exe")
    assert not entry.whole and len(entry.sources) == 1
    _, old_size, offset, length = entry.sources[0]
    blob = patch.payload[offset:offset + length]
    cmds, p = v11patch._sub_stream(blob, 0)
    lits, _ = v11patch._sub_stream(blob, p)
    zeros = v11patch._apply_delta(bytes(old_size), cmds, lits)
    ones = v11patch._apply_delta(b"\xff" * old_size, cmds, lits)
    assert len(zeros) == len(ones) == entry.new_size
    return zeros, bytes(a == b for a, b in zip(zeros, ones))


@pytest.mark.parametrize("zip_name", ["eubeachlifep1.zip", "ukbeachlifep1.zip"])
def test_the_other_patches_section_table_is_not_the_builds(zip_name):
    """`.rdata`'s and `.data`'s virtual sizes, at file 0x250 and 0x278, are
    literals of both deltas: 0x86DC and 0x10F354, not the build's 0x86A4 and
    0x10F344."""
    out, literal = _exe_literals(zip_name)
    assert literal[0x250] and out[0x250] == 0xDC          # 0x86A4's low byte: 0xA4
    assert literal[0x278] and literal[0x279]
    assert out[0x278:0x27A] == b"\x54\xf3"                 # 0x10F344's: 44 F3


@needs_pristine
@pytest.mark.parametrize("zip_name, other", [("blife11pl.zip", False),
                                             ("eubeachlifep1.zip", True),
                                             ("ukbeachlifep1.zip", True)])
def test_no_old_exe_can_make_the_other_patches_output_the_build(pf, zip_name, other):
    """Inside the build-hash ranges, literal bytes of the European and UK
    deltas differ from the build's own (thousands of them, from the first
    range's first byte); the Polish delta's literals all agree."""
    out, literal = _exe_literals(zip_name)
    build = PRISTINE_EXE.read_bytes()
    differ = shared = 0
    for va, n in pf.build_ranges:
        for o in range(va - 0x400000, va - 0x400000 + n):
            if o < len(out) and literal[o]:
                shared += 1
                differ += out[o] != build[o]
    assert shared > 1000, shared
    assert (differ > 1000) is other, (zip_name, differ)
    if not other:
        assert differ == 0
