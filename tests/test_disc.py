"""Recognising and unpacking a Beach Life disc, on synthetic discs."""
import dataclasses
import hashlib
import json
import os
import shutil
import types
from pathlib import Path

import pytest

from discfix import build_disc, build_iso, fake_pe
from paths import DISC_IMAGE, have_disc

from installer import disc, preflight
from installer.iso9660 import IsoError, IsoImage

FILES = {"BeachLife.exe": b"MZ" + b"e" * 3000, "BeachLife.ini": b"[Video]\r\n",
         "Data/text_uk.ble": b"t" * 70000, "Data/Sprites/BLSprite.dat": bytes(range(256)) * 600,
         "Web Links/Eidos.url": b"u"}

WRAPPED = fake_pe((".text", ".rdata", ".data", ".cms_t", ".cms_d"), 5000)


def unpack(src, target, man, log=lambda m: None, progress=lambda *a: None,
           language=""):
    """Recognise the disc against `man`, then unpack what that found."""
    return disc.unpack(src, target, disc.recognise(src, man), language, log,
                       progress)


@pytest.fixture(autouse=True)
def sources(monkeypatch):
    """Every source a test opens, closed when the test ends.

    The tests open sources inline (`disc.open_source(iso)`) and never close
    them; this records each one through the real `open_source` and closes it
    at teardown, so no image is left open (and no ResourceWarning fires).
    """
    opened, real = [], disc.open_source

    def recording(path):
        src = real(path)
        opened.append(src)
        return src

    monkeypatch.setattr(disc, "open_source", recording)
    yield opened
    for src in opened:
        src.close()


def made(tmp_path):
    iso, man = build_disc(tmp_path, FILES)
    return disc.open_source(iso), disc.load_manifest(man)


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_recognises_its_own_disc(tmp_path):
    src, man = made(tmp_path)
    r = disc.recognise(src, man)
    assert r.ok and r.messages == ["Test disc"]
    # the manifest's disc is the English v1.1 one, whatever its test exe
    assert (r.layout.name, r.version, r.languages, r.protected) == ("uk", "1.1", ["English"], False)
    assert r.files == {"English": man}


def test_unpack_writes_exactly_the_manifest(tmp_path):
    src, man = made(tmp_path); target = tmp_path / "game"; seen = []
    unpack(src, target, man, lambda m: None, lambda done, total: seen.append((done, total)))
    assert tree(target) == FILES
    assert (target / "Data" / "Temp").is_dir() and not any((target / "Data" / "Temp").iterdir())
    assert not (tmp_path / "game.partial").exists()
    assert seen[-1] == (man.total_bytes, man.total_bytes)
    assert [d for d, _ in seen] == sorted(d for d, _ in seen)


def test_an_empty_existing_target_is_fine(tmp_path):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir()
    unpack(src, target, man, lambda m: None, lambda *a: None)
    assert tree(target) == FILES


def test_target_must_be_empty_or_absent(tmp_path):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir(); (target / "x").write_bytes(b"1")
    with pytest.raises(disc.DiscError, match="not empty"):
        unpack(src, target, man, lambda m: None, lambda *a: None)
    assert tree(target) == {"x": b"1"}
    afile = tmp_path / "afile"; afile.write_bytes(b"1")
    with pytest.raises(disc.DiscError, match="not empty"):
        unpack(src, afile, man, lambda m: None, lambda *a: None)


def test_a_stale_partial_folder_is_replaced(tmp_path):
    src, man = made(tmp_path); (tmp_path / "game.partial").mkdir(); (tmp_path / "game.partial" / "junk").write_bytes(b"j")
    (tmp_path / "game.partial" / disc.PARTIAL_MARKER).write_bytes(b"")   # one of ours
    unpack(src, tmp_path / "game", man, lambda m: None, lambda *a: None)
    assert "junk" not in tree(tmp_path / "game")


def test_a_manifest_that_disagrees_with_the_header_is_refused(tmp_path):
    iso, man_path = build_disc(tmp_path, FILES); man = disc.load_manifest(man_path)
    files = [(p, s, "0" * 32 if p == "Data/text_uk.ble" else m) for p, s, m in man.files]
    wrong = dataclasses.replace(man, files=tuple(files))
    with pytest.raises(disc.DiscError, match="files differ"):
        unpack(disc.open_source(iso), tmp_path / "game", wrong, lambda m: None, lambda *a: None)
    assert not (tmp_path / "game").exists() and not (tmp_path / "game.partial").exists()


def test_damaged_data_leaves_nothing(tmp_path):
    # the header is intact, the stored bytes are not: caught by the md5 while writing
    iso, man_path = build_disc(tmp_path, FILES); man = disc.load_manifest(man_path)
    src = disc.open_source(iso); real = src.read
    def rotten(name, offset=0, length=None):
        data = real(name, offset, length)
        return bytes(len(data)) if name.lower().endswith(".cab") and offset > 0 else data
    src.read = rotten
    with pytest.raises(disc.DiscError, match="damaged"):
        unpack(src, tmp_path / "game", man, lambda m: None, lambda *a: None)
    assert not (tmp_path / "game").exists() and not (tmp_path / "game.partial").exists()


