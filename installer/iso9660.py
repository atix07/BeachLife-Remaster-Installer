"""A small read-only ISO 9660 reader (with Joliet), standard library only.

Used to pull files out of the player's own disc image without mounting it.
Names are listed with forward slashes in the disc's own case; lookups ignore
case and accept either slash.
"""
import os

SECTOR = 2048
_NOT_ISO = "not an ISO 9660 image"
_RAW = ("this is a raw CD image (.bin / .img), not an .iso: "
        "mount it and choose the drive, or convert it to .iso")


class IsoError(Exception):
    pass


def _norm(name):
    return name.replace("\\", "/").strip("/").lower()


class IsoImage:
    def __init__(self, path):
        self._f = open(path, "rb")
        try:
            self._size = os.fstat(self._f.fileno()).st_size
            self._files = {}   # normalised name -> (display name, extent, length)
            self._load()
        except BaseException:
            self._f.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._f.close()

    def _at(self, offset, n):
        self._f.seek(offset)
        return self._f.read(n)

    def _load(self):
        if self._at(0x8001, 5) != b"CD001":
            raise IsoError(_RAW if self._at(0x9311, 5) == b"CD001" else _NOT_ISO)
        primary = joliet = None
        sector = 16
        while True:
            d = self._at(sector * SECTOR, SECTOR)
            if len(d) < SECTOR or d[1:6] != b"CD001" or d[0] == 255:
                break
            if d[0] == 1 and primary is None:
                primary = d
            elif d[0] == 2 and d[88:91] in (b"%/@", b"%/C", b"%/E"):
                joliet = d
            sector += 1
        chosen = joliet or primary
        if chosen is None:
            raise IsoError(_NOT_ISO)
        self._walk(chosen[156:190], "", joliet is not None)

    def _walk(self, rec, prefix, joliet):
        extent = int.from_bytes(rec[2:6], "little")
        length = int.from_bytes(rec[10:14], "little")
        data = self._at(extent * SECTOR, length)
        pos = 0
        while pos < len(data):
            n = data[pos]
            if n == 0:   # records never cross a sector: skip to the next one
                pos = (pos // SECTOR + 1) * SECTOR
                continue
            r = data[pos:pos + n]
            pos += n
            raw = r[33:33 + r[32]]
            if raw in (b"\x00", b"\x01"):
                continue
            name = raw.decode("utf-16-be" if joliet else "latin-1")
            if name.endswith(";1"):
                name = name[:-2]
            full = prefix + name
            if r[25] & 2:
                self._walk(r, full + "/", joliet)
            else:
                self._files[_norm(full)] = (
                    full, int.from_bytes(r[2:6], "little"), int.from_bytes(r[10:14], "little"))

    def _entry(self, name):
        try:
            return self._files[_norm(name)]
        except KeyError:
            raise KeyError(name) from None

    def names(self):
        return [v[0] for v in self._files.values()]

    def size(self, name):
        return self._entry(name)[2]

    def read(self, name, offset=0, length=None):
        full, extent, size = self._entry(name)
        if length is None or offset + length > size:
            length = max(0, size - offset)
        data = self._at(extent * SECTOR + offset, length)
        if len(data) < length:
            raise IsoError(f"{full}: the image ends before the file does")
        return data
