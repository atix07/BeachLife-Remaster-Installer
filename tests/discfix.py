"""Build minimal valid ISO 9660 images (optionally with a Joliet tree) in memory,
InstallShield 6 cabinets, and whole synthetic Beach Life discs.

Synthetic only: nothing here reads or embeds bytes from a real disc.
"""
import hashlib
import json
import struct
import zlib
from pathlib import Path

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


def build_cabinet(groups, flags_override=None):
    """An InstallShield 6 header and its volumes, in memory (all in volume 1).

    `groups`: [(group name, [(directory, name, data, kind)])], kind one of
    "cab" (chunked raw deflate), "loose" (flags 0, no data), "placeholder"
    (flags 12, size 0). File data starts at volume offset 0, in file order.
    """
    flags_override = flags_override or {}
    vol = bytearray()
    dirs, files = [], []
    for _, members in groups:
        for directory, name, data, kind in members:
            if directory not in dirs:
                dirs.append(directory)
            payload = data if kind != "placeholder" else b""
            flags, off, stored = {"cab": 4, "loose": 0, "placeholder": 12}[kind], 0, 0
            if kind == "cab":
                off = len(vol)
                for i in range(0, len(data), 32768):
                    c = zlib.compressobj(wbits=-15)
                    raw = c.compress(data[i:i + 32768]) + c.flush()
                    vol += struct.pack("<H", len(raw)) + raw
                stored = len(vol) - off
            files.append((directory, name, payload, flags_override.get(name, flags),
                          off, stored))
    cd = 0x200
    strings = bytearray()

    def string(s):
        o = len(strings)
        strings.extend(s.encode("latin-1") + b"\0")
        return o

    dir_names = [string(d.replace("/", "\\")) for d in dirs]
    file_names = [string(n) for _, n, *_ in files]
    ndirs, nfiles = len(dirs), len(files)
    desc_off = ndirs * 4
    names_off = desc_off + nfiles * 0x57
    descs = bytearray()
    for i, (directory, name, payload, flags, off, stored) in enumerate(files):
        d = bytearray(0x57)
        struct.pack_into("<H", d, 0, flags)
        struct.pack_into("<I", d, 2, len(payload))
        struct.pack_into("<I", d, 0x0A, stored)
        struct.pack_into("<I", d, 0x12, off)
        d[0x1A:0x2A] = hashlib.md5(payload).digest()
        struct.pack_into("<I", d, 0x3A, names_off + file_names[i])
        struct.pack_into("<H", d, 0x3E, dirs.index(directory))
        struct.pack_into("<H", d, 0x55, 1)
        descs += d
    table = (b"".join(struct.pack("<I", names_off + o) for o in dir_names)
             + bytes(descs) + bytes(strings))
    # cd-relative layout: fixed part 0x200, file table, then group records.
    ft_rel = 0x200
    rec = ft_rel + len(table)
    gstrings = bytearray()
    index = 0
    nodes = []
    gds = []
    base = rec + len(groups) * (12 + 0x1E)
    for gi, (gname, members) in enumerate(groups):
        node_off = rec + gi * 12
        gd_off = rec + len(groups) * 12 + gi * 0x1E
        name_off = base + len(gstrings)
        gstrings += gname.encode("latin-1") + b"\0"
        g = bytearray(0x1E)
        struct.pack_into("<I", g, 0, name_off)
        struct.pack_into("<I", g, 0x16, index)
        struct.pack_into("<I", g, 0x1A, (index + len(members) - 1) & 0xFFFFFFFF)
        index += len(members)
        gds.append(bytes(g))
        nodes.append(struct.pack("<III", 0, gd_off, node_off + 12 if gi + 1 < len(groups) else 0))
    fixed = bytearray(0x200)
    struct.pack_into("<I", fixed, 0x0C, ft_rel)
    struct.pack_into("<I", fixed, 0x1C, ndirs)
    struct.pack_into("<I", fixed, 0x28, nfiles)
    struct.pack_into("<I", fixed, 0x2C, desc_off)
    if groups:
        struct.pack_into("<I", fixed, 0x3E, rec)   # one list holds every group
    header = bytearray(0x200)
    struct.pack_into("<IIII", header, 0, 0x28635349, 0x0100600C, 0, cd)
    header += fixed + table + b"".join(nodes) + b"".join(gds) + gstrings
    return bytes(header), {1: bytes(vol)}


