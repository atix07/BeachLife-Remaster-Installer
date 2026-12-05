"""probe_hud_state.py: the read-only Q1 probe (an ignored HudScale=).

There is no live game in a test, so the reading is exercised against a fake
memory image built from the same addresses, and the Windows plumbing
(process lookup, OpenProcess, ReadProcessMemory) against this Python process
itself."""
import os
import re
import struct
import sys
from pathlib import Path

import pytest

import patch_beachlife as pb
import probe_hud_state as P

APP, SETTINGS, DISPLAY, INI = 0x01000000, 0x01000100, 0x01000200, 0x01000300


class Image:
    """A sparse 32-bit address space: read(va, n) like ReadProcessMemory."""

    def __init__(self):
        self.mem = {}

    def put(self, va, data):
        for i, b in enumerate(data):
            self.mem[va + i] = b

    def u32(self, va, v):
        self.put(va, struct.pack("<I", v & 0xFFFFFFFF))

    def read(self, va, n):
        if va not in self.mem:
            raise OSError(299, f"nothing mapped at 0x{va:08X}")
        return bytes(self.mem.get(va + i, 0) for i in range(n))


def hud_state(m, tier=0, override=0, ini_state=0, ini_value=b"", hooked=True,
              patched=True):
    m.u32(pb.HUD_TIER_STATE, tier)
    m.u32(pb.HUD_OVERRIDE_STATE, override)
    m.u32(pb.HUD_INI_STATE, ini_state)
    m.put(pb.HUD_INI_VALUE, (ini_value + bytes(8))[:8])
    m.put(pb.HUD_GETTER_VA, b"\xe9\0\0\0\0" if patched else b"\xa1\0\0\0\0")
    m.put(pb.SETTINGS_LOAD_SITE,
          pb._call_bytes(pb.SETTINGS_LOAD_SITE, 0x00612C00 if hooked else pb.SETTINGS_LOAD_VA))


def game(tier=15, override=21, size=(1920, 1080), lang=0,
         path=b"C:\\Games\\Beach Life\\BeachLife.ini", patched=True, ini_state=2,
         ini_value=b"1.75", hooked=True):
    m = Image()
    hud_state(m, tier, override, ini_state, ini_value, hooked and patched, patched)
    m.u32(pb.HUD_APP_PTR, APP)
    m.u32(APP + 0x54, SETTINGS)
    m.u32(SETTINGS + 4, INI)
    m.u32(SETTINGS + 0x2C, size[0])
    m.u32(SETTINGS + 0x30, size[1])
    m.u32(SETTINGS + 0x3C, lang)
    m.put(INI, path + b"\0")
    m.u32(P.DISPLAY_PTR, DISPLAY)
    m.u32(DISPLAY + 4, size[0])
    m.u32(DISPLAY + 8, size[1])
    return m


def test_the_addresses_are_the_builds():
    """The probe reads the addresses the --hud-scale stubs write."""
    assert (pb.HUD_TIER_STATE, pb.HUD_OVERRIDE_STATE) == (0x0060BFF0, 0x0060BFF4)
    assert (pb.HUD_INI_VALUE, pb.HUD_INI_STATE) == (0x0060BFE0, 0x0060BFE8)
    assert pb.HUD_APP_PTR == 0x005BB02C and P.DISPLAY_PTR == 0x005A88B0


def test_read_state_decodes_the_game():
    st = P.read_state(game(lang=5).read)
    assert st["tier"] == 15 and st["override"] == 21 and st["getter_patched"]
    assert st["ini_state"] == 2 and st["ini_value"] == "1.75" and st["load_hooked"]
    assert st["size"] == (1920, 1080) and st["display_size"] == (1920, 1080)
    assert st["language"] == 5
    assert st["ini_ptr"] == INI
    assert st["ini_path"] == "C:\\Games\\Beach Life\\BeachLife.ini"


def test_a_long_path_is_read_in_pieces_up_to_its_nul():
    path = b"D:\\" + b"x" * 300 + b"\\BeachLife.ini"
    assert P.read_state(game(path=path).read)["ini_path"] == path.decode()


def test_before_the_settings_exist():
    m = Image()
    hud_state(m)
    m.u32(pb.HUD_APP_PTR, 0)
    m.u32(P.DISPLAY_PTR, 0)
    st = P.read_state(m.read)
    assert st["settings"] is None and st["size"] is None
    lines = P.report(st)
    assert any("not created yet" in ln for ln in lines)
    assert any("not matched yet" in ln for ln in lines)


