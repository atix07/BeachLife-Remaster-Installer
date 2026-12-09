"""The remaster's patch file (`BeachLifeRemaster.blp`), version 1, and a
Python model of what the loader DLL (`native/loader/loader.c`) does with it.

The file is the contract between this module and the DLL. Little-endian:

    +0x00  "BLRP"
    +0x04  u32 version = 1
    +0x08  u32 file size
    +0x0C  u32 flags: bit 0 cursors, bit 1 controls
    +0x10  u64 checksum: fnv64 of the whole file with these 8 bytes zero
    +0x18  u64 build hash: fnv64 of the build ranges' bytes, in order
    +0x20  u32 block_va; +0x24 u32 block_size; +0x28 u32 block_off
    +0x2C  u32 sea_off (inside the block); +0x30 u32 sea_len
    +0x34  u32 n_sites; +0x38 n_relocs; +0x3C n_imports; +0x40 n_zero;
           +0x44 n_build
    +0x48  u32 trigger_ret = 0x004EE959; +0x4C u32 status_va = 0x0060BFF8
           (fixed: `load` refuses other values, as the loader does, and a
           file over MAX_FILE bytes)
    +0x50  the tables, in this order, then the site bytes and the strings,
           then the block (the last block_size bytes of the file)

`load` also refuses, as the loader does, a site, an import slot or a zero
range that ends past IMAGE_END, and a string that does not lie between the
tables' end and the block.

    sites    20 bytes {u32 va, u32 len, u64 orig_hash, u32 data_off}
    relocs    8 bytes {u32 file_off, i32 sign}: the 4-byte field at file_off,
                      inside a site's new bytes or the block, gets
                      sign * (block address - block_va) added
    imports  12 bytes {u32 slot_va, u32 dll_off, u32 name_off}, NUL-terminated
                      ASCII
    zero, build  8 bytes {u32 va, u32 len}

Original bytes are present only as hashes (`orig_hash`, the build hash); new
bytes are the remaster's own. The hash everywhere is FNV-1a 64.

The model (`Memory`, `apply`, `report`) is the equivalence oracle for the
DLL: `apply` runs the loader's checks and writes in the same order, and
`report` hashes what the DLL's report mode hashes. On `Refused` the reason
is a code of the loader's message (`REASONS`) and `va` the address it names:
the first build range's start (3), the site's start (4), the import slot
(5) or the first non-zero byte of a zero range (5).
"""
import struct
from dataclasses import dataclass

MAGIC = b"BLRP"
VERSION = 1
HEADER = 0x50
SITE, RELOC, IMPORT, RANGE = 20, 8, 12, 8
SEA_TABLE, SEA_KEYS = 0x600, 96
# Fixed by the format: the loader is built for these and reads no other file.
TRIGGER_RET, STATUS_VA = 0x004EE959, 0x0060BFF8
# The largest file the loader reads (loader.c BLR_MAX_FILE); a version-1
# file is ~46 KB.
MAX_FILE = 1 << 20
# The end of the game's own image (.data's end; .rsrc follows): every site,
# import slot and zero range ends at or below it (loader.c BLR_IMAGE_END).
IMAGE_END = 0x0060C000

# The loader's refusal reasons, by code (index 0 unused).
REASONS = (None, "no patch file", "damaged patch file", "another build of the game",
           "different code", "memory in use", "out of memory", "not applied")

FNV_BASIS, FNV_PRIME = 0xCBF29CE484222325, 0x100000001B3
_M64 = (1 << 64) - 1


def fnv64(data: bytes, h: int = FNV_BASIS) -> int:
    """FNV-1a 64. Pass a previous result as `h` to continue a stream."""
    for b in data:
        h = ((h ^ b) * FNV_PRIME) & _M64
    return h


class BlpError(ValueError):
    """The patch file is damaged or not version 1 (the loader's reason 2)."""


class Refused(Exception):
    """The loader would refuse: nothing was written."""

    def __init__(self, reason: int, va: int):
        super().__init__(f"{REASONS[reason]} at 0x{va:08X}")
        self.reason = reason
        self.va = va


@dataclass(frozen=True)
class Site:
    va: int
    orig_hash: int
    new: bytes


@dataclass(frozen=True)
class Import:
    slot_va: int
    dll: str
    name: str


@dataclass(frozen=True)
class Reloc:
    """A 4-byte field at `va` in built coordinates: inside a site, or inside
    the block as it sits at `block_va`."""
    va: int
    sign: int


