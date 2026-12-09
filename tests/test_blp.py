"""The patch file (installer/blp.py): the version-1 format, its damage checks,
the sea slot, and the Python model of what the loader DLL does with it. No
game needed: everything here is hand-made."""
import struct

import pytest

from installer import blp

BLOCK_VA = 0x00700000
TEXT_VA, DATA_VA = 0x00401000, 0x00500000


def text_bytes():
    return bytes(range(0x100))


def data_bytes():
    d = bytearray(0x100)
    d[:0x40] = bytes((7 * i + 3) & 0xFF for i in range(0x40))   # the build range
    return bytes(d)          # 0x80..0x8C import slots, 0xC0..0x100 zero range


def site_orig():
    return text_bytes()[0x10:0x18]


def make_pf(flags=3):
    # a call from .text into the block: its rel32 moves with the block (+)
    call = b"\xe8" + struct.pack("<i", BLOCK_VA + 0x700 - (TEXT_VA + 0x15)) + b"\x90" * 3
    block = bytearray(0x800)
    block[0x700:0x705] = b"\xe9" + struct.pack("<i", TEXT_VA - (BLOCK_VA + 0x705))  # (-)
    block[0x710:0x714] = struct.pack("<I", BLOCK_VA + 0x780)                       # (+)
    block[0x780:0x78C] = b"our own code"
    return blp.PatchFile(
        flags=flags,
        build_hash=blp.fnv64(data_bytes()[:0x40]),
        build_ranges=((DATA_VA, 0x40),),
        block_va=BLOCK_VA,
        block=bytes(block),
        sea=(0, 0x660),
        sites=(blp.Site(TEXT_VA + 0x10, blp.fnv64(site_orig()), call),
               blp.Site(TEXT_VA + 0x40, blp.fnv64(text_bytes()[0x40:0x42]), b"\xeb\xfe")),
        relocs=(blp.Reloc(TEXT_VA + 0x11, +1), blp.Reloc(BLOCK_VA + 0x701, -1),
                blp.Reloc(BLOCK_VA + 0x710, +1)),
        imports=(blp.Import(DATA_VA + 0x80, "KERNEL32.dll", "LoadLibraryA"),
                 blp.Import(DATA_VA + 0x84, "KERNEL32.dll", "GetProcAddress"),
                 blp.Import(DATA_VA + 0x88, "USER32.dll", "MessageBoxA")),
        zero_ranges=((DATA_VA + 0xC0, 0x40),),
        trigger_ret=0x004EE959,
        status_va=0x0060BFF8)


def make_mem():
    return blp.Memory({TEXT_VA: text_bytes(), DATA_VA: data_bytes()})


def reseal(data):
    return blp.seal(bytes(data))


def header(data):
    return dict(zip(
        ("n_sites", "n_relocs", "n_imports", "n_zero", "n_build"),
        struct.unpack_from("<5I", data, 0x34)))


# --- hash -----------------------------------------------------------------

def test_fnv64_is_fnv1a_64():
    assert blp.fnv64(b"") == 0xCBF29CE484222325
    assert blp.fnv64(b"a") == 0xAF63DC4C8601EC8C
    assert blp.fnv64(b"foobar") == 0x85944171F73967E8


# --- the format -----------------------------------------------------------

def test_dump_load_round_trip():
    pf = make_pf()
    data = blp.dump(pf)
    assert blp.load(data) == pf
    assert blp.dump(blp.load(data)) == data