def test_a_short_read_fails_cleanly(tmp_path):
    iso, man_path = build_disc(tmp_path, FILES); man = disc.load_manifest(man_path)
    src = disc.open_source(iso); real = src.read
    def flaky(name, offset=0, length=None):
        if name.lower().endswith(".cab") and offset > 0:
            raise IsoError("data1.cab: the image ends before the file does")
        return real(name, offset, length)
    src.read = flaky
    with pytest.raises(disc.DiscError, match="Data/"):
        unpack(src, tmp_path / "game", man, lambda m: None, lambda *a: None)
    assert not (tmp_path / "game").exists() and not (tmp_path / "game.partial").exists()


def test_not_enough_space_is_refused(tmp_path, monkeypatch):
    src, man = made(tmp_path)
    monkeypatch.setattr(disc.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=1024))
    with pytest.raises(disc.DiscError, match="Not enough free space"):
        unpack(src, tmp_path / "game", man, lambda m: None, lambda *a: None)
    assert not (tmp_path / "game.partial").exists()


@pytest.mark.parametrize("bad", ["../evil.txt", "C:/x.txt", "Data/../../evil.txt"])
def test_paths_cannot_leave_the_target(tmp_path, bad):
    iso, man_path = build_disc(tmp_path, {**FILES, bad: b"x"})
    with pytest.raises(disc.DiscError, match="unsafe path"):
        unpack(disc.open_source(iso), tmp_path / "game", disc.load_manifest(man_path),
                    lambda m: None, lambda *a: None)
    assert not (tmp_path / "evil.txt").exists() and not (tmp_path / "game").exists()


def test_folder_source_ignores_case(tmp_path):
    iso, man_path = build_disc(tmp_path, FILES); folder = tmp_path / "mounted"
    with IsoImage(iso) as img:
        for n in img.names():
            out = folder / n.swapcase(); out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(img.read(n))
    src = disc.open_source(folder)
    assert disc.recognise(src, disc.load_manifest(man_path)).ok
    unpack(src, tmp_path / "game", disc.load_manifest(man_path), lambda m: None, lambda *a: None)
    assert tree(tmp_path / "game") == FILES            # written with the HEADER's case


@pytest.mark.parametrize("change, message", [
    (lambda f: {k: v for k, v in f.items() if k != "Web Links/Eidos.url"}, "files differ"),
    (lambda f: {**f, "Data/extra.dat": b"x"}, "files differ"),
])
def test_other_discs_are_refused_with_the_differences(tmp_path, change, message):
    _, man_path = build_disc(tmp_path / "a", FILES)
    iso, _ = build_disc(tmp_path / "b", change(FILES))
    r = disc.recognise(disc.open_source(iso), disc.load_manifest(man_path))
    assert not r.ok and message in r.messages[0] and len(r.messages) >= 2


def test_not_a_disc_at_all(tmp_path):
    p = tmp_path / "x.iso"; p.write_bytes(build_iso({"readme.txt": b"hi"}))
    r = disc.recognise(disc.open_source(p), made(tmp_path / "m")[1])
    assert not r.ok and "not a Beach Life disc" in r.messages[0]
    with pytest.raises(disc.DiscError, match="not an ISO 9660 image"):
        junk = tmp_path / "junk.iso"; junk.write_bytes(b"z" * 100000); disc.open_source(junk)


def test_a_uk_disc_that_is_not_the_known_one_is_taken_by_its_header(tmp_path):
    """Not the English v1.1 disc the manifest describes, but the UK layout:
    accepted, and unpacked by the header's own sizes and md5s."""
    iso, man_path = build_disc(tmp_path, FILES); man = disc.load_manifest(man_path)
    src = disc.open_source(iso)
    r = disc.recognise(src, dataclasses.replace(man, exe_md5="f" * 32))
    assert r.ok and r.messages == ["Beach Life, UK disc"]
    assert (r.layout.name, r.version, r.languages, r.protected) == ("uk", "", ["English"], False)
    disc.unpack(src, tmp_path / "game", r, "", lambda m: None, lambda *a: None)
    assert tree(tmp_path / "game") == FILES


@pytest.mark.parametrize("pinned", [False, True], ids=["as-is", "exe-pinned"])
def test_a_v10_uk_disc_is_refused_at_recognition(tmp_path, monkeypatch, pinned):
    """C1: the first English disc (v1.0, the UK layout) is refused when it is
    recognised, before anything is unpacked or downloaded, and without the
    update notice: no official patch the launcher uses takes English, even
    an exe the Polish patch would take."""
    from conftest import accept_v10_exe
    _, man_path = build_disc(tmp_path / "a", FILES)
    exe = b"MZ" + b"o" * 3000
    monkeypatch.setattr(disc, "V10_EXE_MD5", hashlib.md5(exe).hexdigest())
    if pinned:
        accept_v10_exe(monkeypatch, exe)
    iso, _ = build_disc(tmp_path / "b", {**FILES, "BeachLife.exe": exe})
    r = disc.recognise(disc.open_source(iso), disc.load_manifest(man_path))
    assert not r.ok
    assert r.messages == [
        "This is a UK Beach Life disc, version 1.0, a pressing the remaster "
        "does not cover.",
        preflight.V10_OTHER_BUILDS, preflight.OPENBEACH]
    assert preflight.V10_NOTICE not in r.messages


def test_space_needed_counts_the_sprite_archive_twice(tmp_path):
    _, man = made(tmp_path)
    assert disc.space_needed(man) == man.total_bytes + 256 * 600 + preflight.SPACE_MARGIN


# Beyond the brief's list: the edges the brief's rules imply.

