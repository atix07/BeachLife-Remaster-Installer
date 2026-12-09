"""Recognise the player's own Beach Life disc and unpack the game from it.

A disc is read through a "source": an ISO 9660 image (`IsoImage`) or a folder
or drive holding the disc's files (`FolderSource`). Both list names, give a
file's size and read a piece of it, with lookups that ignore case.

The game is the files of InstallShield file groups in the disc's `data1.hdr`.
The 2002 setup was built in two layouts (`UK`, `EURO`): the same shared
groups, the layout's own `<UK|EURO> Comp` / `Uncomp` groups, and one
`Ess_<Language>` group per language, holding that language's
`BeachLife.ini` (`Language=N`) and web links. The English disc has only
`Ess_English`; the European disc, one pressing for five countries, has five,
and the player chooses one. A compressed entry is expanded from
`data<volume>.cab`; an uncompressed one lies loose on the disc at the path
the header names; a placeholder in a sub-folder stands for an empty folder
the 2002 setup created.

Only the cabinet is read: its header, its volumes, and the loose files the
chosen groups name (the exe, its DLLs, the readmes). Never another
language's group, or anything else on the disc beside the cabinets; an
image's folders are read only on the path to such a file (`IsoImage`). The
autorun (`NOT_THE_GAME`) is left out of a disc taken by its header; the
English v1.1 disc's exact file list (`english.json`) keeps it, as every
disc install has since 1.3.

`recognise` decides whether a disc can be installed, without writing
anything. The English v1.1 disc is the one `payload/disc/english.json`
describes, file for file. Another disc of a known layout is taken by its
header, every file checked against the header's own size and md5; the one
exception is a SecuROM-wrapped loose exe, whose header entry records the
unwrapped build: it is taken as the disc holds it (the official patch's
prescan and the loader check it later). A v1.0 disc is taken only when the
official patch the launcher uses updates its exe (`preflight.v10_patch`, by
the exe's bytes as the disc holds them); any other v1.0 disc, the first
English disc among them, is refused here, before anything is unpacked. The
US release and unknown layouts are refused (`describe`).

`unpack` writes the game, in the chosen language, into `<target>.partial`
beside the target, checking every file as it goes, and renames it to the
target only when everything is right. On any failure the partial folder is
deleted. If another program holds a file in it open so that it cannot be
deleted completely, what is left keeps the marker file, and the next unpack
into the same target removes it.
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
_NOT_A_LANGUAGE = "{} is not one of this disc's languages ({})."


@dataclasses.dataclass(frozen=True, eq=False)
class Layout:
    """One of the 2002 setup's two disc layouts: its game groups and, per
    edition name, that language's `Ess_` group."""
    name: str                  # "uk" or "euro"
    groups: tuple              # the game, in every language
    language_groups: dict      # edition name -> "Ess_<Language>"
    title: str                 # what the player is told the disc is

    @property
    def marker(self):
        """The group only this layout has."""
        return self.groups[2]


_SHARED = ("BeachLife Comp Ess", "Blanks")
UK = Layout("uk", _SHARED + ("UK Comp", "BeachLife Uncomp Esss", "UK Uncomp"),
            {"English": "Ess_English"}, "Beach Life, UK disc")
EURO = Layout("euro", _SHARED + ("EURO Comp", "BeachLife Uncomp Esss", "EURO Uncomp"),
              {e.name: f"Ess_{e.name}" for e in editions.EDITIONS
               if not e.is_english}, "Beach Life, European disc")
LAYOUTS = (UK, EURO)
# Named by the layout's loose group, but the disc's own start menu, not the
# game: left out of a disc taken by its header (never read, never installed).
# The English v1.1 disc's exact file list (english.json) keeps them, as every
# disc install has since 1.3.
NOT_THE_GAME = ("autorun.inf", "autorun.exe")

# Every layout's header records the unwrapped v1.0 August 2002 build; the
# European disc holds that exe SecuROM-wrapped.
V10_EXE_MD5 = "685d45994b9784cdb2a2d6ac99f40949"
# A refused disc's first line is all the disc tile shows of it (3 lines:
# tests/test_refusal_fit.py); the rest goes to Details.
US_DISC = ("This is the US Virtual Resort: Spring Break disc. Its game is "
           f"{preflight.US_EXE_NAME}, a different program the remaster does "
           "not fit.")