def test_the_header_is_the_contract():
    pf = make_pf(flags=2)
    data = blp.dump(pf)
    assert data[:4] == b"BLRP"
    (version, size, flags) = struct.unpack_from("<3I", data, 4)
    assert (version, size, flags) == (1, len(data), 2)
    checksum, build_hash = struct.unpack_from("<2Q", data, 0x10)
    assert checksum == blp.fnv64(data[:0x10] + bytes(8) + data[0x18:])
    assert build_hash == pf.build_hash
    block_va, block_size, block_off, sea_off, sea_len = struct.unpack_from("<5I", data, 0x20)
    assert (block_va, block_size, sea_off, sea_len) == (BLOCK_VA, 0x800, 0, 0x660)
    assert data[block_off:block_off + block_size] == pf.block
    assert block_off + block_size == len(data)
    assert header(data) == {"n_sites": 2, "n_relocs": 3, "n_imports": 3,
                            "n_zero": 1, "n_build": 1}
    assert struct.unpack_from("<2I", data, 0x48) == (0x004EE959, 0x0060BFF8)
    # the tables start at 0x50: sites, relocs, imports, zero ranges, build ranges
    va, length, orig, data_off = struct.unpack_from("<IIQI", data, 0x50)
    assert (va, length, orig) == (TEXT_VA + 0x10, 8, blp.fnv64(site_orig()))
    assert data[data_off:data_off + 8] == pf.sites[0].new
    relocs = 0x50 + 2 * 20
    file_off, sign = struct.unpack_from("<Ii", data, relocs)
    assert (file_off, sign) == (data_off + 1, 1)
    file_off, sign = struct.unpack_from("<Ii", data, relocs + 8)
    assert (file_off, sign) == (block_off + 0x701, -1)
    imports = relocs + 3 * 8
    slot, dll_off, name_off = struct.unpack_from("<3I", data, imports)
    assert slot == DATA_VA + 0x80
    assert data[dll_off:data.index(b"\0", dll_off)] == b"KERNEL32.dll"
    assert data[name_off:data.index(b"\0", name_off)] == b"LoadLibraryA"
    zero = imports + 3 * 12
    assert struct.unpack_from("<2I", data, zero) == (DATA_VA + 0xC0, 0x40)
    assert struct.unpack_from("<2I", data, zero + 8) == (DATA_VA, 0x40)


def test_the_original_bytes_are_not_in_the_file():
    data = blp.dump(make_pf())
    assert site_orig() not in data


def damaged(mutate, seal=True):
    data = bytearray(blp.dump(make_pf()))
    mutate(data)
    return reseal(data) if seal else bytes(data)


@pytest.mark.parametrize("mutate", [
    lambda d: d.__setitem__(slice(0, 4), b"BLRQ"),
    lambda d: struct.pack_into("<I", d, 4, 2),
    lambda d: struct.pack_into("<I", d, 8, len(d) + 1),
    lambda d: struct.pack_into("<I", d, 0x2C, 0x200),           # sea past the block
    lambda d: struct.pack_into("<I", d, 0x24, 0x801),           # block past the end
    lambda d: struct.pack_into("<I", d, 0x28, len(d)),          # block_off past the end
    lambda d: struct.pack_into("<I", d, 0x34, 0x1000),          # n_sites past the end
    lambda d: struct.pack_into("<I", d, 0x50 + 16, len(d) - 4),  # site bytes past the end
    lambda d: struct.pack_into("<I", d, 0x50 + 40, len(d)),     # reloc past the end
    lambda d: struct.pack_into("<I", d, 0x50 + 40, 0x50),       # reloc in no site, not the block
    lambda d: struct.pack_into("<i", d, 0x50 + 44, 2),          # sign not +-1
    lambda d: struct.pack_into("<I", d, 0x50 + 64 + 4, len(d) + 3),   # dll name past the end
    lambda d: (d.__setitem__(-1, 0x41),                          # name not terminated
               struct.pack_into("<I", d, 0x50 + 64 + 8, len(d) - 1)),
    lambda d: struct.pack_into("<I", d, 0x44, 0x1000),          # n_build past the end
], ids=["magic", "version", "size", "sea", "block size", "block off", "n_sites",
        "site data", "reloc off", "reloc outside", "sign", "dll name", "unterminated",
        "n_build"])
def test_damage_is_refused(mutate):
    with pytest.raises(blp.BlpError):
        blp.load(damaged(mutate))


@pytest.mark.parametrize("field,value", [(0x48, 0x004EE95A), (0x4C, 0x0060BFF4)],
                         ids=["trigger_ret", "status_va"])
def test_a_file_for_another_trigger_or_status_is_refused(field, value):
    """The format fixes trigger_ret and status_va; the loader is built for
    those values and reads no other file."""
    with pytest.raises(blp.BlpError):
        blp.load(damaged(lambda d: struct.pack_into("<I", d, field, value)))
    assert (blp.TRIGGER_RET, blp.STATUS_VA) == (0x004EE959, 0x0060BFF8)


