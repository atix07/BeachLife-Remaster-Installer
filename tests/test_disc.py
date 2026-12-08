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

OTHER = ["This is a UK Beach Life disc. " + disc.NEEDS_ENGLISH_CD,
         preflight.NEEDED_VERSION, preflight.OPENBEACH]
WRAPPED = fake_pe((".text", ".rdata", ".data", ".cms_t", ".cms_d"), 5000)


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


def test_unpack_writes_exactly_the_manifest(tmp_path):
    src, man = made(tmp_path); target = tmp_path / "game"; seen = []
    disc.unpack(src, target, man, lambda m: None, lambda done, total: seen.append((done, total)))
    assert tree(target) == FILES
    assert (target / "Data" / "Temp").is_dir() and not any((target / "Data" / "Temp").iterdir())
    assert not (tmp_path / "game.partial").exists()
    assert seen[-1] == (man.total_bytes, man.total_bytes)
    assert [d for d, _ in seen] == sorted(d for d, _ in seen)


def test_an_empty_existing_target_is_fine(tmp_path):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir()
    disc.unpack(src, target, man, lambda m: None, lambda *a: None)
    assert tree(target) == FILES


def test_target_must_be_empty_or_absent(tmp_path):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir(); (target / "x").write_bytes(b"1")
    with pytest.raises(disc.DiscError, match="not empty"):
        disc.unpack(src, target, man, lambda m: None, lambda *a: None)
    assert tree(target) == {"x": b"1"}
    afile = tmp_path / "afile"; afile.write_bytes(b"1")
    with pytest.raises(disc.DiscError, match="not empty"):
        disc.unpack(src, afile, man, lambda m: None, lambda *a: None)


def test_a_stale_partial_folder_is_replaced(tmp_path):
    src, man = made(tmp_path); (tmp_path / "game.partial").mkdir(); (tmp_path / "game.partial" / "junk").write_bytes(b"j")
    (tmp_path / "game.partial" / disc.PARTIAL_MARKER).write_bytes(b"")   # one of ours
    disc.unpack(src, tmp_path / "game", man, lambda m: None, lambda *a: None)
    assert "junk" not in tree(tmp_path / "game")


def test_a_manifest_that_disagrees_with_the_header_is_refused(tmp_path):
    iso, man_path = build_disc(tmp_path, FILES); man = disc.load_manifest(man_path)
    files = [(p, s, "0" * 32 if p == "Data/text_uk.ble" else m) for p, s, m in man.files]
    wrong = dataclasses.replace(man, files=tuple(files))
    with pytest.raises(disc.DiscError, match="files differ"):
        disc.unpack(disc.open_source(iso), tmp_path / "game", wrong, lambda m: None, lambda *a: None)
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
        disc.unpack(src, tmp_path / "game", man, lambda m: None, lambda *a: None)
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
        disc.unpack(src, tmp_path / "game", man, lambda m: None, lambda *a: None)
    assert not (tmp_path / "game").exists() and not (tmp_path / "game.partial").exists()


def test_not_enough_space_is_refused(tmp_path, monkeypatch):
    src, man = made(tmp_path)
    monkeypatch.setattr(disc.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=1024))
    with pytest.raises(disc.DiscError, match="Not enough free space"):
        disc.unpack(src, tmp_path / "game", man, lambda m: None, lambda *a: None)
    assert not (tmp_path / "game.partial").exists()


@pytest.mark.parametrize("bad", ["../evil.txt", "C:/x.txt", "Data/../../evil.txt"])
def test_paths_cannot_leave_the_target(tmp_path, bad):
    iso, man_path = build_disc(tmp_path, {**FILES, bad: b"x"})
    with pytest.raises(disc.DiscError, match="unsafe path"):
        disc.unpack(disc.open_source(iso), tmp_path / "game", disc.load_manifest(man_path),
                    lambda m: None, lambda *a: None)
    assert not (tmp_path / "evil.txt").exists() and not (tmp_path / "game").exists()


