"""--hud-scale: the in-game HUD script follows the resolution.

The in-game screen's GetScriptName (vtable 0x004F4E78, slot +0x18) is
0x004E9CE0. --hud-scale turns it into a jmp to a stub that picks
data/script/gui/GUI[_Polish][15|20].PIS from the settings' width and height,
capped by BeachLife.ini [Video] HudScale. The Python model is
hud_tier.tier_for. HudScale is read at the startup INI load (apply_hud_ini,
tests/test_hud_ini.py), so the Rig below runs that load before the getter.

Spec: docs/superpowers/specs/2026-12-04-hud-scale-tiers-design.md, "The getter".
"""
import struct
import sys

import pytest

from paths import PRISTINE_EXE, have_game

import hud_tier
import patch_beachlife as pb
from test_wide_zoom import SHIPPING_ARGV, stub_keys, stub_table

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")

APP_PTR = 0x005BB02C              # [app+0x54] -> the settings object
GPPS_IAT = 0x004F306C             # KERNEL32!GetPrivateProfileStringA
VTABLE_SLOT = 0x004F4E90          # in-game screen vtable 0x004F4E78, +0x18
STOCK = "data/script/gui/GUI.PIS"
STOCK_POLISH = "data/script/gui/GUI_Polish.PIS"
INI_PATH = b"C:\\Games\\Beach Life\\BeachLife.ini"


def build(tmp_path, extra=()):
    dst = tmp_path / f"BeachLife{len(extra)}.exe"
    argv = sys.argv
    sys.argv = ["patch_beachlife.py", "--src", str(PRISTINE_EXE), "--dst", str(dst),
                *SHIPPING_ARGV, *extra]
    try:
        assert pb.main() == 0
    finally:
        sys.argv = argv
    return dst.read_bytes()


@pytest.fixture(scope="module")
def pristine():
    if not have_game():
        pytest.skip("no development Beach Life install")
    return PRISTINE_EXE.read_bytes()


@pytest.fixture(scope="module")
def shipping(tmp_path_factory):
    if not have_game():
        pytest.skip("no development Beach Life install")
    return build(tmp_path_factory.mktemp("ship"))


@pytest.fixture(scope="module")
def hud(tmp_path_factory, shipping):
    return build(tmp_path_factory.mktemp("hud"), ["--hud-scale"])


@pytest.fixture
def emu_patched(hud):
    """A fresh emulator over the --hud-scale build (the override cache is
    per-process state, so every test starts from a just-loaded image)."""
    emu = pytest.importorskip("emu")
    return Rig(emu.Emu(hud))


def cstr(e, va, limit=256):
    raw = e.read(va, limit)
    return raw[:raw.index(b"\0")].decode("latin-1")


LOAD_FROM, LOAD_TO = 0x004E651D, 0x004E6524   # settings ctor: mov ecx,ebp; call Load


class Rig:
    """The app and settings objects the getter reads, and a fake INI that
    holds one key, [Video] HudScale. The startup load runs before the first
    get(): Settings::Load finds no Version=1 and returns at once, then the
    --hud-scale load hook reads HudScale."""

    def __init__(self, e):
        self.e = e
        app = e.alloc(0x100)
        self.settings = e.alloc(0x100)
        path = e.alloc(0x80)
        e.write(path, INI_PATH + b"\0")
        e.w32(self.settings + 4, path)        # the loader's lpFileName
        e.w32(app + 0x54, self.settings)
        e.w32(APP_PTR, app)
        self.screen = e.alloc(0x100)
        self.ini = None                       # None: the key is absent
        self.junk = False                     # fill the buffer past the NUL
        self.calls = []                       # the reads of HudScale
        self.loaded = False
        e.import_hook(GPPS_IAT, self._gpps)

    def _gpps(self, e):
        esp = e.reg("esp")
        sect, key, dflt, buf, size, name = (e.r32(esp + 4 + 4 * i) & 0xFFFFFFFF
                                            for i in range(6))
        call = (cstr(e, sect), cstr(e, key), cstr(e, dflt), size, cstr(e, name))
        hud = call[:2] == ("Video", "HudScale")
        if hud:
            self.calls.append(call)
        value = (self.ini if hud and self.ini is not None else call[2]).encode()
        value = value[:size - 1]
        tail = b"\xAA" * (size - len(value) - 1) if self.junk else b""
        e.write(buf, value + b"\0" + tail)
        e.set("eax", len(value))
        return 6                              # stdcall, six arguments

    def size(self, w, h, lang=0):
        self.e.w32(self.settings + 0x2C, w)
        self.e.w32(self.settings + 0x30, h)
        self.e.w32(self.settings + 0x3C, lang)

    def load(self):
        """The startup INI load, at its real call site."""
        self.e.call(LOAD_FROM, regs={"ebp": self.settings}, ret=LOAD_TO)
        self.loaded = True

    def get(self):
        if not self.loaded:
            self.load()
        eax = self.e.call(pb.HUD_GETTER_VA, ecx=self.screen) & 0xFFFFFFFF
        return cstr(self.e, eax)


def expected(w, h, ini, lang):
    tier = hud_tier.tier_for(w, h, ini)
    base = STOCK_POLISH if lang == 5 else STOCK
    return hud_tier.tier_script_name(base, tier) if tier else base


