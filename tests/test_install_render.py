"""The installer's multi-core renderer: option, files, DDrawCompat setting.

`Options.multicore` (on by default) installs BeachLifeRender.dll and its INI
and adds `CpuAffinity = app` to the DDrawCompat INI; off is exactly the
single-core setup the remaster shipped before. The patcher flag
`--fast-render` is always passed: the exe's stub works with the DLL missing.
"""
import json
import shutil
import sys
from pathlib import Path

import pytest

from installer import backup, cli, steps

from paths import ROOT
from test_runner import add_fonts

RENDER_ASSETS = ROOT / "assets" / "render"
INI = "BeachLifeRender.ini"
DLL = "BeachLifeRender.dll"


def quiet(_msg):
    pass


def make_payload(tmp_path):
    payload = tmp_path / "payload"
    for sub in ("scripts", "screens", "islands", "config", "wrapper", "ble"):
        (payload / sub).mkdir(parents=True)
    shutil.copytree(RENDER_ASSETS, payload / "render")
    (payload / "config" / "DDrawCompat-BeachLife.ini").write_bytes(
        (ROOT / "assets" / "config" / "DDrawCompat-BeachLife.ini").read_bytes())
    (payload / "config" / "BeachLife.ini").write_bytes(
        b"[Video]\r\nResWidth=1\r\nResHeight=1\r\n[Language]\r\nLanguage=0\r\n")
    (payload / "wrapper" / "ddraw.dll").write_bytes(b"wrapper")
    (payload / "ble" / "MainMenu.ble.diff").write_text("")
    add_fonts(payload)
    return payload


def plan_for(tmp_path, **opts):
    game = tmp_path / "game"
    game.mkdir(exist_ok=True)
    payload = make_payload(tmp_path) if not (tmp_path / "payload").exists() \
        else tmp_path / "payload"
    return game, payload, steps.build(game, payload, steps.Options(**opts))


def renderer_step(plan):
    found = [s for s in plan if "multi-core renderer" in s.label]
    assert len(found) == 1
    return found[0]


@pytest.mark.parametrize("multicore", [True, False])
def test_plan_patches_with_fast_render(tmp_path, multicore, monkeypatch):
    import installer.runner as runner_mod
    recorded = []
    monkeypatch.setattr(runner_mod, "run_tool",
                        lambda s, argv, *a, **k: recorded.append((s, argv)))
    _, _, plan = plan_for(tmp_path, multicore=multicore)
    plan[0].run()
    script, argv = recorded[0]
    assert script == "patch_beachlife.py"
    assert "--fast-render" in argv


def test_the_step_alone_copies_the_dll_and_keeps_an_existing_ini(tmp_path):
    """The step on its own never overwrites an INI already in the folder. A
    full reinstall restores the backup first, which removes the INI, so there
    the step writes the default again."""
    game, _, plan = plan_for(tmp_path, multicore=True)
    step = renderer_step(plan)
    step.run()
    assert (game / DLL).read_bytes() == (RENDER_ASSETS / DLL).read_bytes()
    assert (game / INI).read_bytes() == (RENDER_ASSETS / INI).read_bytes()

    (game / INI).write_bytes(b"[Render]\r\nThreads=off\r\n")
    (game / DLL).write_bytes(b"stale")
    step.run()
    assert (game / INI).read_bytes() == b"[Render]\r\nThreads=off\r\n"
    assert (game / DLL).read_bytes() == (RENDER_ASSETS / DLL).read_bytes()


def test_multicore_off_installs_no_renderer(tmp_path):
    game, _, plan = plan_for(tmp_path, multicore=False)
    assert not [s for s in plan if "multi-core renderer" in s.label]
    assert not (game / DLL).exists() and not (game / INI).exists()


def lines_of(path):
    return Path(path).read_bytes().decode("latin-1").splitlines()


def live(lines, key="CpuAffinity"):
    return [l for l in lines if l.lstrip().startswith(key)]