def test_folder_source_ignores_case(tmp_path):
    iso, man_path = build_disc(tmp_path, FILES); folder = tmp_path / "mounted"
    with IsoImage(iso) as img:
        for n in img.names():
            out = folder / n.swapcase(); out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(img.read(n))
    src = disc.open_source(folder)
    assert disc.recognise(src, disc.load_manifest(man_path)).ok
    disc.unpack(src, tmp_path / "game", disc.load_manifest(man_path), lambda m: None, lambda *a: None)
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


def test_a_wrong_exe_is_refused(tmp_path):
    iso, man_path = build_disc(tmp_path, FILES); man = disc.load_manifest(man_path)
    r = disc.recognise(disc.open_source(iso), dataclasses.replace(man, exe_md5="f" * 32))
    assert not r.ok and r.messages == OTHER


def test_another_version_of_the_disc_is_named(tmp_path):
    _, man_path = build_disc(tmp_path / "a", FILES)
    iso, _ = build_disc(tmp_path / "b", {**FILES, "BeachLife.exe": b"MZ" + b"o" * 3000})
    r = disc.recognise(disc.open_source(iso), disc.load_manifest(man_path))
    assert not r.ok and r.messages == OTHER


def test_space_needed_counts_the_sprite_archive_twice(tmp_path):
    _, man = made(tmp_path)
    assert disc.space_needed(man) == man.total_bytes + 256 * 600 + preflight.SPACE_MARGIN


# Beyond the brief's list: the edges the brief's rules imply.

@pytest.mark.parametrize("bad", [r"Data\..\..\evil.txt", "D:evil.txt"])
def test_windows_style_escapes_are_refused_on_every_system(tmp_path, bad):
    iso, man_path = build_disc(tmp_path, {**FILES, bad: b"x"})
    with pytest.raises(disc.DiscError, match="unsafe path"):
        disc.unpack(disc.open_source(iso), tmp_path / "game", disc.load_manifest(man_path),
                    lambda m: None, lambda *a: None)
    assert not (tmp_path / "game").exists() and not (tmp_path / "game.partial").exists()


def test_progress_is_reported_inside_a_large_file(tmp_path):
    big = {**FILES, "Data/Sprites/BLSprite.dat": bytes(range(256)) * (20 << 12)}   # 20 MiB
    iso, man_path = build_disc(tmp_path, big); man = disc.load_manifest(man_path); seen = []
    disc.unpack(disc.open_source(iso), tmp_path / "game", man, lambda m: None,
                lambda done, total: seen.append(done))
    steps = [b - a for a, b in zip(seen, seen[1:])]
    assert seen[-1] == man.total_bytes and min(steps) >= 0 and max(steps) <= 8 << 20


def test_missing_parent_folders_are_made_and_unmade(tmp_path):
    src, man = made(tmp_path)
    disc.unpack(src, tmp_path / "new" / "deeper" / "game", man, lambda m: None, lambda *a: None)
    assert tree(tmp_path / "new" / "deeper" / "game") == FILES
    real = src.read
    src.read = lambda name, offset=0, length=None: (
        bytes(len(real(name, offset, length))) if name.lower().endswith(".cab") and offset > 0
        else real(name, offset, length))
    with pytest.raises(disc.DiscError, match="damaged"):
        disc.unpack(src, tmp_path / "other" / "deeper" / "game", man, lambda m: None, lambda *a: None)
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
        disc.unpack(src, tmp_path / "game", man, lambda m: None, lambda *a: None)
    assert tree(stale) == {"keep": b"mine"} and not (tmp_path / "game").exists()


def test_the_top_of_a_drive_is_refused(tmp_path, monkeypatch):
    src, man = made(tmp_path); target = tmp_path / "card"; target.mkdir()
    real = disc.os.path.ismount
    monkeypatch.setattr(disc.os.path, "ismount",
                        lambda p: disc.Path(p) == target or real(p))
    with pytest.raises(disc.DiscError, match="top of a drive"):
        disc.unpack(src, target, man, lambda m: None, lambda *a: None)
    assert not any(target.iterdir()) and not (tmp_path / "card.partial").exists()


