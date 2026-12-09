"""The loader DLL, part two (native/loader/loader.c): check, apply, refuse,
report.

At the game's first `__set_app_type` call (return address 0x004EE959) the
loader reads `BeachLifeRemaster.blp` beside the exe, checks it and the
process, and applies it, or refuses: a message box naming the reason, then
exit code 3. In report mode (BLR_LOADER_REPORT) it writes a report instead of
showing the box and ends the process before WinMain either way.

The oracle is the Python model (installer/blp.py): a report's hashes must be
what `blp.report` gives after `blp.apply` on the pristine exe's image, with
the block at the address the DLL chose. Every game run here happens in a
scratch folder under pytest's basetemp, from a copy of the pristine exe; all
but one end before WinMain in report mode. That one shows the refusal's
message box and is terminated by the test once the window is seen.
"""
import ctypes
import ctypes.wintypes as wt
import importlib.util
import os
import shutil
import struct
import subprocess
import sys
import time

import pytest

import loader_lib
from installer import blp
from paths import GAME_ROOT, PRISTINE_EXE, ROOT

pytestmark = pytest.mark.skipif(sys.platform != "win32",
                                reason="the loader is a Windows DLL")

TOOL = ROOT / "tools" / "build_render_dll.py"
ASSETS = ROOT / "assets" / "loader"
VARIANTS = [(c, k) for c in (False, True) for k in (False, True)]
TRIGGER = 0x004EE959
BLOCK_VA = 0x0060E000
TEXT = (0x00401000, 0x004F3000)
ZERO16 = "0" * 16


