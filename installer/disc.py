"""Recognise the player's own Beach Life disc and unpack the game from it.

A disc is read through a "source": an ISO 9660 image (`IsoImage`) or a folder
or drive holding the disc's files (`FolderSource`). Both list names, give a
file's size and read a piece of it, with lookups that ignore case.

The game is the files of six InstallShield file groups (`GAME_GROUPS`) in the
disc's `data1.hdr`. A compressed entry is expanded from `data<volume>.cab`; an
uncompressed one lies loose on the disc at its own path; a placeholder in a
sub-folder stands for an empty folder the 2002 setup created.

`recognise` decides whether a disc is the one a manifest describes, without
writing anything. `unpack` writes the game into `<target>.partial` beside the
target, checking every file against the manifest as it goes, and renames it
to the target only when everything is right. On any failure the partial
folder is deleted. If another program holds a file in it open so that it
cannot be deleted completely, what is left keeps the marker file, and the
next unpack into the same target removes it.
"""
import dataclasses
import hashlib
import json
import os
import shutil
import time
from pathlib import Path, PurePosixPath, PureWindowsPath

from installer import editions, preflight, protection
from installer.iscab import MAX_HEADER, Cabinet, CabError
from installer.iso9660 import IsoError, IsoImage

GAME_GROUPS = ("BeachLife Comp Ess", "Ess_English", "Blanks", "UK Comp",
               "BeachLife Uncomp Esss", "UK Uncomp")
HEADER = "data1.hdr"
EXE = "BeachLife.exe"
SPRITE_ARCHIVE = "Data/Sprites/BLSprite.dat"
# Written first into every `.partial` folder this module creates: only a
# folder holding it is ever deleted as an earlier, unfinished unpack.
PARTIAL_MARKER = ".beachlife-remaster-unpack"

_PIECE = 1 << 20            # a loose file is copied this much at a time
_BLOCK = 1 << 20            # cabinet volumes are read this much at a time
_PROGRESS_STEP = 4 << 20    # report progress inside a file this often
# The final rename is tried this often, this many seconds apart: on Windows
# it fails while another program (a virus scanner) has a new file open.
_RENAME_TRIES = 10
_RENAME_DELAY = 0.5

_NO_HEADER = "This is not a Beach Life disc (no data1.hdr on it)."
_NOT_BEACH_LIFE = "This is not a Beach Life disc."
_FILES_DIFFER = ("This looks like the English v1.1 disc, but its files differ "
                 "from the one the remaster knows.")
_INCOMPLETE = "The disc is incomplete: {} is missing."
_DAMAGED_EXE = ("The game exe on this disc did not read back correctly; "
                "the disc or image may be damaged.")
_MAX_DIFFERENCES = 5

# Another Beach Life disc is described rather than just refused. The 2002
# setup was built in a "UK" and a "EURO" layout; the European disc adds one
# `Ess_<Language>` group per language. Its header records the unwrapped v1.0
# August 2002 build, while the disc holds that exe SecuROM-wrapped.
V10_EXE_MD5 = "685d45994b9784cdb2a2d6ac99f40949"
# The end of a refused disc's first line, which is all the disc tile shows of
# it (3 lines: tests/test_refusal_fit.py); the rest goes to Details.
NEEDS_ENGLISH_CD = "The remaster needs the English v1.1 CD."
LAYOUTS = (("EURO Comp", "the European Beach Life disc"),
           ("UK Comp", "a UK Beach Life disc"))


class DiscError(Exception):
    pass


class FolderSource:
    """A disc's files in a folder or on a drive; the `IsoImage` interface.

    Each lookup resolves the name one folder at a time, ignoring case, so a
    drive's root is never walked as a whole. Only `names()` walks the tree.
    """

    def __init__(self, path):
        self._root = os.fspath(path)
        self._listings = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._listings.clear()

    def _listing(self, folder):
        if folder not in self._listings:
            names = {}
            with os.scandir(folder) as it:
                for e in it:
                    names.setdefault(e.name.lower(), []).append(e.name)
            self._listings[folder] = names
        return self._listings[folder]

    def _path(self, name):
        parts = [p for p in name.replace("\\", "/").split("/") if p]
        if not parts or any(p in (".", "..") for p in parts):
            raise KeyError(name)
        here = self._root
        for part in parts:
            try:
                found = self._listing(here).get(part.lower(), ())
            except OSError:
                raise KeyError(name) from None
            if part in found:
                real = part
            elif len(found) == 1:
                real = found[0]
            else:                       # absent, or ambiguous in case
                raise KeyError(name)
            here = os.path.join(here, real)
        if not os.path.isfile(here):
            raise KeyError(name)
        return here

    def names(self):
        out = []
        for folder, subdirs, files in os.walk(self._root):
            subdirs.sort()
            rel = os.path.relpath(folder, self._root)
            for f in sorted(files):
                out.append(f if rel == "." else
                           PurePosixPath(*Path(rel).parts, f).as_posix())
        return out

    def size(self, name):
        return os.path.getsize(self._path(name))

    def read(self, name, offset=0, length=None):
        path = self._path(name)
        size = os.path.getsize(path)
        if length is None or offset + length > size:
            length = max(0, size - offset)
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read(length)
        if len(data) < length:
            raise OSError(f"{name}: the file ends before its size says it does")
        return data