@needs_game
@pytest.mark.parametrize("w,h,ini,lang,expect", [
    (1280, 720, "auto", 0, "data/script/gui/GUI.PIS"),
    (1920, 1080, "auto", 0, "data/script/gui/GUI15.PIS"),
    (2560, 1440, "auto", 0, "data/script/gui/GUI20.PIS"),
    (2560, 1440, "auto", 5, "data/script/gui/GUI_Polish20.PIS"),
    (1920, 1080, "1.75", 0, "data/script/gui/GUI15.PIS"),
    (2560, 1440, "1", 0, "data/script/gui/GUI.PIS"),
    (2560, 1440, "junk", 0, "data/script/gui/GUI20.PIS"),
    # and the rest of the six names, the absent key, and the 1.25 override
    (1280, 720, "auto", 5, "data/script/gui/GUI_Polish.PIS"),
    (1920, 1080, "auto", 5, "data/script/gui/GUI_Polish15.PIS"),
    (2560, 1440, "1.25", 0, "data/script/gui/GUI15.PIS"),
    (2560, 1440, "1.75", 5, "data/script/gui/GUI_Polish20.PIS"),
    # the first build's values: aliases of the same tiers
    (2560, 1440, "1.5", 0, "data/script/gui/GUI15.PIS"),
    (1920, 1080, "2", 0, "data/script/gui/GUI15.PIS"),
    (2560, 1440, "2", 0, "data/script/gui/GUI20.PIS"),
    # 4-character lookalikes and longer values are auto (the second dword)
    (2560, 1440, "1.20", 0, "data/script/gui/GUI20.PIS"),
    (2560, 1440, "1.250", 0, "data/script/gui/GUI20.PIS"),
    (2560, 1440, "1.25x", 0, "data/script/gui/GUI20.PIS"),
    (2560, 1440, "1.75000", 0, "data/script/gui/GUI20.PIS"),
    (2560, 1440, None, 0, "data/script/gui/GUI20.PIS"),
    (2560, 1080, "auto", 0, "data/script/gui/GUI15.PIS"),
    (1600, 1440, "auto", 0, "data/script/gui/GUI.PIS"),
])
def test_getter_picks_script(emu_patched, w, h, ini, lang, expect):
    rig = emu_patched
    rig.ini = ini
    rig.size(w, h, lang)
    assert rig.get() == expect
    assert expect == expected(w, h, ini, lang)          # the model agrees


@needs_game
def test_getter_matches_the_model(hud):
    """Every size boundary x every override x both languages."""
    emu = pytest.importorskip("emu")
    sizes = [(w, h) for w in (640, 1919, 1920, 2559, 2560, 3840)
             for h in (480, 1079, 1080, 1439, 1440, 2160)]
    for ini in ("auto", "1", "1.25", "1.75", "1.5", "2", "junk", "", "1.50", "20", "3",
                "1.250", "1.25x", "1.7", "1.2", "1.72", "1.755", "12345678", None):
        rig = Rig(emu.Emu(hud))
        rig.ini = ini
        for w, h in sizes:
            for lang in (0, 3, 5):
                rig.size(w, h, lang)
                assert rig.get() == expected(w, h, ini, lang), (w, h, ini, lang)
        assert len(rig.calls) == 1


@needs_game
@pytest.mark.parametrize("ini,cap", [("1", 0), ("1.25", 15), ("1.75", 20), ("1.5", 15),
                                     ("2", 20), ("1.250", 20), ("1.2", 20), ("auto", 20)])
def test_getter_reads_only_up_to_the_terminator(emu_patched, ini, cap):
    """Whatever the stored buffer holds past the value's NUL (here 0xAA),
    the getter decides on the value alone: a 4-character value is checked to
    end at buf[4], the terminator GetPrivateProfileString writes."""
    rig = emu_patched
    rig.ini, rig.junk = ini, True
    rig.size(2560, 1440)
    rig.get()
    assert rig.e.r32(pb.HUD_TIER_STATE) == cap
    assert hud_tier.tier_for(2560, 1440, ini) == (str(cap) if cap else None)


@needs_game
def test_ini_read_once_across_100_calls(emu_patched):
    rig = emu_patched
    rig.ini = "auto"
    sizes = [(1280, 720), (1920, 1080), (2560, 1440)]
    for n in range(100):
        w, h = sizes[n % 3]
        rig.size(w, h)
        assert rig.get() == expected(w, h, "auto", 0), n
    assert len(rig.calls) == 1
    # the game's own INI: section Video, the full path the loader passes, and
    # a default no INI line can hold (so an absent key is told apart)
    assert rig.calls[0] == ("Video", "HudScale", "\x01", 8, INI_PATH.decode())


@needs_game
def test_tier_state_written(emu_patched):
    rig = emu_patched
    rig.ini = "auto"
    for (w, h), tier in (((1280, 720), 0), ((1920, 1080), 15), ((2560, 1440), 20),
                         ((1366, 768), 0)):
        rig.size(w, h)
        rig.get()
        assert rig.e.r32(pb.HUD_TIER_STATE) == tier, (w, h)


@needs_game
def test_state_dwords_are_in_the_data_tail(pristine):
    """Both dwords sit in .data's zero-filled tail, past every byte the file
    holds, and clear of --wide-zoom's state block. (The stored HudScale:
    test_hud_ini.test_state_is_free_data_tail_space.)"""
    tail_va, tail_len = pb.data_tail_padding(bytearray(pristine))
    wide_end = pb.wide_state_va(bytearray(pristine)) + pb.ST_SIZE
    for va in (pb.HUD_TIER_STATE, pb.HUD_OVERRIDE_STATE):
        assert isinstance(va, int) and va % 4 == 0
        assert wide_end <= va and va + 4 <= tail_va + tail_len
    assert pb.HUD_TIER_STATE != pb.HUD_OVERRIDE_STATE


