"""Build minimal valid ISO 9660 images (optionally with a Joliet tree) in memory.

Synthetic only: nothing here reads or embeds bytes from a real disc.
"""
import struct

SECTOR = 2048


def _both32(n):
    return struct.pack("<I", n) + struct.pack(">I", n)


def _both16(n):
    return struct.pack("<H", n) + struct.pack(">H", n)


def _record(name_bytes, extent, length, is_dir):
    rec_len = 33 + len(name_bytes)
    if rec_len % 2:
        rec_len += 1
    r = bytearray(rec_len)
    r[0] = rec_len
    r[2:10] = _both32(extent)
    r[10:18] = _both32(length)
    r[18:25] = bytes([126, 1, 1, 0, 0, 0, 0])
    r[25] = 2 if is_dir else 0
    r[28:32] = _both16(1)
    r[32] = len(name_bytes)
    r[33:33 + len(name_bytes)] = name_bytes
    return bytes(r)


def _tree(files):
    """{'dir': {...}, 'file': bytes} nested from slash-separated keys."""
    root = {}
    for key, data in files.items():
        parts = key.split("/")
        node = root
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = data
    return root


def _pack(records):
    """Pack records into sectors; none may cross a sector boundary."""
    out = bytearray()
    for r in records:
        if len(out) % SECTOR + len(r) > SECTOR:
            out += bytes(SECTOR - len(out) % SECTOR)
        out += r
    if len(out) % SECTOR:
        out += bytes(SECTOR - len(out) % SECTOR)
    return bytes(out) or bytes(SECTOR)


def _dirs_of(tree):
    dirs = []  # (node, parent_index), depth-first

    def collect(node, parent):
        idx = len(dirs)
        dirs.append((node, parent))
        for v in node.values():
            if isinstance(v, dict):
                collect(v, idx)

    collect(tree, 0)
    return dirs


def _encode(name, is_dir, joliet):
    if joliet:
        return name.encode("utf-16-be")
    n = name.upper()
    return n.encode("ascii") if is_dir else (n + ";1").encode("ascii")


def _dir_blobs(dirs, joliet, dir_sectors, file_sectors, dir_sizes):
    index = {id(n): i for i, (n, _) in enumerate(dirs)}
    blobs = []
    for i, (node, parent) in enumerate(dirs):
        recs = [_record(b"\x00", dir_sectors[i], 0, True),
                _record(b"\x01", dir_sectors[parent], 0, True)]
        for name, v in node.items():
            if isinstance(v, dict):
                recs.append(_record(_encode(name, True, joliet), dir_sectors[index[id(v)]], dir_sizes[index[id(v)]], True))
            else:
                recs.append(_record(_encode(name, False, joliet), file_sectors[id(v)], len(v), False))
        blobs.append(_pack(recs))
    return blobs


def _place_dirs(dirs, joliet, first, file_sectors):
    """Assign extents from `first`; the sizes do not depend on the sectors."""
    zeros = [0] * len(dirs)
    sizes = [len(b) for b in _dir_blobs(dirs, joliet, zeros, file_sectors, zeros)]
    sectors, s = [], first
    for n in sizes:
        sectors.append(s)
        s += n // SECTOR
    return sectors, _dir_blobs(dirs, joliet, sectors, file_sectors, sizes), s


def _descriptor(kind, joliet, root_extent, root_len, total_sectors):
    d = bytearray(SECTOR)
    d[0] = kind
    d[1:6] = b"CD001"
    d[6] = 1
    if joliet:
        d[88:91] = b"%/E"
    d[80:88] = _both32(total_sectors)
    d[120:124] = _both16(1)
    d[124:128] = _both16(1)
    d[128:132] = _both16(SECTOR)
    d[156:190] = _record(b"\x00", root_extent, root_len, True)[:34]
    return bytes(d)


def build_iso(files, joliet=True):
    """A minimal valid image holding `files` (keys may contain `/` for folders).

    Every directory extent comes first, then the file data. With `joliet` the
    Joliet tree (UTF-16BE names) precedes the primary one (upper-cased, `;1`).
    """
    tree = _tree(files)
    dirs = _dirs_of(tree)
    all_files = [v for node, _ in dirs for v in node.values() if not isinstance(v, dict)]
    trees = [True, False] if joliet else [False]
    first = 16 + len(trees) + 1
    # Directory sizes do not depend on the sectors they point at: size first.
    dummy = {id(v): 0 for v in all_files}
    s = first
    for j in trees:
        s = _place_dirs(dirs, j, s, dummy)[2]
    file_sectors = {}
    for v in all_files:
        file_sectors[id(v)] = s
        s += -(-len(v) // SECTOR)
    total = s
    placed, s = [], first
    for j in trees:
        sectors, blobs, s = _place_dirs(dirs, j, s, file_sectors)
        placed.append((j, sectors[0], blobs))
    out = bytearray(16 * SECTOR)
    for j, root, blobs in sorted(placed, key=lambda t: t[0]):  # primary (False) first
        out += _descriptor(2 if j else 1, j, root, len(blobs[0]), total)
    out += bytes([255]) + b"CD001" + bytes([1]) + bytes(SECTOR - 7)
    for j, root, blobs in placed:
        for b in blobs:
            out += b
    for v in all_files:
        out += v + bytes((-len(v)) % SECTOR)
    return bytes(out)
