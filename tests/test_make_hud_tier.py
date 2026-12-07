"""make_hud_tier: build, check and remove the HUD scale tiers.

The live 467 MB archive is never copied: a reduced archive is built in tmp from
the sprites the stock scaled blocks name, with their stream blocks copied
byte-for-byte out of the live .dat.
"""
import hashlib
import os
import shutil
import subprocess
import sys

import pytest

from paths import GAME_ROOT, have_game

import blsprite as B
import hud_tier as T
import make_hud_tier as M
import scale_hud as S
import sim_text

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")
pytestmark = needs_game
# Building a tier renders its fonts from Windows' Arial and Tahoma Bold
# (%WINDIR%\Fonts): every test that builds one needs Windows.
builds_tiers = pytest.mark.windows_only

SCRIPTS = GAME_ROOT / "installer" / "scripts"
STOCK_BAK = GAME_ROOT / "modding" / "backup" / "Script" / "GUI"
POLISH = "GUI_Polish.ble"


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def reduced_archive(live_hdr, live_dat, names, out_hdr, out_dat):
    """Write a small archive holding only `names`, blocks copied verbatim."""
    stamp, version, sprites, _, _ = B.parse(live_hdr)
    by = {s.name.lower(): s for s in sprites}
    keep = [by[n] for n in sorted(set(names)) if n in by]
    with open(live_dat, "rb") as src, open(out_dat, "wb") as dst:
        for sp in keep:
            for st in sp.streams:
                if not (st.width and st.height):
                    st.off = 0
                    continue
                n = st.frames * st.chunks * 2 + st.noffsets * 4 + st.size
                src.seek(st.off)
                blob = src.read(n)
                st.off = dst.tell()
                dst.write(blob)
    with open(out_hdr, "wb") as fh:
        fh.write(B.build_hdr(stamp, version, keep))


def needed_sprites():
    live = GAME_ROOT / "Data" / "Sprites"
    ar = B.Archive(str(live / "BLSprite.hdr"), str(live / "BLSprite.dat"))
    dims = M.sprite_dims(ar)
    names = set(s.lower() for s in M.RUNTIME_SPRITES)
    for t in T.TIERS:
        out, _ = S.make_tier_script((STOCK_BAK / "GUI.ble").read_bytes(), t, dims)
        names.update(M.sprite_names(out, t))
    return names


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    """A minimal game tree: stock script, stock fonts + backup, small archive."""
    d = tmp_path_factory.mktemp("game")
    (d / "Data" / "Script" / "GUI").mkdir(parents=True)
    shutil.copy(GAME_ROOT / "Data" / "Script" / "GUI" / "GUI.ble",
                d / "Data" / "Script" / "GUI" / "GUI.ble")
    shutil.copytree(GAME_ROOT / "modding" / "backup" / "Fonts", d / "modding" / "backup" / "Fonts")
    shutil.copytree(GAME_ROOT / "modding" / "backup" / "Fonts", d / "Data" / "Fonts")
    (d / "Data" / "Sprites").mkdir()
    live = GAME_ROOT / "Data" / "Sprites"
    reduced_archive(str(live / "BLSprite.hdr"), str(live / "BLSprite.dat"),
                    needed_sprites(), str(d / "Data" / "Sprites" / "BLSprite.hdr"),
                    str(d / "Data" / "Sprites" / "BLSprite.dat"))
    return d


@pytest.fixture(scope="module")
def built(base, tmp_path_factory):
    """`base` with both tiers built once."""
    d = tmp_path_factory.mktemp("built")
    shutil.copytree(base, d, dirs_exist_ok=True)
    for t in T.TIERS:
        assert M.main(["--tier", t, "--game-dir", str(d)]) == 0
    return d


@pytest.fixture
def game_copy(built, tmp_path):
    shutil.copytree(built, tmp_path, dirs_exist_ok=True)
    return tmp_path


def tree(root):
    out = {}
    for r, _, files in os.walk(root):
        for f in files:
            p = os.path.join(r, f)
            out[os.path.relpath(p, root)] = sha(p)
    return out


