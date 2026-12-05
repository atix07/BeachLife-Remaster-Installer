"""BeachLife.ini [Video] HudScale survives the game's own settings saves.

Q1: `HudScale=1` was ignored at 2560x1440, and the line was gone from the INI
afterwards. The game's two settings savers -- 0x004E6760 (called at
0x004E9AD7 in the in-game screen's setup, and from two other places) and
0x004E6540 (the settings destructor, from the app shutdown at 0x004E2E67) --
open the INI with fopen(path, "wt"), which truncates it, then write back
every key the 2002 game knows. The first --hud-scale getter read HudScale at
the first HUD load, which comes after the 0x004E9AD7 save, so it never saw
the key. docs/reference/hud.md, "HUD scale tiers".

The fix reads HudScale once, right after the startup INI load (the settings
constructor's call to Settings::Load, 0x004E651F), keeps it in .data's tail,
and has both savers write it back when it was present.

These tests run the game's own code in the emulator, with the files the
profile API and fopen see modelled in memory (IniFiles). The sequence is the
game's: the startup load, the 0x004E9AD7 save, the HUD getter, then the
shutdown save.
"""
import re
import struct

import pytest

from paths import PRISTINE_EXE, have_game

import hud_tier
import patch_beachlife as pb
from test_hud_scale import STOCK, build

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")

GPPS_IAT = 0x004F306C         # KERNEL32!GetPrivateProfileStringA
WPPS_IAT = 0x004F3070         # KERNEL32!WritePrivateProfileStringA
FOPEN_IAT = 0x004F317C        # msvcrt!fopen
FCLOSE_IAT = 0x004F30EC       # msvcrt!fclose
SPRINTF_IAT = 0x004F31BC      # msvcrt!sprintf
ATOI_IAT = 0x004F3114         # msvcrt!atoi
APP_PTR = 0x005BB02C          # [app+0x54] -> the settings object

# The real call sites the sequence runs through
LOAD_FROM, LOAD_TO = 0x004E651D, 0x004E6524      # settings ctor: mov ecx,ebp; call Load
SAVE_FROM, SAVE_TO = 0x004E9ACE, 0x004E9ADC      # in-game setup: the settings save
SHUTDOWN_FROM = 0x004E2E65                       # app shutdown: mov ecx,edi; call 0x4E6540
SHUTDOWN_TO = 0x004E6628                         # the destructor, its INI writes done
SUB_LOADERS = (0x004E7430, 0x004E6FE0)           # Sound / Dialog loaders: lists, atof

INI_PATH = "C:\\Games\\Beach Life\\BeachLife.ini"

VALUES = ["1", "1.25", "1.75", "1.5", "2", "auto", "junk", None]
SIZES = [(1366, 768), (1920, 1080), (2560, 1440)]


def base_ini(w, h, hud=None, extra_video=()):
    """A BeachLife.ini as the game writes it (the live one's layout)."""
    lines = ["[Beach Life Options]", "Version=1", "[Language]", "Language=0",
             "[Dialog]", "DialogCount=0", "[Video]", f"ResWidth={w}",
             f"ResHeight={h}", "NudgeScroll=1", "SeaEffects=1", "LightEffects=1",
             "Keyline=0", *extra_video]
    if hud is not None:
        lines.append(f"HudScale={hud}")
    lines += ["[Mouse]", "SystemCursor=1"]
    return ("\r\n".join(lines) + "\r\n").encode("latin-1")


# --------------------------------------------------------------------------
# the files

