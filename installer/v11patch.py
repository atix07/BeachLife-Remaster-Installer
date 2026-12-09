"""Eidos' official Beach Life 1.1 patch, read and applied without running it.

The official patch is an updater exe (`BeachLifePolishPatch.exe`,
`EuroBeachLifePatch.exe`, `UKBeachLifePatch.exe`, each in its zip): a generic
stub, then records from the end of the stub's last section. A record is `u16
tag, u16 flags, u32 length`, then the body; flag bit 0 means the body is a
`u32` unpacked size and a stream in the stub's modified deflate (`vinflate`).
The records read here:

* 0x1244, the patch id (NUL-terminated cp1252);
* 0x1242, the file directory;
* 0x7F7F, last: `u32 total`, then every file's data. Payload offsets count
  from the byte after `total`. A payload shorter than `total` continues in
  another volume, which is not supported.

A directory entry (`u32 count`, then entries, each starting with its size):

    +00 u32 entry size    +04 u8 where (0 game folder, 1 Windows, 2 system)
    +05 u8 if missing (0 skip, 1 install new, 2 error)
    +06 u8 if the version is unknown (0 error)    +07 u8 1 = delete the file
    +08 u16 flags: 0x02 whole file (not a delta), 0x20 restore the file times
    +0A u32 new size      +0E u32 new checksum
    +12 u16 accepted source versions    +16 u16 their table's offset
    +18 runtime state     +1A, +1C u16 offset and count of preserved regions
    +1E three FILETIMEs: creation, access, write
    +36 the file name, cp1252, NUL-terminated, relative to "where"

A source row is 16 bytes: old checksum XOR the key, old size, payload offset,
payload length. The key is the stub's own checksum over its code from the
marker "wwINSS" to the marker "wwINSE" (the updater's self-integrity check).

`checksum`: from 0, for each little-endian u32: rotate left 1, add the word;
the leftover bytes are added the same way.

A delta's payload holds two sub-streams, commands then literals, each a byte
`f`, a size (`u32` if `f & 2` else `u16`) and, if `f & 1`, a compressed size
(`u32` if `f & 4` else `u16`) and a stream, else the raw bytes. The commands
run against a source pointer `p` (from 0); for each byte `b`:

* bit 7 set: `n = (b >> 5) & 3`; `n == 0` inserts `(b & 0x1f) + 1` literals
  and copies nothing; else it inserts `n` literals, then copies
  `(b & 0x1f) + 2` bytes;
* `b` 1..0x7f copies `b + 1` bytes; `b` 0 copies `u16 + 0x81` bytes.

Each copy reads a signed distance `d` from `p`: `11xxxxxx` + 2 bytes, 22 bits
big-endian, then +/-0x4020 (0x100000 escapes to 4 bytes, 32 bits); `10sxxxxx`,
6 bits; `0sxxxxxx` + 1 byte, 15 bits, then +/-0x20. It copies `old[p+d :
p+d+len]`, and `p` becomes `p+d+len`. A whole file is one compressed stream.

`prescan` checks every file before anything is written, as the updater does
(size and checksum): an accepted old version is to do, the new version is
done, a missing file is skipped, anything else refuses the whole update
(`UnknownVersion`). `apply` rebuilds every file into `<name>.$$A` beside it
and verifies each one's checksum; then, one by one, it copies the original
to `<name>.$$B` and moves the new file in. Any failure puts every swapped
file back from its `.$$B` and removes the temporary files: all or nothing.
The stored write and access times are set; the creation time is not
(Python cannot set it portably). No registry and no INI is touched.

Names are found case-insensitively and written back under the name on disk
(Linux, through Wine, is case-sensitive). The module holds no game data.
"""
import array
import os
import shutil
import stat
import struct
import sys
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from installer import vinflate

UNKNOWN_VERSION = ("{file} is not the version the official patch updates, "
                   "so nothing was changed.")