@builds_tiers
def test_tier_files_written(built):
    gui, fonts = built / "Data" / "Script" / "GUI", built / "Data" / "Fonts"
    for t in T.TIERS:
        assert (gui / f"GUI{t}.ble").is_file()
        for f in ("GuiFont8", "GuiFont8b", "GuiFont14b", "GuiFont7"):
            for suf in (".tiff", ".dat", "TexCoord.dat"):
                assert (fonts / f"{f}x{t}{suf}").is_file(), (f, t, suf)
        assert not (fonts / f"Photo16x{t}.tiff").exists()


@builds_tiers
def test_scaled_sprites_added_with_stock_untouched(base, built):
    stock = B.Archive(str(base / "Data" / "Sprites" / "BLSprite.hdr"),
                      str(base / "Data" / "Sprites" / "BLSprite.dat"))
    now = B.Archive(str(built / "Data" / "Sprites" / "BLSprite.hdr"),
                    str(built / "Data" / "Sprites" / "BLSprite.dat"))
    for t in T.TIERS:
        for n in M.sprite_names(
                (built / "Data" / "Script" / "GUI" / f"GUI{t}.ble").read_bytes(), t):
            if n in stock.by_name:               # UI3_PANEL_REPEAT is not in the archive
                assert T.scaled_sprite_name(n, t) in now.by_name
    assert len(now.sprites) > len(stock.sprites)
    for sp in stock.sprites:             # every stock entry still resolves identically
        assert str(now.by_name[sp.name.lower()].streams[0]) == str(sp.streams[0])


@builds_tiers
def test_stock_script_untouched(base, built):
    p = "Data/Script/GUI/GUI.ble"
    assert sha(base / p) == sha(built / p) == sha(GAME_ROOT / p)


@builds_tiers
def test_second_run_changes_nothing(game_copy):
    before = tree(game_copy)
    n = len(B.Archive(str(game_copy / "Data/Sprites/BLSprite.hdr"),
                      str(game_copy / "Data/Sprites/BLSprite.dat")).sprites)
    for t in T.TIERS:
        assert M.main(["--tier", t, "--game-dir", str(game_copy)]) == 0
    assert tree(game_copy) == before
    assert len(B.Archive(str(game_copy / "Data/Sprites/BLSprite.hdr"),
                         str(game_copy / "Data/Sprites/BLSprite.dat")).sprites) == n


@builds_tiers
def test_polish_only_when_present(game_copy, built):
    assert not (game_copy / "Data/Script/GUI/GUI_Polish15.ble").exists()
    # a Polish script whose Font() lines name the GuiFontPol* set
    stock = (game_copy / "Data/Script/GUI/GUI.ble").read_bytes()
    text = bytes(x ^ 0xFF for x in stock).decode("latin-1")
    for f in ("GuiFont8b", "GuiFont14b", "GuiFont8", "GuiFont7"):
        text = text.replace(f"Font({f})", f"Font(GuiFontPol{f[7:]})")
    pol = bytes(x ^ 0xFF for x in text.encode("latin-1"))
    (game_copy / "Data/Script/GUI" / POLISH).write_bytes(pol)
    assert M.main(["--tier", "15", "--game-dir", str(game_copy)]) == 0
    assert (game_copy / "Data/Script/GUI/GUI_Polish15.ble").is_file()
    assert (game_copy / "Data/Fonts/GuiFontPol8x15.tiff").is_file()
    assert not (game_copy / "Data/Script/GUI/GUI_Polish20.ble").exists()


@builds_tiers
def test_restore_leaves_stock(base, game_copy):
    pristine = tree(base)
    assert M.main(["--restore", "--game-dir", str(game_copy)]) == 0
    assert tree(game_copy).keys() - pristine.keys() == set() or \
        {k for k in tree(game_copy) if k not in pristine} == set()
    now = tree(game_copy)
    for k, h in pristine.items():
        if k.endswith("BLSprite.dat"):
            continue                            # dead space stays by design
        assert now[k] == h, k
    gui = os.listdir(game_copy / "Data/Script/GUI")
    assert not [g for g in gui if g.startswith("GUI") and g != "GUI.ble"]
    assert FeFont_untouched(game_copy)


