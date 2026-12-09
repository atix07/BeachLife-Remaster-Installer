"""Eidos' official 1.1 patch, read and applied in Python (`installer.v11patch`).

The patch is an updater exe: a generic stub, then records (the file
directory, then every file's delta) compressed with a modified deflate
(`installer.vinflate`). The game-free tests build a small updater of their
own. The game tests read the owner's files on E: (`tests/paths.py`) and skip
without them: the European v1.0 install is only read; every write goes to a
copy in a tmp folder."""
import hashlib
import json
import os
import shutil
import struct
import sys
import zlib
from pathlib import Path

import pytest

from installer import v11patch, vinflate
from installer.v11patch import Entry, Patch, UnknownVersion, V11PatchError
from paths import PATCH_ZIPS, V10_AFTER_JSON, V10_DIR, have_patch, have_v10

POLISH = "blife11pl.zip"
V11_EXE_MD5 = "0a79e6487d1a564fc40b60bc5161b049"
FILETIME_EPOCH = 116444736000000000     # 1970-01-01 in 100 ns ticks since 1601

needs_polish = pytest.mark.skipif(
    not have_v10() or not have_patch(POLISH),
    reason=f"needs the European v1.0 install ({V10_DIR}, BEACHLIFE_V10_DIR), "
           f"its after list ({V10_AFTER_JSON}) and {POLISH} "
           f"({PATCH_ZIPS}, BEACHLIFE_PATCH_ZIPS)")


def _md5(data):
    return hashlib.md5(data).hexdigest()


def _rel(name):
    return name.replace("\\", "/")


def _snapshot(folder):
    """{relative path: md5} of every file under `folder`."""
    return {p.relative_to(folder).as_posix(): _md5(p.read_bytes())
            for p in sorted(folder.rglob("*")) if p.is_file()}


def _leftovers(folder):
    return sorted(p.name for p in folder.rglob("*")
                  if p.name.endswith((".$$A", ".$$B")))


def _log():
    lines = []
    return lines, lines.append


# -- the inflater: standard deflate with three changes ------------------------

class _BitReader:
    def __init__(self, data):
        self.data, self.pos = data, 0

    def get(self, n):
        v = 0
        for i in range(n):
            byte = self.data[self.pos >> 3] if self.pos >> 3 < len(self.data) else 0
            v |= ((byte >> (self.pos & 7)) & 1) << i
            self.pos += 1
        return v


class _BitWriter:
    def __init__(self):
        self.bits = []

    def put(self, v, n):
        self.bits += [(v >> i) & 1 for i in range(n)]

    def align(self):
        while len(self.bits) % 8:
            self.bits.append(0)

    def bytes(self):
        self.align()
        return bytes(sum(b << i for i, b in enumerate(self.bits[k:k + 8]))
                     for k in range(0, len(self.bits), 8))


STD_CLORDER = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15]
VARIANT_CLORDER = [18, 17, 16] + list(range(16))


def _to_variant(raw):
    """Rewrite one raw-deflate block (zlib, wbits -15) into the updater's
    variant: a 4-bit header, stored blocks without NLEN, dynamic code
    lengths in the order 18, 17, 16, 0..15. Handles a single final block."""
    r, w = _BitReader(raw), _BitWriter()
    final, btype = r.get(1), r.get(2)
    assert final == 1
    w.put(8 | (5, 6, 7)[(1, 2, 0).index(btype)], 4)
    if btype == 0:
        r.pos = (r.pos + 7) & ~7
        n = r.get(16)
        r.get(16)                                       # NLEN, dropped
        w.align()
        w.put(n, 16)
        for _ in range(n):
            w.put(r.get(8), 8)
        return w.bytes()
    if btype == 2:
        hlit, hdist, hclen = r.get(5), r.get(5), r.get(4)
        lengths = [0] * 19
        for i in range(hclen + 4):
            lengths[STD_CLORDER[i]] = r.get(3)
        w.put(hlit, 5)
        w.put(hdist, 5)
        w.put(15, 4)                                    # all 19, in its order
        for sym in VARIANT_CLORDER:
            w.put(lengths[sym], 3)
    while r.pos < len(raw) * 8:
        w.put(r.get(1), 1)
    return w.bytes()


def _raw_deflate(data, strategy):
    c = zlib.compressobj(9, zlib.DEFLATED, -15, 9, strategy)
    return c.compress(data) + c.flush()


