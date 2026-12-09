"""A small read-only ISO 9660 reader (with Joliet), standard library only.

Used to pull files out of the player's own disc image without mounting it.
Names are given with forward slashes in the disc's own case; lookups ignore
case and accept either slash.

A path is resolved one folder at a time from the root, as `disc.FolderSource`
does: the root's records are read when the image is opened, and a folder's
records only when a lookup passes through it. A folder no lookup names is
never read, so whatever lies in it (damaged records, names that differ only
in case, deep nesting) cannot fail the image. Only `names()` walks every
folder; the launcher never calls it.
"""
SECTOR = 2048
_MAX_DEPTH = 64             # ISO 9660 allows 8 levels of folders
_MAX_DIR = 4 << 20          # one folder's records; a real one is a few KB
_NOT_ISO = "not an ISO 9660 image"
_RAW = ("this is a raw CD image (.bin / .img), not an .iso: "
        "mount it and choose the drive, or convert it to .iso")


class IsoError(Exception):
    pass


class IsoImage:
    def __init__(self, path):
        self._f = open(path, "rb")
        try:
            # seek / tell, not fstat: a block device (/dev/sr0) has size 0 there
            self._size = self._f.seek(0, 2)
            self._listings = {}   # folder extent -> its records (_listing)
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
        self._joliet = joliet is not None
        root = chosen[156:190]
        self._root = (int.from_bytes(root[2:6], "little"),
                      int.from_bytes(root[10:14], "little"))
        self._listing(self._root, "/")          # the root is always read

    def _listing(self, folder, where):
        """The records of one folder, `(extent, length)`, read once:
        {lower-case name: [(name, extent, length, is_folder), ...]}."""
        if folder in self._listings:
            return self._listings[folder]
        extent, length = folder
        if extent * SECTOR + length > self._size:
            raise IsoError(f"{where}: the directory runs past the end of the image")
        if length > _MAX_DIR:
            raise IsoError(f"{where}: damaged directory (it claims {length} bytes)")
        data = self._at(extent * SECTOR, length)
        out = {}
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
                name = raw.decode("utf-16-be" if self._joliet else "latin-1")
            except UnicodeDecodeError:
                raise IsoError(f"{where}: damaged directory record") from None
            if name.endswith(";1"):
                name = name[:-2]
            out.setdefault(name.lower(), []).append(
                (name, int.from_bytes(r[2:6], "little"),
                 int.from_bytes(r[10:14], "little"), bool(r[25] & 2)))
        self._listings[folder] = out
        return out

    def _pick(self, listing, part, where):
        """The record `part` names in a folder's listing: the one in that
        case, else the only one in any case. KeyError when absent."""
        found = listing.get(part.lower(), ())
        exact = [e for e in found if e[0] == part]
        if len(exact) == 1:
            return exact[0]
        if len(found) == 1:
            return found[0]
        if found:
            raise IsoError(f"{where}{part}: the image lists this name twice")
        raise KeyError(part)

    def _entry(self, name):
        """(path in the disc's case, extent, length) of a file, resolved one
        folder at a time; only the folders on its path are read."""
        parts = [p for p in name.replace("\\", "/").split("/") if p]
        if not parts:
            raise KeyError(name)
        if len(parts) - 1 > _MAX_DEPTH:
            raise IsoError(f"{name}: damaged directory tree (folders nested "
                           f"more than {_MAX_DEPTH} deep)")
        folder, where, path = self._root, "/", []
        ancestors = {self._root[0]}
        try:
            for i, part in enumerate(parts):
                shown, extent, length, is_folder = self._pick(
                    self._listing(folder, where), part, "" if where == "/" else where)
                path.append(shown)
                last = i == len(parts) - 1
                if last:
                    if is_folder:
                        raise KeyError(name)
                    return "/".join(path), extent, length
                if not is_folder:
                    raise KeyError(name)
                if extent in ancestors:
                    raise IsoError(f"{'/'.join(path)}/: damaged directory tree "
                                   "(a folder contains itself)")
                ancestors.add(extent)
                folder, where = (extent, length), "/".join(path) + "/"
        except KeyError:
            raise KeyError(name) from None

    def names(self):
        """Every file on the image, walking every folder (tests and tools
        only: an install names its files and never lists the disc)."""
        out, seen = [], set()

        def walk(folder, prefix, depth):
            where = prefix or "/"
            if depth > _MAX_DEPTH:
                raise IsoError(f"{where}: damaged directory tree (folders nested "
                               f"more than {_MAX_DEPTH} deep)")
            if folder[0] in seen:
                raise IsoError(f"{where}: damaged directory tree (a folder contains itself)")
            seen.add(folder[0])
            for entries in self._listing(folder, where).values():
                if len(entries) > 1:
                    raise IsoError(f"{prefix}{entries[0][0]}: the image lists this name twice")
                for name, extent, length, is_folder in entries:
                    if is_folder:
                        walk((extent, length), prefix + name + "/", depth + 1)
                    else:
                        out.append(prefix + name)

        walk(self._root, "", 0)
        return out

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