def FeFont_untouched(root):
    return all(sha(root / "Data/Fonts" / f) == sha(GAME_ROOT / "modding/backup/Fonts" / f)
               for f in os.listdir(GAME_ROOT / "modding/backup/Fonts"))


@builds_tiers
def test_check(base, game_copy):
    assert M.main(["--check", "--game-dir", str(game_copy)]) == 0
    os.remove(game_copy / "Data/Script/GUI/GUI15.ble")
    assert M.main(["--check", "--game-dir", str(game_copy)]) == 1
    assert M.main(["--tier", "15", "--game-dir", str(game_copy)]) == 0
    assert M.main(["--check", "--game-dir", str(game_copy)]) == 0
    p = game_copy / "Data/Script/GUI/GUI20.ble"
    p.write_bytes(p.read_bytes() + b"\xf5")            # stale
    assert M.main(["--check", "--game-dir", str(game_copy)]) == 1
    # fresh tree with nothing built
    assert M.main(["--check", "--game-dir", str(base)]) == 1


def _plant_old_towerinfo(game_copy):
    """Put back the defect of the 1.5x line that made the game exit silently,
    at the current factor: the TowerInfo radio group 1 px shorter than its
    second button (gui_parse; test_gui_parse.plant_short_group)."""
    from test_gui_parse import plant_short_group
    p = game_copy / "Data/Script/GUI/GUI15.ble"
    text = bytes(x ^ 0xFF for x in p.read_bytes()).decode("latin-1")
    text = plant_short_group(text)
    p.write_bytes(bytes(x ^ 0xFF for x in text.encode("latin-1")))


@builds_tiers
def test_check_runs_the_parser_model(game_copy, capsys):
    _plant_old_towerinfo(game_copy)
    assert M.main(["--check", "--game-dir", str(game_copy)]) == 1
    out = capsys.readouterr().out
    assert "GUI15.ble at 1920x1080: line 925: RadioButton" in out
    assert "the game exits" in out


@builds_tiers
def test_check_gui_rejects_the_old_towerinfo_line(game_copy):
    _plant_old_towerinfo(game_copy)
    r = subprocess.run([sys.executable, str(SCRIPTS / "check_gui.py")],
                       cwd=game_copy, capture_output=True, text=True)
    assert r.returncode == 1
    assert "GUI15.ble at 1920x1080: line 925" in r.stdout


@builds_tiers
def test_check_gui_rejects_a_negative_number(game_copy):
    p = game_copy / "Data/Script/GUI/GUI20.ble"
    text = bytes(x ^ 0xFF for x in p.read_bytes()).decode("latin-1")
    # the header the first build's integer scaler wrote (x2 = x1 + 2*(x2 - x1)
    # on a B axis): y2 -230, read by the parser as a huge number
    import re
    m = re.search(r"DialogItem BuildPanel\(BC10, \d+, (\d+), \d+,", text)
    assert m and text.count("DialogItem BuildPanel(") == 1
    text = text.replace(m.group(0), f"DialogItem BuildPanel(BC10, 426, {m.group(1)}, -230,")
    p.write_bytes(bytes(x ^ 0xFF for x in text.encode("latin-1")))
    r = subprocess.run([sys.executable, str(SCRIPTS / "check_gui.py")],
                       cwd=game_copy, capture_output=True, text=True)
    assert r.returncode == 1 and "negative number" in r.stdout


def test_check_without_archive_is_clear(tmp_path, capsys):
    assert M.main(["--check", "--game-dir", str(tmp_path)]) == 1
    assert "not found" in capsys.readouterr().out


def _hdr_dat(d):
    return (str(d / "Data/Sprites/BLSprite.hdr"), str(d / "Data/Sprites/BLSprite.dat"))