def _ranges(a, b):
    out, start = [], None
    for i in range(len(a)):
        if a[i] != b[i]:
            start = i if start is None else start
        elif start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(a)))
    return out


def _allowed(image):
    cave_off, _, cave_len = pb.text_tail_padding(bytearray(image))
    g = pb.HUD_GETTER_VA - 0x400000
    return [(g, g + len(pb.HUD_GETTER_ORIG)),
            (cave_off + pb.HUD_CODE_SLOT, cave_off + pb.HUD_CODE_END),
            (cave_off + pb.HUD_STR_SLOT, cave_off + pb.HUD_STR_END)]


def _allowed_pictures(image):
    """What apply_hud_pictures may change in an image of len(image): the PE
    header's NumberOfSections and SizeOfImage, the next section header slot,
    each hooked call's rel32, the PANEL_REPEAT and GUI-load jmps."""
    pe = struct.unpack_from("<I", image, 0x3C)[0]
    nsec = struct.unpack_from("<H", image, pe + 6)[0]
    optsz = struct.unpack_from("<H", image, pe + 20)[0]
    slot = pe + 24 + optsz + nsec * 40
    out = [(pe + 6, pe + 8), (pe + 24 + 56, pe + 24 + 60), (slot, slot + 40)]
    for va, _, _, _ in pb.HUD_PICTURE_SITES:
        out.append((va - 0x400000 + 1, va - 0x400000 + 5))
    out.append((pb.REPEAT_SITE_VA - 0x400000, pb.REPEAT_SITE_VA - 0x400000 + 6))
    out.append((pb.GUI_LOAD_VA - 0x400000, pb.GUI_LOAD_VA - 0x400000 + 7))
    for off, orig, _ in pb.HUD_GEOMETRY_SITES:        # Task 7
        out.append((off, off + len(orig)))
    for off, orig, _ in pb.HUD_RADAR_SITES:           # Task 9
        out.append((off, off + len(orig)))
    for off, orig, _ in pb.HUD_CONTROL_SITES:         # Task 11
        out.append((off, off + len(orig)))
    for va, orig in pb.HUD_INI_SITES:                 # Task 13
        out.append((va - 0x400000, va - 0x400000 + len(orig)))
    return out


def _check_hud_diff(before, after):
    """after = before + --hud-scale: only the allowed bytes moved, and the
    file grew by exactly the .hudsc section, appended."""
    assert len(after) == len(before) + pb.HUDSC_SIZE
    allowed = _allowed(before) + _allowed_pictures(before)
    diff = _ranges(before, after[:len(before)])
    assert diff
    ok = set()
    for a, b in allowed:                     # neighbours may touch: go by byte
        ok.update(range(a, b))
    for lo, hi in diff:
        assert set(range(lo, hi)) <= ok, (hex(lo), hex(hi))
    # the cave slots were zero before, and nothing else in the cave moved
    for a, b in _allowed(before)[1:]:
        assert not any(before[a:b])
    sec = after[len(before):]
    assert any(sec[:pb.HUDSC_PICTURES_END])
    assert any(sec[pb.HUDSC_PICTURES_END:pb.HUDSC_GEOMETRY_END])    # Task 7
    assert any(sec[pb.HUDSC_GEOMETRY_END:pb.HUDSC_RADAR_END])       # Task 9
    assert any(sec[pb.HUDSC_RADAR_END:pb.HUDSC_CONTROLS_END])       # Task 11
    assert any(sec[pb.HUDSC_CONTROLS_END:pb.HUDSC_INI_END])         # Task 13
    assert not any(sec[pb.HUDSC_INI_END:])


@needs_game
def test_only_getter_bytes_and_padding_changed(shipping, hud):
    _check_hud_diff(shipping, hud)


@needs_game
def test_getter_site_holds_pristine_bytes(pristine):
    off = pb.HUD_GETTER_VA - 0x400000
    assert pristine[off:off + len(pb.HUD_GETTER_ORIG)] == pb.HUD_GETTER_ORIG
    assert len(pb.HUD_GETTER_ORIG) == 25
    # it is the in-game screen's slot +0x18, and the vtable is not touched
    assert struct.unpack_from("<I", pristine, VTABLE_SLOT - 0x400000)[0] == pb.HUD_GETTER_VA