def test_free_space_is_measured_where_the_partial_folder_goes(tmp_path, monkeypatch):
    src, man = made(tmp_path); asked = []
    real = disc.shutil.disk_usage
    monkeypatch.setattr(disc.shutil, "disk_usage", lambda p: asked.append(p) or real(p))
    (tmp_path / "game").mkdir()              # an existing target, as a mount point would be
    disc.unpack(src, tmp_path / "game", man, lambda m: None, lambda *a: None)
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
        disc.unpack(src, target, man, lambda m: None, lambda *a: seen.append(a))
    assert seen == [] and target.is_dir() and not any(target.iterdir())
    assert not (tmp_path / "game.partial").exists()


def test_an_empty_target_that_cannot_be_removed_names_the_cause(tmp_path, monkeypatch):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir()
    monkeypatch.setattr(disc.Path, "rmdir", _held(target, winerror=None))
    with pytest.raises(disc.DiscError, match=r"cannot be replaced \(The process cannot"):
        disc.unpack(src, target, man, lambda m: None, lambda *a: None)
    assert target.is_dir() and not (tmp_path / "game.partial").exists()


@pytest.mark.skipif(os.name != "nt", reason="only Windows keeps a current directory from removal")
def test_the_current_directory_as_target_is_refused_at_once_on_windows(tmp_path, monkeypatch):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir(); seen = []
    monkeypatch.chdir(target)
    with pytest.raises(disc.DiscError, match="is in use"):
        disc.unpack(src, ".", man, lambda m: None, lambda *a: seen.append(a))
    assert seen == [] and target.is_dir() and not (tmp_path / "game.partial").exists()


def test_a_removed_empty_target_is_put_back_when_the_partial_is_in_the_way(tmp_path):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir()
    (tmp_path / "game.partial").mkdir(); (tmp_path / "game.partial" / "keep").write_bytes(b"k")
    with pytest.raises(disc.DiscError, match="in the way"):
        disc.unpack(src, target, man, lambda m: None, lambda *a: None)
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
    disc.unpack(src, target, man, lambda m: None, lambda *a: None)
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
        disc.unpack(src, target, man, lambda m: None, lambda *a: None)
    assert len(calls) == disc._RENAME_TRIES and not target.exists()
    assert sorted(p.name for p in partial.iterdir()) == sorted(["BeachLife.exe", disc.PARTIAL_MARKER])
    monkeypatch.undo()                                       # the next run may remove it
    disc.unpack(src, target, man, lambda m: None, lambda *a: None)
    assert tree(target) == FILES and not partial.exists()


def test_a_failed_rename_puts_back_a_removed_empty_target(tmp_path, monkeypatch):
    src, man = made(tmp_path); target = tmp_path / "game"; target.mkdir()
    _failing_replace(monkeypatch, tmp_path / "game.partial", 99)
    with pytest.raises(disc.DiscError, match="Access is denied"):
        disc.unpack(src, target, man, lambda m: None, lambda *a: None)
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
    disc.unpack(disc.open_source(iso), tmp_path / "game", man, lambda m: None, lambda *a: None)
    assert tree(tmp_path / "game") == FILES


def _euro(tmp_path, exe=WRAPPED, header_exe=b"MZ" + b"1" * 3000, **kw):
    """A synthetic European disc: EURO groups, two Ess_ INIs, a wrapped loose
    exe whose header entry records `header_exe` instead."""
    iso, _ = build_disc(
        tmp_path, {**FILES, "BeachLife.exe": exe},
        comp_group="EURO Comp", uncomp_group="EURO Uncomp",
        extra_groups=[("Ess_Polish", {"BeachLife.ini": b"[Language]\r\nLanguage=5\r\n"}),
                      ("Ess_French", {"BeachLife.ini": b"[Language]\r\nLanguage=1\r\n"})],
        header_files={"BeachLife.exe": header_exe}, **kw)
    return iso