TEMP_SUFFIX = ".$$A"            # the rebuilt file, beside the target
KEPT_SUFFIX = ".$$B"            # the original, kept until every file is in
PAYLOAD_TAG = 0x7F7F
DIRECTORY_TAG = 0x1242
ID_TAG = 0x1244
KEY_START, KEY_END = b"wwINSS", b"wwINSE"
WHOLE_FILE = 0x02
RESTORE_TIMES = 0x20
FILETIME_EPOCH = 116444736000000000     # 1970-01-01, in 100 ns ticks since 1601
MAX_UPDATER = 64 << 20                  # the largest updater exe a zip may hold
_MASK = 0xFFFFFFFF


class V11PatchError(Exception):
    """The patch cannot be read or applied; `str(exc)` says why."""


class UnknownVersion(V11PatchError):
    """A file the patch updates is neither the version it updates nor the
    new one (a fan fix, a mod). Nothing was changed."""

    def __init__(self, file):
        super().__init__(UNKNOWN_VERSION.format(file=file))
        self.file = file


@dataclass(frozen=True)
class Entry:
    """One file of the patch. `name` is as the patch spells it (backslashes,
    relative to the game folder). `sources`: one (old checksum, old size,
    payload offset, payload length) per accepted old version, the checksum
    already un-keyed. `times`: the FILETIMEs (creation, access, write) to
    set, None when the patch keeps the file's own. `regions`: the count of
    preserved regions."""
    name: str
    new_size: int
    new_sum: int
    sources: tuple
    whole: bool
    delete: bool
    where: int
    missing: int
    times: tuple = None
    regions: int = 0


@dataclass(frozen=True)
class Patch:
    id: str
    entries: tuple
    payload: bytes = field(default=b"", repr=False, compare=False)


@dataclass
class Plan:
    """What `prescan` found: `todo` (an accepted old version), `done` (the
    new version already), `missing` (absent; skipped). `paths`: each found
    entry's file on disk, by entry name."""
    todo: list
    done: list
    missing: list
    paths: dict = field(default_factory=dict, repr=False)


# -- reading ------------------------------------------------------------------

def checksum(data):
    """The updater's checksum (stub 0x403dc9)."""
    n = len(data) & ~3
    words = array.array("I")
    if words.itemsize == 4:
        words.frombytes(bytes(data[:n]))
        if sys.byteorder == "big":
            words.byteswap()
    else:
        words = [w for (w,) in struct.iter_unpack("<I", bytes(data[:n]))]
    c = 0
    for w in words:
        c = (((c << 1) | (c >> 31)) + w) & _MASK
    for b in data[n:]:
        c = (((c << 1) | (c >> 31)) + b) & _MASK
    return c


def _stub_end(data):
    """The end of the stub's last section; the records start there."""
    if data[:2] != b"MZ":
        raise ValueError("not an exe")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise ValueError("not a PE exe")
    count = struct.unpack_from("<H", data, pe + 6)[0]
    optional = struct.unpack_from("<H", data, pe + 20)[0]
    end = 0
    for i in range(count):
        size, offset = struct.unpack_from("<II", data, pe + 24 + optional + 40 * i + 16)
        end = max(end, offset + size)
    if not 0 < end <= len(data):
        raise ValueError("its sections do not fit the file")
    return end


def _records(data, start):
    """{tag: (flags, body offset, length)}, up to the payload record."""
    found, o = {}, start
    while True:
        if o + 8 > len(data):
            raise ValueError("the records end before the payload")
        tag, flags, length = struct.unpack_from("<HHI", data, o)
        found.setdefault(tag, (flags, o + 8, length))
        if tag == PAYLOAD_TAG:
            return found
        o += 8 + length


def _body(data, record):
    flags, o, length = record
    body = data[o:o + length]
    if len(body) != length:
        raise ValueError("a record is cut short")
    if flags & 1:
        size = struct.unpack_from("<I", body)[0]
        body, _ = vinflate.inflate(body, 4)
        if len(body) != size:
            raise ValueError("a record unpacks to the wrong size")
    return body