def test_cpu_affinity_follows_the_option(tmp_path):
    ini = tmp_path / "d.ini"
    shutil.copy2(ROOT / "assets" / "config" / "DDrawCompat-BeachLife.ini", ini)
    comments = [l for l in lines_of(ini) if l.lstrip().startswith("#")]

    steps.set_cpu_affinity(ini, True)
    assert live(lines_of(ini)) == ["CpuAffinity = app"]
    steps.set_cpu_affinity(ini, True)
    assert live(lines_of(ini)) == ["CpuAffinity = app"]
    assert [l for l in lines_of(ini) if l.lstrip().startswith("#")] == comments

    steps.set_cpu_affinity(ini, False)
    assert live(lines_of(ini)) == []
    assert [l for l in lines_of(ini) if l.lstrip().startswith("#")] == comments
    steps.set_cpu_affinity(ini, False)
    assert live(lines_of(ini)) == []


def test_cpu_affinity_keeps_crlf_and_other_lines(tmp_path):
    ini = tmp_path / "d.ini"
    ini.write_bytes(b"# c\r\nDisplayFilter = bicubic\r\nCpuAffinity = 1\r\n")
    steps.set_cpu_affinity(ini, True)
    assert ini.read_bytes() == \
        b"# c\r\nDisplayFilter = bicubic\r\nCpuAffinity = app\r\n"
    steps.set_cpu_affinity(ini, False)
    assert ini.read_bytes() == b"# c\r\nDisplayFilter = bicubic\r\n"


def test_cpu_affinity_matches_the_key_exactly(tmp_path):
    ini = tmp_path / "d.ini"
    ini.write_bytes(b"CpuAffinityRotation = true\r\nCpuAffinity=1\r\n"
                    b"  CpuAffinity  = 3\r\n")
    steps.set_cpu_affinity(ini, True)
    assert ini.read_bytes() == \
        b"CpuAffinityRotation = true\r\nCpuAffinity = app\r\n"
    steps.set_cpu_affinity(ini, False)
    assert ini.read_bytes() == b"CpuAffinityRotation = true\r\n"
    steps.set_cpu_affinity(ini, True)
    assert ini.read_bytes() == \
        b"CpuAffinityRotation = true\r\nCpuAffinity = app\r\n"


def test_shipped_ddrawcompat_ini_leaves_affinity_unset():
    lines = lines_of(ROOT / "assets" / "config" / "DDrawCompat-BeachLife.ini")
    assert live(lines) == []
    comments = "\n".join(l for l in lines if l.lstrip().startswith("#"))
    assert "CpuAffinity = app" in comments
    assert "multi-core" in comments.lower()


def test_config_writer_applies_the_option(tmp_path):
    for multicore in (True, False):
        sub = tmp_path / str(multicore)
        sub.mkdir()
        game, _, plan = plan_for(sub, multicore=multicore)
        [s for s in plan if s.label == "Writing the configuration"][0].run()
        found = live(lines_of(game / "DDrawCompat-BeachLife.ini"))
        assert found == (["CpuAffinity = app"] if multicore else [])


def test_uninstall_removes_the_renderer(tmp_path):
    game = tmp_path / "game"
    for sub in ("Screens", "Fonts", "Sprites", "Script/GUI"):
        (game / "Data" / sub).mkdir(parents=True)
    (game / "BeachLife.exe").write_bytes(b"exe")
    (game / "BeachLife.ini").write_bytes(b"ini")
    (game / "Data" / "Sprites" / "BLSprite.hdr").write_bytes(b"hdr")
    backup.create(game, log=quiet)
    _, _, plan = plan_for(tmp_path, multicore=True)
    renderer_step(plan).run()
    assert (game / DLL).exists() and (game / INI).exists()
    backup.restore(game, log=quiet)
    assert not (game / DLL).exists() and not (game / INI).exists()


