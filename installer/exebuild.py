"""Is this exe the v1.1 build the remaster's patch file is made for?

The patch file holds a hash over a set of virtual-address ranges of the
original exe (`blp.PatchFile.build_ranges`, `.build_hash`). The SecuROM-wrapped
v1.1 exe that Eidos' Polish 1.1 patch makes on the European pressing is the
same build: its `.text`, `.rdata` and `.data` are the same bytes, but its
later sections sit elsewhere. So the ranges are located through the PE
section headers, never by file offset. (The exe Eidos' European and UK 1.1
patches make is another build: its `.rdata` and `.data` differ, so it fails
the hash.) Read-only: the exe, and a wrapper's sections beyond the headers, are
never written or interpreted.
"""
import functools
import struct
import sys
from pathlib import Path

from installer import blp


def _sections(data: bytes):
    """(image base, [(rva, virtual size, raw offset, raw size)]), or None."""
    try:
        if data[:2] != b"MZ":
            return None
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        if data[pe:pe + 4] != b"PE\0\0":
            return None
        count = struct.unpack_from("<H", data, pe + 6)[0]
        optional = struct.unpack_from("<H", data, pe + 20)[0]
        base = struct.unpack_from("<I", data, pe + 24 + 28)[0]
        table = pe + 24 + optional
        out = []
        for i in range(count):
            _vs, vsize, rva, rsize, raw = (0,) + struct.unpack_from(
                "<IIII", data, table + 40 * i + 8)
            out.append((rva, vsize, raw, rsize))
        return base, out
    except struct.error:
        return None


def build_hash(exe, ranges) -> int | None:
    """The patch file's build hash of the file `exe` (`build_hash_bytes`);
    None when it cannot be read."""
    try:
        data = Path(exe).read_bytes()
    except OSError:
        return None
    return build_hash_bytes(data, ranges)


def build_hash_bytes(data: bytes, ranges) -> int | None:
    """The patch file's build hash of an exe's bytes over `ranges` ((va,
    length), ...), each located through the section headers. Bytes past a
    section's raw data (its zero-filled tail) hash as zeros. None for no
    readable PE or a range that is not wholly inside one section."""
    found = _sections(data)
    if found is None:
        return None
    base, sections = found
    h = blp.FNV_BASIS
    for va, n in ranges:
        rva = va - base
        for s_rva, vsize, raw, rsize in sections:
            if s_rva <= rva and rva + n <= s_rva + max(vsize, rsize):
                at = rva - s_rva
                got = data[raw + at:raw + min(at + n, rsize)] if at < rsize else b""
                if len(got) != min(n, max(rsize - at, 0)):
                    return None       # the raw data runs past the file
                h = blp.fnv64(got + bytes(n - len(got)), h)
                break
        else:
            return None
    return h


def _loader_dirs() -> list[Path]:
    """Where the patch files are: the frozen payload's `loader`, or the
    development tree's `assets/loader`."""
    if getattr(sys, "frozen", False):
        return [Path(sys._MEIPASS) / "payload" / "loader"]   # noqa: SLF001
    return [Path(__file__).resolve().parents[1] / "assets" / "loader"]


@functools.lru_cache(maxsize=1)
def _build():
    """The (ranges, hash) every patch-file variant shares, from the first
    `.blp` found; None when there is none or it does not load."""
    for folder in _loader_dirs():
        for path in sorted(folder.glob("*.blp")):
            try:
                pf = blp.load(path.read_bytes())
            except (OSError, blp.BlpError):
                return None
            return pf.build_ranges, pf.build_hash
    return None


def is_v11(exe) -> bool:
    """Whether the file `exe` is the v1.1 build the patch file is made for,
    wrapped or not. False for anything else, and when no patch file is
    found."""
    build = _build()
    if build is None:
        return False
    ranges, want = build
    return build_hash(exe, ranges) == want


def is_v11_bytes(data: bytes) -> bool:
    """`is_v11` for an exe's bytes in memory: the official update's rebuilt
    exe is checked this way before anything is written."""
    build = _build()
    if build is None:
        return False
    ranges, want = build
    return build_hash_bytes(data, ranges) == want