TEXT = (b"Beach Life: sun, sand and a resort to run. " * 40
        + bytes(range(256)) + b"the end")


@pytest.mark.parametrize("strategy", [zlib.Z_FIXED, zlib.Z_DEFAULT_STRATEGY],
                         ids=["fixed", "dynamic"])
def test_inflate_reads_the_variant_huffman_blocks(strategy):
    out, end = vinflate.inflate(_to_variant(_raw_deflate(TEXT, strategy)))
    assert out == TEXT


def test_inflate_reads_a_stored_block_with_no_complement():
    assert vinflate.inflate(b"\x0f\x03\x00abc") == (b"abc", 6)
    assert vinflate.inflate(b"xx\x0f\x02\x00hi", 2) == (b"hi", 7)


def test_inflate_refuses_a_truncated_or_bad_stream():
    with pytest.raises(ValueError):
        vinflate.inflate(b"\x0f\x09\x00abc")            # 9 bytes promised, 3 there
    with pytest.raises(ValueError):
        vinflate.inflate(b"\x08")                       # block type 0: not the variant's
    variant = _to_variant(_raw_deflate(TEXT, zlib.Z_DEFAULT_STRATEGY))
    with pytest.raises(ValueError):
        vinflate.inflate(variant[:len(variant) // 2])


# -- the checksum -------------------------------------------------------------

def test_checksum_matches_the_updater():
    # vectors from the prototype's blsum (stub 0x403dc9)
    assert v11patch.checksum(b"") == 0
    assert v11patch.checksum(b"\x01") == 1
    assert v11patch.checksum(b"\x01\x00\x00\x00\x02") == 4
    assert v11patch.checksum(b"\xff" * 9) == 0xFC
    assert v11patch.checksum(bytes(range(256)) * 3 + b"\xff\xfe\xfd") == 0x81F404A8


# -- a small updater of the tests' own ----------------------------------------

STUB_END = 0x400
KEY_CODE = b"wwINSS" + bytes(range(1, 200)) + b"wwINSE"


def _stored(data):
    """`data` as variant-deflate stored blocks."""
    out = bytearray()
    chunks = [data[i:i + 0xFFFF] for i in range(0, len(data), 0xFFFF)] or [b""]
    for i, chunk in enumerate(chunks):
        out += bytes([0x07 | (0x08 if i == len(chunks) - 1 else 0)])
        out += struct.pack("<H", len(chunk)) + chunk
    return bytes(out)


def _stub():
    stub = bytearray(STUB_END)
    stub[0:2] = b"MZ"
    struct.pack_into("<I", stub, 0x3C, 0x40)
    stub[0x40:0x44] = b"PE\0\0"
    struct.pack_into("<H", stub, 0x40 + 6, 1)           # one section
    struct.pack_into("<H", stub, 0x40 + 20, 0)          # no optional header
    struct.pack_into("<II", stub, 0x40 + 24 + 16, 0x200, 0x200)  # raw size, offset
    stub[0x200:0x200 + len(KEY_CODE)] = KEY_CODE
    return bytes(stub)


def _record(tag, body, compressed=False):
    if compressed:
        body = struct.pack("<I", len(body)) + _stored(body)
    return struct.pack("<HHI", tag, 1 if compressed else 0, len(body)) + body


def _entry_bytes(name, new, sources, flags=0x21, where=0, missing=0,
                 delete=0, times=(0, 0, 0), regions=0):
    """One directory entry; `sources`: (old checksum, old size, offset, length)."""
    key = v11patch.checksum(KEY_CODE[:-6])
    raw_name = name.encode("cp1252") + b"\0"
    toff = 0x36 + len(raw_name)
    table = b"".join(struct.pack("<IIII", s ^ key, size, off, ln)
                     for s, size, off, ln in sources)
    head = struct.pack("<IBBBBHIIHHHhHH", toff + len(table), where, missing, 0,
                       delete, flags, len(new), v11patch.checksum(new),
                       len(sources), 0, toff, 0, 0, regions)
    return head + struct.pack("<QQQ", *times) + raw_name + table


def _block(data):
    """A delta sub-stream: f = 0 (u16 size, raw), or 2 (u32 size, raw)."""
    if len(data) > 0xFFFF:
        return b"\x02" + struct.pack("<I", len(data)) + data
    return b"\x00" + struct.pack("<H", len(data)) + data


def _updater(files, *, cut=0, patch_id="TEST000001"):
    """An updater exe for `files`: [(name, old bytes, new bytes, delta
    commands, delta literals, extra entry fields)]; `cut` drops payload
    bytes from the end (a second volume would hold them)."""
    payload, entries = bytearray(), []
    for name, old, new, cmds, lits, extra in files:
        body = _block(cmds) + _block(lits)
        entries.append(_entry_bytes(name, new, [(v11patch.checksum(old),
                                                  len(old), len(payload),
                                                  len(body))], **extra))
        payload += body
    directory = struct.pack("<I", len(entries)) + b"".join(entries)
    total = len(payload)
    payload = bytes(payload[:len(payload) - cut])
    return (_stub()
            + _record(0x1244, patch_id.encode() + b"\0" + patch_id.encode() + b"\0",
                      compressed=True)
            + _record(0x123D, b"path\0")
            + _record(0x1242, directory, compressed=True)
            + struct.pack("<HHI", 0x7F7F, 0, total)
            + struct.pack("<I", total) + payload)


OLD_A = bytes(range(256)) * 200                 # 51,200 bytes
NEW_A = OLD_A[:10] + b"XYZ" + OLD_A[20:30] + OLD_A[0x9000:0x9000 + 300]
# copy 10 (6-bit distance 0), insert 3, copy 10 (6-bit distance +10),
# copy 300 (u16 count; 22-bit distance), into ptr 30 -> 0x9000
CMDS_A = (b"\x09\x80" + b"\x82" + b"\x09\x8a"
          + b"\x00" + struct.pack("<H", 300 - 0x81)
          + bytes([0xC0 | ((0x9000 - 30 - 0x4020) >> 16),
                   ((0x9000 - 30 - 0x4020) >> 8) & 0xFF,
                   (0x9000 - 30 - 0x4020) & 0xFF]))
OLD_B = b"guest script v1.0 " * 30
NEW_B = b">>" + OLD_B[100:130] + OLD_B[60:80] + b"<<"
# insert 2 + copy 30 (15-bit distance +100), copy 20 (15-bit distance -70),
# insert 2
CMDS_B = (bytes([0x80 | 2 << 5 | (30 - 2)])
          + bytes([(100 - 0x20) >> 8, (100 - 0x20) & 0xFF])
          + bytes([20 - 1])
          + bytes([0x40 | ((-70 + 0x20) >> 8 & 0x3F), (-70 + 0x20) & 0xFF])
          + b"\x81")
WRITE_TIME = FILETIME_EPOCH + 1_234_567_890 * 10_000_000 + 1234500


def _files(**extra_b):
    return [("Data\\Script\\Object\\guest.ble", OLD_A, NEW_A, CMDS_A, b"XYZ",
             {"times": (WRITE_TIME, WRITE_TIME, WRITE_TIME)}),
            ("Readme.htm", OLD_B, NEW_B, CMDS_B, b">><<",
             {"flags": 0x01, **extra_b})]           # no stored times


def _synthetic_game(tmp_path):
    game = tmp_path / "game"
    (game / "Data" / "Script" / "Object").mkdir(parents=True)
    (game / "Data" / "Script" / "Object" / "guest.ble").write_bytes(OLD_A)
    (game / "Readme.htm").write_bytes(OLD_B)
    return game


def test_a_small_updater_reads_and_applies(tmp_path):
    patch = v11patch.read_updater(_updater(_files()))
    assert patch.id == "TEST000001"
    assert [e.name for e in patch.entries] == ["Data\\Script\\Object\\guest.ble",
                                               "Readme.htm"]
    guest = patch.entries[0]
    assert (guest.new_size, guest.new_sum) == (len(NEW_A), v11patch.checksum(NEW_A))
    assert guest.sources[0][:2] == (v11patch.checksum(OLD_A), len(OLD_A))
    assert guest.times == (WRITE_TIME,) * 3
    assert patch.entries[1].times is None             # flag 0x20 clear
    assert not guest.whole and not guest.delete and guest.where == 0

    game = _synthetic_game(tmp_path)
    plan = v11patch.prescan(patch, game)
    assert [e.name for e in plan.todo] == [e.name for e in patch.entries]
    lines, log = _log()
    ticks = []
    v11patch.apply(patch, game, plan, log, progress=lambda d, t: ticks.append((d, t)))
    assert (game / "Data/Script/Object/guest.ble").read_bytes() == NEW_A
    assert (game / "Readme.htm").read_bytes() == NEW_B
    assert ticks[-1] == (2, 2)
    assert _leftovers(game) == []
    again = v11patch.prescan(patch, game)
    assert again.todo == [] and len(again.done) == 2


def test_a_rerun_after_an_interrupted_one_finishes_and_tidies(tmp_path):
    """A run cut off mid-swap (power loss) left Readme new, its kept original
    and a temp beside it, and guest old: the rerun updates guest and removes
    what the first run left."""
    patch = v11patch.read_updater(_updater(_files()))
    game = _synthetic_game(tmp_path)
    (game / "Readme.htm").write_bytes(NEW_B)
    (game / "Readme.htm.$$B").write_bytes(OLD_B)
    (game / "Readme.htm.$$A").write_bytes(NEW_B)
    plan = v11patch.prescan(patch, game)
    assert [e.name for e in plan.done] == ["Readme.htm"]
    lines, log = _log()
    v11patch.apply(patch, game, plan, log)
    assert (game / "Data/Script/Object/guest.ble").read_bytes() == NEW_A
    assert _leftovers(game) == []


def test_a_read_only_original_is_updated(tmp_path):
    """A copy from a disc can keep the read-only attribute."""
    patch = v11patch.read_updater(_updater(_files()))
    game = _synthetic_game(tmp_path)
    guest = game / "Data/Script/Object/guest.ble"
    os.chmod(guest, 0o444)
    lines, log = _log()
    v11patch.apply(patch, game, v11patch.prescan(patch, game), log)
    assert guest.read_bytes() == NEW_A
    assert _leftovers(game) == []


@pytest.mark.parametrize("locked", ["guest.ble", "Readme.htm"])
def test_a_file_in_use_stops_the_update_and_leaves_nothing(tmp_path, monkeypatch,
                                                          locked):
    """The game running, or a virus scan, holds a target: nothing can move
    onto it, neither the new file nor the kept original. Its swap never
    happened, so it needs no restore: the error names the real cause and no
    .$$B stays behind."""
    patch = v11patch.read_updater(_updater(_files()))
    game = _synthetic_game(tmp_path)
    before = _snapshot(game)
    real = os.replace

    def replace(src, dst, *a, **kw):
        if Path(dst).name == locked:
            raise PermissionError(13, "The process cannot access the file "
                                      "because it is being used by another "
                                      "process", str(dst))
        return real(src, dst, *a, **kw)

    monkeypatch.setattr(os, "replace", replace)
    lines, log = _log()
    with pytest.raises(V11PatchError) as info:
        v11patch.apply(patch, game, v11patch.prescan(patch, game), log)
    message = str(info.value)
    assert "used by another process" in message
    assert "every file was put back as it was" in message
    assert "could not be put back" not in message
    assert _snapshot(game) == before
    assert _leftovers(game) == []


@pytest.mark.skipif(sys.platform != "win32",
                    reason="an open handle blocks a replace on Windows only")
def test_a_file_held_open_on_windows_leaves_nothing(tmp_path):
    patch = v11patch.read_updater(_updater(_files()))
    game = _synthetic_game(tmp_path)
    before = _snapshot(game)
    lines, log = _log()
    with open(game / "Readme.htm", "rb"):
        with pytest.raises(V11PatchError) as info:
            v11patch.apply(patch, game, v11patch.prescan(patch, game), log)
    assert "could not be put back" not in str(info.value)
    assert _snapshot(game) == before
    assert _leftovers(game) == []


def test_a_patch_in_several_volumes_refuses():
    with pytest.raises(V11PatchError, match="volume"):
        v11patch.read_updater(_updater(_files(), cut=5))


def test_a_file_that_is_not_an_updater_refuses(tmp_path):
    with pytest.raises(V11PatchError):
        v11patch.read_updater(b"MZ" + bytes(100))
    with pytest.raises(V11PatchError):
        v11patch.read_updater(_stub())                  # no records
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"PK\x03\x04 not really")
    with pytest.raises(V11PatchError):
        v11patch.read_zip(bad)


def test_a_missing_file_is_skipped(tmp_path):
    patch = v11patch.read_updater(_updater(_files()))
    game = _synthetic_game(tmp_path)
    (game / "Readme.htm").unlink()
    plan = v11patch.prescan(patch, game)
    assert [e.name for e in plan.missing] == ["Readme.htm"]
    assert len(plan.todo) == 1


def _entry(**kw):
    fields = dict(name="Data\\x.ble", new_size=3, new_sum=v11patch.checksum(b"new"),
                  sources=((v11patch.checksum(b"old"), 3, 0, 0),), whole=False,
                  delete=False, where=0, missing=0)
    fields.update(kw)
    return Entry(**fields)


@pytest.mark.parametrize("kw, present", [
    ({"where": 1}, True),                     # the Windows folder
    ({"where": 2}, True),                     # the system folder
    ({"regions": 1}, True),                   # preserved regions
    ({"delete": True}, True),                 # deletes a file
    ({"missing": 1}, False),                  # missing: install new
    ({"missing": 2}, False),                  # missing: an error
], ids=["windows", "system", "regions", "delete", "install-new", "missing-error"])
def test_unsupported_paths_refuse(tmp_path, kw, present):
    (tmp_path / "Data").mkdir()
    if present:
        (tmp_path / "Data" / "x.ble").write_bytes(b"old")
    patch = Patch("T", (_entry(**kw),))
    with pytest.raises(V11PatchError) as info:
        v11patch.prescan(patch, tmp_path)
    assert not isinstance(info.value, UnknownVersion)


def test_install_new_is_fine_while_the_file_is_there(tmp_path):
    (tmp_path / "Data").mkdir()
    (tmp_path / "Data" / "x.ble").write_bytes(b"new")
    plan = v11patch.prescan(Patch("T", (_entry(missing=1),)), tmp_path)
    assert len(plan.done) == 1


def test_a_name_that_leaves_the_game_folder_refuses(tmp_path):
    for name in ("..\\x.ble", "C:\\x.ble", "\\x.ble"):
        with pytest.raises(V11PatchError):
            v11patch.prescan(Patch("T", (_entry(name=name),)), tmp_path)


# -- the official Polish patch on the European v1.0 install -------------------

@pytest.fixture(scope="module")
def polish():
    if not have_patch(POLISH):
        pytest.skip(f"needs {POLISH}")
    return v11patch.read_zip(PATCH_ZIPS / POLISH)


@pytest.fixture(scope="module")
def after():
    if not have_v10():
        pytest.skip("needs the European v1.0 install's after list")
    raw = json.loads(V10_AFTER_JSON.read_text(encoding="utf-8"))
    return {k.casefold(): v for k, v in raw.items()}


@pytest.fixture
def v10_copy(tmp_path, polish):
    """The files the Polish patch names, copied from the v1.0 install."""
    game = tmp_path / "game"
    for e in polish.entries:
        dst = game / _rel(e.name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(V10_DIR / _rel(e.name), dst)
    return game


@needs_polish
def test_inflate_reads_the_modified_deflate(polish):
    assert polish.id == "100Z0897H0"
    assert len(polish.entries) == 60
    assert all(e.where == 0 and not e.whole and not e.delete for e in polish.entries)
    assert sum(e.name == "BeachLife.exe" for e in polish.entries) == 1


@needs_polish
def test_the_polish_patch_turns_v10_into_v11(polish, after, v10_copy):
    plan = v11patch.prescan(polish, v10_copy)
    assert len(plan.todo) == 60 and plan.done == [] and plan.missing == []
    lines, log = _log()
    v11patch.apply(polish, v10_copy, plan, log)
    for e in polish.entries:
        data = (v10_copy / _rel(e.name)).read_bytes()
        assert [len(data), _md5(data)] == after[_rel(e.name).casefold()], e.name
    assert _md5((v10_copy / "BeachLife.exe").read_bytes()) == V11_EXE_MD5
    assert _leftovers(v10_copy) == []


@needs_polish
def test_a_second_run_finds_everything_done(polish, v10_copy):
    lines, log = _log()
    v11patch.apply(polish, v10_copy, v11patch.prescan(polish, v10_copy), log)
    plan = v11patch.prescan(polish, v10_copy)
    assert plan.todo == []
    assert len(plan.done) == 60


@needs_polish
def test_an_unknown_file_refuses_before_any_write(polish, v10_copy):
    text = v10_copy / "Data" / "text_polish.ble"
    data = bytearray(text.read_bytes())
    data[1000] ^= 0x40
    text.write_bytes(bytes(data))
    before = _snapshot(v10_copy)
    with pytest.raises(UnknownVersion) as info:
        v11patch.prescan(polish, v10_copy)
    assert str(info.value) == ("Data/text_polish.ble is not the version the "
                               "official patch updates, so nothing was changed.")
    assert info.value.file == "Data/text_polish.ble"
    assert _snapshot(v10_copy) == before


@needs_polish
def test_a_file_changed_after_the_prescan_refuses_too(polish, v10_copy):
    plan = v11patch.prescan(polish, v10_copy)
    text = v10_copy / "Data" / "text_polish.ble"
    data = bytearray(text.read_bytes())
    data[1000] ^= 0x40
    text.write_bytes(bytes(data))
    before = _snapshot(v10_copy)
    lines, log = _log()
    with pytest.raises(UnknownVersion):
        v11patch.apply(polish, v10_copy, plan, log)
    assert _snapshot(v10_copy) == before


@needs_polish
@pytest.mark.parametrize("when", ["before", "after"])
def test_a_failure_mid_apply_puts_v10_back(polish, v10_copy, monkeypatch, when):
    """The 30th swap fails: before its file moved, or once it had."""
    before = _snapshot(v10_copy)
    real, calls = v11patch._swap, []

    def flaky(temp, path):
        calls.append(path)
        if len(calls) == 30 and when == "before":
            raise OSError("injected: the file is in use")
        real(temp, path)
        if len(calls) == 30:
            raise OSError("injected: after the move")

    monkeypatch.setattr(v11patch, "_swap", flaky)
    lines, log = _log()
    with pytest.raises(V11PatchError, match="injected"):
        v11patch.apply(polish, v10_copy, v11patch.prescan(polish, v10_copy), log)
    assert len(calls) == 30
    assert _snapshot(v10_copy) == before
    assert _leftovers(v10_copy) == []


@needs_polish
def test_names_are_found_case_insensitively(polish, after, v10_copy):
    gui = v10_copy / "Data" / "Script" / "GUI"
    (gui / "MainMenu_pol.ble").rename(gui / "mainmenu_pol.ble")
    gui.rename(gui.with_name("gui_tmp"))
    gui.with_name("gui_tmp").rename(gui.with_name("gui"))
    plan = v11patch.prescan(polish, v10_copy)
    assert plan.missing == [] and len(plan.todo) == 60
    lines, log = _log()
    v11patch.apply(polish, v10_copy, plan, log)
    assert "gui" in os.listdir(v10_copy / "Data" / "Script")
    assert "GUI" not in os.listdir(v10_copy / "Data" / "Script")
    names = os.listdir(v10_copy / "Data" / "Script" / "gui")
    assert "mainmenu_pol.ble" in names and "MainMenu_pol.ble" not in names
    data = (v10_copy / "Data" / "Script" / "gui" / "mainmenu_pol.ble").read_bytes()
    assert [len(data), _md5(data)] == after["data/script/gui/mainmenu_pol.ble"]


@needs_polish
def test_stored_file_times_are_restored(polish, v10_copy):
    lines, log = _log()
    v11patch.apply(polish, v10_copy, v11patch.prescan(polish, v10_copy), log)
    timed = [e for e in polish.entries if e.times]
    assert len(timed) == 60
    for e in timed:
        written = (e.times[2] - FILETIME_EPOCH) * 100
        assert (v10_copy / _rel(e.name)).stat().st_mtime_ns == written, e.name


def test_stored_file_times_are_restored_on_a_small_updater(tmp_path):
    patch = v11patch.read_updater(_updater(_files()))
    game = _synthetic_game(tmp_path)
    lines, log = _log()
    v11patch.apply(patch, game, v11patch.prescan(patch, game), log)
    guest = game / "Data/Script/Object/guest.ble"
    assert guest.stat().st_mtime_ns == (WRITE_TIME - FILETIME_EPOCH) * 100


# -- the European and UK patches: their directories, read only ----------------

@pytest.mark.parametrize("name, count", [("eubeachlifep1.zip", 58),
                                         ("ukbeachlifep1.zip", 47)])
def test_the_other_patches_directories_read(name, count):
    if not have_patch(name):
        pytest.skip(f"needs {name} ({PATCH_ZIPS}, BEACHLIFE_PATCH_ZIPS)")
    patch = v11patch.read_zip(PATCH_ZIPS / name)
    assert len(patch.entries) == count
    assert all(e.where == 0 for e in patch.entries)
    assert all(e.regions == 0 and not e.delete for e in patch.entries)
    assert sum(e.name == "BeachLife.exe" for e in patch.entries) == 1
    for e in patch.entries:
        if e.whole:     # a whole file needs no old one: it must rebuild as is
            new = v11patch.rebuild(patch, e, b"")
            assert (len(new), v11patch.checksum(new)) == (e.new_size, e.new_sum)