SITES, IMPORTS, ZERO = 0x50, 0x50 + 2 * 20 + 3 * 8, 0x50 + 2 * 20 + 3 * 8 + 3 * 12


@pytest.mark.parametrize("mutate", [
    lambda d: struct.pack_into("<I", d, SITES, 0x0060BFFC),       # 8 bytes: to 0x0060C004
    lambda d: struct.pack_into("<I", d, SITES, 0xFFFFFFFC),       # wraps past 4 GB
    lambda d: struct.pack_into("<I", d, IMPORTS, 0x0060BFFE),     # slot to 0x0060C002
    lambda d: struct.pack_into("<I", d, IMPORTS + 12, 0x0060C000),
    lambda d: struct.pack_into("<I", d, ZERO, 0x0060BFC1),        # 0x40 bytes: to 0x0060C001
    lambda d: struct.pack_into("<2I", d, ZERO, 0x0060B000, 0xFFFFF000),
], ids=["site", "site wraps", "slot", "slot at the end", "zero range", "zero range wraps"])
def test_nothing_the_loader_writes_or_clears_is_past_the_image_end(mutate):
    """The loader writes the sites and the import slots and reads the zero
    ranges as the game's own memory, which ends at 0x0060C000 (.data's end;
    .rsrc follows): any of them that ends past it is a damaged file."""
    assert blp.IMAGE_END == 0x0060C000
    with pytest.raises(blp.BlpError):
        blp.load(damaged(mutate))


def test_a_range_that_ends_exactly_at_the_image_end_is_read():
    """The shipped zero range is 0x0060B344..0x0060C000."""
    data = damaged(lambda d: struct.pack_into("<I", d, ZERO, 0x0060BFC0))
    assert blp.load(data).zero_ranges == ((0x0060BFC0, 0x40),)
    data = damaged(lambda d: struct.pack_into("<I", d, IMPORTS, 0x0060BFFC))
    assert blp.load(data).imports[0].slot_va == 0x0060BFFC


@pytest.mark.parametrize("at", [0x52, 0x53], ids=["in the site table", "empty"])
def test_a_string_inside_the_tables_is_refused(at):
    """Strings lie between the tables' end and the block, not in the tables
    (here a NUL-terminated run of the site table: the site's va bytes)."""
    data = damaged(lambda d: struct.pack_into("<I", d, IMPORTS + 8, at))
    assert bytes(data[at:data.index(b"\0", at)]).isascii()
    with pytest.raises(blp.BlpError):
        blp.load(data)


def test_a_file_over_the_loaders_cap_is_refused():
    """The loader reads at most MAX_FILE bytes (loader.c BLR_MAX_FILE); a
    larger file, well-formed otherwise, is damaged for both."""
    assert blp.MAX_FILE == 1 << 20
    pf = make_pf()
    pad = blp.MAX_FILE - len(blp.dump(pf))
    big = blp.PatchFile(**{**pf.__dict__, "block": pf.block + bytes(pad)})
    assert len(blp.dump(big)) == blp.MAX_FILE
    blp.load(blp.dump(big))                          # exactly the cap: read
    bigger = blp.PatchFile(**{**pf.__dict__, "block": pf.block + bytes(pad + 4)})
    with pytest.raises(blp.BlpError):
        blp.load(blp.dump(bigger))


