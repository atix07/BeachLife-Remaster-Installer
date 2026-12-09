"""The committed BeachLifeRender.dll: current with its sources, and shaped as
the game expects. Needs no compiler."""
import shutil
import subprocess
import sys

import pefile
import pytest

from paths import ROOT

TOOL = ROOT / "tools" / "build_render_dll.py"
DLL = ROOT / "assets" / "render" / "BeachLifeRender.dll"


def test_committed_dll_is_current():
    r = subprocess.run([sys.executable, str(TOOL), "--check"], cwd=ROOT,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_dll_exports_and_imports():
    pe = pefile.PE(str(DLL))
    assert pe.FILE_HEADER.Machine == 0x14C
    assert pe.FILE_HEADER.Characteristics & 0x2000          # a DLL
    assert pe.OPTIONAL_HEADER.Magic == 0x10B                # PE32
    exports = {e.name.decode() for e in pe.DIRECTORY_ENTRY_EXPORT.symbols}
    assert exports == {"blr_init", "blr_bg_copy", "blr_convert", "blr_bg_flush",
                       "blr_bg1_copy", "blr_convert0", "blr_haze", "blr_haze0",
                       "blr_light_stamp2", "blr_light_stamp01",
                       "blr_light_end_frame", "blr_light_sync", "blr_light_stats",
                       "blr_bg_dirty", "blr_bg_unmap", "blr_bg_cache_stats",
                       "blr_bg_cache_ctl", "blr_sprite2", "blr_convertu",
                       "blr_convert0u", "blr_sprite01", "blr_sprite01k"}
    imports = {d.dll.decode().lower() for d in pe.DIRECTORY_ENTRY_IMPORT}
    assert imports == {"kernel32.dll", "api-ms-win-core-synch-l1-2-0.dll"}
    dc = pe.OPTIONAL_HEADER.DllCharacteristics
    assert dc & 0x40 and dc & 0x100                         # ASLR, NX


# The DATA exports and their sizes in bytes: blr_light_stats, the night
# counters probe_light_stats.py reads (four dwords: queued, sync flushes,
# final applied, late applied); blr_bg_cache_stats, the background cache's
# counters (bgcache.h BlrBgcStats: twelve dwords and thirteen site counts);
# blr_bg_cache_ctl, the cache's switch a tool writes (one dword).
DATA_EXPORTS = {"blr_light_stats": 16, "blr_bg_cache_stats": 4 * (12 + 13),
                "blr_bg_cache_ctl": 4}


def test_light_stats_is_a_data_export():
    """The DATA exports are in a writable, non-executable section with room
    for their whole size; every other export is code."""
    pe = pefile.PE(str(DLL))
    by_name = {e.name.decode(): e.address for e in pe.DIRECTORY_ENTRY_EXPORT.symbols}
    assert set(DATA_EXPORTS) <= set(by_name)

    def section(rva):
        for s in pe.sections:
            if s.VirtualAddress <= rva < s.VirtualAddress + s.Misc_VirtualSize:
                return s
        return None
    for name, rva in by_name.items():
        s = section(rva)
        assert s is not None, name
        execute = bool(s.Characteristics & 0x20000000)
        if name in DATA_EXPORTS:
            assert not execute and s.Characteristics & 0x80000000, name  # RW data
            assert rva + DATA_EXPORTS[name] <= s.VirtualAddress + s.Misc_VirtualSize
        else:
            assert execute, name


def test_build_flags_are_part_of_the_hash(monkeypatch):
    """BUILD.json's sources_sha256 covers the DLL's compiler and linker
    switches: changing one reads as stale."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_render_dll", TOOL)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    before = tool.sources_sha256()
    monkeypatch.setattr(tool, "DLL_CL_FLAGS", tool.DLL_CL_FLAGS + ("/GS-",))
    assert tool.sources_sha256() != before
    monkeypatch.undo()
    monkeypatch.setattr(tool, "DLL_LINK_FLAGS", tool.DLL_LINK_FLAGS[:-1])
    assert tool.sources_sha256() != before


def _load_tool():
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_render_dll", TOOL)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


def test_check_covers_the_loader(tmp_path, monkeypatch):
    """check() also holds assets/loader/ijl15.dll to LOADER.json: it fails
    when a file of native/loader changes, or one of the loader's switches."""
    tool = _load_tool()
    copy = tmp_path / "loader"
    shutil.copytree(tool.LOADER_NATIVE, copy)
    monkeypatch.setattr(tool, "LOADER_NATIVE", copy)
    assert tool.check() == 0
    src = copy / "loader.c"
    src.write_bytes(src.read_bytes() + b"\n/* changed */\n")
    assert tool.check() == 1
    monkeypatch.undo()
    assert tool.check() == 0
    monkeypatch.setattr(tool, "LOADER_CL_FLAGS", tool.LOADER_CL_FLAGS + ("/Od",))
    assert tool.check() == 1


def test_check_fails_on_a_changed_loader_dll(tmp_path, monkeypatch):
    tool = _load_tool()
    assets = tmp_path / "loader"
    shutil.copytree(tool.LOADER_ASSETS, assets)
    monkeypatch.setattr(tool, "LOADER_ASSETS", assets)
    monkeypatch.setattr(tool, "LOADER_JSON", assets / "LOADER.json")
    assert tool.check() == 0
    dll = assets / "ijl15.dll"
    dll.write_bytes(dll.read_bytes() + b"\0")
    assert tool.check() == 1


def test_an_observe_build_into_the_assets_is_refused(monkeypatch):
    """The observe build (exports without the status test) never goes into
    assets/loader: build_loader refuses before any compiler runs."""
    tool = _load_tool()

    def no_compiler(*args, **kwargs):
        raise AssertionError("the compiler ran")
    monkeypatch.setattr(tool, "_vc", no_compiler)
    with pytest.raises(ValueError):
        tool.build_loader(tool.LOADER_ASSETS, observe=True)
    with pytest.raises(ValueError):
        tool.build_loader(tool.LOADER_ASSETS / "." , observe=True)
    # nor does the test build whose hook cannot be armed
    with pytest.raises(ValueError):
        tool.build_loader(tool.LOADER_ASSETS, unhookable=True)


def test_check_help_names_both_asset_folders(capsys):
    tool = _load_tool()
    with pytest.raises(SystemExit):
        tool.main(["--help"])
    out = " ".join(capsys.readouterr().out.split())
    check = out[out.index("--check exit"):]        # the option's help, not the usage
    check = check[:check.index(" --", 1)]          # up to the next option
    assert "assets/render" in check and "assets/loader" in check, check


def test_dll_has_no_mmx_code():
    """The haze and zoom-0 thunks resume past the original loops' `emms`, so
    the DLL must never leave the FPU in MMX state: no instruction in its code
    (ours and the static CRT's) names an MMX register or is emms / femms. A
    linear sweep of every executable section, skipping a byte past anything
    undecodable (a false MMX hit would fail loudly, not pass)."""
    import re
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    pe = pefile.PE(str(DLL))
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    mmx, swept = [], 0
    for s in pe.sections:
        if not s.Characteristics & 0x20000000:
            continue
        data = s.get_data()[:s.Misc_VirtualSize]
        va = pe.OPTIONAL_HEADER.ImageBase + s.VirtualAddress
        off = 0
        while off < len(data):
            for ins in md.disasm(data[off:], va + off):
                swept += 1
                if (ins.mnemonic in ("emms", "femms") or
                        re.search(r"\bmm[0-7]\b", ins.op_str)):
                    mmx.append(f"{ins.address:#x} {ins.mnemonic} {ins.op_str}")
                off = ins.address + ins.size - va
            if off < len(data):
                off += 1
    assert swept > 1000
    assert mmx == []


def test_a_failed_build_leaves_no_work_folder(tmp_path, monkeypatch):
    """build_dll removes its _build folder even when the compiler fails."""
    sys.path.insert(0, str(ROOT / "tools"))
    import build_render_dll as brd

    def failing_cl(arch, workdir, cl_args):
        workdir.mkdir(parents=True, exist_ok=True)
        (workdir / "half.obj").write_bytes(b"x")
        raise RuntimeError("cl failed (2)")
    monkeypatch.setattr(brd, "_msvc", failing_cl)
    with pytest.raises(RuntimeError):
        brd.build_dll(tmp_path)
    assert not (tmp_path / "_build").exists()