def _key(stub):
    a, b = stub.find(KEY_START), stub.find(KEY_END)
    if a < 0 or b < a:
        raise ValueError("its stub has no checksum markers")
    return checksum(stub[a:b])


def _directory(d, key):
    count = struct.unpack_from("<I", d)[0]
    o, entries = 4, []
    for _ in range(count):
        size = struct.unpack_from("<I", d, o)[0]
        e = d[o:o + size]
        if size < 0x37 or len(e) != size:
            raise ValueError("a directory entry is cut short")
        where, missing, _unknown, delete = e[4], e[5], e[6], e[7]
        flags = struct.unpack_from("<H", e, 0x08)[0]
        new_size, new_sum, versions = struct.unpack_from("<IIH", e, 0x0A)
        table, _state, _regions_at, regions = struct.unpack_from("<HhHH", e, 0x16)
        end = e.find(b"\0", 0x36)
        if end < 0:
            raise ValueError("a file name is not terminated")
        name = e[0x36:end].decode("cp1252")
        sources = []
        for i in range(versions):
            old_sum, old_size, offset, length = struct.unpack_from(
                "<IIII", e, table + 16 * i)
            sources.append((old_sum ^ key, old_size, offset, length))
        times = (struct.unpack_from("<QQQ", e, 0x1E)
                 if flags & RESTORE_TIMES else None)
        entries.append(Entry(name, new_size, new_sum, tuple(sources),
                             bool(flags & WHOLE_FILE), bool(delete), where,
                             missing, times, regions))
        o += size
    return tuple(entries)


def read_updater(data):
    """The patch inside an updater exe's bytes. V11PatchError if it is not
    one, or if it spans several volumes."""
    try:
        end = _stub_end(data)
        key = _key(data[:end])
        records = _records(data, end)
        if ID_TAG not in records or DIRECTORY_TAG not in records:
            raise ValueError("it has no patch id or no file directory")
        patch_id = _body(data, records[ID_TAG]).split(b"\0")[0].decode("cp1252")
        entries = _directory(_body(data, records[DIRECTORY_TAG]), key)
        start = records[PAYLOAD_TAG][1]
        total = struct.unpack_from("<I", data, start)[0]
    except (ValueError, struct.error, IndexError, UnicodeDecodeError) as exc:
        raise V11PatchError(f"this is not an official Beach Life updater: {exc}")
    payload = data[start + 4:start + 4 + total]
    if len(payload) < total:
        raise V11PatchError("the patch continues in another volume (it spans "
                            "several files); only a single-file patch is "
                            "supported")
    for e in entries:
        for _, _, offset, length in e.sources:
            if offset + length > total:
                raise V11PatchError(f"{e.name}: its data lies outside the patch")
    return Patch(patch_id, entries, bytes(payload))


def read_zip(zip_path):
    """The patch inside an official patch zip (its one updater exe)."""
    zip_path = Path(zip_path)
    try:
        with zipfile.ZipFile(zip_path) as z:
            exes = [i for i in z.infolist()
                    if i.filename.lower().endswith(".exe") and not i.is_dir()]
            if len(exes) != 1:
                raise V11PatchError(f"{zip_path.name} holds {len(exes)} "
                                    f"programs, not the one updater")
            if exes[0].file_size > MAX_UPDATER:
                raise V11PatchError(f"{zip_path.name}: {exes[0].filename} is "
                                    f"too large to be the updater")
            data = z.read(exes[0])
    except (OSError, zipfile.BadZipFile, EOFError, RuntimeError,
            NotImplementedError, zlib.error) as exc:
        raise V11PatchError(f"could not read {zip_path.name}: {exc}")
    return read_updater(data)


# -- rebuilding ---------------------------------------------------------------