@pytest.mark.parametrize("bad", [r"Data\..\..\evil.txt", "D:evil.txt"])
def test_windows_style_escapes_are_refused_on_every_system(tmp_path, bad):
    iso, man_path = build_disc(tmp_path, {**FILES, bad: b"x"})
    with pytest.raises(disc.DiscError, match="unsafe path"):
        unpack(disc.open_source(iso), tmp_path / "game", disc.load_manifest(man_path),
                    lambda m: None, lambda *a: None)
    assert not (tmp_path / "game").exists() and not (tmp_path / "game.partial").exists()


def test_progress_is_reported_inside_a_large_file(tmp_path):
    big = {**FILES, "Data/Sprites/BLSprite.dat": bytes(range(256)) * (20 << 12)}   # 20 MiB
    iso, man_path = build_disc(tmp_path, big); man = disc.load_manifest(man_path); seen = []
    unpack(disc.open_source(iso), tmp_path / "game", man, lambda m: None,
                lambda done, total: seen.append(done))
    steps = [b - a for a, b in zip(seen, seen[1:])]
    assert seen[-1] == man.total_bytes and min(steps) >= 0 and max(steps) <= 8 << 20


def test_missing_parent_folders_are_made_and_unmade(tmp_path):
    src, man = made(tmp_path)
    unpack(src, tmp_path / "new" / "deeper" / "game", man, lambda m: None, lambda *a: None)
    assert tree(tmp_path / "new" / "deeper" / "game") == FILES
    real = src.read
    src.read = lambda name, offset=0, length=None: (
        bytes(len(real(name, offset, length))) if name.lower().endswith(".cab") and offset > 0
        else real(name, offset, length))
    with pytest.raises(disc.DiscError, match="damaged"):
        unpack(src, tmp_path / "other" / "deeper" / "game", man, lambda m: None, lambda *a: None)
    assert not (tmp_path / "other").exists()


def test_a_disc_without_its_cabinet_volume_is_incomplete(tmp_path):
    iso, man_path = build_disc(tmp_path, FILES); folder = tmp_path / "mounted"
    with IsoImage(iso) as img:
        for n in img.names():
            if n.lower() != "data1.cab":
                out = folder / n; out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(img.read(n))
    r = disc.recognise(disc.open_source(folder), disc.load_manifest(man_path))
    assert not r.ok and r.messages == ["The disc is incomplete: data1.cab is missing."]


def test_a_missing_loose_file_is_incomplete(tmp_path):
    iso, man_path = build_disc(tmp_path, FILES, loose=("BeachLife.exe", "BeachLife.ini"))
    folder = tmp_path / "mounted"
    with IsoImage(iso) as img:
        for n in img.names():
            if n != "BeachLife.ini":
                out = folder / n; out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(img.read(n))
    r = disc.recognise(disc.open_source(folder), disc.load_manifest(man_path))
    assert not r.ok and r.messages == ["The disc is incomplete: BeachLife.ini is missing."]


def test_a_missing_source_is_a_disc_error(tmp_path):
    with pytest.raises(disc.DiscError, match="does not exist"):
        disc.open_source(tmp_path / "nowhere.iso")


def test_manifest_path():
    assert disc.manifest_path(Path("payload")) == Path("payload") / "disc" / "english.json"


@pytest.mark.skipif(not have_disc(), reason="no Beach Life disc image")
def test_the_real_disc_lays_out_the_english_game():
    with disc.open_source(DISC_IMAGE) as src:
        found = disc.layout(src)
    assert (len(found.files), found.total_bytes) == (214, 905_639_893)
    assert found.dirs == ("Data/Temp", "Music", "Photos", "SaveGames")
    assert found.exe_md5 == "e1ba27d63a379b83093abc1c67a31bea"


def test_an_unmarked_partial_folder_is_not_ours_to_delete(tmp_path):
    src, man = made(tmp_path); stale = tmp_path / "game.partial"
    stale.mkdir(); (stale / "keep").write_bytes(b"mine")
    with pytest.raises(disc.DiscError, match="in the way"):
        unpack(src, tmp_path / "game", man, lambda m: None, lambda *a: None)
    assert tree(stale) == {"keep": b"mine"} and not (tmp_path / "game").exists()


def test_the_top_of_a_drive_is_refused(tmp_path, monkeypatch):
    src, man = made(tmp_path); target = tmp_path / "card"; target.mkdir()
    real = disc.os.path.ismount
    monkeypatch.setattr(disc.os.path, "ismount",
                        lambda p: disc.Path(p) == target or real(p))
    with pytest.raises(disc.DiscError, match="top of a drive"):
        unpack(src, target, man, lambda m: None, lambda *a: None)
    assert not any(target.iterdir()) and not (tmp_path / "card.partial").exists()


def test_free_space_is_measured_where_the_partial_folder_goes(tmp_path, monkeypatch):
    src, man = made(tmp_path); asked = []
    real = disc.shutil.disk_usage
    monkeypatch.setattr(disc.shutil, "disk_usage", lambda p: asked.append(p) or real(p))
    (tmp_path / "game").mkdir()              # an existing target, as a mount point would be
    unpack(src, tmp_path / "game", man, lambda m: None, lambda *a: None)
    assert [disc.Path(p) for p in asked] == [tmp_path]