class IniFiles:
    """Files by path, with the kernel32 profile API's rules as the game uses
    them: sections and keys case-insensitive, values trimmed, a new key goes
    after the section's last line, a new section at the end."""

    def __init__(self):
        self.files = {}

    @staticmethod
    def _lines(raw):
        lines = re.split(r"\r\n|\n", raw.decode("latin-1"))
        if lines[-1] == "":
            lines.pop()
        return lines

    @staticmethod
    def _section(line):
        s = line.strip()
        return s[1:s.index("]")].strip().lower() if s.startswith("[") and "]" in s else None

    def get(self, path, section, key):
        if path not in self.files:
            return None
        cur = None
        for ln in self._lines(self.files[path]):
            sec = self._section(ln)
            if sec is not None:
                cur = sec
            elif cur == section.lower() and "=" in ln:
                k, v = ln.split("=", 1)
                if k.strip().lower() == key.lower():
                    v = v.strip()
                    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                        v = v[1:-1]
                    return v
        return None

    def put(self, path, section, key, value):
        lines = self._lines(self.files.get(path, b""))
        start = next((i for i, ln in enumerate(lines)
                      if self._section(ln) == section.lower()), None)
        if start is None:
            lines += [f"[{section}]", f"{key}={value}"]
        else:
            end = next((i for i in range(start + 1, len(lines))
                        if self._section(lines[i]) is not None), len(lines))
            hit = next((i for i in range(start + 1, end) if "=" in lines[i]
                        and lines[i].split("=", 1)[0].strip().lower() == key.lower()), None)
            if hit is not None:
                lines[hit] = f"{key}={value}"
            else:
                last = max([start] + [i for i in range(start + 1, end) if lines[i].strip()])
                lines.insert(last + 1, f"{key}={value}")
        self.files[path] = ("\r\n".join(lines) + "\r\n").encode("latin-1")


def cstr(e, va, limit=512):
    """A C string, read up to each 16-byte boundary at a time: a buffer near
    the top of the stack must not be read past the end of its mapping."""
    raw = b""
    while b"\0" not in raw and len(raw) < limit:
        raw += e.read(va + len(raw), 16 - (va + len(raw)) % 16)
    return raw[:raw.index(b"\0")].decode("latin-1")


def arg(e, i):
    return e.r32(e.reg("esp") + 4 + 4 * i) & 0xFFFFFFFF


def c_format(e, fmt, first):
    """msvcrt sprintf for the conversions the settings code uses."""
    out, at = [], first
    for lit, spec in re.findall(r"([^%]*)(%[-+ #0]*\d*(?:\.\d+)?[a-zA-Z%]|$)", fmt):
        out.append(lit)
        if not spec:
            continue
        conv = spec[-1]
        if conv == "%":
            out.append("%")
        elif conv in "di":
            out.append((spec[:-1] + "d") % e.r32(at))
            at += 4
        elif conv in "uxX":
            out.append((spec) % (e.r32(at) & 0xFFFFFFFF))
            at += 4
        elif conv == "s":
            out.append(cstr(e, e.r32(at) & 0xFFFFFFFF))
            at += 4
        elif conv in "fgeG":
            out.append(spec % struct.unpack("<d", e.read(at, 8))[0])
            at += 8
        else:
            raise AssertionError(f"sprintf: {spec!r} not modelled")
    return "".join(out)