_UNKNOWN_LAYOUT = "in a layout the launcher cannot unpack"
_NO_EXE = f"but its file list has no {EXE}"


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
    """`recognise`'s verdict. When `ok`, the first message is the disc's
    title and the rest are notices for Details (its languages, the v1.0
    update, the copy protection); when not, the first says why, standing
    alone (the window shows only that line)."""
    ok: bool
    messages: list
    layout: Layout | None = None
    version: str = ""              # "1.0", "1.1", or "" when not known
    languages: list = dataclasses.field(default_factory=list)   # EDITIONS order
    protected: bool = False        # the exe is SecuROM-wrapped: an advisory
    # What an unpack writes, per language: the files and the empty folders.
    files: dict = dataclasses.field(default_factory=dict)       # name -> Manifest
    # The header's groups each language's unpack takes.
    groups: dict = dataclasses.field(default_factory=dict)      # name -> tuple

    @property
    def title(self):
        return self.messages[0] if self.ok and self.messages else ""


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


def _pieces(source, cab, f, size=None):
    """The file's bytes in pieces: expanded from its cabinet, or copied
    (`size` bytes of a loose file: the header's size unless given)."""
    if f.compressed:
        yield from cab.expand(f, _VolumeReader(source, f))
        return
    size = f.size if size is None else size
    pos = 0
    while pos < size:
        n = min(_PIECE, size - pos)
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


_DISC_NAMES = {"uk": "a UK Beach Life disc", "euro": "the European Beach Life disc"}
_VERSION_TEXT = {"1.0": ", version 1.0", "1.1": ", version 1.1"}


def _version(md5):
    """The build the header's exe entry records: "1.0", "1.1" or ""."""
    md5 = md5.lower()
    if md5 == V10_EXE_MD5:
        return "1.0"
    if md5 == preflight.PRISTINE_EXE_MD5:
        return "1.1"
    return ""


def _layout_of(cab):
    return next((lay for lay in LAYOUTS if lay.marker in cab.groups), None)


def _languages(cab, lay):
    """The layout's languages this disc holds, in the game's order. A layout
    of one language (the UK's) holds it whatever its groups are called."""
    if len(lay.language_groups) == 1:
        return list(lay.language_groups)
    return sorted((name for name, group in lay.language_groups.items()
                   if group in cab.groups), key=_language_order)


def _selection(cab, groups):
    """The groups' files, {path: CabFile} (a later group wins a path both
    name), and their empty folders. The autorun is not the game's."""
    entries, dirs = {}, set()
    for group in groups:
        for f in cab.groups.get(group, ()):
            if f.placeholder:
                if f.directory:
                    dirs.add(f.directory)
            elif f.path.lower() not in NOT_THE_GAME:
                entries[f.path] = f
    return entries, tuple(sorted(dirs))


def describe(source, cab):
    """Why a Beach Life disc cannot be installed: what it is (its edition,
    version and copy protection) and why not, in one first line that stands
    alone (the window shows only that line); then its languages, and where
    it can be played instead."""
    exe = _header_exe(cab)
    if exe is None and _header_exe(cab, preflight.US_EXE_NAME) is not None:
        return [US_DISC, preflight.OPENBEACH]
    lay = _layout_of(cab)
    name = _DISC_NAMES[lay.name] if lay is not None else "a Beach Life disc"
    version = _VERSION_TEXT.get(_version(exe.md5), "") if exe is not None else ""
    wrapped = exe is not None and protection.is_securom(_exe_head(source, cab, exe))
    why = (_UNKNOWN_LAYOUT if lay is None else _NO_EXE if exe is None
           else "but it holds none of the game's languages")
    out = [f"This is {name}{version}"
           + (", copy-protected (SecuROM)" if wrapped else "") + f", {why}."]
    langs = sorted((g[len("Ess_"):] for g in cab.groups if g.startswith("Ess_")),
                   key=_language_order)
    if langs:
        out.append(f"Its languages: {', '.join(langs)}.")
    return out + [preflight.OPENBEACH]


