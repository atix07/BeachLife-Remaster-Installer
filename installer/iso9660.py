"""A small read-only ISO 9660 reader (with Joliet), standard library only.

Used to pull files out of the player's own disc image without mounting it.
Names are listed with forward slashes in the disc's own case; lookups ignore
case and accept either slash.
"""
SECTOR = 2048
_MAX_DEPTH = 64             # ISO 9660 allows 8 levels of folders
_MAX_DIR = 4 << 20          # one folder's records; a real one is a few KB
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
            # seek / tell, not fstat: a block device (/dev/sr0) has size 0 there
            self._size = self._f.seek(0, 2)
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
        self._walk(chosen[156:190], "", joliet is not None, set(), 0)

    def _walk(self, rec, prefix, joliet, seen, depth):
        extent = int.from_bytes(rec[2:6], "little")
        length = int.from_bytes(rec[10:14], "little")
        where = prefix or "/"
        if depth > _MAX_DEPTH:
            raise IsoError(f"{where}: damaged directory tree (folders nested "
                           f"more than {_MAX_DEPTH} deep)")
        if extent in seen:
            raise IsoError(f"{where}: damaged directory tree (a folder contains itself)")
        seen.add(extent)
        if extent * SECTOR + length > self._size:
            raise IsoError(f"{where}: the directory runs past the end of the image")
        if length > _MAX_DIR:
            raise IsoError(f"{where}: damaged directory (it claims {length} bytes)")
        data = self._at(extent * SECTOR, length)
        pos = 0
        while pos < len(data):
            n = data[pos]
            if n == 0:   # records never cross a sector: skip to the next one
                pos = (pos // SECTOR + 1) * SECTOR
                continue
            r = data[pos:pos + n]
            pos += n
            if len(r) < n or n < 34 or n < 33 + r[32]:
                raise IsoError(f"{where}: damaged directory record")
            raw = r[33:33 + r[32]]
            if raw in (b"\x00", b"\x01"):
                continue
            try:
                name = raw.decode("utf-16-be" if joliet else "latin-1")
            except UnicodeDecodeError:
                raise IsoError(f"{where}: damaged directory record") from None
            if name.endswith(";1"):
                name = name[:-2]
            full = prefix + name
            if r[25] & 2:
                self._walk(r, full + "/", joliet, seen, depth + 1)
            else:
                if _norm(full) in self._files:
                    raise IsoError(f"{full}: the image lists this name twice")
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