def test_a_european_v10_disc_is_described(tmp_path, monkeypatch):
    _, man_path = build_disc(tmp_path / "a", FILES)
    header_exe = b"MZ" + b"1" * 3000
    monkeypatch.setattr(disc, "V10_EXE_MD5", hashlib.md5(header_exe).hexdigest())
    r = disc.recognise(disc.open_source(_euro(tmp_path / "b", header_exe=header_exe)),
                       disc.load_manifest(man_path))
    assert not r.ok
    assert r.messages == [
        "This is the European Beach Life disc, version 1.0, copy-protected "
        "(SecuROM). " + disc.NEEDS_ENGLISH_CD,
        "Its languages: French, Polish.",
        preflight.NEEDED_VERSION,
        preflight.PATCH_KEEPS_PROTECTION,
        preflight.OPENBEACH,
    ]


def test_a_protected_exe_without_a_known_version_gets_no_patch_line(tmp_path):
    _, man_path = build_disc(tmp_path / "a", FILES)
    r = disc.recognise(disc.open_source(_euro(tmp_path / "b")), disc.load_manifest(man_path))
    assert r.messages == [
        "This is the European Beach Life disc, copy-protected (SecuROM). "
        + disc.NEEDS_ENGLISH_CD,
        "Its languages: French, Polish.",
        preflight.NEEDED_VERSION, preflight.OPENBEACH]


def test_a_compressed_exe_is_described_without_raising(tmp_path):
    _, man_path = build_disc(tmp_path / "a", FILES)
    iso, _ = build_disc(tmp_path / "b", {**FILES, "BeachLife.exe": WRAPPED}, loose=())
    r = disc.recognise(disc.open_source(iso), disc.load_manifest(man_path))
    assert not r.ok
    assert r.messages[0] == ("This is a UK Beach Life disc, copy-protected "
                             "(SecuROM). " + disc.NEEDS_ENGLISH_CD)


def test_the_patch_is_never_recommended():
    assert not hasattr(preflight, "PATCH_11_URL")
    assert not hasattr(disc, "_OTHER_VERSION") and not hasattr(disc, "_OTHER_DISC")


def test_a_lone_european_group_without_the_game_exe_is_not_beach_life(tmp_path):
    _, man_path = build_disc(tmp_path / "a", FILES)
    iso, _ = build_disc(tmp_path / "b", {"Data/x.dat": b"1"}, loose=(),
                        comp_group="EURO Comp", uncomp_group="EURO Uncomp")
    r = disc.recognise(disc.open_source(iso), disc.load_manifest(man_path))
    assert r.messages == [disc._NOT_BEACH_LIFE]


def test_a_us_spring_break_disc_is_named(tmp_path):
    _, man_path = build_disc(tmp_path / "a", FILES)
    iso, _ = build_disc(tmp_path / "b", {"SpringBreak.exe": b"MZ" + b"u" * 2000,
                                         "Data/text_us.ble": b"t" * 500},
                        loose=("SpringBreak.exe",))
    r = disc.recognise(disc.open_source(iso), disc.load_manifest(man_path))
    assert r.messages == [
        "This is the US Virtual Resort: Spring Break disc. " + disc.NEEDS_ENGLISH_CD,
        preflight.NEEDED_VERSION, preflight.OPENBEACH]


def test_the_languages_are_listed_in_the_game_order(tmp_path):
    _, man_path = build_disc(tmp_path / "a", FILES)
    iso, _ = build_disc(tmp_path / "b", {**FILES, "BeachLife.exe": WRAPPED},
                        comp_group="EURO Comp", uncomp_group="EURO Uncomp",
                        extra_groups=[("Ess_German", {"BeachLife.ini": b"3"}),
                                      ("Ess_Italian", {"BeachLife.ini": b"2"})])
    r = disc.recognise(disc.open_source(iso), disc.load_manifest(man_path))
    assert r.messages[1] == "Its languages: Italian, German."
