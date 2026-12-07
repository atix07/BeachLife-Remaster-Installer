"""A read-only InstallShield 6 cabinet reader, standard library only.

Reads the header (`data1.hdr`) of the cabinet on the player's own disc and
expands the files it describes from the `data<N>.cab` volumes. The format is
documented by the source of unshield (MIT licence,
https://github.com/twogood/unshield), which this reader follows.

Every value in the header is untrusted: anything that points outside the
header raises `CabError`.
"""
import dataclasses
import struct
import zlib

SIGNATURE = 0x28635349
_FILE_DESC = 0x57
_MAX_GROUPS = 71
_MAX_NAME = 1024
# The real header is about 47 KB; anything this large is not one.
MAX_HEADER = 8 << 20
_NOT_CAB = "not an InstallShield cabinet"


class CabError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class CabFile:
    index: int
    group: str
    directory: str
    name: str
    size: int
    stored_size: int
    offset: int
    volume: int
    md5: str
    flags: int

    @property
    def compressed(self):
        return bool(self.flags & 4)

    @property
    def placeholder(self):
        return bool(self.flags & 8)

    @property
    def path(self):
        return f"{self.directory}/{self.name}" if self.directory else self.name


class _Reader:
    def __init__(self, data):
        self.data = data

    def u(self, fmt, off, what):
        n = struct.calcsize(fmt)
        if off < 0 or off + n > len(self.data):
            raise CabError(f"damaged cabinet header: {what} lies outside it")
        return struct.unpack_from(fmt, self.data, off)[0]

    def span(self, off, length, what):
        if off < 0 or length < 0 or off + length > len(self.data):
            raise CabError(f"damaged cabinet header: {what} lies outside it")

    def string(self, off, what):
        if off < 0 or off >= len(self.data):
            raise CabError(f"damaged cabinet header: {what} lies outside it")
        end = self.data.find(b"\0", off, off + _MAX_NAME)
        if end < 0:
            raise CabError(f"damaged cabinet header: {what} is not terminated")
        return self.data[off:end].decode("cp1252", "replace")


class Cabinet:
    def __init__(self, header):
        if len(header) > MAX_HEADER:
            raise CabError("damaged cabinet header: larger than "
                           f"{MAX_HEADER >> 20} MiB")
        r = _Reader(bytes(header))
        if len(r.data) < 0x10 or r.u("<I", 0, "signature") != SIGNATURE:
            raise CabError(_NOT_CAB)
        raw = r.u("<I", 4, "version")
        self.version = (raw >> 12) & 0xF if raw >> 24 == 1 else raw
        if self.version != 6:
            raise CabError(f"InstallShield cabinet version {self.version} "
                           "is not supported")
        cd = r.u("<I", 0x0C, "cabinet descriptor")
        ft = cd + r.u("<I", cd + 0x0C, "file table")
        ndirs = r.u("<I", cd + 0x1C, "directory count")
        nfiles = r.u("<I", cd + 0x28, "file count")
        fd0 = ft + r.u("<I", cd + 0x2C, "file descriptors")
        r.span(ft, ndirs * 4, "the directory table")
        r.span(fd0, nfiles * _FILE_DESC, "the file descriptors")
        dirs = [r.string(ft + r.u("<I", ft + 4 * i, "a directory name"),
                         "a directory name").replace("\\", "/")
                for i in range(ndirs)]
        files = [self._file(r, i, ft, fd0, dirs) for i in range(nfiles)]
        self.groups = self._groups(r, cd, files)

    @staticmethod
    def _file(r, i, ft, fd0, dirs):
        d = fd0 + i * _FILE_DESC
        for off in (0x06, 0x0E, 0x16):
            if r.u("<I", d + off, "a file size") != 0:
                raise CabError("damaged cabinet header: "
                               "a file is larger than 4 GiB")
        di = r.u("<H", d + 0x3E, "a directory index")
        if di >= len(dirs):
            raise CabError("damaged cabinet header: "
                           "a directory index lies outside the table")
        r.span(d + 0x1A, 16, "a checksum")
        return dict(
            index=i, directory=dirs[di],
            name=r.string(ft + r.u("<I", d + 0x3A, "a file name"), "a file name"),
            size=r.u("<I", d + 0x02, "a file size"),
            stored_size=r.u("<I", d + 0x0A, "a file size"),
            offset=r.u("<I", d + 0x12, "a file offset"),
            volume=r.u("<H", d + 0x55, "a volume number"),
            md5=r.data[d + 0x1A:d + 0x2A].hex(),
            flags=r.u("<H", d, "a file's flags"))

    @staticmethod
    def _groups(r, cd, files):
        # Each list node is visited once in all, and each file belongs to one
        # group, so the work is bounded by the header's size and file count.
        groups = {}
        seen = set()
        named = 0
        for slot in range(_MAX_GROUPS):
            node = r.u("<I", cd + 0x3E + 4 * slot, "a file group list")
            while node:
                if node in seen:
                    raise CabError("damaged cabinet header: "
                                   "a file group list loops or is shared")
                seen.add(node)
                gd = cd + r.u("<I", cd + node + 4, "a file group")
                name = r.string(cd + r.u("<I", gd, "a group name"), "a group name")
                first = r.u("<I", gd + 0x16, "a group's first file")
                last = r.u("<I", gd + 0x1A, "a group's last file")
                if last < first or last == 0xFFFFFFFF:   # an empty group
                    members = []
                elif last >= len(files):
                    raise CabError("damaged cabinet header: "
                                   "a group names a file that does not exist")
                else:
                    named += last - first + 1
                    if named > len(files):
                        raise CabError("damaged cabinet header: the groups "
                                       "name more files than it holds")
                    members = [CabFile(group=name, **files[i])
                               for i in range(first, last + 1)]
                groups[name] = members
                node = r.u("<I", cd + node + 8, "a file group list")
        return groups

    def expand(self, f, read_volume):
        """Yield the expanded file in pieces (one per deflate chunk)."""
        if f.flags & 1:
            raise CabError(f"{f.path} is split across volumes (not supported)")
        if f.flags & 2:
            raise CabError(f"{f.path} is obfuscated (not supported)")
        if f.placeholder or not f.compressed:
            raise CabError(f"{f.path} is not stored in the cabinet")
        pos = total = 0
        while pos < f.stored_size:
            if pos + 2 > f.stored_size:
                raise CabError(f"{f.path} is damaged: a chunk header is cut off")
            n = struct.unpack("<H", self._read(read_volume, f, pos, 2))[0]
            if pos + 2 + n > f.stored_size:
                raise CabError(f"{f.path} is damaged: a chunk runs past the file")
            raw = self._read(read_volume, f, pos + 2, n)
            pos += 2 + n
            d = zlib.decompressobj(-15)
            try:
                out = d.decompress(raw, f.size - total + 1)
            except zlib.error as e:
                raise CabError(f"{f.path} is damaged: {e}") from None
            if not d.eof or d.unconsumed_tail or total + len(out) > f.size:
                raise CabError(f"{f.path} is damaged: a chunk does not inflate "
                               "to its size")
            total += len(out)
            yield out
        if total != f.size:
            raise CabError(f"{f.path} is damaged: expanded to {total} bytes, "
                           f"expected {f.size}")

    @staticmethod
    def _read(read_volume, f, rel, n):
        data = read_volume(f.volume, f.offset + rel, n)
        if len(data) < n:
            raise CabError(f"data{f.volume}.cab ends before {f.path} does")
        return data