@pytest.mark.parametrize("override,text", [
    (0, "not matched yet"), (1, "cap 0, from HudScale=1"), (16, "cap 15"),
    (21, "cap 20"), (100, "cap 99, from auto"), (7, "not a value")])
def test_report_names_the_override(override, text):
    st = P.read_state(game(override=override).read)
    line = next(ln for ln in P.report(st) if ln.startswith("HUD_OVERRIDE_STATE"))
    assert "0x0060BFF4" in line and text in line


def test_report_the_q1_case_on_an_exe_without_the_load_hook():
    """The crash run's exe: HudScale=1 in the INI at launch, gone after the
    in-game setup's save, and the 1.75x HUD at 2560."""
    st = P.read_state(game(tier=20, override=100, size=(2560, 1440), ini_state=0,
                           ini_value=b"", hooked=False).read)
    text = "\n".join(P.report(st, ini_value=P.ABSENT, ini_exists=True))
    assert "HUD_TIER_STATE     0x0060BFF0 = 20 (1.75x)" in text
    assert "screen 2560x1440" in text
    assert "HUD_INI_STATE      0x0060BFE8 = 0: not read" in text
    assert "startup load 0x004E651F: STOCK" in text
    assert "absent -> auto" in text


def test_report_shows_the_launch_value():
    st = P.read_state(game(tier=0, override=1, size=(2560, 1440), ini_value=b"1").read)
    text = "\n".join(P.report(st, ini_value="1", ini_exists=True))
    assert "HUD_INI_STATE      0x0060BFE8 = 2: present at launch" in text
    assert "HUD_INI_VALUE      0x0060BFE0 = '1' -> cap 0" in text


def test_report_a_consistent_run_has_no_notes():
    st = P.read_state(game(tier=0, override=1, size=(2560, 1440), ini_value=b"1").read)
    lines = P.report(st, ini_value="1", ini_exists=True)
    assert not [ln for ln in lines if "NOTE" in ln]
    assert "size tier 20, cap 0 -> tier 0" in "\n".join(lines)
    st = P.read_state(game(tier=20, override=100, size=(2560, 1440), ini_state=1,
                           ini_value=b"").read)
    lines = P.report(st, ini_value=P.ABSENT, ini_exists=True)
    assert not [ln for ln in lines if "NOTE" in ln]


def test_report_before_the_first_hud_load_uses_the_launch_value():
    st = P.read_state(game(tier=0, override=0, size=(2560, 1440), ini_value=b"1.25").read)
    assert "size tier 20, cap 15 -> tier 15" in "\n".join(P.report(st))


@pytest.mark.parametrize("state,launch,now", [(2, b"1", "1.75"), (2, b"1", P.ABSENT),
                                              (1, b"", "1")])
def test_report_an_ini_edited_after_launch(state, launch, now):
    """The INI is read at launch; a later edit counts from the next start,
    and the game's next save writes the launch value back over it."""
    st = P.read_state(game(tier=0 if launch else 20, override=1 if launch else 100,
                           size=(2560, 1440),
                           ini_state=state, ini_value=launch).read)
    note = [ln for ln in P.report(st, ini_value=now, ini_exists=True) if "NOTE" in ln]
    assert len(note) == 1
    assert "read once, at launch" in note[0] and "writes the launch value back" in note[0]


def test_report_a_stored_cap_that_is_not_the_launch_values():
    st = P.read_state(game(tier=20, override=100, size=(2560, 1440), ini_value=b"1").read)
    lines = P.report(st, ini_value="1", ini_exists=True)
    assert any("bug to chase" in ln for ln in lines)


def test_report_flags_a_stock_exe_and_a_missing_ini():
    st = P.read_state(game(patched=False).read)
    lines = P.report(st, ini_value=P.ABSENT, ini_exists=False)
    assert any("STOCK" in ln for ln in lines)
    assert any("does not exist" in ln for ln in lines)


ENV = {"LOCALAPPDATA": "C:\\Users\\p\\AppData\\Local",
       "ProgramFiles": "C:\\Program Files",
       "ProgramFiles(x86)": "C:\\Program Files (x86)",
       "SystemRoot": "C:\\WINDOWS", "ProgramData": "C:\\ProgramData"}