def _sub_stream(blob, p):
    """A delta sub-stream at `blob[p]`: (bytes, the offset after it)."""
    f = blob[p]
    p += 1
    if f & 2:
        size = struct.unpack_from("<I", blob, p)[0]
        p += 4
    else:
        size = struct.unpack_from("<H", blob, p)[0]
        p += 2
    if size == 0:
        return b"", p
    if f & 1:
        if f & 4:
            csize = struct.unpack_from("<I", blob, p)[0]
            p += 4
        else:
            csize = struct.unpack_from("<H", blob, p)[0]
            p += 2
        if p + csize > len(blob):
            raise ValueError("a compressed sub-stream is cut short")
        out, _ = vinflate.inflate(blob[p:p + csize])
        p += csize
    else:
        out = blob[p:p + size]
        p += size
    if len(out) != size:
        raise ValueError("a sub-stream has the wrong size")
    return out, p


def _apply_delta(old, cmds, lits):
    """Copy/insert delta (stub 0x404e95..0x4050cd)."""
    out = bytearray()
    c, lp, ptr = 0, 0, 0
    while c < len(cmds):
        b = cmds[c]
        c += 1
        count = 0
        if b & 0x80:
            n = (b >> 5) & 3
            if n == 0:
                insert = (b & 0x1F) + 1
            else:
                insert = n
                count = (b & 0x1F) + 2
            if lp + insert > len(lits):
                raise ValueError("the delta runs out of literals")
            out += lits[lp:lp + insert]
            lp += insert
        elif b:
            count = b + 1
        else:
            count = struct.unpack_from("<H", cmds, c)[0] + 0x81
            c += 2
        if not count:
            continue
        b2 = cmds[c]
        c += 1
        if b2 & 0xC0 == 0xC0:
            d = ((b2 & 0x3F) << 16) | (cmds[c] << 8) | cmds[c + 1]
            c += 2
            if d == 0x100000:
                d = int.from_bytes(cmds[c:c + 4], "big", signed=True)
                c += 4
            elif d & 0x200000:
                d -= 0x400000
            d = d - 0x4020 if d < 0 else d + 0x4020
        elif b2 & 0x80:
            d = b2 & 0x3F
            if b2 & 0x20:
                d -= 0x40
        else:
            d = ((b2 & 0x7F) << 8) | cmds[c]
            c += 1
            if d & 0x4000:
                d -= 0x8000
            d = d - 0x20 if d < 0 else d + 0x20
        src = ptr + d
        if src < 0 or src + count > len(old):
            raise ValueError("the delta copies from outside the old file")
        out += old[src:src + count]
        ptr = src + count
    if lp != len(lits):
        raise ValueError("the delta leaves literals unused")
    return bytes(out)


def _source(entry, old):
    """The source row `old` is, or None."""
    s = checksum(old)
    for row in entry.sources:
        if row[1] == len(old) and row[0] == s:
            return row
    return None


def rebuild(patch, entry, old):
    """The new file from the old one's bytes, verified against the patch's
    size and checksum. UnknownVersion if `old` is not an accepted version;
    V11PatchError if the result does not check."""
    row = _source(entry, old)
    if row is None:
        raise UnknownVersion(_posix(entry.name))
    _, _, offset, length = row
    blob = patch.payload[offset:offset + length]
    try:
        if entry.whole:
            new, _ = vinflate.inflate(blob)
        else:
            cmds, p = _sub_stream(blob, 0)
            lits, p = _sub_stream(blob, p)
            new = _apply_delta(old, cmds, lits)
    except (ValueError, IndexError, struct.error) as exc:
        raise V11PatchError(f"{entry.name}: the patch data is damaged: {exc}")
    if len(new) != entry.new_size or checksum(new) != entry.new_sum:
        raise V11PatchError(f"{entry.name}: the rebuilt file fails the patch's "
                            f"checksum")
    return new


# -- finding the files --------------------------------------------------------

def _posix(name):
    return name.replace("\\", "/")


def _parts(name):
    raw = name.replace("\\", "/")
    parts = raw.split("/")
    if (raw.startswith("/") or ":" in raw or any(p in ("", ".", "..") for p in parts)):
        raise V11PatchError(f"{name}: the patch names a file outside the game "
                            f"folder")
    return parts