def test_a_damaged_exe_is_called_damaged_not_another_version(tmp_path):
    # the header names the right exe, but the bytes on the disc are not it
    iso, man_path = build_disc(tmp_path, FILES); folder = tmp_path / "mounted"
    with IsoImage(iso) as img:
        for n in img.names():
            out = folder / n; out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(img.read(n))
    exe = folder / "BeachLife.exe"; exe.write_bytes(b"MZ" + b"x" * (len(FILES["BeachLife.exe"]) - 2))
    r = disc.recognise(disc.open_source(folder), disc.load_manifest(man_path))
    assert not r.ok and r.messages == [
        "The game exe on this disc did not read back correctly; the disc or image may be damaged."]


def test_an_oversized_header_is_refused_before_it_is_read(tmp_path):
    src, man = made(tmp_path); read = []
    real_size, real_read = src.size, src.read
    src.size = lambda name: disc.MAX_HEADER + 1 if name == disc.HEADER else real_size(name)
    src.read = lambda name, *a: read.append(name) or real_read(name, *a)
    r = disc.recognise(src, man)
    assert not r.ok and r.messages == ["This is not a Beach Life disc."] and read == []


# The target: an empty one in use, and the final rename.

def _held(target, winerror=32):
    """A `Path.rmdir` that fails for `target`, as Windows does for a folder
    that is some process's current directory."""
    real = disc.Path.rmdir

    def rmdir(self):
        if disc.Path(self) == target:
            e = PermissionError(13, "The process cannot access the file because "
                                    "it is being used by another process")
            e.winerror = winerror
            raise e
        return real(self)
    return rmdir


def test_an_empty_target_in_use_is_refused_before_writing(tmp_path, monkeypatch):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir(); seen = []
    monkeypatch.setattr(disc.Path, "rmdir", _held(target))
    with pytest.raises(disc.DiscError, match=r"is in use: close the terminal"):
        unpack(src, target, man, lambda m: None, lambda *a: seen.append(a))
    assert seen == [] and target.is_dir() and not any(target.iterdir())
    assert not (tmp_path / "game.partial").exists()


def test_an_empty_target_that_cannot_be_removed_names_the_cause(tmp_path, monkeypatch):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir()
    monkeypatch.setattr(disc.Path, "rmdir", _held(target, winerror=None))
    with pytest.raises(disc.DiscError, match=r"cannot be replaced \(The process cannot"):
        unpack(src, target, man, lambda m: None, lambda *a: None)
    assert target.is_dir() and not (tmp_path / "game.partial").exists()


@pytest.mark.skipif(os.name != "nt", reason="only Windows keeps a current directory from removal")
def test_the_current_directory_as_target_is_refused_at_once_on_windows(tmp_path, monkeypatch):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir(); seen = []
    monkeypatch.chdir(target)
    with pytest.raises(disc.DiscError, match="is in use"):
        unpack(src, ".", man, lambda m: None, lambda *a: seen.append(a))
    assert seen == [] and target.is_dir() and not (tmp_path / "game.partial").exists()


def test_a_removed_empty_target_is_put_back_when_the_partial_is_in_the_way(tmp_path):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir()
    (tmp_path / "game.partial").mkdir(); (tmp_path / "game.partial" / "keep").write_bytes(b"k")
    with pytest.raises(disc.DiscError, match="in the way"):
        unpack(src, target, man, lambda m: None, lambda *a: None)
    assert target.is_dir() and not any(target.iterdir())


def _failing_replace(monkeypatch, partial, fail_times):
    """`os.replace` refusing `partial` `fail_times` times, as Windows does
    while a scanner holds a file in it open; the calls are counted."""
    real, calls = os.replace, []

    def replace(src, dst):
        if disc.Path(src) == partial:
            calls.append(1)
            if len(calls) <= fail_times:
                raise PermissionError(13, "Access is denied")
        return real(src, dst)
    monkeypatch.setattr(disc.os, "replace", replace)
    monkeypatch.setattr(disc, "_RENAME_DELAY", 0)
    return calls


def test_the_final_rename_is_retried(tmp_path, monkeypatch):
    src, man = made(tmp_path); target = tmp_path / "game"
    calls = _failing_replace(monkeypatch, tmp_path / "game.partial", 3)
    unpack(src, target, man, lambda m: None, lambda *a: None)
    assert len(calls) == 4 and tree(target) == FILES        # and no marker
    assert not (tmp_path / "game.partial").exists()


def test_a_failed_rename_leaves_only_a_marked_partial(tmp_path, monkeypatch):
    src, man = made(tmp_path); target = tmp_path / "game"; partial = tmp_path / "game.partial"
    calls = _failing_replace(monkeypatch, partial, 99)
    real_rmtree = shutil.rmtree

    def held_rmtree(path, ignore_errors=False, **kw):
        if not ignore_errors:
            return real_rmtree(path, **kw)
        for p in sorted(disc.Path(path).rglob("*"), reverse=True):     # children first
            if p.is_file() and p.name != "BeachLife.exe":    # that one is held open
                p.unlink()
            elif p.is_dir() and not any(p.iterdir()):
                p.rmdir()
    monkeypatch.setattr(disc.shutil, "rmtree", held_rmtree)
    with pytest.raises(disc.DiscError, match="Access is denied"):
        unpack(src, target, man, lambda m: None, lambda *a: None)
    assert len(calls) == disc._RENAME_TRIES and not target.exists()
    assert sorted(p.name for p in partial.iterdir()) == sorted(["BeachLife.exe", disc.PARTIAL_MARKER])
    monkeypatch.undo()                                       # the next run may remove it
    unpack(src, target, man, lambda m: None, lambda *a: None)
    assert tree(target) == FILES and not partial.exists()