class Game:
    """One run of the game's settings code over an in-memory INI."""

    def __init__(self, image, ini_bytes, path=INI_PATH):
        emu = pytest.importorskip("emu")
        e = self.e = emu.Emu(image)
        e.uc.mem_map(0, 0x1000)               # fs:[0]: the SEH frames (fs base 0)
        self.path = path
        self.ini = IniFiles()
        if ini_bytes is not None:
            self.ini.files[path] = ini_bytes
        self.gpps = []                        # (section, key, default, size, path)
        app = e.alloc(0x100)
        self.settings = s = e.alloc(0x100)
        p = e.alloc(0x100)
        e.write(p, path.encode("latin-1") + b"\0")
        e.w32(s + 4, p)                       # the INI's full path
        e.write(p + 0x80, b"DirectSound3D Software Emulation\0")
        e.w32(s + 0x10, p + 0x80)             # [Sound] 3DProvider (its loader is stubbed)
        node = e.alloc(12)                    # an empty list at +0x28
        e.w32(node, node)
        e.w32(node + 4, node)
        e.w32(s + 0x28, node)
        e.w32(app + 0x54, s)
        e.w32(APP_PTR, app)
        self.screen = e.alloc(0x100)
        e.import_hook(GPPS_IAT, self._gpps)
        e.import_hook(WPPS_IAT, self._wpps)
        e.import_hook(FOPEN_IAT, self._fopen)
        e.import_hook(FCLOSE_IAT, lambda e: e.set("eax", 0))
        e.import_hook(SPRINTF_IAT, self._sprintf)
        e.import_hook(ATOI_IAT, self._atoi)
        for va in SUB_LOADERS:                # thiscall, no arguments
            e.hook(va, lambda e: 0)

    # -- the imports
    def _gpps(self, e):
        sect, key, dflt, buf, size, name = (arg(e, i) for i in range(6))
        call = (cstr(e, sect), cstr(e, key), cstr(e, dflt), size, cstr(e, name))
        self.gpps.append(call)
        v = self.ini.get(call[4], call[0], call[1])
        value = (call[2].rstrip(" ") if v is None else v).encode("latin-1")[:size - 1]
        e.write(buf, value + b"\0")
        e.set("eax", len(value))
        return 6

    def _wpps(self, e):
        sect, key, value, name = (arg(e, i) for i in range(4))
        assert key and value, "deleting keys or sections is not modelled"
        self.ini.put(cstr(e, name), cstr(e, sect), cstr(e, key), cstr(e, value))
        e.set("eax", 1)
        return 4

    def _fopen(self, e):
        name, mode = cstr(e, arg(e, 0)), cstr(e, arg(e, 1))
        if mode.startswith("w"):
            self.ini.files[name] = b""        # "wt": created or truncated
        elif name not in self.ini.files:
            e.set("eax", 0)
            return 0
        e.set("eax", e.alloc(0x20))
        return 0

    def _sprintf(self, e):
        buf, fmt = arg(e, 0), cstr(e, arg(e, 1))
        text = c_format(e, fmt, e.reg("esp") + 12).encode("latin-1")
        e.write(buf, text + b"\0")
        e.set("eax", len(text))
        return 0

    def _atoi(self, e):
        m = re.match(r"\s*([-+]?\d+)", cstr(e, arg(e, 0)))
        e.set("eax", int(m.group(1)) if m else 0)
        return 0

    # -- the game's sequence
    def startup(self):
        self.e.call(LOAD_FROM, regs={"ebp": self.settings}, ret=LOAD_TO)

    def save(self):
        self.e.call(SAVE_FROM, ret=SAVE_TO)

    def shutdown(self):
        self.e.call(SHUTDOWN_FROM, regs={"edi": self.settings}, ret=SHUTDOWN_TO)

    def getter(self):
        eax = self.e.call(pb.HUD_GETTER_VA, ecx=self.screen) & 0xFFFFFFFF
        return cstr(self.e, eax)

    def file_value(self):
        return self.ini.get(self.path, "Video", "HudScale")

    def file(self):
        return self.ini.files.get(self.path)


def expected_name(w, h, value):
    tier = hud_tier.tier_for(w, h, value)
    return hud_tier.tier_script_name(STOCK, tier) if tier else STOCK


@pytest.fixture(scope="module")
def shipping(tmp_path_factory):
    if not have_game():
        pytest.skip("no development Beach Life install")
    return build(tmp_path_factory.mktemp("ship"))


@pytest.fixture(scope="module")
def hud(tmp_path_factory):
    if not have_game():
        pytest.skip("no development Beach Life install")
    return build(tmp_path_factory.mktemp("hud"), ["--hud-scale"])


# --------------------------------------------------------------------------
# the model of the files is the profile API's

def test_ini_files_model():
    m = IniFiles()
    m.files["p"] = base_ini(2560, 1440)
    assert m.get("p", "video", "RESWIDTH") == "2560"
    assert m.get("p", "Video", "HudScale") is None
    m.put("p", "Video", "HudScale", "1")
    assert m.get("p", "Video", "HudScale") == "1"
    assert b"Keyline=0\r\nHudScale=1\r\n[Mouse]" in m.files["p"]
    m.put("p", "Video", "hudscale", "1.75")
    assert m.files["p"].lower().count(b"hudscale=") == 1
    m.files["q"] = b""
    m.put("q", "A", "k", "v")
    m.put("q", "B", "k", "w")
    assert m.files["q"] == b"[A]\r\nk=v\r\n[B]\r\nk=w\r\n"