def _find(game, name, listings):
    """The file `name` names under `game`, matched case-insensitively and
    spelled as on disk; None if absent. `listings` caches folder listings."""
    folder = game
    parts = _parts(name)
    for i, part in enumerate(parts):
        names = listings.get(folder)
        if names is None:
            try:
                names = os.listdir(folder)
            except (FileNotFoundError, NotADirectoryError):
                return None
            except OSError as exc:
                raise V11PatchError(f"could not read the folder {folder}: {exc}")
            listings[folder] = names
        if part not in names:
            matches = [n for n in names if n.casefold() == part.casefold()]
            if not matches:
                return None
            if len(matches) > 1:
                raise V11PatchError(f"{folder}: {', '.join(sorted(matches))} differ "
                                    f"only in case; the patch cannot tell which "
                                    f"is {part}")
            part = matches[0]
        folder = folder / part
    if not folder.is_file():
        raise V11PatchError(f"{folder} is not a file")
    return folder


def _rel(game, path):
    return path.relative_to(game).as_posix()


def _refuse_unsupported(entry):
    if entry.where != 0:
        place = {1: "the Windows folder", 2: "the system folder"}.get(
            entry.where, f"folder kind {entry.where}")
        raise V11PatchError(f"{entry.name}: the patch writes into {place}, "
                            f"which the launcher does not support")
    if entry.regions:
        raise V11PatchError(f"{entry.name}: the patch keeps preserved regions "
                            f"of the old file, which the launcher does not "
                            f"support")
    if entry.delete:
        raise V11PatchError(f"{entry.name}: the patch deletes this file, which "
                            f"the launcher does not support")


def prescan(patch, game_dir):
    """Check every file the patch names, writing nothing. UnknownVersion
    (nothing changed) for a file that is neither an accepted old version nor
    the new one; V11PatchError for what the launcher does not support."""
    game = Path(game_dir)
    plan = Plan([], [], [])
    listings = {}
    for entry in patch.entries:
        _refuse_unsupported(entry)
        path = _find(game, entry.name, listings)
        if path is None:
            if entry.missing != 0:
                what = ("installs it new" if entry.missing == 1
                        else "needs it")
                raise V11PatchError(f"{_posix(entry.name)} is missing, and "
                                    f"the official patch {what}, which the "
                                    f"launcher does not support")
            plan.missing.append(entry)
            continue
        plan.paths[entry.name] = path
        sizes = {row[1] for row in entry.sources} | {entry.new_size}
        try:
            if path.stat().st_size not in sizes:
                raise UnknownVersion(_rel(game, path))
            data = path.read_bytes()
        except OSError as exc:
            raise V11PatchError(f"could not read {_rel(game, path)}: {exc}")
        if _source(entry, data) is not None:
            plan.todo.append(entry)
        elif len(data) == entry.new_size and checksum(data) == entry.new_sum:
            plan.done.append(entry)
        else:
            raise UnknownVersion(_rel(game, path))
    return plan


# -- applying -----------------------------------------------------------------

def _remove(path):
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        try:                    # a read-only copy, e.g. from a disc
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            os.unlink(path)
            return True
        except OSError:
            return False


def _write_temp(temp, data, entry):
    with open(temp, "wb") as f:
        f.write(data)
    if entry.times:
        _, access, write = entry.times
        os.utime(temp, ns=((access - FILETIME_EPOCH) * 100,
                           (write - FILETIME_EPOCH) * 100))


def _keep(path, kept):
    """Copy the original aside (times kept); a partial copy is removed."""
    try:
        shutil.copy2(path, kept)
    except BaseException:
        _remove(kept)
        raise


def _swap(temp, path):
    """Move the rebuilt file over the original, in one step."""
    if not os.access(path, os.W_OK):
        os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE)
    os.replace(temp, path)