def _not_covered(lay, languages):
    """Why a v1.0 disc whose exe the official patch the launcher uses does
    not update is refused: one first line for the disc tile, then Details."""
    out = [f"This is {_DISC_NAMES[lay.name]}, version 1.0, a pressing the "
           f"remaster does not cover."]
    if len(languages) > 1:
        out.append(f"Its languages: {', '.join(languages)}.")
    return out + [preflight.V10_OTHER_BUILDS, preflight.OPENBEACH]


def _missing(source, entries, sizes):
    """The first file of `entries` the disc lacks (a loose file not there at
    its size, or a cabinet volume), else None. `sizes` overrides a loose
    file's header size."""
    for path, f in entries.items():
        if f.compressed:
            continue
        try:
            if source.size(path) != sizes.get(path, f.size):
                return path
        except KeyError:
            return path
    for volume in sorted({f.volume for f in entries.values() if f.compressed}):
        try:
            source.size(f"data{volume}.cab")
        except KeyError:
            return f"data{volume}.cab"
    return None


def _recognise_known(source, cab, manifest):
    """The English v1.1 disc: exactly the manifest's files."""
    found, entries = _game(cab)
    if (found.files, found.dirs) != (manifest.files, manifest.dirs):
        return DiscReport(False, [_FILES_DIFFER] + _differences(found, manifest))
    missing = _missing(source, entries, {})
    if missing is not None:
        return DiscReport(False, [_INCOMPLETE.format(missing)])
    exe = next((f for p, f in entries.items() if p.lower() == EXE.lower()), None)
    if exe is None:
        return DiscReport(False, describe(source, cab))
    h = hashlib.md5()
    for piece in _pieces(source, cab, exe):
        h.update(piece)
    if h.hexdigest() != manifest.exe_md5.lower():
        # the header names the right exe (checked above); its bytes are not it
        return DiscReport(False, [_DAMAGED_EXE])
    return DiscReport(True, [manifest.title], layout=UK, version="1.1",
                      languages=["English"], files={"English": manifest},
                      groups={"English": GAME_GROUPS})


def _recognise_by_header(source, cab, lay):
    """A disc of a known layout: every language's files, by the header."""
    languages = _languages(cab, lay)
    base, _ = _selection(cab, lay.groups)
    exe = next((f for p, f in base.items() if p.lower() == EXE.lower()), None)
    if exe is None or not languages:
        return DiscReport(False, describe(source, cab))
    # The exe as the disc holds it. A loose exe may be SecuROM-wrapped, the
    # header recording the unwrapped build: it is taken as it is.
    try:
        size = exe.size if exe.compressed else source.size(exe.path)
    except KeyError:
        return DiscReport(False, [_INCOMPLETE.format(exe.path)])
    h, pieces = hashlib.md5(), []
    for piece in _pieces(source, cab, exe, size):
        h.update(piece)
        pieces.append(piece)
    data = b"".join(pieces)                       # about 2 MB
    n, digest = len(data), h.hexdigest()
    protected = protection.is_securom(data[:protection.HEAD_BYTES])
    if (n, digest) != (exe.size, exe.md5.lower()) and (
            exe.compressed or not protected or n != size):
        return DiscReport(False, [_DAMAGED_EXE])
    version = _version(exe.md5)
    # A v1.0 disc is installed only when the official patch the launcher
    # uses updates its exe; any other is refused now, before an unpack.
    if version == "1.0" and not all(
            preflight.v10_patch(data, editions.by_name(language), lay.name)
            for language in languages):
        return DiscReport(False, _not_covered(lay, languages))

    files, groups = {}, {}
    for language in languages:
        group = lay.language_groups[language]
        chosen = lay.groups + ((group,) if group in cab.groups else ())
        entries, dirs = _selection(cab, chosen)
        missing = _missing(source, entries, {exe.path: size})
        if missing is not None:
            return DiscReport(False, [_INCOMPLETE.format(missing)])
        listed = [(p, size, digest) if f is exe else (p, f.size, f.md5.lower())
                  for p, f in entries.items()]
        files[language] = Manifest(
            title=f"{lay.title} ({language})", exe_md5=digest,
            files=tuple(sorted(listed, key=lambda t: t[0].lower())), dirs=dirs)
        groups[language] = chosen

    messages = [lay.title + _VERSION_TEXT.get(version, "")]
    if len(languages) > 1:
        messages.append(f"Its languages: {', '.join(languages)}.")
    if version == "1.0":
        messages.append(preflight.V10_NOTICE)
    if protected:
        messages.append(preflight.PROTECTED_ADVISORY)
    return DiscReport(True, messages, layout=lay, version=version,
                      languages=languages, protected=protected, files=files,
                      groups=groups)