def v12_game(tmp_path):
    """A game installed by the released v1.2: its backup index was written
    before the renderer's two names were in BACKED_UP, so it lists them in
    neither `present` nor `absent`."""
    game = tmp_path / "game"
    for sub in ("Screens", "Fonts", "Sprites", "Script/GUI"):
        (game / "Data" / sub).mkdir(parents=True)
    (game / "BeachLife.exe").write_bytes(b"exe")
    (game / "BeachLife-backup.exe").write_bytes(b"pristine")
    (game / "BeachLife.ini").write_bytes(b"ini")
    (game / "Data" / "Sprites" / "BLSprite.hdr").write_bytes(b"hdr")
    backup.create(game, log=quiet)
    index_file = backup.backup_root(game) / backup.INDEX_NAME
    index = json.loads(index_file.read_text(encoding="utf-8"))
    for key in ("present", "absent"):
        index[key] = [r for r in index[key] if r not in (DLL, INI)]
    index_file.write_text(json.dumps(index, indent=2), encoding="utf-8")
    return game


def reinstall(tmp_path, game, multicore):
    """What runner.install does around the steps that matter here: restore
    from the existing backup first, then the plan's renderer steps."""
    backup.restore(game, log=quiet)
    _, _, plan = plan_for(tmp_path, multicore=multicore)
    for step in plan:
        if "renderer" in step.label:
            step.run()


def test_restore_removes_the_renderer_a_v12_index_does_not_list(tmp_path):
    game = v12_game(tmp_path)
    (game / DLL).write_bytes(b"dll")
    (game / INI).write_bytes(b"ini")
    backup.restore(game, log=quiet)
    assert not (game / DLL).exists() and not (game / INI).exists()
    index = json.loads((backup.backup_root(game) / backup.INDEX_NAME)
                       .read_text(encoding="utf-8"))
    assert DLL in index["absent"] and INI in index["absent"]
    assert DLL not in index["present"] and INI not in index["present"]


def test_upgrade_over_v12_on_then_off_then_uninstall(tmp_path):
    game = v12_game(tmp_path)
    (game / "BeachLife.ini").write_bytes(b"installed ini")

    reinstall(tmp_path, game, multicore=True)
    assert (game / DLL).read_bytes() == (RENDER_ASSETS / DLL).read_bytes()
    assert (game / INI).is_file()

    reinstall(tmp_path, game, multicore=False)
    assert not (game / DLL).exists() and not (game / INI).exists()

    reinstall(tmp_path, game, multicore=True)
    assert (game / DLL).exists()
    backup.restore(game, log=quiet)                    # UNINSTALL MOD
    assert not (game / DLL).exists() and not (game / INI).exists()
    assert (game / "BeachLife.ini").read_bytes() == b"ini"
    assert (game / "BeachLife.exe").read_bytes() == b"pristine"
    assert (game / "Data" / "Sprites" / "BLSprite.hdr").read_bytes() == b"hdr"
    assert (game / "BeachLife-backup.exe").read_bytes() == b"pristine"


def test_multicore_off_removes_a_leftover_renderer(tmp_path):
    game, _, plan = plan_for(tmp_path, multicore=False)
    removal = [s for s in plan if "renderer" in s.label]
    assert len(removal) == 1
    removal[0].run()                                   # nothing there: fine
    (game / DLL).write_bytes(b"old dll")
    (game / INI).write_bytes(b"old ini")
    (game / "BeachLife.ini").write_bytes(b"keep")
    removal[0].run()
    assert not (game / DLL).exists() and not (game / INI).exists()
    assert (game / "BeachLife.ini").read_bytes() == b"keep"


def test_multicore_on_has_no_removal_step(tmp_path):
    _, _, plan = plan_for(tmp_path, multicore=True)
    assert [s.label for s in plan if "renderer" in s.label] == \
        ["Installing the multi-core renderer"]


def test_cli_no_multicore():
    ns = cli.build_parser().parse_args(["--game-dir", "X", "--no-multicore"])
    assert ns.no_multicore is True
    ns = cli.build_parser().parse_args(["--game-dir", "X"])
    assert ns.no_multicore is False


def test_cli_maps_the_flag_to_options(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli.runner, "install",
                        lambda g, p, o, log, prog: seen.setdefault("o", o) and True)
    payload = tmp_path / "p"
    payload.mkdir()
    cli.main(["--game-dir", str(tmp_path), "--payload-dir", str(payload),
              "--quiet", "--no-multicore"])
    assert seen["o"].multicore is False
    seen.clear()
    cli.main(["--game-dir", str(tmp_path), "--payload-dir", str(payload),
              "--quiet"])
    assert seen["o"].multicore is True