def apply(patch, game_dir, plan, log, progress=None):
    """Update every file in `plan.todo`: all or nothing. `progress(done,
    total)` counts files rebuilt. Raises UnknownVersion (a file changed
    since the prescan; nothing changed) or V11PatchError (the folder is as
    it was, or the message names what could not be put back)."""
    game = Path(game_dir)
    todo = list(plan.todo)
    for entry in todo:
        _refuse_unsupported(entry)
    listings = {}
    work = []
    for entry in todo:
        path = plan.paths.get(entry.name) or _find(game, entry.name, listings)
        if path is None:
            raise V11PatchError(f"{_posix(entry.name)} is gone since the "
                                f"check; nothing was changed")
        work.append((entry, path, path.with_name(path.name + TEMP_SUFFIX),
                     path.with_name(path.name + KEPT_SUFFIX)))
    if not work:
        _sweep(plan)
        log("Every file is already version 1.1")
        return
    log(f"Updating {len(work)} files to version 1.1 (official patch "
        f"{patch.id})")

    try:                                    # 1. rebuild and verify, beside each
        for i, (entry, path, temp, _) in enumerate(work, 1):
            try:
                old = path.read_bytes()
            except OSError as exc:
                raise V11PatchError(f"could not read {_rel(game, path)}: {exc}")
            try:
                new = rebuild(patch, entry, old)
            except UnknownVersion:
                raise UnknownVersion(_rel(game, path)) from None
            try:
                _write_temp(temp, new, entry)
            except OSError as exc:
                raise V11PatchError(f"could not write {_rel(game, temp)}: {exc}; "
                                    f"nothing was changed")
            if progress:
                progress(i, len(work))
    except BaseException:
        for _, _, temp, _ in work:
            _remove(temp)
        raise

    kept = []                               # 2. swap, keeping each original
    current = None
    try:
        for entry, path, temp, keep in work:
            current = path
            _keep(path, keep)
            kept.append((path, keep))
            _swap(temp, path)
    except BaseException as exc:
        failed = _roll_back(kept, work)
        where = _rel(game, current)
        if failed:
            raise V11PatchError(
                f"the update stopped at {where} ({exc}), and these files could "
                f"not be put back: {', '.join(_rel(game, p) for p in failed)}; "
                f"each original is kept beside it as <name>{KEPT_SUFFIX}") from exc
        if not isinstance(exc, Exception):
            raise
        raise V11PatchError(f"the update stopped at {where} ({exc}); every "
                            f"file was put back as it was") from exc

    for _, keep in kept:                    # 3. done: drop the originals
        if not _remove(keep):
            log(f"Could not remove {keep}; it can be deleted")
    _sweep(plan)
    log(f"Updated {len(work)} files to version 1.1")


def _sweep(plan):
    """Remove the temporary and kept files an interrupted earlier run left
    beside files that are new now (a rerun finds those done)."""
    for entry in plan.done:
        path = plan.paths.get(entry.name)
        if path is not None:
            _remove(path.with_name(path.name + TEMP_SUFFIX))
            _remove(path.with_name(path.name + KEPT_SUFFIX))


def _same(path, keep):
    """`path` still holds the original kept as `keep` (its swap never
    happened: the file was in use). False when either cannot be read."""
    try:
        return path.read_bytes() == keep.read_bytes()
    except OSError:
        return False


def _roll_back(kept, work):
    """Put every kept original back and remove the temporary files; the
    paths that could not be put back. A file whose swap never happened (it
    still equals its kept copy, e.g. the game held it open) needs no
    restore: its kept copy is only removed."""
    failed = []
    for path, keep in reversed(kept):
        if _same(path, keep):
            if not _remove(keep):
                failed.append(path)
            continue
        try:
            if os.path.exists(path) and not os.access(path, os.W_OK):
                os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE)
            os.replace(keep, path)
        except OSError:
            failed.append(path)
    for _, _, temp, _ in work:
        _remove(temp)
    return failed