def open_source(path):
    """A `FolderSource` for a folder or drive, an `IsoImage` for a file."""
    p = Path(path)
    if p.is_dir():
        return FolderSource(p)
    if not p.exists():
        raise DiscError(f"{p} does not exist.")
    try:
        return IsoImage(p)
    except IsoError as e:
        raise DiscError(str(e)) from None
    except OSError as e:
        raise DiscError(f"{p}: {e.strerror or e}") from None


@dataclasses.dataclass(frozen=True)
class Manifest:
    title: str
    exe_md5: str
    files: tuple    # ((path with forward slashes, size, md5 hex), ...)
    dirs: tuple     # (empty folder, ...)

    @property
    def total_bytes(self):
        return sum(size for _, size, _ in self.files)


def manifest_path(payload_dir):
    return Path(payload_dir) / "disc" / "english.json"


def load_manifest(path):
    try:
        with open(path, "rb") as fh:
            raw = json.loads(fh.read().decode("utf-8"))
        files = [(str(p), int(s), str(m).lower()) for p, s, m in raw["files"]]
        return Manifest(          # in `layout`'s order and case, whatever the file's
            title=str(raw["title"]), exe_md5=str(raw["exe_md5"]).lower(),
            files=tuple(sorted(files, key=lambda t: t[0].lower())),
            dirs=tuple(sorted(str(d) for d in raw["dirs"])))
    except OSError as e:
        raise DiscError(f"{path}: {e.strerror or e}") from None
    except (KeyError, TypeError, ValueError) as e:
        raise DiscError(f"{path}: damaged disc manifest ({e})") from None


def _game(cab):
    """The game's entries of a parsed header: (Manifest, {path: CabFile})."""
    entries = [f for g in GAME_GROUPS for f in cab.groups.get(g, ())]
    files = [f for f in entries if not f.placeholder]
    exe = next((f for f in files if f.path.lower() == EXE.lower()), None)
    found = Manifest(
        title="", exe_md5=exe.md5 if exe else "",
        files=tuple(sorted(((f.path, f.size, f.md5) for f in files),
                           key=lambda t: t[0].lower())),
        dirs=tuple(sorted({f.directory for f in entries
                           if f.placeholder and f.directory})))
    return found, {f.path: f for f in files}


def _header(source):
    """The source's parsed `data1.hdr`, its size checked before reading it."""
    if source.size(HEADER) > MAX_HEADER:
        raise CabError(f"damaged cabinet header: larger than {MAX_HEADER >> 20} MiB")
    return Cabinet(source.read(HEADER))


def layout(source):
    """What this disc would install, from its `data1.hdr`.

    Raises `KeyError` when the source has no header, `CabError` when it does
    not parse, and `IsoError` / `OSError` when it cannot be read.
    """
    return _game(_header(source))[0]


@dataclasses.dataclass
class DiscReport:
    ok: bool
    messages: list


class _VolumeReader:
    """`read_volume` for `Cabinet.expand`, reading in large blocks.

    One per file: a block starts where the read does and stops at the end of
    that file's stored bytes, so a file never reads past its own data.
    """

    def __init__(self, source, f):
        self._source = source
        self._end = f.offset + f.stored_size
        self._at = None          # (volume, offset) of the block in _buf
        self._buf = b""

    def __call__(self, volume, offset, length):
        at = self._at
        if (at is None or at[0] != volume or offset < at[1]
                or offset + length > at[1] + len(self._buf)):
            want = max(length, min(_BLOCK, self._end - offset))
            self._buf = self._source.read(f"data{volume}.cab", offset, want)
            self._at = at = (volume, offset)
        i = offset - at[1]
        return self._buf[i:i + length]