# --------------------------------------------------------------------------
# the sequence: startup load -> the 0x004E9AD7 save -> the getter -> shutdown

@needs_game
@pytest.mark.parametrize("w,h", SIZES)
@pytest.mark.parametrize("value", VALUES)
def test_the_sequence_keeps_hudscale(hud, value, w, h):
    """The test that would have caught Q1: the value in the INI at launch
    decides the tier, and both saves leave it in the file."""
    g = Game(hud, base_ini(w, h, value))
    g.startup()
    g.save()
    assert g.file_value() == value, "the 0x004E9AD7 save lost or changed HudScale"
    assert g.getter() == expected_name(w, h, value)
    assert g.e.r32(pb.HUD_TIER_STATE) == int(hud_tier.tier_for(w, h, value) or 0)
    g.save()                                  # an Options save, later
    assert g.file_value() == value
    g.shutdown()
    assert g.file_value() == value, "the shutdown save lost or changed HudScale"
    # and the next launch reads it again
    g2 = Game(hud, g.file())
    g2.startup()
    g2.save()
    assert g2.getter() == expected_name(w, h, value)


@needs_game
@pytest.mark.parametrize("value", VALUES)
def test_the_file_otherwise_is_the_stock_games(shipping, hud, value):
    """Every other byte both savers write is the shipping build's; HudScale
    comes back as the [Video] section's last key."""
    for which in ("save", "shutdown"):
        files = []
        for image in (shipping, hud):
            g = Game(image, base_ini(2560, 1440, value))
            g.startup()
            getattr(g, which)()
            files.append(g.file())
        stock, ours = files
        if value is None:
            assert ours == stock, which
        else:
            assert b"HudScale" not in stock          # the stock game drops it
            assert ours == stock.replace(b"[Mouse]",
                                         f"HudScale={value}\r\n[Mouse]".encode()), which


@needs_game
def test_no_hudscale_key_writes_the_shipping_bytes(shipping, hud):
    """Tier 0 and no key: the INI bytes both savers write equal the shipping
    build's, at every size, and the file never gains a HudScale line."""
    for w, h in SIZES:
        for which in ("save", "shutdown"):
            out = []
            for image in (shipping, hud):
                g = Game(image, base_ini(w, h))
                g.startup()
                getattr(g, which)()
                out.append(g.file())
            assert out[0] == out[1], (w, h, which)
            assert b"HudScale" not in out[1]


@needs_game
def test_hudscale_is_read_once_at_startup(hud):
    g = Game(hud, base_ini(2560, 1440, "1"))
    g.startup()
    reads = [c for c in g.gpps if c[1] == "HudScale"]
    assert reads == [("Video", "HudScale", pb.HUD_INI_ABSENT.decode("latin-1"),
                      pb.HUD_INI_BUF, INI_PATH)]
    g.save()
    for _ in range(5):
        g.getter()
    g.shutdown()
    assert len([c for c in g.gpps if c[1] == "HudScale"]) == 1


@needs_game
def test_an_edit_while_running_counts_from_the_next_launch(hud):
    """Read at launch: an INI edited while the game runs changes nothing
    now, and the game's next save writes the launch value back."""
    g = Game(hud, base_ini(2560, 1440, "1"))
    g.startup()
    g.ini.put(INI_PATH, "Video", "HudScale", "1.75")     # edited in a text editor
    g.save()
    assert g.getter() == expected_name(2560, 1440, "1")
    assert g.file_value() == "1"


@needs_game
@pytest.mark.parametrize("value,stored", [("", ""), ("1.750000", "1.75000"),
                                          (" 1 ", "1"), ("\"1.25\"", "1.25")])