@builds_tiers
def test_stale_sprite_detected_and_repaired(game_copy, capsys):
    ar = B.Archive(*_hdr_dat(game_copy))
    name = next(n for n in sorted(ar.by_name) if n.startswith("u15_")
                and any(st.width and st.size for st in ar.by_name[n].streams))
    st = next(st for st in ar.by_name[name].streams if st.width and st.size)
    end = st.off + st.frames * st.chunks * 2 + st.noffsets * 4 + st.size - 1
    with open(_hdr_dat(game_copy)[1], "r+b") as fh:       # flip one pixel byte
        fh.seek(end)
        b = fh.read(1)
        fh.seek(end)
        fh.write(bytes([b[0] ^ 0x01]))
    ar._dat and ar._dat.close()
    assert M.main(["--check", "--game-dir", str(game_copy)]) == 1
    assert f"sprite {name}: stale" in capsys.readouterr().out
    n_before = len(B.Archive(*_hdr_dat(game_copy)).sprites)
    assert M.main(["--tier", "15", "--game-dir", str(game_copy)]) == 0
    assert len(B.Archive(*_hdr_dat(game_copy)).sprites) == n_before   # replaced in place
    assert M.main(["--check", "--game-dir", str(game_copy)]) == 0


@builds_tiers
def test_stale_font_detected_and_repaired(game_copy, capsys):
    f = game_copy / "Data/Fonts/GuiFont8bx15.tiff"
    f.write_bytes(f.read_bytes()[:-1] + b"")
    assert M.main(["--check", "--game-dir", str(game_copy)]) == 1
    assert "font GuiFont8bx15: stale" in capsys.readouterr().out
    assert M.main(["--tier", "15", "--game-dir", str(game_copy)]) == 0
    assert M.main(["--check", "--game-dir", str(game_copy)]) == 0


def test_dry_run_writes_nothing(base, tmp_path):
    shutil.copytree(base, tmp_path, dirs_exist_ok=True)
    before = tree(tmp_path)
    assert M.main(["--tier", "20", "--dry-run", "--game-dir", str(tmp_path)]) == 0
    assert tree(tmp_path) == before