def test_a_failed_rename_puts_back_a_removed_empty_target(tmp_path, monkeypatch):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir()
    _failing_replace(monkeypatch, tmp_path / "game.partial", 99)
    with pytest.raises(disc.DiscError, match="Access is denied"):
        unpack(src, target, man, lambda m: None, lambda *a: None)
    assert target.is_dir() and not any(target.iterdir())
    assert not (tmp_path / "game.partial").exists()


def test_a_shuffled_upper_case_manifest_still_recognises(tmp_path):
    iso, man_path = build_disc(tmp_path, FILES, dirs=("Data/Temp", "Music"))
    raw = json.loads(man_path.read_text(encoding="utf-8"))
    raw["files"] = [[p, s, m.upper()] for p, s, m in reversed(raw["files"])]
    raw["dirs"] = list(reversed(raw["dirs"])); raw["exe_md5"] = raw["exe_md5"].upper()
    man_path.write_text(json.dumps(raw), encoding="utf-8")
    man = disc.load_manifest(man_path)
    assert disc.recognise(disc.open_source(iso), man).messages == ["Test disc"]
    unpack(disc.open_source(iso), tmp_path / "game", man, lambda m: None, lambda *a: None)
    assert tree(tmp_path / "game") == FILES




# --- the European layout -----------------------------------------------------
#
# One pressing for five languages: the game in `EURO Comp` / `EURO Uncomp`
# (every language's data files), and one `Ess_<Language>` group per language
# holding its BeachLife.ini (`Language=N`) and translated web links. The exe
# lies loose on the disc SecuROM-wrapped, while the header records the
# unwrapped build's size and md5.

HEADER_EXE = b"MZ" + b"1" * 3000
PL_INI = b"[Language]\r\nLanguage=5\r\n"
FR_INI = b"[Language]\r\nLanguage=1\r\n"
EURO_FILES = {"BeachLife.exe": WRAPPED, "Readme.htm": b"<html>readme</html>",
              "autorun.inf": b"[autorun]\r\nopen=autorun.exe\r\n",
              "Data/text_french.ble": b"f" * 5000, "Data/text_polish.ble": b"p" * 5000,
              "Data/Sprites/BLSprite.dat": bytes(range(256)) * 600}
EURO_LOOSE = ("BeachLife.exe", "Readme.htm", "autorun.inf")
LANGUAGE_GROUPS = [("Ess_Polish", {"BeachLife.ini": PL_INI, "Web Links/Eidos.url": b"pl"}),
                   ("Ess_French", {"BeachLife.ini": FR_INI, "Liens Web/Eidos.url": b"fr"})]
# On the image beside the cabinets, named by no group: never read.
BESIDE = {"Setup.exe": b"MZ setup", "Extras/BeachLife.exe": b"MZ not the game",
          "Extras/readme.txt": b"x"}


def _euro(tmp_path, exe=WRAPPED, header_exe=HEADER_EXE, files=None, **kw):
    """A synthetic European disc: EURO groups, two Ess_ groups, a wrapped
    loose exe whose header entry records `header_exe` instead, and files
    beside the cabinets that no group names. Returns the image's path."""
    kw.setdefault("extra_groups", LANGUAGE_GROUPS)
    kw.setdefault("beside", BESIDE)
    iso, _ = build_disc(
        tmp_path, {**(files or EURO_FILES), "BeachLife.exe": exe},
        loose=EURO_LOOSE, comp_group="EURO Comp", uncomp_group="EURO Uncomp",
        header_files={"BeachLife.exe": header_exe}, **kw)
    return iso


def _english(tmp_path):
    return disc.load_manifest(build_disc(tmp_path / "en", FILES)[1])


def _polish_tree():
    """What a Polish unpack of `_euro` writes: the game groups, Ess_Polish,
    the exe as the disc holds it, and not the autorun."""
    out = {k: v for k, v in EURO_FILES.items() if k != "autorun.inf"}
    return {**out, "BeachLife.ini": PL_INI, "Web Links/Eidos.url": b"pl"}


def test_a_european_v10_disc_of_another_pressing_is_refused(tmp_path, monkeypatch):
    """C1: a European v1.0 disc whose exe (as the disc holds it) is not the
    one the Polish patch updates is refused at recognition, nothing
    unpacked, without the update notice."""
    monkeypatch.setattr(disc, "V10_EXE_MD5", hashlib.md5(HEADER_EXE).hexdigest())
    r = disc.recognise(disc.open_source(_euro(tmp_path)), _english(tmp_path))
    assert not r.ok
    assert r.messages == [
        "This is the European Beach Life disc, version 1.0, a pressing the "
        "remaster does not cover.",
        "Its languages: French, Polish.",
        preflight.V10_OTHER_BUILDS, preflight.OPENBEACH]