def test_the_refresh_normalises_the_shipped_ini(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "tools"))
    import build_payload as bp
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    game = tmp_path / "game"
    (game / "Data" / "Screens").mkdir(parents=True)
    (game / "modding" / "screens_1080p_final").mkdir(parents=True)
    for n in bp.ISLAND_ART:
        (game / "modding" / "screens_1080p_final" / n).write_bytes(b"x")
    (game / "DDrawCompat-BeachLife.ini").write_bytes(
        b"# c\nCpuAffinity = app\nDisplayFilter = bicubic\n")
    monkeypatch.setattr(bp, "CONFIG_SRC", str(cfg))
    monkeypatch.setattr(bp, "SCREEN_SRC", str(tmp_path / "s"))
    monkeypatch.setattr(bp, "ISLAND_SRC", str(tmp_path / "i"))
    monkeypatch.setattr(bp, "WRAPPER_DLL", str(tmp_path / "w.dll"))
    (tmp_path / "i").mkdir()
    bp.refresh_assets(str(game))
    assert live(lines_of(cfg / "DDrawCompat-BeachLife.ini")) == []
    assert b"DisplayFilter = bicubic" in \
        (cfg / "DDrawCompat-BeachLife.ini").read_bytes()
    # the dev game root's own file is not touched
    assert b"CpuAffinity = app" in \
        (game / "DDrawCompat-BeachLife.ini").read_bytes()


def test_payload_refuses_a_stale_dll(tmp_path, monkeypatch):
    """build_payload exits non-zero when BUILD.json no longer matches."""
    sys.path.insert(0, str(ROOT / "tools"))
    import build_payload as bp
    import build_render_dll as brd
    stale = tmp_path / "render"
    shutil.copytree(RENDER_ASSETS, stale)
    rec = json.loads((stale / "BUILD.json").read_text())
    rec["sources_sha256"] = "0" * 64
    (stale / "BUILD.json").write_text(json.dumps(rec))
    monkeypatch.setattr(brd, "ASSETS", stale)
    monkeypatch.setattr(brd, "BUILD_JSON", stale / "BUILD.json")
    with pytest.raises(SystemExit) as exc:
        bp.require_fresh_render()
    assert exc.value.code not in (0, None)


def fake_exe(path, sections):
    """A PE header with just enough in it to list `sections` by name."""
    import struct
    e_lfanew, opt_size = 0x80, 0xE0
    head = bytearray(e_lfanew + 4 + 20 + opt_size + 40 * len(sections))
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, e_lfanew)
    head[e_lfanew:e_lfanew + 4] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", head, e_lfanew + 4, 0x14C, len(sections),
                     0, 0, 0, opt_size, 0x102)
    table = e_lfanew + 4 + 20 + opt_size
    for i, name in enumerate(sections):
        at = table + 40 * i
        head[at:at + 8] = name.encode().ljust(8, b"\0")
    Path(path).write_bytes(bytes(head))


STOCK = [".text", ".rdata", ".data", ".rsrc"]


@pytest.mark.parametrize("sections, dll, want", [
    (STOCK, False, True),                              # stock game
    (STOCK + [".wzoom", ".hudsc"], False, True),       # a v1.2 install
    (STOCK + [".wzoom", ".hudsc", ".fastr"], True, True),   # installed, on
    (STOCK + [".wzoom", ".hudsc", ".fastr"], False, False),  # installed, off
])
def test_multicore_preselection(tmp_path, sections, dll, want):
    fake_exe(tmp_path / "BeachLife.exe", sections)
    if dll:
        (tmp_path / DLL).write_bytes(b"dll")
    assert steps.read_multicore(tmp_path) is want


def test_multicore_preselection_without_a_readable_exe(tmp_path):
    assert steps.read_multicore(tmp_path) is True
    (tmp_path / "BeachLife.exe").write_bytes(b"MZ junk")
    assert steps.read_multicore(tmp_path) is True