def test_a_flipped_byte_anywhere_is_refused():
    data = blp.dump(make_pf())
    for at in (0, 0x0C, 0x18, 0x50, len(data) // 2, len(data) - 1):
        bad = bytearray(data)
        bad[at] ^= 0x01
        with pytest.raises(blp.BlpError):
            blp.load(bytes(bad))


def boundaries(data):
    h = header(data)
    out = [0, 0x10, 0x50]
    for n, size in ((h["n_sites"], 20), (h["n_relocs"], 8), (h["n_imports"], 12),
                    (h["n_zero"], 8), (h["n_build"], 8)):
        out.append(out[-1] + n * size)
    block_off = struct.unpack_from("<I", data, 0x28)[0]
    out += [block_off, block_off + 0x10, len(data) - 1]
    return out


def test_a_cut_file_is_refused_at_every_table_boundary():
    data = blp.dump(make_pf())
    for cut in boundaries(data):
        with pytest.raises(blp.BlpError):
            blp.load(data[:cut])
        if cut >= 0x50:
            # even with the size and the checksum made to agree with the cut
            bad = bytearray(data[:cut])
            struct.pack_into("<I", bad, 8, cut)
            with pytest.raises(blp.BlpError):
                blp.load(reseal(bad))


def test_with_sea_changes_only_the_slot_and_the_checksum():
    data = blp.dump(make_pf())
    table = bytes((i * 5 + 1) & 0xFF for i in range(0x600))
    keys = bytes(range(1, 97))
    out = blp.with_sea(data, table, keys)
    assert len(out) == len(data)
    block_off = struct.unpack_from("<I", data, 0x28)[0]
    diff = [i for i in range(len(data)) if data[i] != out[i]]
    assert diff
    assert all(0x10 <= i < 0x18 or block_off <= i < block_off + 0x660 for i in diff)
    pf = blp.load(out)
    assert pf.block[:0x600] == table and pf.block[0x600:0x660] == keys
    assert pf.block[0x660:] == make_pf().block[0x660:]
    with pytest.raises(ValueError):
        blp.with_sea(data, table[:-1], keys)
    with pytest.raises(blp.BlpError):
        blp.with_sea(data[:-1], table, keys)


# --- the model ------------------------------------------------------------

def test_memory_reads_and_writes_its_regions():
    mem = make_mem()
    assert mem.read(TEXT_VA + 0x10, 3) == bytes((0x10, 0x11, 0x12))
    mem.write(DATA_VA + 0xFE, b"\x01\x02")
    assert mem.read(DATA_VA + 0xFE, 2) == b"\x01\x02"
    with pytest.raises(IndexError):
        mem.read(DATA_VA + 0xFF, 2)
    with pytest.raises(IndexError):
        mem.write(0x00600000, b"\0")


def test_apply_writes_the_sites_and_relocates_by_both_signs():
    pf, mem = make_pf(), make_mem()
    base = BLOCK_VA + 0x12000
    block = blp.apply(pf, mem, base)
    delta = base - BLOCK_VA
    # the call reaches the moved block
    call = mem.read(TEXT_VA + 0x10, 8)
    assert call[0] == 0xE8
    assert TEXT_VA + 0x15 + struct.unpack_from("<i", call, 1)[0] == base + 0x700
    assert mem.read(TEXT_VA + 0x40, 2) == b"\xeb\xfe"
    # the jump back still reaches .text, the pointer follows the block
    assert base + 0x705 + struct.unpack_from("<i", block, 0x701)[0] == TEXT_VA
    assert struct.unpack_from("<I", block, 0x710)[0] == base + 0x780
    assert block[0x780:0x78C] == b"our own code"
    assert len(block) == 0x800
    # nothing else moved: the import slots stay as they were (zero)
    assert mem.read(DATA_VA, 0x100) == data_bytes()
    untouched = bytearray(text_bytes())
    untouched[0x10:0x18] = call
    untouched[0x40:0x42] = b"\xeb\xfe"
    assert mem.read(TEXT_VA, 0x100) == bytes(untouched)
    assert delta == 0x12000


def test_apply_at_block_va_writes_the_file_bytes():
    pf, mem = make_pf(), make_mem()
    block = blp.apply(pf, mem, BLOCK_VA)
    assert block == pf.block
    assert mem.read(TEXT_VA + 0x10, 8) == pf.sites[0].new


def refused(mem_mutate):
    pf, mem = make_pf(), make_mem()
    mem_mutate(mem)
    before = {va: bytes(b) for va, b in mem.regions.items()}
    with pytest.raises(blp.Refused) as exc:
        blp.apply(pf, mem, BLOCK_VA + 0x10000)
    assert {va: bytes(b) for va, b in mem.regions.items()} == before
    return exc.value


def test_a_wrong_build_byte_is_refused_with_3():
    exc = refused(lambda m: m.write(DATA_VA + 0x3F, b"\xAA"))
    assert (exc.reason, exc.va) == (3, DATA_VA)


def test_a_wrong_original_byte_is_refused_with_4():
    exc = refused(lambda m: m.write(TEXT_VA + 0x41, b"\x00"))
    assert (exc.reason, exc.va) == (4, TEXT_VA + 0x40)


def test_a_used_import_slot_is_refused_with_5():
    exc = refused(lambda m: m.write(DATA_VA + 0x86, b"\x01"))
    assert (exc.reason, exc.va) == (5, DATA_VA + 0x84)


def test_a_non_zero_zero_range_is_refused_with_5():
    exc = refused(lambda m: m.write(DATA_VA + 0xF0, b"\x01"))
    assert (exc.reason, exc.va) == (5, DATA_VA + 0xF0)


def test_refused_names_its_reason():
    exc = blp.Refused(4, 0x00401234)
    assert "different code" in str(exc) and "0x00401234" in str(exc)
    assert blp.REASONS[1:] == ("no patch file", "damaged patch file",
                               "another build of the game", "different code",
                               "memory in use", "out of memory", "not applied")


def test_report_hashes_sites_build_and_block():
    pf, mem = make_pf(), make_mem()
    before = blp.report(pf, mem, None)
    assert before == {
        "sites": "%016X" % blp.fnv64(site_orig() + text_bytes()[0x40:0x42]),
        "build": "%016X" % blp.fnv64(data_bytes()[:0x40]),
        "block": "%016X" % 0}
    block = blp.apply(pf, mem, BLOCK_VA + 0x10000)
    after = blp.report(pf, mem, block)
    assert after["sites"] == "%016X" % blp.fnv64(
        mem.read(TEXT_VA + 0x10, 8) + mem.read(TEXT_VA + 0x40, 2))
    assert after["build"] == before["build"]
    assert after["block"] == "%016X" % blp.fnv64(block)


def test_variant_name():
    assert blp.variant_name(True, True) == "BeachLifeRemaster-c1k1.blp"
    assert blp.variant_name(False, True) == "BeachLifeRemaster-c0k1.blp"
    assert blp.variant_name(True, False) == "BeachLifeRemaster-c1k0.blp"
    assert blp.variant_name(False, False) == "BeachLifeRemaster-c0k0.blp"


def test_memory_from_exe_maps_sections_at_their_addresses():
    # a two-section PE: .text 0x1800 bytes of virtual size, 0x200 raw;
    # .data 0x10 virtual, 0x200 raw (raw beyond the page is not mapped)
    pe = 0x80
    img = bytearray(0x600)
    img[:2] = b"MZ"
    struct.pack_into("<I", img, 0x3C, pe)
    img[pe:pe + 4] = b"PE\0\0"
    struct.pack_into("<H", img, pe + 6, 2)
    struct.pack_into("<H", img, pe + 20, 0xE0)
    opt = pe + 24
    struct.pack_into("<I", img, opt + 28, 0x00400000)
    struct.pack_into("<I", img, opt + 32, 0x1000)
    table = opt + 0xE0
    for i, (name, vs, rva, rs, rp) in enumerate(((b".text", 0x1800, 0x1000, 0x200, 0x200),
                                                  (b".data", 0x10, 0x3000, 0x200, 0x400))):
        o = table + 40 * i
        img[o:o + len(name)] = name
        struct.pack_into("<4I", img, o + 8, vs, rva, rs, rp)
    img[0x200:0x400] = b"\x11" * 0x200
    img[0x400:0x600] = b"\x22" * 0x200
    mem = blp.Memory.from_exe(bytes(img))
    assert mem.read(0x00401000, 0x200) == b"\x11" * 0x200
    assert mem.read(0x00401200, 0xE00) == bytes(0xE00)       # zero-filled
    assert mem.read(0x00403000, 0x200) == b"\x22" * 0x200
    assert mem.read(0x00403200, 0xE00) == bytes(0xE00)       # raw past vsize: zero
    with pytest.raises(IndexError):
        mem.read(0x00404000, 1)