@needs_game
def test_patched_getter_re_disassembles(hud, shipping):
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    off = pb.HUD_GETTER_VA - 0x400000
    n = len(pb.HUD_GETTER_ORIG)
    ins = list(md.disasm(hud[off:off + n], pb.HUD_GETTER_VA))
    assert sum(i.size for i in ins) == n
    assert [i.mnemonic for i in ins] == ["jmp"] + ["nop"] * (n - 5)
    stub = int(ins[0].op_str, 16)
    cave_off, cave_va, _ = pb.text_tail_padding(bytearray(shipping))
    assert stub == cave_va + pb.HUD_CODE_SLOT
    # the function after the getter is untouched
    assert hud[off + n:off + n + 16] == shipping[off + n:off + n + 16]
    assert struct.unpack_from("<I", hud, VTABLE_SLOT - 0x400000)[0] == pb.HUD_GETTER_VA

    # the stub decodes from its start to a ret, inside its slot, and reads
    # the HudScale stored at launch (it calls nothing: no INI read here)
    code = hud[cave_off + pb.HUD_CODE_SLOT:cave_off + pb.HUD_CODE_END]
    body = []
    for i in md.disasm(code, stub):
        body.append(i)
        if i.mnemonic == "ret":
            break
    assert body[-1].mnemonic == "ret"
    end = body[-1].address + body[-1].size
    assert end <= cave_va + pb.HUD_CODE_END
    assert sum(i.size for i in body) == end - stub
    assert not any(i.mnemonic == "call" for i in body)
    assert any(f"0x{pb.HUD_INI_VALUE:x}" in i.op_str for i in body)
    # every jump stays in the stub
    for i in body:
        if i.mnemonic.startswith("j"):
            assert stub <= int(i.op_str, 16) < end, (hex(i.address), i.op_str)

    # the six-entry name table after the code points at the six names
    table = end
    names = []
    for k in range(6):
        p = struct.unpack_from("<I", hud, table - 0x400000 + 4 * k)[0]
        names.append(hud[p - 0x400000:hud.index(b"\0", p - 0x400000)].decode())
    assert names == ["data/script/gui/GUI.PIS", "data/script/gui/GUI15.PIS",
                     "data/script/gui/GUI20.PIS", "data/script/gui/GUI_Polish.PIS",
                     "data/script/gui/GUI_Polish15.PIS",
                     "data/script/gui/GUI_Polish20.PIS"]


@needs_game
def test_apply_twice_refuses(shipping):
    data = bytearray(shipping)
    pb.apply_hud_scale(data)
    with pytest.raises(ValueError):
        pb.apply_hud_scale(data)


@needs_game
def test_with_wide_zoom_sections(shipping):
    """--wide-zoom's section and state block do not collide with the stub:
    the shipping build plus .wzoom (stub sea table), then --hud-scale."""
    emu = pytest.importorskip("emu")
    data = bytearray(shipping)
    name, _, _, raw = pb.WIDE_SECTION
    sec_off, sec_va = pb.add_section(data, name, raw)
    used = pb.apply_wide_camera(data, sec_off, sec_va, pb.WIDE_CODE_OFF)
    drew = pb.apply_wide_zoom(data, sec_off, sec_va, pb.WIDE_CODE_OFF + used,
                              stub_table(), stub_keys())
    picked = pb.apply_wide_pick(data, sec_off, sec_va, pb.WIDE_CODE_OFF + used + drew)
    pb.apply_wide_radar(data, sec_off, sec_va, pb.WIDE_CODE_OFF + used + drew + picked)
    wide = bytes(data)
    pb.apply_hud_scale(data)
    for lo, hi in _ranges(wide, data):
        assert any(a <= lo and hi <= b for a, b in _allowed(wide)), (hex(lo), hex(hi))
    rig = Rig(emu.Emu(bytes(data)))
    rig.ini = "auto"
    rig.size(2560, 1440)
    assert rig.get() == "data/script/gui/GUI20.PIS"


@needs_game
def test_cli_without_flag_leaves_getter(shipping):
    off = pb.HUD_GETTER_VA - 0x400000
    assert shipping[off:off + len(pb.HUD_GETTER_ORIG)] == pb.HUD_GETTER_ORIG


@needs_game
@pytest.mark.slow
def test_cli_with_wide_zoom_and_hud_scale(tmp_path):
    """The full shipping command, --wide-zoom included, plus --hud-scale:
    only the getter, its slots, the picture hooks and .hudsc differ."""
    wide = build(tmp_path, ["--wide-zoom"])
    both = build(tmp_path, ["--wide-zoom", "--hud-scale"])
    _check_hud_diff(wide, both)
    # .wzoom keeps its VA; .hudsc follows it
    assert pb.hud_section(bytearray(both))[:2] == (0x18C000, 0x0060F000)
    alone = build(tmp_path, ["--hud-scale"])
    assert pb.hud_section(bytearray(alone))[:2] == (0x18B000, 0x0060E000)


# ---------------------------------------------------------------------------
# Run-time pictures (Task 6): VariableImage lookups take the scaled copy.
#
# Spec: "Pictures the exe picks at run time". Mechanism: docs/reference/hud.md,
# "Run-time pictures (VariableImage)".

ARCHIVE_PTR = 0x005A8920          # [ptr] -> the sprite archive
GUI_PTR = 0x005BAED8              # the GUI singleton
SPRINTF_IAT = 0x004F31BC
RELEASE_VA = 0x00417D10           # thiscall Archive::Release(inst), ret 4
GUI_SUBJECT_VA = 0x004B1B90       # thiscall gui -> the object a panel shows
DRAW_VA = 0x004CB9E0              # VariableImage vtable +0x0C
DRAW2_VA = 0x004CC450             # VariableImage vtable +0x1C
STARS_A_VA = 0x004CD630           # cdecl (name, rect, value)
STARS_B_VA = 0x004CD7B0
# the draw methods and star helpers, without the jump tables between them
VARIMG_CODE = [(0x004CB9E0, 0x004CC424), (0x004CC450, 0x004CD62A),
               (0x004CD630, 0x004CD7B0), (0x004CD7B0, 0x004CD92D)]
LOOKUPS = (pb.LOOKUP_VA, pb.LOOKUP_FWD_VA)