def test_odd_values_round_trip_as_read(hud, value, stored):
    """The stored value is what GetPrivateProfileStringA returned into the
    8-byte buffer (7 characters and a NUL), and that is what goes back."""
    g = Game(hud, base_ini(2560, 1440, value))
    g.startup()
    g.save()
    assert g.file_value() == stored
    assert g.getter() == expected_name(2560, 1440, stored)
    assert g.e.read(pb.HUD_INI_VALUE, len(stored) + 1) == stored.encode() + b"\0"
    assert g.e.r32(pb.HUD_INI_STATE) == 2


@needs_game
def test_state_after_the_startup_load(hud):
    g = Game(hud, base_ini(2560, 1440))
    assert g.e.r32(pb.HUD_INI_STATE) == 0              # not read yet
    g.startup()
    assert g.e.r32(pb.HUD_INI_STATE) == 1              # read: absent
    assert g.e.read(pb.HUD_INI_VALUE, 8) == bytes(8)
    g = Game(hud, base_ini(2560, 1440, "1.25"))
    g.startup()
    assert g.e.r32(pb.HUD_INI_STATE) == 2              # read: present
    assert g.e.read(pb.HUD_INI_VALUE, 5) == b"1.25\0"


@needs_game
def test_no_ini_file_at_all(hud, shipping):
    """First run: no BeachLife.ini. HudScale is absent, auto applies, and
    the savers write the stock file."""
    out = []
    for image in (shipping, hud):
        g = Game(image, None)
        g.startup()
        g.save()
        out.append(g.file())
    assert out[0] == out[1]
    g = Game(hud, None)
    g.startup()
    g.e.w32(g.settings + 0x2C, 2560)
    g.e.w32(g.settings + 0x30, 1440)
    assert g.getter() == expected_name(2560, 1440, None)


@needs_game
def test_the_startup_load_keeps_its_result_and_registers(hud):
    """The load hook returns Settings::Load's result (al -> [settings+0]),
    and the constructor's callee-saved registers are untouched."""
    for ini, want in ((base_ini(2560, 1440, "1"), 1), (b"[Video]\r\nHudScale=1\r\n", 0)):
        g = Game(hud, ini)
        regs = {"ebp": g.settings, "ebx": 0x11111111, "esi": 0x22222222,
                "edi": 0x33333333}
        g.e.call(LOAD_FROM, regs=regs, ret=LOAD_TO)
        assert g.e.reg("eax") & 0xFF == want
        for r in ("ebx", "esi", "edi", "ebp"):
            assert g.e.reg(r) == regs[r], r
        assert g.e.read(pb.HUD_INI_VALUE, 2) == b"1\0"


# --------------------------------------------------------------------------
# the order, from the pristine code

def _rel_callers(image, target):
    out = []
    for op in (0xE8, 0xE9):
        for m in re.finditer(bytes([op]), image[0x1000:0xF3000]):
            o = m.start() + 0x1000
            if o + 0x400000 + 5 + struct.unpack_from("<i", image, o + 1)[0] == target:
                out.append((op, o + 0x400000))
    return sorted(out, key=lambda t: t[1])