def _pieces(source, cab, f):
    """The file's bytes in pieces: expanded from its cabinet, or copied."""
    if f.compressed:
        yield from cab.expand(f, _VolumeReader(source, f))
        return
    pos = 0
    while pos < f.size:
        n = min(_PIECE, f.size - pos)
        data = source.read(f.path, pos, n)
        if len(data) != n:
            raise OSError(f"{f.path}: the disc ends before the file does")
        pos += n
        yield data


def _differences(found, manifest):
    have = {p: (s, m) for p, s, m in found.files}
    want = {p: (s, m) for p, s, m in manifest.files}
    lines = [f"  missing: {p}" for p in want if p not in have]
    lines += [f"  different: {p}" for p in want if p in have and have[p] != want[p]]
    lines += [f"  extra: {p}" for p in have if p not in want]
    lines += [f"  missing: {d}" for d in manifest.dirs if d not in found.dirs]
    lines += [f"  extra: {d}" for d in found.dirs if d not in manifest.dirs]
    return lines[:_MAX_DIFFERENCES]


def _header_exe(cab, name=EXE):
    """The header's entry for exe `name` in any game group, or None."""
    return next((f for g, members in cab.groups.items() if not g.startswith("<")
                 for f in members
                 if not f.placeholder and f.name.lower() == name.lower()), None)


def _language_order(name):
    """The game's own order (editions.EDITIONS); unknown names last, A-Z."""
    order = [e.name for e in editions.EDITIONS]
    return (order.index(name), "") if name in order else (len(order), name)


def _exe_head(source, cab, f):
    """The exe's first bytes as the disc holds it; b"" when unreadable."""
    try:
        if not f.compressed:
            return source.read(f.path, 0, protection.HEAD_BYTES)
        head = b""
        for piece in _pieces(source, cab, f):
            head += piece
            if len(head) >= protection.HEAD_BYTES:
                break
        return head[:protection.HEAD_BYTES]
    except (IsoError, CabError, OSError, KeyError):
        return b""


def describe(source, cab, manifest):
    """Why a Beach Life disc that is not the manifest's cannot be installed:
    its edition, languages, version and copy protection, in one first line
    that stands alone (the window shows only that line)."""
    name = next((text for group, text in LAYOUTS if group in cab.groups),
                "a Beach Life disc")
    if _header_exe(cab, preflight.US_EXE_NAME) is not None:
        name = "the US Virtual Resort: Spring Break disc"
    langs = sorted((g[len("Ess_"):] for g in cab.groups if g.startswith("Ess_")),
                   key=_language_order)
    exe = _header_exe(cab)
    version = ""
    if exe is not None and exe.md5.lower() == V10_EXE_MD5:
        version = ", version 1.0"
    elif exe is not None and exe.md5.lower() == manifest.exe_md5.lower():
        version = ", version 1.1"
    wrapped = exe is not None and protection.is_securom(_exe_head(source, cab, exe))
    first = (f"This is {name}{version}"
             + (", copy-protected (SecuROM)" if wrapped else "")
             + ". " + NEEDS_ENGLISH_CD)
    out = [first]
    if langs:
        out.append(f"Its languages: {', '.join(langs)}.")
    out.append(preflight.NEEDED_VERSION)
    if wrapped and version == ", version 1.0":
        out.append(preflight.PATCH_KEEPS_PROTECTION)
    return out + [preflight.OPENBEACH]