def _calls_in(image, lo, hi, targets):
    out = []
    for o in range(lo - 0x400000, hi - 0x400000 - 4):
        if image[o] == 0xE8:
            t = struct.unpack_from("<i", image, o + 1)[0] + o + 5 + 0x400000
            if t in targets:
                out.append((o + 0x400000, t))
    return out


def _cstr_img(image, va):
    o = va - 0x400000
    return image[o:image.index(b"\0", o)].decode("latin-1")


def _site_names(image):
    """{site VA: [stock names]} read from the exe at each hooked site."""
    out = {}
    for va, _, names, _ in pb.HUD_PICTURE_SITES:
        got = []
        for n in names:
            if n.startswith("["):
                cell = int(n[1:-1], 16)
                got.append(_cstr_img(image, struct.unpack_from("<I", image, cell - 0x400000)[0]))
            else:
                got.append(n)
        out[va] = got
    return out


@needs_game
def test_variable_image_class(pristine):
    """The keyword table maps VariableImage to id 12, whose parser builds a
    0x6C-byte object with vtable 0x004F4CB4; its +0x0C and +0x1C slots are
    the two draw methods the sites live in."""
    o = 0x0057EE58 - 0x400000
    table = {}
    for k in range(25):
        p, i = struct.unpack_from("<II", pristine, o + 8 * k)
        table[_cstr_img(pristine, p)] = i
    assert table["VariableImage"] == 12
    assert struct.unpack_from("<I", pristine, 0x004AAB0C + 4 * 12 - 0x400000)[0] == 0x004AA9AA
    assert _site_calls_to(pristine, 0x004AA9AC) == 0x004ACB30          # the parser
    assert _site_calls_to(pristine, 0x004ACBDB) == 0x004CB920          # its constructor
    ctor = pristine[0x004CB95A - 0x400000:0x004CB960 - 0x400000]
    assert ctor == b"\xc7\x03" + struct.pack("<I", pb.VARIMG_VTABLE)
    vt = pb.VARIMG_VTABLE - 0x400000
    assert struct.unpack_from("<I", pristine, vt + 0x0C)[0] == DRAW_VA
    assert struct.unpack_from("<I", pristine, vt + 0x1C)[0] == DRAW2_VA


def _site_calls_to(image, va):
    o = va - 0x400000
    assert image[o] == 0xE8
    return struct.unpack_from("<i", image, o + 1)[0] + va + 5


@needs_game
def test_picture_sites_are_every_lookup_in_the_draw_methods(pristine):
    found = []
    for lo, hi in VARIMG_CODE:
        found += _calls_in(pristine, lo, hi, LOOKUPS)
    hooked = {va: t for va, t, _, _ in pb.HUD_PICTURE_SITES}
    skipped = {va for va, _ in pb.HUD_PICTURE_SKIPPED}
    assert len(hooked) == len(pb.HUD_PICTURE_SITES) == 33
    assert not hooked.keys() & skipped
    assert {va for va, _ in found} == hooked.keys() | skipped
    for va, t in found:
        if va in hooked:
            assert hooked[va] == t, hex(va)
    # each is preceded by `mov ecx,[0x5A8920]`, the sprite archive
    for va in hooked.keys() | skipped:
        o = va - 0x400000
        assert b"\x8b\x0d" + struct.pack("<I", ARCHIVE_PTR) in pristine[o - 24:o], hex(va)
    # the star helpers are called from the draw methods only
    for helper in (STARS_A_VA, STARS_B_VA):
        callers = _calls_in(pristine, 0x00401000, 0x004F2000, (helper,))
        assert callers and all(any(lo <= va < hi for lo, hi in VARIMG_CODE[:2])
                               for va, _ in callers), hex(helper)


@needs_game
def test_picture_site_names_come_from_the_exe(pristine):
    """Each listed name is what the code before the call pushes or loads."""
    def string_vas(name):
        b = name.encode() + b"\0"
        out, i = set(), 0
        while (i := pristine.find(b, i)) >= 0:
            out.add(i + 0x400000)
            i += 1
        return out

    for va, _, names, what in pb.HUD_PICTURE_SITES:
        o = va - 0x400000
        if va in (0x004CD648, 0x004CD7C8):               # the star helpers' argument
            helper = STARS_A_VA if va == 0x004CD648 else STARS_B_VA
            pushed = set()
            for cva, _ in _calls_in(pristine, 0x00401000, 0x004F2000, (helper,)):
                pre = pristine[cva - 0x400000 - 48:cva - 0x400000]
                hits = {n for n in names for s in string_vas(n)
                        if b"\x68" + struct.pack("<I", s) in pre}
                assert len(hits) == 1, hex(cva)
                pushed |= hits
            assert pushed == set(names), what
            continue
        pre = pristine[o - 24:o]
        for n in names:
            if n.startswith("["):
                assert struct.pack("<I", int(n[1:-1], 16)) in pre, (what, n)
            else:
                assert any(b"\x68" + struct.pack("<I", s) in pre for s in string_vas(n)), \
                    (what, n)