def _recognise(source, manifest):
    try:
        cab = _header(source)
    except KeyError:
        return DiscReport(False, [_NO_HEADER])
    except CabError:
        return DiscReport(False, [_NOT_BEACH_LIFE])
    if not any(g in cab.groups
               for g in GAME_GROUPS + tuple(lay.marker for lay in LAYOUTS)):
        return DiscReport(False, [_NOT_BEACH_LIFE])
    header_exe = _header_exe(cab)
    if (header_exe is None and not any(g in cab.groups for g in GAME_GROUPS)
            and _header_exe(cab, preflight.US_EXE_NAME) is None):
        # only a group name shared with other Eidos discs, and no game exe
        return DiscReport(False, [_NOT_BEACH_LIFE])
    lay = _layout_of(cab)
    if header_exe is None or lay is None:
        return DiscReport(False, describe(source, cab))
    if (manifest is not None and lay is UK
            and header_exe.md5.lower() == manifest.exe_md5.lower()):
        return _recognise_known(source, cab, manifest)
    return _recognise_by_header(source, cab, lay)


def recognise(source, manifest=None):
    """Can this disc be installed, and in which languages? Reads only; never
    raises for a bad disc. `manifest` is the English v1.1 disc's
    (`payload/disc/english.json`): that disc must match it file for file.
    When the report is not `ok`, its first message says why."""
    try:
        return _recognise(source, manifest)
    except (IsoError, CabError, OSError, KeyError, DiscError) as e:
        return DiscReport(False, [f"The disc could not be read: {e}"])


_LANGIDS = {0x09: "English", 0x0C: "French", 0x10: "Italian", 0x07: "German",
            0x0A: "Spanish", 0x15: "Polish"}       # Windows primary language ids
_LOCALES = {"en": "English", "fr": "French", "it": "Italian", "de": "German",
            "es": "Spanish", "pl": "Polish"}


def system_language():
    """The edition named by the system's display language (Windows' UI
    language; elsewhere the locale), or "" when it is none of the six."""
    try:
        if os.name == "nt":
            import ctypes
            langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            return _LANGIDS.get(langid & 0x3FF, "")
        for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
            value = os.environ.get(key, "")
            if value:
                code = value.split(".")[0].split("_")[0].split("@")[0].lower()
                return _LOCALES.get(code, "")
    except Exception:                                  # noqa: BLE001
        pass
    return ""


def choose_language(report, language=""):
    """The language an unpack of this disc installs: `language`, which must
    be one of the disc's; or, when "", the system's language when the disc
    has it, else the disc's first in the game's order. Raises DiscError."""
    if language:
        if language not in report.languages:
            raise DiscError(_NOT_A_LANGUAGE.format(
                language, ", ".join(report.languages) or "none"))
        return language
    if not report.languages:
        raise DiscError("This disc holds none of the game's languages.")
    mine = system_language()
    if mine in report.languages:
        return mine
    return sorted(report.languages, key=_language_order)[0]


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


def unpack(source, target, report, language, log, progress):
    """Write the game from `source` into `target`, verified, atomically: the
    files `recognise` found (`report`) for `language` ("": `choose_language`'s
    pick), each checked against its size and md5 as it is written.

    `progress(done_bytes, total_bytes)`. Raises `DiscError`; on any failure
    the partial folder is deleted (or, if a file in it is held open, left
    with its marker for the next run to remove) and the target is left as it
    was: an empty target is removed before writing and put back on failure.
    An exception raised from `progress` (a cancel) cleans up the same way.
    """
    if not report.ok:
        raise DiscError(report.messages[0] if report.messages else _NOT_BEACH_LIFE)
    language = choose_language(report, language)
    manifest = report.files[language]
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
    # Only the chosen groups' entries: nothing else on the disc is read.
    entries = {f.path: f for g in report.groups[language]
               for f in cab.groups.get(g, ()) if not f.placeholder}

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
        if len(report.languages) > 1:
            log(f"Language: {language}.")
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
                for piece in _pieces(source, cab, entries[path], size):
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