def _tool():
    spec = importlib.util.spec_from_file_location("build_render_dll", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """The plain (shipping) loader and passcheck.exe, built from the current
    sources once."""
    tool = _tool()
    try:
        tool.find_vcvars("x86")
    except FileNotFoundError as exc:
        pytest.skip(f"no MSVC to build the loader: {exc}")
    base = tmp_path_factory.mktemp("loader_apply_build")
    return {"plain": tool.build_loader(base / "plain"),
            "unhookable": tool.build_loader(base / "unhookable", unhookable=True),
            "passcheck": tool.build_passcheck(base / "passcheck")}


@pytest.fixture(scope="module")
def pristine():
    loader_lib.need_game()
    return PRISTINE_EXE.read_bytes()


@pytest.fixture(scope="module")
def sea():
    """The real sea table and map keys, from the game's own maps."""
    import sea_fill
    if not (GAME_ROOT / "Data" / "Scenario").is_dir():
        pytest.skip("needs the game's maps")
    return sea_fill.build_table(str(GAME_ROOT)), sea_fill.key_bytes(str(GAME_ROOT))


def patch_file(variant, sea):
    data = (ASSETS / blp.variant_name(*variant)).read_bytes()
    return blp.with_sea(data, *sea)


def changed(exe: bytes, va: int) -> bytes:
    """The exe with the byte at `va` inverted (file offset == VA - 0x400000
    in .text, .rdata and the file-backed .data)."""
    d = bytearray(exe)
    d[va - 0x400000] ^= 0xFF
    return bytes(d)


def hashes(r):
    return r["sites"], r["build"], r["blockhash"]


def model_refusal(pf, exe):
    """(reason, va, report) the model gives for `exe`: nothing applied."""
    mem = blp.Memory.from_exe(exe)
    with pytest.raises(blp.Refused) as exc:
        blp.apply(pf, mem, 0x00700000)
    rep = blp.report(pf, mem, None)
    return exc.value.reason, exc.value.va, (rep["sites"], rep["build"], rep["block"])


# --- applied ----------------------------------------------------------------

@pytest.mark.parametrize("variant", VARIANTS, ids=lambda v: "c%dk%d" % v)
def test_each_variant_applies_as_the_model_does(tmp_path, built, pristine, sea, variant):
    data = patch_file(variant, sea)
    folder = loader_lib.scratch(tmp_path, data, loader=built["plain"])
    r = loader_lib.run(folder)
    assert r["exit"] == 0, r
    assert (r["status"], r["reason"], r["at"]) == ("1", "0", "0x00000000")
    block = int(r["block"], 16)
    assert block not in (0, BLOCK_VA)
    pf = blp.load(data)
    mem = blp.Memory.from_exe(pristine)
    want = blp.report(pf, mem, blp.apply(pf, mem, block))
    assert hashes(r) == (want["sites"], want["build"], want["block"])
    assert r["imports"] == "4"
    assert loader_lib.log_lines(folder) == [f"trigger from 0x{TRIGGER:08X}",
                                            f"applied, block at 0x{block:08X}"]


def test_a_folder_outside_the_code_page_is_found(tmp_path, built, pristine, sea):
    """The loader finds the patch file, writes its log and the report in a
    game folder whose name the system code page (1252 here) cannot spell:
    its paths are wide-character ones."""
    folder = loader_lib.scratch(tmp_path / "ビーチ ü",
                                patch_file((True, True), sea), loader=built["plain"])
    r = loader_lib.run(folder)
    assert (r["exit"], r.get("status"), r.get("reason")) == (0, "1", "0"), r
    block = int(r["block"], 16)
    assert loader_lib.log_lines(folder) == [f"trigger from 0x{TRIGGER:08X}",
                                            f"applied, block at 0x{block:08X}"]


def test_a_log_that_cannot_be_made_does_not_stop_it(tmp_path, built, pristine, sea):
    """Review Focus 4: a folder where the log cannot be written (here a
    directory in its place): the loader applies all the same."""
    folder = loader_lib.scratch(tmp_path, patch_file((True, True), sea),
                                loader=built["plain"])
    (folder / loader_lib.LOG).mkdir()
    r = loader_lib.run(folder)
    assert (r["exit"], r["status"], r["reason"]) == (0, "1", "0"), r


# --- refused ----------------------------------------------------------------

def test_a_changed_site_byte_is_refused_with_4(tmp_path, built, pristine, sea):
    data = patch_file((True, True), sea)
    pf = blp.load(data)
    site = next(s for s in pf.sites if TEXT[0] <= s.va < TEXT[1])
    exe = changed(pristine, site.va + len(site.new) // 2)
    reason, va, want = model_refusal(pf, exe)
    assert (reason, va) == (4, site.va)
    folder = loader_lib.scratch(tmp_path, data, exe, loader=built["plain"])
    r = loader_lib.run(folder)
    assert r["exit"] == 3, r
    assert (r["status"], r["reason"], r["at"]) == ("0", "4", f"0x{site.va:08X}")
    assert (r["block"], r["imports"]) == ("0x00000000", "0")
    assert hashes(r) == want
    assert r["blockhash"] == ZERO16
    assert loader_lib.log_lines(folder) == [
        f"trigger from 0x{TRIGGER:08X}", f"refused: different code at 0x{site.va:08X}"]


def test_a_changed_rdata_byte_is_refused_with_3(tmp_path, built, pristine, sea):
    data = patch_file((True, True), sea)
    pf = blp.load(data)
    exe = changed(pristine, 0x004F4000)
    reason, va, want = model_refusal(pf, exe)
    assert reason == 3
    folder = loader_lib.scratch(tmp_path, data, exe, loader=built["plain"])
    r = loader_lib.run(folder)
    assert r["exit"] == 3, r
    assert (r["status"], r["reason"], r["at"]) == ("0", "3", f"0x{va:08X}")
    assert hashes(r) == want


def test_no_patch_file_is_refused_with_1(tmp_path, built, pristine):
    folder = loader_lib.scratch(tmp_path, None, loader=built["plain"])
    r = loader_lib.run(folder)
    assert r["exit"] == 3, r
    assert (r["status"], r["reason"], r["at"], r["block"]) == (
        "0", "1", "0x00000000", "0x00000000")
    assert hashes(r) == (ZERO16, ZERO16, ZERO16)
    assert loader_lib.log_lines(folder) == [
        f"trigger from 0x{TRIGGER:08X}", "refused: no patch file at 0x00000000"]


@pytest.mark.parametrize("damage", ["flipped", "cut"])
def test_a_damaged_patch_file_is_refused_with_2(tmp_path, built, pristine, sea, damage):
    """Review Focus 5: a flipped byte, a file cut in half."""
    data = bytearray(patch_file((True, True), sea))
    if damage == "flipped":
        data[len(data) // 2] ^= 0x01
    else:
        del data[len(data) // 2:]
    with pytest.raises(blp.BlpError):
        blp.load(bytes(data))
    folder = loader_lib.scratch(tmp_path, bytes(data), loader=built["plain"])
    r = loader_lib.run(folder)
    assert r["exit"] == 3, r
    assert (r["status"], r["reason"], r["at"]) == ("0", "2", "0x00000000")
    assert hashes(r) == (ZERO16, ZERO16, ZERO16)


def _tables(data):
    """The real file's table offsets: sites, relocs, imports."""
    n_sites, n_relocs = struct.unpack_from("<2I", data, 0x34)
    sites = 0x50
    relocs = sites + 20 * n_sites
    return sites, relocs, relocs + 8 * n_relocs


def _zero_table(d, i):
    """The zero ranges' table: after the imports."""
    return i + 12 * struct.unpack_from("<I", d, 0x3C)[0]


def _tables_end(d, i):
    n_zero, n_build = struct.unpack_from("<2I", d, 0x40)
    return _zero_table(d, i) + 8 * (n_zero + n_build)


def _string_in_tables(d, s):
    """An offset inside the tables where a NUL-terminated ASCII string
    starts (the first zero byte: the empty string)."""
    return d.index(0, s)


def _sealed(data, mutate):
    d = bytearray(data)
    mutate(d, *_tables(data))
    return blp.seal(bytes(d))


SEALED_DAMAGE = {
    # checksum and size agree; what is wrong is inside (the C port's bounds)
    "n_sites": lambda d, s, r, i: struct.pack_into("<I", d, 0x34, 0x10000000),
    "n_build": lambda d, s, r, i: struct.pack_into("<I", d, 0x44, 0xFFFFFFFF),
    "block_off": lambda d, s, r, i: struct.pack_into("<I", d, 0x28, len(d)),
    "sea": lambda d, s, r, i: struct.pack_into("<I", d, 0x2C, 0xFFFFFFF0),
    "site data": lambda d, s, r, i: struct.pack_into("<I", d, s + 16, 0xFFFFFFFE),
    "site len": lambda d, s, r, i: struct.pack_into("<I", d, s + 4, 0xFFFFFFFF),
    "reloc off": lambda d, s, r, i: struct.pack_into("<I", d, r, 0xFFFFFFFE),
    "reloc outside": lambda d, s, r, i: struct.pack_into("<I", d, r, 0x50),
    "sign": lambda d, s, r, i: struct.pack_into("<i", d, r + 4, 2),
    "dll name": lambda d, s, r, i: struct.pack_into("<I", d, i + 4, 0xFFFFFFFF),
    "name in header": lambda d, s, r, i: struct.pack_into("<I", d, i + 8, 0x4F),
    "name in block": lambda d, s, r, i: struct.pack_into(
        "<I", d, i + 8, struct.unpack_from("<I", d, 0x28)[0]),
    # what the loader writes or reads as the game's memory ends at 0x0060C000
    "site past the image": lambda d, s, r, i: struct.pack_into("<I", d, s, 0x0060C000),
    "slot past the image": lambda d, s, r, i: struct.pack_into("<I", d, i, 0x0060BFFE),
    "zero range past the image": lambda d, s, r, i: struct.pack_into(
        "<I", d, _zero_table(d, i) + 4,
        struct.unpack_from("<I", d, _zero_table(d, i) + 4)[0] + 1),
    # strings lie between the tables' end and the block
    "name in the tables": lambda d, s, r, i: struct.pack_into(
        "<I", d, i + 8, _string_in_tables(d, s)),
}


@pytest.mark.parametrize("what", list(SEALED_DAMAGE))
def test_sealed_damage_is_refused_with_2(tmp_path, built, pristine, sea, what):
    """Review Focus 5 past the checksum: a file whose checksum holds but whose
    fields point outside it. The model refuses each; so does the DLL, with
    nothing written."""
    data = _sealed(patch_file((True, True), sea), SEALED_DAMAGE[what])
    with pytest.raises(blp.BlpError):
        blp.load(data)
    folder = loader_lib.scratch(tmp_path, data, loader=built["plain"])
    r = loader_lib.run(folder)
    assert r["exit"] == 3, r
    assert (r["status"], r["reason"], r["at"]) == ("0", "2", "0x00000000")


@pytest.mark.parametrize("field,value", [(0x48, 0x004EE95A), (0x4C, 0x0060BFF4)],
                         ids=["trigger_ret", "status_va"])
def test_a_file_for_another_trigger_or_status_is_refused_with_2(
        tmp_path, built, pristine, sea, field, value):
    """The format fixes trigger_ret and status_va; this loader is built for
    those values and reads no other file (nor does the model)."""
    data = _sealed(patch_file((True, True), sea),
                   lambda d, s, r, i: struct.pack_into("<I", d, field, value))
    with pytest.raises(blp.BlpError):
        blp.load(data)
    folder = loader_lib.scratch(tmp_path, data, loader=built["plain"])
    r = loader_lib.run(folder)
    assert (r["exit"], r["reason"]) == (3, "2"), r


def test_a_used_import_slot_is_refused_with_5(tmp_path, built, pristine, sea):
    data = patch_file((True, True), sea)
    pf = blp.load(data)
    slot = pf.imports[1].slot_va
    exe = changed(pristine, slot + 2)
    reason, va, want = model_refusal(pf, exe)
    assert (reason, va) == (5, slot)
    folder = loader_lib.scratch(tmp_path, data, exe, loader=built["plain"])
    r = loader_lib.run(folder)
    assert r["exit"] == 3, r
    assert (r["status"], r["reason"], r["at"]) == ("0", "5", f"0x{slot:08X}")
    assert hashes(r) == want


# --- the message box --------------------------------------------------------

MESSAGE = ("The remaster does not fit this BeachLife.exe, so the game was not started."
           "\n\nNothing was changed. To play the original game, open the Beach Life "
           "Remaster launcher and choose Uninstall remaster in Game files."
           "\n\nDetails for a bug report: no patch file at 0x00000000.")


def _dialogs_of(pid):
    """{title: text} of the top-level #32770 windows of process `pid` (the
    text of a message box is its static control, id 0xFFFF)."""
    user32 = ctypes.windll.user32
    found = {}
    proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def each(hwnd, _):
        owner = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            cls = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls, 64)
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title, 256)
            if cls.value == "#32770":
                text = ctypes.create_unicode_buffer(1024)
                user32.GetDlgItemTextW(hwnd, 0xFFFF, text, 1024)
                found[title.value] = text.value
        return True

    user32.EnumWindows(proc(each), 0)
    return found


def test_a_refusal_shows_its_box(tmp_path, built, pristine):
    """Without report mode and with no patch file the loader shows its
    message box (and would end the process with 3 once it is closed). The
    test only waits for the window, then terminates the process."""
    folder = loader_lib.scratch(tmp_path, None, loader=built["plain"])
    env = {k: v for k, v in os.environ.items() if k != loader_lib.REPORT_ENV}
    with loader_lib.no_error_boxes():
        p = subprocess.Popen([str(folder / "BeachLife.exe")], cwd=folder, env=env)
    try:
        boxes = {}
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and p.poll() is None:
            boxes = _dialogs_of(p.pid)
            if boxes.get("Beach Life Remaster"):
                break
            time.sleep(0.2)
        assert "Beach Life Remaster" in boxes, (boxes, p.poll())
        assert boxes["Beach Life Remaster"].replace("\r\n", "\n") == MESSAGE
    finally:
        if p.poll() is None:
            p.kill()
        p.wait(timeout=30)


# --- another host -----------------------------------------------------------

def _passcheck_folder(tmp_path, built, blp_bytes=None, loader="plain"):
    folder = tmp_path / "pass"
    folder.mkdir()
    shutil.copy2(built["passcheck"], folder / "passcheck.exe")
    shutil.copy2(built[loader], folder / "ijl15.dll")
    shutil.copy2(loader_lib.game_library(), folder / "ijl15_game.dll")
    if blp_bytes is not None:
        (folder / loader_lib.BLP).write_bytes(blp_bytes)
    return folder


@pytest.mark.parametrize("with_blp", [False, True], ids=["no-blp", "blp"])
def test_passcheck_passes_through_then_the_jpeg_call_is_refused(tmp_path, built, with_blp):
    """passcheck.exe beside the shipping build: its two __set_app_type calls
    are not the game's, so a failed check passes them through (no patch file:
    1; a patch file, but no game image at 0x00400000: 3) and the hook stays
    armed; the JPEG call then finds the patch not applied: reason 7, exit 3."""
    data = (ASSETS / blp.variant_name(True, True)).read_bytes() if with_blp else None
    folder = _passcheck_folder(tmp_path, built, data)
    r = loader_lib.run(folder, exe="passcheck.exe")
    assert r["exit"] == 3, r
    assert r["stdout"].splitlines() == ["set_app_type 1 returned",
                                        "set_app_type 2 returned"]
    assert (r["status"], r["reason"], r["block"]) == ("0", "7", "0x00000000")
    assert int(r["at"], 16) != 0
    lines = loader_lib.log_lines(folder)
    why = "another build of the game" if with_blp else "no patch file"
    assert len(lines) == 3, lines
    for line in lines[:2]:
        assert line.startswith("call from 0x"), lines
        assert line.endswith(f", passed through: {why} at 0x00000000"), lines
    assert lines[0] != lines[1]
    assert lines[2] == f"refused: not applied at {r['at']}"


# --- a hook that cannot be armed --------------------------------------------

STATUS_DLL_INIT_FAILED = 0xC0000142
UNHOOKABLE_LINE = ("cannot hook __set_app_type: msvcrt.dll has no "
                   "__set_app_type_not_there; the game was not started")


def test_a_hook_that_cannot_be_armed_stops_the_game(tmp_path, built, pristine, sea):
    """The test build looks for an export msvcrt.dll does not have, so its
    hook cannot be armed. In the game's process the DLL then fails to load
    (DllMain returns FALSE) and Windows does not start the exe -- the same
    outcome as a missing loader, never the stock code on remastered data.
    One log line says why; there is no report, the hook never ran."""
    folder = loader_lib.scratch(tmp_path, patch_file((True, True), sea),
                                loader=built["unhookable"])
    r = loader_lib.run(folder)
    assert r["exit"] & 0xFFFFFFFF == STATUS_DLL_INIT_FAILED, r
    assert "status" not in r, r
    assert loader_lib.log_lines(folder) == [UNHOOKABLE_LINE]


def test_another_host_still_loads_a_loader_that_cannot_hook(tmp_path, built):
    """passcheck.exe is not the game (its image does not reach 0x0060C000):
    there a hook that cannot be armed is no reason to refuse the DLL. Its
    __set_app_type calls go straight to msvcrt, nothing is logged for them,
    and the JPEG call still finds the patch not applied."""
    folder = _passcheck_folder(tmp_path, built, loader="unhookable")
    r = loader_lib.run(folder, exe="passcheck.exe")
    assert r["stdout"].splitlines() == ["set_app_type 1 returned",
                                        "set_app_type 2 returned"], r
    assert (r["exit"], r["status"], r["reason"]) == (3, "0", "7"), r
    assert loader_lib.log_lines(folder) == [f"refused: not applied at {r['at']}"]