@dataclass(frozen=True)
class PatchFile:
    flags: int
    build_hash: int
    build_ranges: tuple          # ((va, len), ...)
    block_va: int
    block: bytes
    sea: tuple                   # (offset in the block, length)
    sites: tuple
    relocs: tuple
    imports: tuple
    zero_ranges: tuple           # ((va, len), ...)
    trigger_ret: int
    status_va: int


def variant_name(cursors: bool, controls: bool) -> str:
    """The committed patch file for an option set (c = cursors, k = controls)."""
    return f"BeachLifeRemaster-c{int(bool(cursors))}k{int(bool(controls))}.blp"


# --- the file ---------------------------------------------------------------

def seal(data: bytes) -> bytes:
    """`data` with its checksum field set."""
    d = bytearray(data)
    if len(d) < HEADER:
        raise BlpError("shorter than the header")
    d[0x10:0x18] = bytes(8)
    struct.pack_into("<Q", d, 0x10, fnv64(d))
    return bytes(d)


def _where(pf: PatchFile, va: int, site_offs: list, block_off: int):
    """The file offset of the 4-byte field at `va`, or None."""
    for site, off in zip(pf.sites, site_offs):
        if site.va <= va and va + 4 <= site.va + len(site.new):
            return off + va - site.va
    if pf.block_va <= va and va + 4 <= pf.block_va + len(pf.block):
        return block_off + va - pf.block_va
    return None


def dump(pf: PatchFile) -> bytes:
    """The file's bytes. Tables keep the order of `pf`."""
    tables = (HEADER + SITE * len(pf.sites) + RELOC * len(pf.relocs)
              + IMPORT * len(pf.imports) + RANGE * (len(pf.zero_ranges)
                                                    + len(pf.build_ranges)))
    body = bytearray()
    site_offs = []
    for s in pf.sites:
        site_offs.append(tables + len(body))
        body += s.new
    strings = {}
    for imp in pf.imports:
        for text in (imp.dll, imp.name):
            if text not in strings:
                strings[text] = tables + len(body)
                body += text.encode("ascii") + b"\0"
    body += bytes(-(tables + len(body)) % 4)
    block_off = tables + len(body)
    size = block_off + len(pf.block)
    off, length = pf.sea
    if off + length > len(pf.block):
        raise ValueError("the sea slot is outside the block")

    out = bytearray(MAGIC)
    out += struct.pack("<3I", VERSION, size, pf.flags)
    out += struct.pack("<2Q", 0, pf.build_hash)
    out += struct.pack("<5I", pf.block_va, len(pf.block), block_off, off, length)
    out += struct.pack("<5I", len(pf.sites), len(pf.relocs), len(pf.imports),
                       len(pf.zero_ranges), len(pf.build_ranges))
    out += struct.pack("<2I", pf.trigger_ret, pf.status_va)
    for s, o in zip(pf.sites, site_offs):
        out += struct.pack("<IIQI", s.va, len(s.new), s.orig_hash, o)
    for r in pf.relocs:
        at = _where(pf, r.va, site_offs, block_off)
        if at is None or r.sign not in (1, -1):
            raise ValueError(f"reloc at 0x{r.va:08X} is in no site and not the block")
        out += struct.pack("<Ii", at, r.sign)
    for imp in pf.imports:
        out += struct.pack("<3I", imp.slot_va, strings[imp.dll], strings[imp.name])
    for va, n in (*pf.zero_ranges, *pf.build_ranges):
        out += struct.pack("<2I", va, n)
    assert len(out) == tables
    out += body + pf.block
    return seal(bytes(out))


def _string(data: bytes, off: int, start: int, limit: int) -> str:
    """The NUL-terminated ASCII string at `off`, inside [start, limit)."""
    if not start <= off < limit:
        raise BlpError(f"a string at 0x{off:X} is outside the file")
    end = data.find(b"\0", off, limit)
    if end < 0:
        raise BlpError(f"the string at 0x{off:X} is not terminated")
    try:
        return data[off:end].decode("ascii")
    except UnicodeDecodeError as exc:
        raise BlpError(f"the string at 0x{off:X} is not ASCII") from exc