def build_disc(tmp_path, files, dirs=("Data/Temp",), loose=("BeachLife.exe",), *,
               comp_group="UK Comp", uncomp_group="UK Uncomp", extra_groups=(),
               header_files=None, beside=None):
    """A synthetic Beach Life disc image and its manifest, in `tmp_path`.

    `files` maps an install path to its bytes. The `loose` ones lie on the
    disc at that path (group `UK Uncomp`, flags 0); the rest are compressed
    into `data1.cab` (group `UK Comp`), followed by one placeholder per entry
    of `dirs`. Writes `disc.iso` and `english.json` (title "Test disc") and
    returns both paths.

    `comp_group` / `uncomp_group` rename those two groups (the European disc
    has `EURO Comp` / `EURO Uncomp`); `extra_groups` adds compressed groups,
    `[(group, {path: bytes})]` (the `Ess_<Language>` INIs). `header_files`
    makes the header record other bytes (size, md5) for a path than the disc
    holds, as the European disc does for its SecuROM-wrapped loose exe.
    `beside` puts more files on the disc that the header does not name
    (`{disc path: bytes}`), as a real image has beside its cabinets.
    """
    tmp_path = Path(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)

    def entry(path, data, kind):
        directory, _, name = path.rpartition("/")
        return directory, name, data, kind

    recorded = {**files, **(header_files or {})}
    comp = [entry(p, recorded[p], "cab") for p in files if p not in loose]
    comp += [(d, "", None, "placeholder") for d in dirs]
    uncomp = [entry(p, recorded[p], "loose") for p in files if p in loose]
    extra = [(g, [entry(p, d, "cab") for p, d in members.items()])
             for g, members in extra_groups]
    header, volumes = build_cabinet([(comp_group, comp), (uncomp_group, uncomp)]
                                    + extra)
    on_disc = {"data1.hdr": header, "data1.cab": volumes[1]}
    on_disc.update((p, d) for p, d in files.items() if p in loose)
    on_disc.update(beside or {})
    iso = tmp_path / "disc.iso"
    iso.write_bytes(build_iso(on_disc))

    exe = files.get("BeachLife.exe")
    manifest = {
        "title": "Test disc",
        "exe_md5": hashlib.md5(exe).hexdigest() if exe is not None else "",
        "files": [[p, len(d), hashlib.md5(d).hexdigest()]
                  for p, d in sorted(files.items(), key=lambda kv: kv[0].lower())],
        "dirs": sorted(dirs),
    }
    man = tmp_path / "english.json"
    man.write_text(json.dumps(manifest, indent=1), encoding="utf-8", newline="\n")
    return iso, man


def fake_pe(sections=(".text",), size=4096):
    """A synthetic PE header naming `sections`, zero-padded to `size` bytes.

    Only the parts a section-table reader looks at: `MZ`, `e_lfanew` (0x80),
    `PE\0\0`, a file header with the section count and a 0xE0-byte (zero)
    optional header, then one 40-byte entry per name.
    """
    pe = 0x80
    head = bytearray(pe)
    head[0:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, pe)
    head += b"PE\0\0"
    head += struct.pack("<HHIIIHH", 0x14C, len(sections), 0, 0, 0, 0xE0, 0x102)
    head += bytes(0xE0)
    for name in sections:
        entry = bytearray(40)
        raw = name.encode("latin-1")[:8]
        entry[0:len(raw)] = raw
        head += entry
    return bytes(head) + bytes(max(0, size - len(head)))