@needs_game
def test_runtime_sprites_are_the_hooked_names(pristine):
    import make_hud_tier as M
    names = {n.lower() for ns in _site_names(pristine).values() for n in ns}
    assert len(names) == 29
    names |= set(pb.HUD_SWAP_SPRITES)              # Task 7: toolbar toggles, palette
    names |= set(pb.HUD_PROGRESS_SPRITES)          # Task 7: the progress panel
    names |= set(pb.HUD_RADAR_SPRITES)             # Task 9: the radar's frame, button
    names |= set(pb.RADAR_PICTURES)                # Task 9: the scenarios' RADAR_IMAGE
    names |= set(pb.HUD_CONTROL_SPRITES)           # Task 11: the widgets' own controls
    assert M.RUNTIME_SPRITES == sorted(names)
    assert len(M.RUNTIME_SPRITES) == len(names) == 84


@needs_game
def test_runtime_sprites_are_in_the_archive():
    import blsprite as B
    import make_hud_tier as M
    from paths import GAME_ROOT
    ar = B.Archive(str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.hdr"),
                   str(GAME_ROOT / "Data" / "Sprites" / "BLSprite.dat"))
    for n in M.RUNTIME_SPRITES:
        sp = ar.by_name.get(n)
        assert sp is not None, n
        # hud_sprites' tier quantiser assumes a full palette: no 64-entry types
        assert sp.type not in B.PAL64_TYPES, n
    # building thumbnails are frames of one sprite, picked by the building's
    # _ICON in BuildingList: every index must be a frame of both pictures
    import re
    bl = (GAME_ROOT / "Data" / "Script" / "BuildingList.ble").read_bytes()
    text = bytes(x ^ 0xFF for x in bl).decode("latin-1")
    icons = [int(v) for v in re.findall(r'"\w+_ICON"\s+"\s*(\d+)\s*"', text)]
    assert len(icons) > 100
    for n in ("ui3_bp_thumb", "ui3_bp_preview"):
        frames = ar.by_name[n].streams[0].frames
        assert max(icons) < frames, n


@needs_game
def test_picture_sites_hold_pristine_bytes(pristine):
    for va, t, _, what in pb.HUD_PICTURE_SITES:
        assert _site_calls_to(pristine, va) == t, what
    va, block = pb.REPEAT_BLOCK
    assert pristine[va - 0x400000:va - 0x400000 + len(block)] == block
    assert block[:6] == pb.REPEAT_SITE_ORIG and va == pb.REPEAT_SITE_VA
    g = pb.GUI_LOAD_VA - 0x400000
    assert pristine[g:g + 7] == pb.GUI_LOAD_ORIG
    # the two GUI script loads are the only callers of 0x004AEDF0
    assert [va for va, _ in _calls_in(pristine, 0x00401000, 0x004F2000,
                                      (pb.GUI_LOAD_VA,))] == [0x004E3A69, 0x004E3C98]


class PicRig:
    """A sprite archive, the lookup/blit/release calls recorded, and a
    VariableImage widget, around the patched (or stock) draw code."""

    def __init__(self, image, names, tier, widths=None):
        emu = pytest.importorskip("emu")
        self.e = e = emu.Emu(image)
        e.install_ftol()
        widths = {k.lower(): v for k, v in (widths or {}).items()}
        arch = e.alloc(0x20)
        table = e.alloc(4 * len(names) + 4)
        self.entries = {}
        for i, n in enumerate(list(names) + ["dummy"]):
            entry = e.alloc(0x20)
            s = e.alloc(len(n) + 1)
            e.write(s, n.encode() + b"\0")
            e.w32(entry, s)
            rec = e.alloc(0x20)                         # frame record: chunks, w, h
            e.write(rec + 0xC, bytes([3]) + b"\0" + struct.pack("<HH", widths.get(n.lower(), 32), 10))
            frames = e.alloc(4)
            e.w32(frames, rec)
            e.w32(entry + 0xC, frames)
            e.w32(table + 4 * i, entry)
            self.entries[n.lower()] = entry
        e.w32(arch + 0xC, len(names) + 1)
        e.w32(arch + 0x10, table)
        e.w32(ARCHIVE_PTR, arch)
        e.w32(pb.HUD_TIER_STATE, tier)
        self.looked_up, self.blits, self.stricmps = [], [], 0
        e.hook(pb.LOOKUP_VA, self._lookup)
        e.hook(pb.BLIT_VA, self._blit)
        e.hook(RELEASE_VA, lambda e: 1)
        e.import_hook(pb.STRICMP_IAT, self._stricmp)
        e.import_hook(SPRINTF_IAT, lambda e: 0)

    def _lookup(self, e):
        name = cstr(e, e.r32(e.reg("esp") + 4) & 0xFFFFFFFF)
        self.looked_up.append(name)
        entry = self.entries.get(name.lower(), self.entries["dummy"])
        inst = e.alloc(0x40)
        s = e.alloc(len(name) + 1)
        e.write(s, name.encode() + b"\0")
        e.w32(inst, s)
        e.w32(inst + 0x30, entry)
        e.set("eax", inst)
        return 1

    def _blit(self, e):
        esp = e.reg("esp")
        inst = e.reg("ecx")
        self.blits.append((cstr(e, e.r32(inst) & 0xFFFFFFFF), e.r32(esp + 4),
                           e.r32(esp + 8), e.r32(inst + 0x14)))
        return 4

    def _stricmp(self, e):
        esp = e.reg("esp")
        a, b = (cstr(e, e.r32(esp + k) & 0xFFFFFFFF) for k in (4, 8))
        self.stricmps += 1
        e.set("eax", 0 if a.lower() == b.lower() else 1)
        return 0

    def widget(self, var, rect=(10, 20, 65, 57), subject=0):
        e = self.e
        w = e.alloc(0x80)
        e.w32(w, pb.VARIMG_VTABLE)
        for i, v in enumerate(rect):
            e.w32(w + 4 + 4 * i, v)
        e.write(w + 0x43, b"\x01")
        e.write(w + 0x44, var.encode() + b"\0")
        e.w32(w + 0x68, subject)
        return w

    def string(self, s):
        p = self.e.alloc(len(s) + 1)
        self.e.write(p, s.encode() + b"\0")
        return p