@builds_tiers
def test_check_gui_accepts_tiers(game_copy):
    r = subprocess.run([sys.executable, str(SCRIPTS / "check_gui.py")],
                       cwd=game_copy, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_check_gui_screen_size_per_file(tmp_path):
    """*20.ble may reach 2560x1440; any other file stops at 1920x1080."""
    (tmp_path / "Data/Script/GUI").mkdir(parents=True)
    body = ("DialogItem Big(0, 0, 2000, 1200)\r\n{\r\n}\r\n").encode()
    enc = bytes(x ^ 0xFF for x in body)
    (tmp_path / "Data/Script/GUI/X20.ble").write_bytes(enc)
    run = lambda: subprocess.run([sys.executable, str(SCRIPTS / "check_gui.py")],
                                 cwd=tmp_path, capture_output=True, text=True)
    assert run().returncode == 0
    (tmp_path / "Data/Script/GUI/X15.ble").write_bytes(enc)
    assert run().returncode == 1


def _boxes(script_bytes):
    """{font index: [box heights]} over Text/Variable widgets."""
    import re
    out = {}
    for ln in bytes(x ^ 0xFF for x in script_bytes).decode("latin-1").split("\r\n"):
        m = re.match(r"\s*(?:Text|Variable)\(([^()]*)\)", ln)
        if not m:
            continue
        a = [x.strip() for x in m.group(1).split(",")]
        try:
            y1, y2, font = int(a[1]), int(a[3]), int(a[5])
        except (ValueError, IndexError):
            continue
        out.setdefault(font, []).append(abs(y2 - y1))
    return out


def _font_lines(script_bytes, font):
    """0-based line numbers of the Text/Variable widgets using font index."""
    import re
    out = set()
    lines = bytes(x ^ 0xFF for x in script_bytes).decode("latin-1").split("\r\n")
    for k, ln in enumerate(lines):
        m = re.match(r"\s*(?:Text|Variable)\(([^()]*)\)", ln)
        a = [x.strip() for x in m.group(1).split(",")] if m else []
        if len(a) > 5 and a[5] == str(font):
            out.add(k)
    return out


def _block_lines(script_bytes, name):
    lines = bytes(x ^ 0xFF for x in script_bytes).decode("latin-1").split("\r\n")
    a, b = S.find_blocks(lines)[name]
    return set(range(a, b + 1))


def ink_height(f):
    """Tallest run of inked rows in any printable glyph (stock GuiFont8: 13)."""
    a, best = f.atlas.load(), 0
    for l, tp, r, b in f.rects[32:127]:
        rows = [y for y in range(tp, b) if any(a[x, y] for x in range(l, r))]
        if rows:
            best = max(best, rows[-1] - rows[0] + 1)
    return best


@builds_tiers
@pytest.mark.parametrize("t", sorted(T.TIERS))
def test_fonts_fit_their_boxes(built, t):
    script = (built / "Data/Script/GUI" / f"GUI{t}.ble").read_bytes()
    names = [l for l in bytes(x ^ 0xFF for x in script).decode("latin-1").split("\r\n")
             if l.startswith("Font(")]
    boxes = _boxes(script)
    stock_boxes = _boxes((GAME_ROOT / "modding/backup/Script/GUI/GUI.ble").read_bytes())
    assert boxes
    checked = []
    for idx, heights in boxes.items():
        name = names[idx][5:-1]
        if name == "Photo16":
            continue
        stock = sim_text.Font(str(GAME_ROOT / "modding/backup/Fonts"),
                              name[:-len("x" + t)])
        # boxes that already clip the STOCK font at 1x (a few 5px stock oddities)
        # are not this tool's to fix: only widgets that fit at 1x count. The
        # filter is on the STOCK box (T12-M5): sc(y2) - sc(y1) can be one less
        # than sc(y2 - y1), and a filter on the tier height dropped exactly
        # those, the tightest boxes (a stock 15 px GuiFont8b box is 18 at 1.25x).
        assert len(stock_boxes[idx]) == len(heights)     # line for line
        if idx == 3:        # GuiFont7: only MainItem640 uses it, never parsed
            assert _font_lines(script, 3) <= _block_lines(script, "MainItem640")
            continue        # at a tier's width (gui_parse: width 640 only)
        fits = [h for h, hs in zip(heights, stock_boxes[idx])
                if hs >= ink_height(stock) + 2]
        assert fits
        h = min(fits)
        checked.append(idx)
        f = sim_text.Font(str(built / "Data/Fonts"), name)
        ink = ink_height(f)
        assert ink <= h - 2, (t, name, ink, h)
        print(f"tier {t} {name}: ink {ink} <= smallest fitting box {h} - 2")
    assert sorted(checked) == [0, 1, 2]


def ink_rows(f):
    """(cap top, ink bottom) in rows below the rect top: where the 'H' fill
    starts, and one past the lowest inked row of printable ASCII. Text is
    drawn top-aligned in its box, so these are its place in the box."""
    a, bot = f.atlas.load(), 0
    for l, tp, r, b in f.rects[32:127]:
        rows = [y - tp for y in range(tp, b) if any(a[x, y] for x in range(l, r))]
        if rows:
            bot = max(bot, rows[-1] + 1)
    l, tp, r, b = f.rects[ord("H")]
    cap = next(y - tp for y in range(tp, b) if any(a[x, y] == 1 for x in range(l, r)))
    return cap, bot


def text_boxes(script_bytes, w, h):
    """[(font index, resolved box height, name)] per Text / Variable, in order."""
    import re
    import gui_parse
    text = gui_parse.decode(script_bytes)
    lines = text.split(chr(10))
    out = []
    for c in gui_parse.parse(text, w, h).calls:
        if c.kw not in ("Text", "Variable"):
            continue
        m = re.search(r"\(([^()]*)\)", lines[c.line - 1])
        a = [x.strip() for x in m.group(1).split(",")]
        try:
            font = int(a[5])
        except (ValueError, IndexError):
            continue
        out.append((font, c.abs[3] - c.abs[1], a[4]))
    return out


@pytest.mark.parametrize("src", [pytest.param("built", marks=builds_tiers), "installed"])
@pytest.mark.parametrize("t", sorted(T.TIERS))
def test_fonts_sit_in_their_boxes(request, src, t):
    """Where the ink sits, not just how tall it is (Task 12 fix 1).

    Text is drawn top-aligned from the box top, so a font whose baseline sits
    lower (Tahoma Bold's taller ascent did, by 2-4 px) hangs its descenders
    past boxes the stock font fits. Against every Text / Variable of the stock
    script and its tier twin:
      * the cap top is the stock's, scaled, within 1 px (bold and regular
        then share a cap line, as stock);
      * the overhang past the box bottom is at most sc(the stock's) + 1.
    """
    if src == "built":
        root = request.getfixturevalue("built")
    else:
        root = GAME_ROOT
        if not (root / "Data/Fonts/GuiFont8x15.tiff").is_file():
            pytest.skip("no tier fonts installed")
    f = T.TIERS[t]
    stock_script = (GAME_ROOT / "modding/backup/Script/GUI/GUI.ble").read_bytes()
    tier_script = (root / "Data/Script/GUI" / f"GUI{t}.ble").read_bytes()
    names = [ln[5:-1] for ln in
             bytes(x ^ 0xFF for x in stock_script).decode("latin-1").split(chr(13) + chr(10))
             if ln.startswith("Font(")]
    stock = text_boxes(stock_script, 1024, 768)
    tier = text_boxes(tier_script, *T.TIER_SCREENS[t])
    assert len(stock) == len(tier) > 100
    rows, bad = {}, []
    for i, n in enumerate(names):
        if n == "Photo16":
            continue
        s_top, s_bot = ink_rows(sim_text.Font(str(GAME_ROOT / "modding/backup/Fonts"), n))
        t_top, t_bot = ink_rows(sim_text.Font(str(root / "Data/Fonts"),
                                              T.scaled_font_name(n, t)))
        if abs(t_top - T.sc(s_top, f)) > 1:
            bad.append((n, f"cap top {t_top}, stock {s_top} scaled {T.sc(s_top, f)}"))
        rows[i] = (s_bot, t_bot)
    for (sf, sh, name), (tf, th, _) in zip(stock, tier):
        assert sf == tf
        if sf not in rows:
            continue
        s_bot, t_bot = rows[sf]
        allowed = T.sc(max(0, s_bot - sh), f) + 1
        if t_bot - th > allowed:
            bad.append((name, names[sf], f"box {th}", f"ink to {t_bot}",
                        f"overhang {t_bot - th} > {allowed}"))
    assert not bad, f"{len(bad)} problems: " + "; ".join(map(str, bad[:8]))


@builds_tiers
def test_word_spacing_ratio(built):
    """Space width and a HUD line's width scale with the factor (recorded)."""
    line = "Screen Resolution"
    for t, f in T.TIERS.items():
        old = sim_text.Font(str(GAME_ROOT / "modding/backup/Fonts"), "GuiFont8")
        new = sim_text.Font(str(built / "Data/Fonts"), T.scaled_font_name("GuiFont8", t))
        r = new.measure(line) / old.measure(line)
        assert f * 0.8 <= r <= f * 1.25, (t, r)
        print(f"tier {t}: GuiFont8 line width ratio {r:.2f}")


@builds_tiers                       # its game_copy is the built tiers
@pytest.mark.parametrize("stale", [False, True])
def test_font_current_survives_a_failed_removal(game_copy, monkeypatch, stale):
    import fs_retry
    f = game_copy / "Data/Fonts/GuiFont8bx15.tiff"
    if stale:
        f.write_bytes(f.read_bytes()[:-1])
    monkeypatch.setattr(fs_retry, "remove_tree", lambda *a, **k: False)
    assert M.font_current(str(game_copy), "GuiFont8b", "15") is (not stale)