@needs_game
def test_the_order_in_the_pristine_exe():
    """The facts the fix rests on (docs/reference/hud.md, "HUD scale tiers"):
    only the two savers open a file "wt"; they are reached from these sites
    only, every one through [[0x5BB02C]+0x54]; and that pointer is set from
    the settings constructor, whose last act is Settings::Load (0x004E651F),
    in the app constructor (0x004E2605), before any screen exists."""
    img = PRISTINE_EXE.read_bytes()
    wt = struct.pack("<I", 0x00573644)
    assert img[0x173644:0x173647] == b"wt\0"
    assert [m.start() + 0x400000 for m in re.finditer(re.escape(wt), img)] \
        == [0x004E6569, 0x004E676F]                 # in 0x004E6540, 0x004E6760
    assert _rel_callers(img, 0x004E6760) == [(0xE9, 0x004A1CA9), (0xE8, 0x004C2840),
                                             (0xE8, 0x004E9AD7)]
    assert _rel_callers(img, 0x004E6540) == [(0xE8, 0x004E2E67)]
    for va in (0x004E6760, 0x004E6540):             # no pointer to either
        assert struct.pack("<I", va) not in img
    # each saver call loads ecx from [[app]+0x54] (or edi = it, at shutdown)
    ctx = {0x004A1CA9: "8b0d2cb05b008b4954", 0x004C2840: "a12cb05b008b4854",
           0x004E9AD7: "8b152cb05b008b4a54", 0x004E2E67: "8b7e543bfb74108bcf"}
    for va, before in ctx.items():
        b = bytes.fromhex(before)
        assert img[va - 0x400000 - len(b):va - 0x400000] == b, hex(va)
    # [app+0x54] is written once, from the settings constructor's result
    assert _rel_callers(img, 0x004E6330) == [(0xE8, 0x004E2605)]
    assert img[0x004E260E - 0x400000:][:3] == bytes.fromhex("894654")
    assert _rel_callers(img, 0x004E2530) == [(0xE8, 0x004A09F1)]
    assert _rel_callers(img, 0x004E2E00) == [(0xE8, 0x004A0ADE)]
    assert 0x004A09F1 < 0x004A0ADE                  # WinMain: create ... destroy
    # Settings::Load is the constructor's last call
    assert _rel_callers(img, pb.SETTINGS_LOAD_VA) == [(0xE8, pb.SETTINGS_LOAD_SITE)]
    assert pb.SETTINGS_LOAD_SITE == 0x004E651F


# --------------------------------------------------------------------------
# the patch

@needs_game
def test_state_is_free_data_tail_space(shipping):
    """HUD_INI_VALUE / HUD_INI_STATE lie in .data's zero-filled tail, between
    the radar's name and HUD_TIER_STATE, and nothing else in the image refers
    to them."""
    data = bytearray(PRISTINE_EXE.read_bytes())
    tail_va, tail_len = pb.data_tail_padding(data)
    wide_end = pb.wide_state_va(data) + pb.ST_SIZE
    ranges = [(pb.RADAR_TIER_STATE, pb.RADAR_NAME_STATE + pb.RADAR_NAME_LEN),
              (pb.HUD_INI_VALUE, pb.HUD_INI_VALUE + pb.HUD_INI_BUF),
              (pb.HUD_INI_STATE, pb.HUD_INI_STATE + 4),
              (pb.HUD_TIER_STATE, pb.HUD_TIER_STATE + 4),
              (pb.HUD_OVERRIDE_STATE, pb.HUD_OVERRIDE_STATE + 4)]
    ranges.sort()
    for (a, b), (c, _) in zip(ranges, ranges[1:]):
        assert b <= c
    for a, b in ranges:
        assert wide_end <= a and b <= tail_va + tail_len
    assert pb.HUD_INI_VALUE % 4 == 0 and pb.HUD_INI_STATE % 4 == 0
    # past .data's raw data (to VA 0x00589000): the loader zero-fills it
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    o = next(pe + 24 + optsz + 40 * i for i in range(8)
             if data[pe + 24 + optsz + 40 * i:][:6] == b".data\0")
    rva, raw = struct.unpack_from("<4xII", data, o + 8)        # VirtualAddress, SizeOfRawData
    assert 0x400000 + rva + raw == 0x00589000 <= pb.HUD_INI_VALUE
    for img in (bytes(data), shipping):
        for va in range(pb.HUD_INI_VALUE, pb.HUD_INI_STATE + 4):
            assert struct.pack("<I", va) not in img, hex(va)


@needs_game
def test_only_the_new_stubs_refer_to_the_state(hud):
    """In the --hud-scale build every reference to 0x0060BFE0..0x0060BFEF is
    in the getter's slot or the .hudsc INI slot."""
    cave_off, _, _ = pb.text_tail_padding(bytearray(hud))
    sec_off, _, _ = pb.hud_section(bytearray(hud))
    ok = [(cave_off + pb.HUD_CODE_SLOT, cave_off + pb.HUD_CODE_END),
          (sec_off + pb.HUDSC_CONTROLS_END, sec_off + pb.HUDSC_INI_END)]
    seen = 0
    for va in range(pb.HUD_INI_VALUE, pb.HUD_INI_STATE + 4):
        for m in re.finditer(re.escape(struct.pack("<I", va)), hud):
            assert any(a <= m.start() and m.end() <= b for a, b in ok), hex(m.start())
            seen += 1
    assert seen == 9      # getter 2 (value, value+4), load 5, write-back 2