def test_a_european_v10_disc_is_recognised(tmp_path, monkeypatch):
    from conftest import accept_v10_exe
    monkeypatch.setattr(disc, "V10_EXE_MD5", hashlib.md5(HEADER_EXE).hexdigest())
    accept_v10_exe(monkeypatch, WRAPPED)        # the exe as the disc holds it
    r = disc.recognise(disc.open_source(_euro(tmp_path)), _english(tmp_path))
    assert r.ok
    assert (r.layout.name, r.version, r.protected) == ("euro", "1.0", True)
    assert r.languages == ["French", "Polish"]                 # EDITIONS order
    assert r.messages == ["Beach Life, European disc, version 1.0",
                          "Its languages: French, Polish.",
                          preflight.V10_NOTICE, preflight.PROTECTED_ADVISORY]
    assert r.title == "Beach Life, European disc, version 1.0"
    assert set(r.files) == {"French", "Polish"}
    polish = {p: (s, m) for p, s, m in r.files["Polish"].files}
    assert polish["BeachLife.exe"] == (len(WRAPPED), hashlib.md5(WRAPPED).hexdigest())
    assert polish["BeachLife.ini"] == (len(PL_INI), hashlib.md5(PL_INI).hexdigest())
    assert "Liens Web/Eidos.url" not in polish and "autorun.inf" not in polish


def test_a_european_disc_of_no_known_version_is_still_taken(tmp_path):
    r = disc.recognise(disc.open_source(_euro(tmp_path)), _english(tmp_path))
    assert r.ok and r.version == ""
    assert r.messages == ["Beach Life, European disc", "Its languages: French, Polish.",
                          preflight.PROTECTED_ADVISORY]


def test_the_languages_are_listed_in_the_game_order(tmp_path):
    iso = _euro(tmp_path, extra_groups=[("Ess_German", {"BeachLife.ini": b"3"}),
                                        ("Ess_Italian", {"BeachLife.ini": b"2"})])
    r = disc.recognise(disc.open_source(iso), _english(tmp_path))
    assert r.languages == ["Italian", "German"]
    assert r.messages[1] == "Its languages: Italian, German."


def test_the_european_unpack_takes_one_language(tmp_path):
    src = disc.open_source(_euro(tmp_path))
    r = disc.recognise(src, _english(tmp_path))
    target = tmp_path / "game"; seen = []
    disc.unpack(src, target, r, "Polish", lambda m: None, lambda d, t: seen.append((d, t)))
    assert tree(target) == _polish_tree()
    assert not (target / "Liens Web").exists() and not (target / "autorun.inf").exists()
    assert (target / "Data" / "Temp").is_dir()
    total = r.files["Polish"].total_bytes
    assert seen[-1] == (total, total) and total == sum(len(v) for v in _polish_tree().values())


def test_unpack_never_opens_loose_paths(tmp_path):
    """Only the cabinet is read: its header, its volumes, and the loose
    files the chosen groups name. Not the autorun, not the other language's
    group, nothing beside the cabinets; and the folder is never walked."""
    folder = tmp_path / "mounted"
    with IsoImage(_euro(tmp_path)) as img:
        for n in img.names():
            out = folder / n; out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(img.read(n))
    src = disc.open_source(folder); real = src.read; read = []

    def recording(name, offset=0, length=None):
        read.append(name)
        return real(name, offset, length)

    def no_walk():
        raise AssertionError("the disc's folders were walked")
    src.read, src.names = recording, no_walk
    r = disc.recognise(src, _english(tmp_path))
    disc.unpack(src, tmp_path / "game", r, "Polish", lambda m: None, lambda *a: None)
    assert set(read) == {"data1.hdr", "data1.cab", "BeachLife.exe", "Readme.htm"}
    assert tree(tmp_path / "game") == _polish_tree()


def test_a_bad_language_group_leaves_the_target_as_found(tmp_path):
    """Review Focus 5: the chosen language's group cannot be read half way
    through the unpack. The reason names the file; the target folder, and
    the folder it is in, are as they were."""
    iso = _euro(tmp_path / "d")
    src = disc.open_source(iso); real = src.read
    cab = disc.Cabinet(real("data1.hdr"))
    start = min(f.offset for f in cab.groups["Ess_Polish"])

    def failing(name, offset=0, length=None):
        if name == "data1.cab" and offset >= start:
            raise OSError("the drive stopped reading")
        return real(name, offset, length)
    src.read = failing
    r = disc.recognise(src, _english(tmp_path))
    assert r.ok
    target = tmp_path / "game"; target.mkdir()
    before = sorted(p.name for p in tmp_path.iterdir())
    with pytest.raises(disc.DiscError) as e:
        disc.unpack(src, target, r, "Polish", lambda m: None, lambda *a: None)
    assert "the drive stopped reading" in str(e.value)
    assert any(name in str(e.value) for name in ("BeachLife.ini", "Web Links/Eidos.url"))
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    assert target.is_dir() and not any(target.iterdir())


def test_a_damaged_language_group_leaves_nothing(tmp_path):
    src = disc.open_source(_euro(tmp_path)); real = src.read
    start = min(f.offset for f in disc.Cabinet(real("data1.hdr")).groups["Ess_Polish"])
    src.read = lambda name, offset=0, length=None: (
        bytes(len(real(name, offset, length))) if name == "data1.cab" and offset >= start
        else real(name, offset, length))
    r = disc.recognise(src, _english(tmp_path))
    with pytest.raises(disc.DiscError, match="BeachLife.ini.* damaged"):
        disc.unpack(src, tmp_path / "game", r, "Polish", lambda m: None, lambda *a: None)
    assert not (tmp_path / "game").exists() and not (tmp_path / "game.partial").exists()