def _recognise(source, manifest):
    try:
        cab = _header(source)
    except KeyError:
        return DiscReport(False, [_NO_HEADER])
    except CabError:
        return DiscReport(False, [_NOT_BEACH_LIFE])
    if not any(g in cab.groups for g in GAME_GROUPS + tuple(g for g, _ in LAYOUTS)):
        return DiscReport(False, [_NOT_BEACH_LIFE])
    header_exe = _header_exe(cab)
    if (header_exe is None and not any(g in cab.groups for g in GAME_GROUPS)
            and _header_exe(cab, preflight.US_EXE_NAME) is None):
        # only a group name shared with other Eidos discs, and no game exe
        return DiscReport(False, [_NOT_BEACH_LIFE])
    if header_exe is None or header_exe.md5.lower() != manifest.exe_md5.lower():
        return DiscReport(False, describe(source, cab, manifest))
    found, entries = _game(cab)
    if (found.files, found.dirs) != (manifest.files, manifest.dirs):
        return DiscReport(False, [_FILES_DIFFER] + _differences(found, manifest))
    for path, _, _ in found.files:
        f = entries[path]
        if f.compressed:
            continue
        try:
            if source.size(path) != f.size:
                return DiscReport(False, [_INCOMPLETE.format(path)])
        except KeyError:
            return DiscReport(False, [_INCOMPLETE.format(path)])
    for volume in sorted({f.volume for f in entries.values() if f.compressed}):
        try:
            source.size(f"data{volume}.cab")
        except KeyError:
            return DiscReport(False, [_INCOMPLETE.format(f"data{volume}.cab")])
    exe = next((f for p, f in entries.items() if p.lower() == EXE.lower()), None)
    if exe is None:
        return DiscReport(False, describe(source, cab, manifest))
    h = hashlib.md5()
    for piece in _pieces(source, cab, exe):
        h.update(piece)
    if h.hexdigest() != manifest.exe_md5.lower():
        # the header names the right exe (checked above); its bytes are not it
        return DiscReport(False, [_DAMAGED_EXE])
    return DiscReport(True, [manifest.title])


def recognise(source, manifest):
    """Is this the disc `manifest` describes? Reads only; never raises for a
    bad disc. The first message says why not, or is the manifest's title."""
    try:
        return _recognise(source, manifest)
    except (IsoError, CabError, OSError, KeyError, DiscError) as e:
        return DiscReport(False, [f"The disc could not be read: {e}"])


def space_needed(manifest):
    """The game, plus the remaster's one-time copy of the sprite archive,
    plus the margin preflight keeps."""
    sprites = next((s for p, s, _ in manifest.files
                    if p.lower() == SPRITE_ARCHIVE.lower()), 0)
    return manifest.total_bytes + sprites + preflight.SPACE_MARGIN


def _unsafe(path):
    """Could writing `path` under a folder land outside it, on any system?"""
    if not path or "\0" in path:
        return True
    for pure in (PureWindowsPath(path), PurePosixPath(path)):
        if pure.is_absolute() or pure.drive or pure.root or not pure.parts:
            return True
        for part in pure.parts:
            # "..", and the names Windows trims to "" or ".." ("...", ". .")
            if ":" in part or part.rstrip(". ") == "":
                return True
    return False


def _free_space(folder):
    """Free bytes on the drive that holds `folder` (which may not exist)."""
    here = folder
    while not here.exists() and here.parent != here:
        here = here.parent
    return shutil.disk_usage(str(here)).free


def _is_link(p):
    return p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())


def _refuse_target(target):
    not_empty = DiscError(f"{target} is not empty. Choose a new or empty folder.")
    if os.path.ismount(target):
        # the partial folder would sit on the drive above, and the final
        # rename could not replace a mount point
        raise DiscError(f"{target} is the top of a drive. Choose a folder "
                        f"inside it, such as {target / 'Beach Life'}.")
    if not target.name:
        raise not_empty
    try:
        if _is_link(target):
            raise not_empty
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            raise not_empty
    except OSError as e:
        raise DiscError(f"{target}: {e.strerror or e}") from None


def _remove_empty(folders):
    """Undo creating `folders` (deepest first), stopping at one in use."""
    for folder in folders:
        try:
            folder.rmdir()
        except OSError:
            break