def load(data: bytes) -> PatchFile:
    """Parse and check a patch file; BlpError on any damage."""
    data = bytes(data)
    if len(data) < HEADER:
        raise BlpError("shorter than the header")
    if len(data) > MAX_FILE:
        raise BlpError(f"{len(data)} bytes, the loader reads at most {MAX_FILE}")
    if data[:4] != MAGIC:
        raise BlpError("not a patch file")
    version, size, flags = struct.unpack_from("<3I", data, 4)
    if version != VERSION:
        raise BlpError(f"version {version}, this reads {VERSION}")
    if size != len(data):
        raise BlpError(f"the header says {size} bytes, the file has {len(data)}")
    checksum, build_hash = struct.unpack_from("<2Q", data, 0x10)
    if fnv64(data[:0x10] + bytes(8) + data[0x18:]) != checksum:
        raise BlpError("checksum")
    block_va, block_size, block_off, sea_off, sea_len = struct.unpack_from("<5I", data, 0x20)
    n_sites, n_relocs, n_imports, n_zero, n_build = struct.unpack_from("<5I", data, 0x34)
    trigger_ret, status_va = struct.unpack_from("<2I", data, 0x48)
    if (trigger_ret, status_va) != (TRIGGER_RET, STATUS_VA):
        raise BlpError(f"trigger 0x{trigger_ret:08X}, status 0x{status_va:08X}: "
                       f"the format fixes 0x{TRIGGER_RET:08X}, 0x{STATUS_VA:08X}")

    tables = (HEADER + SITE * n_sites + RELOC * n_relocs + IMPORT * n_imports
              + RANGE * (n_zero + n_build))
    if tables > size:
        raise BlpError("the tables run past the end")
    if not tables <= block_off or block_off + block_size != size:
        raise BlpError("the block is not where the header says")
    if sea_off + sea_len > block_size:
        raise BlpError("the sea slot is outside the block")
    block = data[block_off:]

    at = HEADER
    sites, site_spans = [], []
    for _ in range(n_sites):
        va, n, orig, off = struct.unpack_from("<IIQI", data, at)
        at += SITE
        if not tables <= off or off + n > block_off:
            raise BlpError(f"site 0x{va:08X}: its bytes are outside the file")
        if va + n > IMAGE_END:
            raise BlpError(f"site 0x{va:08X}+{n:#x} ends past 0x{IMAGE_END:08X}")
        sites.append(Site(va, orig, data[off:off + n]))
        site_spans.append((off, va, n))
    relocs = []
    for _ in range(n_relocs):
        off, sign = struct.unpack_from("<Ii", data, at)
        at += RELOC
        if sign not in (1, -1):
            raise BlpError(f"reloc at 0x{off:X}: sign {sign}")
        if block_off <= off and off + 4 <= size:
            va = block_va + off - block_off
        else:
            for s_off, s_va, n in site_spans:
                if s_off <= off and off + 4 <= s_off + n:
                    va = s_va + off - s_off
                    break
            else:
                raise BlpError(f"reloc at 0x{off:X} is in no site and not the block")
        relocs.append(Reloc(va, sign))
    imports = []
    for _ in range(n_imports):
        slot, dll_off, name_off = struct.unpack_from("<3I", data, at)
        at += IMPORT
        if slot + 4 > IMAGE_END:
            raise BlpError(f"import slot 0x{slot:08X} ends past 0x{IMAGE_END:08X}")
        imports.append(Import(slot, _string(data, dll_off, tables, block_off),
                              _string(data, name_off, tables, block_off)))
    ranges = []
    for i in range(n_zero + n_build):
        va, n = struct.unpack_from("<2I", data, at)
        at += RANGE
        if i < n_zero and va + n > IMAGE_END:
            raise BlpError(f"zero range 0x{va:08X}+{n:#x} ends past 0x{IMAGE_END:08X}")
        ranges.append((va, n))
    return PatchFile(
        flags=flags, build_hash=build_hash,
        build_ranges=tuple(ranges[n_zero:]), block_va=block_va, block=block,
        sea=(sea_off, sea_len), sites=tuple(sites), relocs=tuple(relocs),
        imports=tuple(imports), zero_ranges=tuple(ranges[:n_zero]),
        trigger_ret=trigger_ret, status_va=status_va)


def with_sea(data: bytes, table: bytes, keys: bytes) -> bytes:
    """The file with `--wide-zoom`'s sea table and map keys written into its
    slot, and the checksum fixed. Nothing else changes."""
    if len(table) != SEA_TABLE or len(keys) != SEA_KEYS:
        raise ValueError(f"the sea wants {SEA_TABLE:#x} table bytes and {SEA_KEYS} key bytes")
    load(data)                                      # a damaged file stays refused
    block_off, sea_off, sea_len = struct.unpack_from("<3I", data, 0x28)
    if sea_len != SEA_TABLE + SEA_KEYS:
        raise BlpError(f"the sea slot is {sea_len:#x} bytes")
    d = bytearray(data)
    at = block_off + sea_off
    d[at:at + sea_len] = table + keys
    return seal(bytes(d))