def test_every_file_is_checked_against_the_headers_md5(tmp_path):
    """The report carries the header's md5 of every file; one that does not
    match what the cabinet expands to is refused, and nothing is left."""
    src = disc.open_source(_euro(tmp_path))
    r = disc.recognise(src, _english(tmp_path))
    polish = r.files["Polish"]
    assert {p: m for p, _, m in polish.files}["BeachLife.ini"] == hashlib.md5(PL_INI).hexdigest()
    wrong = tuple((p, s, "0" * 32 if p == "BeachLife.ini" else m) for p, s, m in polish.files)
    r.files["Polish"] = dataclasses.replace(polish, files=wrong)
    with pytest.raises(disc.DiscError, match="BeachLife.ini did not unpack correctly"):
        disc.unpack(src, tmp_path / "game", r, "Polish", lambda m: None, lambda *a: None)
    assert not (tmp_path / "game").exists() and not (tmp_path / "game.partial").exists()


def test_a_language_not_on_the_disc_is_refused_before_writing(tmp_path):
    src = disc.open_source(_euro(tmp_path))
    r = disc.recognise(src, _english(tmp_path))
    with pytest.raises(disc.DiscError, match="German is not one of this disc's languages"):
        disc.unpack(src, tmp_path / "game", r, "German", lambda m: None, lambda *a: None)
    with pytest.raises(disc.DiscError, match="Klingon"):
        disc.choose_language(r, "Klingon")
    assert not (tmp_path / "game").exists() and not (tmp_path / "game.partial").exists()


def test_the_english_disc_has_english_only(tmp_path):
    src, man = made(tmp_path)
    r = disc.recognise(src, man)
    assert disc.choose_language(r, "") == "English"
    assert disc.choose_language(r, "English") == "English"
    with pytest.raises(disc.DiscError, match="Polish"):
        disc.unpack(src, tmp_path / "game", r, "Polish", lambda m: None, lambda *a: None)
    assert not (tmp_path / "game").exists()


@pytest.mark.parametrize("system, chosen", [("Polish", "Polish"), ("French", "French"),
                                            ("German", "French"), ("", "French"),
                                            ("English", "French")])
def test_no_language_given_takes_the_systems_else_the_first(tmp_path, monkeypatch,
                                                            system, chosen):
    monkeypatch.setattr(disc, "system_language", lambda: system)
    r = disc.recognise(disc.open_source(_euro(tmp_path)), _english(tmp_path))
    assert disc.choose_language(r, "") == chosen


@pytest.mark.parametrize("lang, expected", [
    ("fr_FR.UTF-8", "French"), ("de_DE", "German"), ("pl_PL.UTF-8", "Polish"),
    ("it_IT", "Italian"), ("es_ES.UTF-8", "Spanish"), ("en_GB.UTF-8", "English"),
    ("nl_NL.UTF-8", ""), ("C", ""), ("", "")])
def test_the_system_language_from_the_environment(monkeypatch, lang, expected):
    monkeypatch.setattr(disc.os, "name", "posix")
    for key in ("LC_ALL", "LC_MESSAGES", "LANGUAGE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LANG", lang)
    assert disc.system_language() == expected


def test_the_windows_language_is_a_known_name_or_nothing():
    assert disc.system_language() in [""] + [e.name for e in disc.editions.EDITIONS]


def test_an_exe_neither_wrapped_nor_the_headers_is_damaged(tmp_path):
    r = disc.recognise(disc.open_source(_euro(tmp_path, exe=b"MZ" + b"x" * 3000)),
                       _english(tmp_path))
    assert not r.ok and r.messages == [
        "The game exe on this disc did not read back correctly; the disc or image may be damaged."]


def test_a_european_disc_missing_a_loose_file_is_incomplete(tmp_path):
    folder = tmp_path / "mounted"
    with IsoImage(_euro(tmp_path)) as img:
        for n in img.names():
            if n != "Readme.htm":
                out = folder / n; out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(img.read(n))
    r = disc.recognise(disc.open_source(folder), _english(tmp_path))
    assert not r.ok and r.messages == ["The disc is incomplete: Readme.htm is missing."]


def test_the_space_needed_is_the_chosen_languages(tmp_path):
    r = disc.recognise(disc.open_source(_euro(tmp_path)), _english(tmp_path))
    files = r.files["Polish"]
    assert disc.space_needed(files) == (files.total_bytes + 256 * 600
                                        + preflight.SPACE_MARGIN)


def test_a_compressed_wrapped_exe_is_read_from_the_cabinet(tmp_path):
    iso, _ = build_disc(tmp_path / "b", {**FILES, "BeachLife.exe": WRAPPED}, loose=())
    src = disc.open_source(iso)
    r = disc.recognise(src, _english(tmp_path))
    assert r.ok and r.protected and r.messages == ["Beach Life, UK disc",
                                                   preflight.PROTECTED_ADVISORY]
    disc.unpack(src, tmp_path / "game", r, "", lambda m: None, lambda *a: None)
    assert (tmp_path / "game" / "BeachLife.exe").read_bytes() == WRAPPED


# --- discs that are still refused ---------------------------------------------

def test_the_patch_is_never_recommended():
    assert not hasattr(preflight, "PATCH_11_URL")
    assert not hasattr(disc, "_OTHER_VERSION") and not hasattr(disc, "_OTHER_DISC")


def test_no_refusal_asks_for_the_english_disc():
    assert not hasattr(disc, "NEEDS_ENGLISH_CD")


def test_a_lone_european_group_without_the_game_exe_is_not_beach_life(tmp_path):
    iso, _ = build_disc(tmp_path / "b", {"Data/x.dat": b"1"}, loose=(),
                        comp_group="EURO Comp", uncomp_group="EURO Uncomp")
    r = disc.recognise(disc.open_source(iso), _english(tmp_path))
    assert r.messages == [disc._NOT_BEACH_LIFE]