def _thumb(image, tier, names):
    """BUILD_THUMB through the real draw method (vtable +0x0C)."""
    rig = PicRig(image, names, tier)
    e = rig.e
    typ = e.alloc(0x200)
    e.w32(typ + 0x1C4, 7)                               # the building's _ICON
    obj = e.alloc(0x80)
    e.w32(obj + 0x60, typ)
    e.w32(GUI_PTR, e.alloc(0x100))

    def subject(e):
        e.set("eax", obj)
        return 0
    e.hook(GUI_SUBJECT_VA, subject)
    e.call(DRAW_VA, ecx=rig.widget("BUILD_THUMB"))
    return rig


ALL_THUMBS = ["UI3_bp_thumb", "u15_bp_thumb", "u20_bp_thumb"]


@needs_game
@pytest.mark.parametrize("tier,names,want", [
    (0, ALL_THUMBS, "UI3_bp_thumb"),
    (15, ALL_THUMBS, "u15_bp_thumb"),
    (20, ALL_THUMBS, "u20_bp_thumb"),
    (15, ["UI3_bp_thumb", "u20_bp_thumb"], "UI3_bp_thumb"),     # no tier-15 copy: stock
    (20, ["UI3_bp_thumb", "u15_bp_thumb"], "UI3_bp_thumb"),
])
def test_build_thumb_draws_the_tier_copy(hud, tier, names, want):
    rig = _thumb(hud, tier, names)
    assert rig.looked_up == [want]
    assert rig.blits == [(want, 10, 20, 7)]             # at the widget, frame = _ICON
    if tier == 0:
        assert rig.stricmps == 0                        # the stock path, untouched


@needs_game
def test_tier_0_is_the_stock_path(hud, shipping):
    """At tier 0 every scenario records exactly what the unpatched exe does."""
    for names in (ALL_THUMBS, ["UI3_bp_thumb"]):
        a, b = _thumb(hud, 0, names), _thumb(shipping, 0, names)
        assert (a.looked_up, a.blits) == (b.looked_up, b.blits)
        assert a.stricmps == 0
    a = _smiley(hud, 0, ["UI3_gp_smile", "u20_gp_smile"])
    b = _smiley(shipping, 0, ["UI3_gp_smile", "u20_gp_smile"])
    assert (a.looked_up, a.blits) == (b.looked_up, b.blits) and a.stricmps == 0
    a = _repeat(hud, 0, {"UI3_Bar_Filler": 32, "u20_bar_filler": 64})
    b = _repeat(shipping, 0, {"UI3_Bar_Filler": 32, "u20_bar_filler": 64})
    assert (a.looked_up, a.blits) == (b.looked_up, b.blits) and a.stricmps == 0


def _smiley(image, tier, names):
    """STAFF_SMILEY through the second draw method (vtable +0x1C), a
    0x417C30 site: the frame comes from the staff member's mood."""
    rig = PicRig(image, names, tier)
    e = rig.e
    staff = e.alloc(0x200)
    e.wf(staff + 0x10C, 0.5)
    e.call(DRAW2_VA, ecx=rig.widget("STAFF_SMILEY", subject=staff))
    return rig


@needs_game
@pytest.mark.parametrize("tier,want", [(0, "UI3_gp_smile"), (15, "UI3_gp_smile"),
                                       (20, "u20_gp_smile")])
def test_staff_smiley_draws_the_tier_copy(hud, tier, want):
    rig = _smiley(hud, tier, ["UI3_gp_smile", "u20_gp_smile"])
    assert rig.looked_up == [want]
    assert [b[0] for b in rig.blits] == [want]


@needs_game
@pytest.mark.parametrize("helper,name,scaled", [
    (STARS_B_VA, "UI3_bi_stars", "u20_bi_stars"),
    (STARS_A_VA, "UI2_BAR_STARS", "u20_UI2_BAR_STARS"),         # not ui3_: prefixed
])
def test_star_rows_follow_the_scaled_width(hud, helper, name, scaled):
    rig = PicRig(hud, [name, scaled], 20, widths={name: 9, scaled: 18})
    rig.e.call(helper, args=(rig.string(name), 100, 40, 200, 60, 3))
    assert [n.lower() for n in rig.looked_up] == [scaled.lower()]
    assert [b[1] for b in rig.blits] == [100, 118, 136, 154, 172]   # 5 stars, 18 apart
    assert {b[0].lower() for b in rig.blits} == {scaled.lower()}


def _repeat(image, tier, widths):
    rig = PicRig(image, list(widths), tier, widths=widths)
    rig.e.call(DRAW_VA, ecx=rig.widget("UI3_PANEL_REPEAT", rect=(100, 50, 420, 0)))
    return rig


def _tiles(x1, x2, w):
    xs, x = [], x1
    while x < x2 - w:
        xs.append(x)
        x += w
    return xs + [x2 - w]