# --- the model --------------------------------------------------------------

class Memory:
    """A process's memory as the loader sees it: regions by start address."""

    def __init__(self, regions: dict):
        self.regions = {va: bytearray(b) for va, b in regions.items()}

    @classmethod
    def from_exe(cls, exe: bytes) -> "Memory":
        """Each section at ImageBase + its RVA, as Windows maps it: its raw
        bytes up to its virtual size rounded up to the section alignment,
        zero-filled to that size."""
        pe = struct.unpack_from("<I", exe, 0x3C)[0]
        n = struct.unpack_from("<H", exe, pe + 6)[0]
        optsz = struct.unpack_from("<H", exe, pe + 20)[0]
        base, align = struct.unpack_from("<2I", exe, pe + 24 + 28)
        table = pe + 24 + optsz
        regions = {}
        for i in range(n):
            vs, rva, rs, rp = struct.unpack_from("<4I", exe, table + 40 * i + 8)
            size = -(-max(vs, 1) // align) * align
            raw = exe[rp:rp + min(rs, size)]
            regions[base + rva] = raw + bytes(size - len(raw))
        return cls(regions)

    def _find(self, va: int, n: int):
        for start, buf in self.regions.items():
            if start <= va and va + n <= start + len(buf):
                return buf, va - start
        raise IndexError(f"0x{va:08X}+{n:#x} is not mapped")

    def read(self, va: int, n: int) -> bytes:
        buf, at = self._find(va, n)
        return bytes(buf[at:at + n])

    def write(self, va: int, data: bytes) -> None:
        buf, at = self._find(va, len(data))
        buf[at:at + len(data)] = data


def _relocated(pf: PatchFile, block_base: int):
    """(the sites' new bytes, the block), relocated for `block_base`."""
    delta = block_base - pf.block_va
    news = [bytearray(s.new) for s in pf.sites]
    block = bytearray(pf.block)
    for r in pf.relocs:
        if pf.block_va <= r.va < pf.block_va + len(block):
            buf, at = block, r.va - pf.block_va
        else:
            i = next(i for i, s in enumerate(pf.sites)
                     if s.va <= r.va and r.va + 4 <= s.va + len(s.new))
            buf, at = news[i], r.va - pf.sites[i].va
        v = struct.unpack_from("<I", buf, at)[0]
        struct.pack_into("<I", buf, at, (v + r.sign * delta) & 0xFFFFFFFF)
    return news, bytes(block)


def apply(pf: PatchFile, mem: Memory, block_base: int) -> bytes:
    """The loader's steps 2 to 5 on the model, all or nothing.

    Checks the build ranges' hash (reason 3), every site's original bytes
    (4), the import slots and the zero ranges being zero (5); only then
    relocates the block and the sites' new bytes for `block_base` and writes
    the sites. The import slots are left as they are (the DLL resolves them;
    the model has nothing to resolve them to). Returns the relocated block.
    Raises Refused, with `mem` untouched, when a check fails."""
    h = FNV_BASIS
    for va, n in pf.build_ranges:
        h = fnv64(mem.read(va, n), h)
    if h != pf.build_hash:
        raise Refused(3, pf.build_ranges[0][0] if pf.build_ranges else 0)
    for s in pf.sites:
        if fnv64(mem.read(s.va, len(s.new))) != s.orig_hash:
            raise Refused(4, s.va)
    for imp in pf.imports:
        if any(mem.read(imp.slot_va, 4)):
            raise Refused(5, imp.slot_va)
    for va, n in pf.zero_ranges:
        got = mem.read(va, n)
        for i, b in enumerate(got):
            if b:
                raise Refused(5, va + i)

    news, block = _relocated(pf, block_base)
    for s, new in zip(pf.sites, news):
        mem.write(s.va, bytes(new))
    return block


def report(pf: PatchFile, mem: Memory, block) -> dict:
    """What the DLL's report mode writes: `sites` the hash of every site's
    current bytes, in file order, as one stream; `build` the hash of the
    build ranges; `block` the hash of the block, or 0 for none. Each as 16
    upper-case hex digits."""
    h = FNV_BASIS
    for s in pf.sites:
        h = fnv64(mem.read(s.va, len(s.new)), h)
    b = FNV_BASIS
    for va, n in pf.build_ranges:
        b = fnv64(mem.read(va, n), b)
    return {"sites": "%016X" % h, "build": "%016X" % b,
            "block": "%016X" % (fnv64(block) if block is not None else 0)}