@needs_game
def test_the_sites_hold_pristine_bytes():
    img = PRISTINE_EXE.read_bytes()
    for va, orig in pb.HUD_INI_SITES:
        assert img[va - 0x400000:va - 0x400000 + len(orig)] == orig, hex(va)


@needs_game
def test_the_patched_sites_re_disassemble(shipping, hud):
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    sec_off, sec_va, _ = pb.hud_section(bytearray(hud))
    lo, hi = sec_va + pb.HUDSC_CONTROLS_END, sec_va + pb.HUDSC_INI_END

    def ins_at(img, va, n):
        return list(md.disasm(img[va - 0x400000:va - 0x400000 + n], va))

    # the load: a call into the slot, the constructor around it unchanged
    (call,) = ins_at(hud, pb.SETTINGS_LOAD_SITE, 5)
    assert call.mnemonic == "call" and lo <= int(call.op_str, 16) < hi
    # the save's epilogue: jmp + nops, ten bytes, nothing after it moved
    ins = ins_at(hud, pb.SAVE_TAIL_VA, 10)
    assert [i.mnemonic for i in ins] == ["jmp"] + ["nop"] * 5
    assert lo <= int(ins[0].op_str, 16) < hi
    # the destructor: one jmp in place of `push 0x4209c0`
    (jmp,) = ins_at(hud, pb.DTOR_SITE_VA, 5)
    assert jmp.mnemonic == "jmp" and lo <= int(jmp.op_str, 16) < hi
    # both functions still decode the same around the sites
    for va, n in ((0x004E6760, pb.SAVE_TAIL_VA - 0x004E6760),
                  (0x004E6540, pb.DTOR_SITE_VA - 0x004E6540),
                  (pb.DTOR_SITE_VA + 5, 0x30), (0x004E6500, 0x1F),
                  (pb.SETTINGS_LOAD_SITE + 5, 0x18)):
        assert [(i.address, i.bytes) for i in ins_at(hud, va, n)] == \
               [(i.address, i.bytes) for i in ins_at(shipping, va, n)], hex(va)

    # the stubs: every one decodes to a ret or a jmp back, inside the slot
    code = hud[sec_off + pb.HUDSC_CONTROLS_END:sec_off + pb.HUDSC_INI_END]
    body = list(md.disasm(code.rstrip(b"\0"), lo))
    assert sum(i.size for i in body) == len(code.rstrip(b"\0"))
    imports = {f"dword ptr [0x{v:x}]" for v in (GPPS_IAT, WPPS_IAT)}
    for i in body:
        if i.mnemonic == "call" and i.op_str.startswith("dword"):
            assert i.op_str in imports, i
        elif i.mnemonic.startswith("j") or i.mnemonic == "call":
            t = int(i.op_str, 16)
            assert lo <= t < hi or t in (pb.DTOR_RESUME_VA, pb.SETTINGS_LOAD_VA), i


@needs_game
def test_the_getter_no_longer_reads_the_ini(hud):
    """The getter decides from the stored value: no import call in it."""
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    cave_off, cave_va, _ = pb.text_tail_padding(bytearray(hud))
    stub = cave_va + pb.HUD_CODE_SLOT
    body = []
    for i in md.disasm(hud[cave_off + pb.HUD_CODE_SLOT:cave_off + pb.HUD_CODE_END], stub):
        body.append(i)
        if i.mnemonic == "ret":
            break
    assert not any(i.mnemonic == "call" for i in body)
    assert any(f"0x{pb.HUD_INI_VALUE:x}" in i.op_str for i in body)


@needs_game
def test_apply_twice_refuses(hud):
    with pytest.raises(ValueError):
        pb.apply_hud_ini(bytearray(hud))