@needs_game
@pytest.mark.parametrize("tier", (0, 15, 20))
def test_panel_repeat_tiles_by_the_sprite_width(hud, tier):
    f = {0: 1, **{int(t): v for t, v in hud_tier.TIERS.items()}}
    widths = {"UI3_Bar_Filler": 32, **{f"u{t}_bar_filler": hud_tier.sc(32, f[t])
                                       for t in (15, 20)}}
    w = hud_tier.sc(32, f[tier])
    rig = _repeat(hud, tier, widths)
    assert [b[1] for b in rig.blits] == _tiles(100, 420, w)
    assert all(b[2] == 50 for b in rig.blits)
    assert rig.blits[-1][1] + w == 420                  # flush with x2, never past it
    want = "ui3_bar_filler" if tier == 0 else f"u{tier}_bar_filler"
    assert {b[0].lower() for b in rig.blits} == {want}  # lookups ignore case


@needs_game
def test_gui_script_load_resets_the_tier(hud):
    emu = pytest.importorskip("emu")
    names = pb.hud_script_names(bytearray(hud))
    e = emu.Emu(hud)
    other = e.alloc(64)
    e.write(other, b"data/script/gui/MainMenu.PIS\0")
    for name, kept in [(n, True) for n in names] + [(other, False)]:
        e.w32(pb.HUD_TIER_STATE, 20)
        e.call(pb.GUI_LOAD_VA, ecx=e.alloc(0x10), args=(name,), ret=pb.GUI_LOAD_RESUME_VA)
        assert e.r32(pb.HUD_TIER_STATE) == (20 if kept else 0), hex(name)
        esp = e.reg("esp")                              # the replaced pushes ran
        assert e.r32(esp) & 0xFFFFFFFF == 0x004F133B and e.r32(esp + 4) == -1


@needs_game
def test_picture_hooks_re_disassemble(hud, shipping):
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    sec_off, sec_va, _ = pb.hud_section(bytearray(hud))
    e20 = sec_va
    entries = set()
    for va, t, _, _ in pb.HUD_PICTURE_SITES:
        o = va - 0x400000
        ins = next(md.disasm(hud[o:o + 5], va))
        assert ins.mnemonic == "call", hex(va)
        entries.add(int(ins.op_str, 16))
        assert (int(ins.op_str, 16) == e20) == (t == pb.LOOKUP_FWD_VA)
        if va != 0x004CBA3E:                 # the PANEL_REPEAT jmp follows that one
            assert hud[o + 5:o + 16] == shipping[o + 5:o + 16]
    assert len(entries) == 2
    for va, n in ((pb.REPEAT_SITE_VA, 6), (pb.GUI_LOAD_VA, 7)):
        o = va - 0x400000
        ins = list(md.disasm(hud[o:o + n], va))
        assert [i.mnemonic for i in ins] == ["jmp"] + ["nop"] * (n - 5)
        entries.add(int(ins[0].op_str, 16))
        assert hud[o + n:o + n + 16] == shipping[o + n:o + n + 16]
    # the whole stub area decodes, from its first byte to its last, and every
    # branch stays in it or lands on a known original address
    code = hud[sec_off:sec_off + pb.HUDSC_PICTURES_END].rstrip(b"\0")
    ins = list(md.disasm(code, sec_va))
    assert sum(i.size for i in ins) == len(code)
    starts = {i.address for i in ins}
    assert entries <= starts
    known = {pb.LOOKUP_VA, pb.LOOKUP_FWD_VA, pb.BLIT_VA, pb.REPEAT_RESUME_VA,
             pb.REPEAT_TAIL_VA, pb.GUI_LOAD_RESUME_VA}
    for i in ins:
        if i.mnemonic.startswith(("j", "call", "loop")) and i.op_str.startswith("0x"):
            t = int(i.op_str, 16)
            assert t in starts or t in known, (hex(i.address), i.mnemonic, i.op_str)
        if i.mnemonic == "call" and "ptr" in i.op_str:
            assert i.op_str == f"dword ptr [0x{pb.STRICMP_IAT:x}]"
    # they read and write only the tier dword in .data
    tier = f"0x{pb.HUD_TIER_STATE:x}"
    assert sum(tier in i.op_str for i in ins) >= 4


@needs_game
def test_hud_pictures_with_wide_zoom(shipping):
    """.wzoom then .hudsc: both sections, the hook still works."""
    data = bytearray(shipping)
    name, _, _, raw = pb.WIDE_SECTION
    sec_off, sec_va = pb.add_section(data, name, raw)
    assert sec_va == 0x0060E000
    pb.apply_hud_scale(data)
    pb.apply_hud_pictures(data)
    assert pb.hud_section(data)[:2] == (0x18C000, 0x0060F000)
    rig = _thumb(bytes(data), 20, ALL_THUMBS)
    assert rig.looked_up == ["u20_bp_thumb"]


@needs_game
def test_apply_hud_pictures_refuses(shipping):
    data = bytearray(shipping)
    with pytest.raises(ValueError):                     # the getter's names missing
        pb.apply_hud_pictures(data)
    pb.apply_hud_scale(data)
    before = bytes(data)
    bad = bytearray(data)
    bad[pb.HUD_PICTURE_SITES[5][0] - 0x400000] = 0x90
    with pytest.raises(ValueError):
        pb.apply_hud_pictures(bad)
    pb.apply_hud_pictures(data)
    with pytest.raises(ValueError):                     # already applied
        pb.apply_hud_pictures(data)
    assert bytes(data[:len(before)]) != before