def test_a_us_spring_break_disc_is_refused(tmp_path):
    iso, _ = build_disc(tmp_path / "b", {"SpringBreak.exe": b"MZ" + b"u" * 2000,
                                         "Data/text_us.ble": b"t" * 500},
                        loose=("SpringBreak.exe",))
    r = disc.recognise(disc.open_source(iso), _english(tmp_path))
    assert not r.ok and r.messages == [disc.US_DISC, preflight.OPENBEACH]
    assert r.messages[0].startswith("This is the US Virtual Resort: Spring Break disc.")


def test_an_unknown_layout_is_described_plainly(tmp_path, monkeypatch):
    monkeypatch.setattr(disc, "V10_EXE_MD5", hashlib.md5(HEADER_EXE).hexdigest())
    iso, _ = build_disc(tmp_path / "b", {**FILES, "BeachLife.exe": WRAPPED},
                        comp_group="Odd Comp", uncomp_group="Odd Uncomp",
                        header_files={"BeachLife.exe": HEADER_EXE},
                        extra_groups=[("Blanks", {"Music/x": b"x"}),
                                      ("Ess_German", {"BeachLife.ini": b"3"})])
    r = disc.recognise(disc.open_source(iso), _english(tmp_path))
    assert not r.ok and r.layout is None
    assert r.messages == [
        "This is a Beach Life disc, version 1.0, copy-protected (SecuROM), in a "
        "layout the launcher cannot unpack.",
        "Its languages: German.", preflight.OPENBEACH]
    assert not any("English" in m for m in r.messages)


# --- a folder beside the cabinets is never read --------------------------------

def joliet_root_folder(data, name):
    """(extent, length) of folder `name` in the Joliet root of a `build_iso`
    image (its Joliet descriptor is sector 17), and the root's own."""
    desc = 17 * 2048
    root = int.from_bytes(data[desc + 158:desc + 162], "little")
    size = int.from_bytes(data[desc + 166:desc + 170], "little")
    pos = root * 2048
    while pos < (root * 2048) + size:
        n = data[pos]
        if n == 0:
            pos = (pos // 2048 + 1) * 2048
            continue
        if bytes(data[pos + 33:pos + 33 + data[pos + 32]]) == name.encode("utf-16-be"):
            return ((int.from_bytes(data[pos + 2:pos + 6], "little"),
                     int.from_bytes(data[pos + 10:pos + 14], "little")),
                    (root, size))
        pos += n
    raise AssertionError(f"{name} is not in the root")


def poisoned_euro(tmp_path):
    """The synthetic European disc with a third folder in the root that
    would fail any reader walking into it: two names that differ only in
    case, folders nested deeper than the reader's limit, and a damaged
    record. Returns the image's path, the folder's (extent, length) and the
    root's."""
    deep = "poisoned/" + "d/" * (disc_iso_depth() + 10) + "f.txt"
    iso = _euro(tmp_path, beside={**BESIDE, "poisoned/Same.txt": b"1",
                                  "poisoned/SAME.TXT": b"2", deep: b"deep",
                                  "poisoned/zz.txt": b"z"})
    data = bytearray(iso.read_bytes())
    folder, root = joliet_root_folder(data, "poisoned")
    # its last record, damaged: shorter than a record header
    pos, last = folder[0] * 2048, None
    while pos < folder[0] * 2048 + folder[1] and data[pos]:
        last, pos = pos, pos + data[pos]
    data[last] = 20
    iso.write_bytes(bytes(data))
    return iso, folder, root


def disc_iso_depth():
    from installer import iso9660
    return iso9660._MAX_DEPTH


def test_a_poisoned_folder_beside_the_cabinets_is_never_read(tmp_path, monkeypatch):
    """C1: the image is opened, recognised and unpacked; not one byte of the
    poisoned folder's records is read, and nothing outside the descriptors,
    the root's records and the files the install names."""
    from installer import iso9660
    iso, (extent, length), (root, root_len) = poisoned_euro(tmp_path)
    with IsoImage(iso) as img, pytest.raises(IsoError):
        img.names()                     # a walk does trip over it
    reads, real_at = [], iso9660.IsoImage._at

    def recording(self, offset, n):
        reads.append((offset, n))
        return real_at(self, offset, n)
    monkeypatch.setattr(iso9660.IsoImage, "_at", recording)
    src = disc.open_source(iso)
    r = disc.recognise(src, _english(tmp_path))
    assert r.ok, r.messages
    disc.unpack(src, tmp_path / "game", r, "Polish", lambda m: None, lambda *a: None)
    assert tree(tmp_path / "game") == _polish_tree()

    bad = range(extent * 2048, extent * 2048 + length)
    assert not any(o in bad or (o < bad.start < o + n) for o, n in reads)
    named = {}
    for entries in src._listing(src._root, "/").values():
        for name, ext, size, _ in entries:
            named[name] = range(ext * 2048, ext * 2048 + max(size, 1))
    allowed = [range(0x8000, 20 * 2048), range(root * 2048, root * 2048 + root_len)]
    allowed += [named[n] for n in ("data1.hdr", "data1.cab", "BeachLife.exe", "Readme.htm")]
    for o, n in reads:
        assert any(o in a and (n == 0 or o + n - 1 in a) for a in allowed), (o, n)