@pytest.mark.skipif(os.name != "nt", reason="Windows paths")
@pytest.mark.parametrize("path,virtual", [
    ("C:\\Program Files (x86)\\Eidos\\Beach Life\\BeachLife.ini",
     "C:\\Users\\p\\AppData\\Local\\VirtualStore\\Program Files (x86)\\Eidos"
     "\\Beach Life\\BeachLife.ini"),
    ("c:\\program files\\Beach Life\\BeachLife.ini",
     "C:\\Users\\p\\AppData\\Local\\VirtualStore\\program files\\Beach Life"
     "\\BeachLife.ini"),
    ("E:\\Games\\Beach Life\\BeachLife.ini", None),
    ("C:\\Program Files Extra\\BeachLife.ini", None),
])
def test_virtual_store_path(path, virtual):
    """N2: under Program Files an unelevated legacy game uses its
    VirtualStore copy; elsewhere there is none."""
    assert P.virtual_store_path(path, ENV) == virtual


@pytest.mark.skipif(os.name != "nt", reason="Windows paths")
def test_the_ini_the_game_reads_is_the_virtualstore_copy_when_there_is_one():
    path = "C:\\Program Files\\Beach Life\\BeachLife.ini"
    vs = P.virtual_store_path(path, ENV)
    assert P.ini_the_game_reads(path, lambda p: p == vs, ENV) == (vs, vs)
    assert P.ini_the_game_reads(path, lambda p: False, ENV) == (path, vs)
    other = "E:\\Games\\Beach Life\\BeachLife.ini"
    assert P.ini_the_game_reads(other, lambda p: True, ENV) == (other, None)
    st = P.read_state(game(path=path.encode()).read)
    text = "\n".join(P.report(st, ini_value="1.75", ini_exists=True, used=vs, virtual=vs))
    assert "the game reads THIS one" in text and vs in text


@pytest.mark.parametrize("value,cap", [("1", 0), ("1.25", 15), ("1.75", 20), ("1.5", 15),
                                       ("2", 20), ("auto", 99), ("1.250", 99), ("", 99)])
def test_cap_for_matches_the_getter(value, cap):
    assert P.cap_for(value) == cap


def test_parse_args():
    a = P.parse_args([])
    assert a.pid is None and a.name == "BeachLife.exe"
    a = P.parse_args(["--pid", "1234", "--name", "Other.exe"])
    assert a.pid == 1234 and a.name == "Other.exe"
    with pytest.raises(SystemExit):
        P.parse_args(["--pid", "x"])


def test_it_never_writes_to_the_process():
    """Read-only by construction: no API that writes, allocates, injects or
    suspends, and an access mask of VM_READ | QUERY_LIMITED_INFORMATION."""
    src = Path(P.__file__).read_text(encoding="utf-8")
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    for api in ("WriteProcessMemory", "VirtualAllocEx", "CreateRemoteThread",
                "SuspendThread", "DebugActiveProcess", "VirtualProtectEx"):
        assert api not in code
    assert P.ACCESS == 0x0010 | 0x1000


windows = pytest.mark.skipif(os.name != "nt", reason="Windows only")


@windows
def test_find_pids_finds_this_process():
    assert os.getpid() in P.find_pids(os.path.basename(sys.executable))


@windows
def test_process_reads_this_process():
    import ctypes
    buf = ctypes.create_string_buffer(b"probe me\0")
    with P.Process(os.getpid()) as p:
        assert p.read(ctypes.addressof(buf), 8) == b"probe me"
        assert P.read_cstr(p.read, ctypes.addressof(buf)) == b"probe me"


@windows
def test_main_without_the_game_says_so(capsys):
    assert P.main(["--name", "NoSuchGame-xyz.exe"]) == 1
    assert "is not running" in capsys.readouterr().out


@windows
def test_ini_hudscale_reads_like_the_load_hook(tmp_path):
    ini = tmp_path / "BeachLife.ini"
    ini.write_bytes(b"[Video]\r\nResWidth=2560\r\nHudScale=1.25\r\n")
    assert P.ini_hudscale(str(ini)) == "1.25"
    ini.write_bytes(b"[Video]\r\nHudScale=1.750000\r\n")
    assert P.ini_hudscale(str(ini)) == "1.75000"         # 8-byte buffer: 7 + NUL
    ini.write_bytes(b"[Video]\r\nHudScale=\r\n")
    assert P.ini_hudscale(str(ini)) == ""                # present, empty
    ini.write_bytes(b"[Video]\r\nResWidth=2560\r\n")
    assert P.ini_hudscale(str(ini)) == P.ABSENT
    assert P.ini_hudscale(str(tmp_path / "missing.ini")) == P.ABSENT