def unpack(source, target, manifest, log, progress):
    """Write the game from `source` into `target`, verified, atomically.

    `progress(done_bytes, total_bytes)`. Raises `DiscError`; on any failure
    the partial folder is deleted (or, if a file in it is held open, left
    with its marker for the next run to remove) and the target is left as it
    was: an empty target is removed before writing and put back on failure.
    An exception raised from `progress` (a cancel) cleans up the same way.
    """
    report = recognise(source, manifest)
    if not report.ok:
        raise DiscError(report.messages[0])
    target = Path(os.path.abspath(target))
    _refuse_target(target)
    for path in [p for p, _, _ in manifest.files] + list(manifest.dirs):
        if _unsafe(path):
            raise DiscError(f"unsafe path on the disc: {path}")
    needed = space_needed(manifest)
    try:
        free = _free_space(target.parent)       # where `.partial` is written
    except OSError as e:
        raise DiscError(f"{target}: {e.strerror or e}") from None
    if free < needed:
        raise DiscError(f"Not enough free space: {needed / 1e9:.1f} GB needed.")
    try:
        cab = _header(source)
    except (IsoError, CabError, OSError, KeyError) as e:
        raise DiscError(f"{HEADER}: {e}") from e
    entries = _game(cab)[1]

    partial = target.with_name(target.name + ".partial")
    made_parents = []       # folders above the target that this run creates
    here = partial.parent
    while not here.exists() and here.parent != here:
        made_parents.append(here)
        here = here.parent
    marker = partial / PARTIAL_MARKER

    # An existing empty target is removed now, not after the unpack: on
    # Windows a folder that is some program's current directory cannot be,
    # and finding that out after every file is written would waste them all.
    removed_target = False
    if target.exists():
        try:
            target.rmdir()
        except OSError as e:
            if getattr(e, "winerror", None) == 32:      # a sharing violation
                raise DiscError(
                    f"{target} is in use: close the terminal or program that "
                    "is open in it, or choose another folder.") from None
            raise DiscError(f"{target} cannot be replaced ({e.strerror or e}). "
                            "Choose another folder.") from None
        removed_target = True

    def put_back_target():
        if removed_target and not target.exists():
            try:
                target.mkdir()
            except OSError:
                pass

    created = False
    try:
        if partial.exists() or _is_link(partial):
            if (_is_link(partial) or not partial.is_dir()
                    or _is_link(marker) or not marker.is_file()):
                raise DiscError(f"{partial} is in the way: move or delete it, "
                                "then try again.")
            log(f"Removing an unfinished earlier unpack: {partial}")
            shutil.rmtree(partial)
        partial.mkdir(parents=True)
        created = True
        with open(marker, "xb"):
            pass
    except (OSError, DiscError) as e:
        if created:
            shutil.rmtree(partial, ignore_errors=True)
        put_back_target()
        _remove_empty(made_parents)
        if isinstance(e, DiscError):
            raise
        raise DiscError(f"{partial}: {e.strerror or e}") from None

    total = manifest.total_bytes
    current = str(partial)
    try:
        log(f"Unpacking {len(manifest.files)} files ({total / 1e6:.0f} MB) "
            f"from the disc...")
        done = 0
        progress(0, total)
        for path, size, md5 in manifest.files:
            current = path
            dest = partial.joinpath(*path.split("/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            h, n, reported = hashlib.md5(), 0, 0
            with open(dest, "xb") as out:
                for piece in _pieces(source, cab, entries[path]):
                    out.write(piece)
                    h.update(piece)
                    n += len(piece)
                    if n - reported >= _PROGRESS_STEP and n <= size:
                        reported = n
                        progress(done + n, total)
            if n != size or h.hexdigest() != md5.lower():
                raise DiscError(f"{path} did not unpack correctly "
                                "(the disc or image may be damaged).")
            done += size
            progress(done, total)
        for d in manifest.dirs:
            current = d
            partial.joinpath(*d.split("/")).mkdir(parents=True, exist_ok=True)
        current = str(target)
        _replace(partial, target)       # the marker goes along, then is removed
    except BaseException as e:
        shutil.rmtree(partial, ignore_errors=True)
        _mark_leftover(partial, marker)
        put_back_target()
        _remove_empty(made_parents)
        if isinstance(e, KeyError):
            raise DiscError(f"{current}: {e.args[0]} is not on the disc") from None
        if isinstance(e, (IsoError, CabError, OSError)):
            raise DiscError(f"{current}: {e}") from e
        raise
    moved = target / PARTIAL_MARKER
    try:
        moved.unlink()
    except OSError as e:
        log(f"Could not remove {moved} ({e.strerror or e}); it is safe to delete.")
    log(f"Unpacked the game into {target}.")


def _replace(partial, target):
    """`os.replace`, tried again while Windows refuses it because another
    program (a virus scanner, an indexer) has a file in `partial` open."""
    for attempt in range(_RENAME_TRIES):
        try:
            os.replace(partial, target)
            return
        except PermissionError:
            if attempt + 1 >= _RENAME_TRIES:
                raise
            time.sleep(_RENAME_DELAY)


def _mark_leftover(partial, marker):
    """After a cleanup that could not delete all of `partial` (a file in it
    held open), put the marker back so the next run may remove the rest."""
    try:
        if partial.is_dir() and not _is_link(partial) and not marker.exists():
            with open(marker, "xb"):
                pass
    except OSError:
        pass
