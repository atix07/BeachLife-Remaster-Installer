"""Spot a copy-protected (SecuROM) game exe by its PE section names.

The retail European and Polish discs install a SecuROM-wrapped BeachLife.exe:
its section table adds `.cms_t` and `.cms_d`, and most of its code is
encrypted. The official 1.1 patch keeps the wrapper. The remaster patches the
code of the unwrapped English v1.1 exe (md5 e1ba27d6...), so a wrapped exe can
never be patched, and is named as such rather than as an unknown build.

Only the header is read; nothing here raises for a file that is not a PE.
"""
import struct

# The section table of every Beach Life exe lies within the first page.
HEAD_BYTES = 0x1000
SECUROM_SECTIONS = (".cms_t", ".cms_d")


def section_names(head: bytes) -> list[str]:
    """The PE section names in `head`, or [] when it holds no whole PE header."""
    try:
        if head[:2] != b"MZ":
            return []
        pe = struct.unpack_from("<I", head, 0x3C)[0]
        if head[pe:pe + 4] != b"PE\0\0":
            return []
        count, optional = struct.unpack_from("<H", head, pe + 6)[0], \
            struct.unpack_from("<H", head, pe + 20)[0]
        table = pe + 24 + optional
        if table + 40 * count > len(head):
            return []
        return [head[table + 40 * i:table + 40 * i + 8].rstrip(b"\0").decode("latin-1")
                for i in range(count)]
    except struct.error:
        return []


def is_securom(head: bytes) -> bool:
    return any(name in SECUROM_SECTIONS for name in section_names(head))


def file_is_securom(path) -> bool:
    """Is the file at `path` a SecuROM-wrapped exe? False when unreadable."""
    try:
        with open(path, "rb") as fh:
            return is_securom(fh.read(HEAD_BYTES))
    except OSError:
        return False
