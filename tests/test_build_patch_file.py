"""tools/build_patch_file.py: the four patch files, generated from the
patcher's own output. The model (blp.apply) on the pristine exe must give
the patcher's image exactly, with the block at its own address and at
shifted ones; the relocations must pass the three-build proof; the files
must carry no game bytes; and the committed assets must be fresh."""
import contextlib
import io
import json
import shutil
import struct
import subprocess
import sys

import pytest

from paths import PRISTINE_EXE, ROOT, have_game

sys.path.insert(0, str(ROOT / "tools"))
import build_patch_file as bpf                                  # noqa: E402

import patch_beachlife as pb                                    # noqa: E402
from installer import blp, steps                                # noqa: E402

needs_game = pytest.mark.skipif(not have_game(), reason="no development Beach Life install")

VARIANTS = [(c, k) for c in (False, True) for k in (False, True)]
ZERO_SEA = (bytes(0x600), bytes(96))
BLOCK_VA, BLOCK_SIZE = 0x0060E000, 0x6000
RAW = ((0x00401000, 0x004F3000), (0x004F3000, 0x004FC000), (0x004FC000, 0x00589000))
SLOTS = (0x004FB6B0, 0x004FB6C0)
COPIED_DIR = (0x5000, 0x50B4)


def image(pristine, cursors, controls, dummy=0):
    """The patcher's image, with a dummy section of `dummy` bytes added first."""
    src = pristine
    if dummy:
        d = bytearray(pristine)
        pb.add_section(d, b".dummy", dummy)
        src = bytes(d)
    with contextlib.redirect_stdout(io.StringIO()):
        return pb.patch_image(src, check_md5=not dummy, sea=ZERO_SEA,
                              **steps.patch_kwargs(cursors, controls))


def sections(img):
    pe = struct.unpack_from("<I", img, 0x3C)[0]
    n = struct.unpack_from("<H", img, pe + 6)[0]
    t = pe + 24 + struct.unpack_from("<H", img, pe + 20)[0]
    out = {}
    for i in range(n):
        o = t + 40 * i
        vs, rva, rs, rp = struct.unpack_from("<4I", img, o + 8)
        out[bytes(img[o:o + 8]).rstrip(b"\0")] = (0x400000 + rva, vs, rp, rs)
    return out


def block_of(img):
    """(VA, bytes) of .wzoom + .hudsc + .fastr as one image, found by name."""
    s = sections(img)
    first = s[b".wzoom"][0]
    block = bytearray(BLOCK_SIZE)
    for name in (b".wzoom", b".hudsc", b".fastr"):
        va, vs, rp, rs = s[name]
        n = min(vs, rs)
        block[va - first:va - first + n] = img[rp:rp + n]
    assert s[b".fastr"][0] + 0x1000 - first == BLOCK_SIZE
    return first, bytes(block)


@pytest.fixture(scope="module")
def pristine():
    if not have_game():
        pytest.skip("no development Beach Life install")
    return PRISTINE_EXE.read_bytes()


@pytest.fixture(scope="module")
def built(pristine):
    return {v: bpf.build(pristine, *v) for v in VARIANTS}


# --- the model gives the patcher's image -----------------------------------

@needs_game
@pytest.mark.parametrize("dummy", [0, 0x10000, 0x200000])
@pytest.mark.parametrize("variant", VARIANTS, ids=lambda v: "c%dk%d" % v)
def test_the_model_gives_the_patchers_image(pristine, built, variant, dummy):
    """At 0x0060E000 and at the shifted bases 0x0061E000 / 0x0080E000: the
    shifted builds are what proves the widened sites."""
    pf = built[variant]
    img = image(pristine, *variant, dummy)
    block_va, want_block = block_of(img)
    assert block_va == BLOCK_VA + dummy
    mem = blp.Memory.from_exe(pristine)
    block = blp.apply(pf, mem, block_va)

    want = bytearray(want_block)
    want[COPIED_DIR[0]:COPIED_DIR[1]] = bytes(COPIED_DIR[1] - COPIED_DIR[0])
    assert block == bytes(want)

    for lo, hi in RAW:
        got = bytearray(mem.read(lo, hi - lo))
        exp = bytearray(img[lo - 0x400000:hi - 0x400000])
        if lo <= SLOTS[0] < hi:
            a, b = SLOTS[0] - lo, SLOTS[1] - lo
            assert got[a:b] == bytes(b - a)          # left for the loader to resolve
            assert exp[a:b] != bytes(b - a)
            exp[a:b] = got[a:b]
        assert got == exp, hex(lo)
    # .data's tail (no file bytes) stays zero: the zero ranges are only checked
    assert mem.read(0x00589000, 0x0060C000 - 0x00589000) == bytes(0x0060C000 - 0x00589000)


@needs_game
def test_the_three_build_proof(pristine):
    base = image(pristine, True, True)
    r1 = bpf.relocations(base, image(pristine, True, True, 0x1000), 0x1000)
    r2 = bpf.relocations(base, image(pristine, True, True, 0x10000), 0x10000)
    assert r1 == r2
    assert len(r1) == 549
    assert bpf.predict(base, r1, 0x25000) == bpf.layout(image(pristine, True, True, 0x25000))
    # a difference that is not +- the shift is an error, in .text and in the block
    for at in (0x5000, None):
        other = bytearray(image(pristine, True, True, 0x1000))
        if at is None:
            at = sections(bytes(other))[b".hudsc"][2] + 0x10
        other[at] ^= 0x40
        with pytest.raises(ValueError):
            bpf.relocations(base, bytes(other), 0x1000)
    # and a prediction that does not hold fails the build
    with pytest.raises(ValueError):
        bpf.prove(base, dict(list(r1.items())[1:]),
                  image(pristine, True, True, 0x25000), 0x25000)


@needs_game
def test_the_counts(built):
    pf = built[(True, True)]
    in_block = [r for r in pf.relocs if BLOCK_VA <= r.va < BLOCK_VA + BLOCK_SIZE]
    in_sites = [r for r in pf.relocs if r.va < BLOCK_VA]
    assert len(pf.relocs) == 545                     # 549 less the 4 import slots
    assert (len(in_sites), len(in_block)) == (228, 317)
    assert sorted(r.sign for r in in_block).count(-1) == 292
    assert all(r.sign == 1 for r in in_sites)
    assert pf.imports == (
        blp.Import(0x004FB6B0, "KERNEL32.dll", "LoadLibraryA"),
        blp.Import(0x004FB6B4, "KERNEL32.dll", "GetProcAddress"),
        blp.Import(0x004FB6B8, "KERNEL32.dll", "GetCurrentThread"),
        blp.Import(0x004FB6BC, "KERNEL32.dll", "SetThreadAffinityMask"))


@needs_game
@pytest.mark.parametrize("variant", VARIANTS, ids=lambda v: "c%dk%d" % v)
def test_the_file_fields(pristine, built, variant):
    pf = built[variant]
    assert pf.flags == (1 if variant[0] else 0) | (2 if variant[1] else 0)
    assert (pf.block_va, len(pf.block), pf.sea) == (BLOCK_VA, BLOCK_SIZE, (0, 0x660))
    assert pf.trigger_ret == 0x004EE959 and pf.status_va == 0x0060BFF8
    assert pf.zero_ranges == ((0x0060B344, 0x0060C000 - 0x0060B344),)
    assert pf.build_ranges == ((0x004F3314, 0x004FB6B0 - 0x004F3314),
                               (0x004FB6C4, 0x004FC000 - 0x004FB6C4),
                               (0x004FC000, 0x00589000 - 0x004FC000))
    assert pf.build_hash == blp.fnv64(b"".join(
        pristine[va - 0x400000:va - 0x400000 + n] for va, n in pf.build_ranges))
    assert pf.block[:0x660] == bytes(0x660)          # the committed sea slot is zero
    assert pf.block[COPIED_DIR[0]:COPIED_DIR[1]] == bytes(COPIED_DIR[1] - COPIED_DIR[0])
    assert blp.load(blp.dump(pf)) == pf


@needs_game
@pytest.mark.parametrize("variant", VARIANTS, ids=lambda v: "c%dk%d" % v)
def test_the_sites_and_relocs_stay_in_their_places(pristine, built, variant):
    pf = built[variant]
    end = 0
    for s in pf.sites:
        assert s.va > end, "sites overlap or touch: %08X" % s.va  # merged when they touch
        end = s.va + len(s.new)
        assert (0x00401000 <= s.va and end <= 0x004FC000) or \
            (0x0057E538 <= s.va and end <= 0x00586DA6), hex(s.va)
        assert not (s.va < SLOTS[1] and end > SLOTS[0]), "a site at the import slots"
        assert s.orig_hash == blp.fnv64(pristine[s.va - 0x400000:end - 0x400000])
    for r in pf.relocs:
        if r.va >= BLOCK_VA:
            off = r.va - BLOCK_VA
            assert off + 4 <= BLOCK_SIZE
            assert off >= 0x660, "a reloc in the sea slot"
            assert not (off < COPIED_DIR[1] and off + 4 > COPIED_DIR[0])
        else:
            assert any(s.va <= r.va and r.va + 4 <= s.va + len(s.new) for s in pf.sites)


@needs_game
def test_the_variants_differ_only_in_text(built):
    ref = built[(True, True)]
    for v in VARIANTS:
        pf = built[v]
        assert pf.block == ref.block
        assert [s for s in pf.sites if s.va >= 0x004F3000] == \
            [s for s in ref.sites if s.va >= 0x004F3000]
        assert [r for r in pf.relocs if r.va >= BLOCK_VA] == \
            [r for r in ref.relocs if r.va >= BLOCK_VA]


@needs_game
def test_no_game_bytes_in_the_block(pristine, built):
    """No 24-byte run of the pristine .text, .rdata or file-backed .data is in
    a block. Padding does not count: a run of one repeated byte value, all
    but at most one byte (16 runs of the block are a function's or a table's
    last byte then zeros, and match the pristine exe's own)."""
    from collections import Counter
    raw = pristine[0x1000:0x00189000]
    windows = set()
    for pf in built.values():
        b = pf.block
        windows |= {w for w in (b[i:i + 24] for i in range(len(b) - 23))
                    if max(Counter(w).values()) < 23}
    hits = [i for i in range(len(raw) - 23) if raw[i:i + 24] in windows]
    assert not hits, ["0x%08X" % (0x401000 + i) for i in hits[:10]]


@needs_game
def test_the_guard_catches_game_bytes(pristine):
    block = bytearray(0x6000)
    block[0x3000:0x3020] = pristine[0x2000:0x2020]
    assert bpf.game_bytes(bytes(block), pristine)
    assert not bpf.game_bytes(bytes(0x6000), pristine)


def test_a_failed_patcher_step_gives_its_reason(tmp_path, monkeypatch, capsys):
    """The patcher prints why a step failed and raises PatchError("step
    failed", printed=True); the generator's error, and its command line's
    `error:` line, carry what it printed. Nothing is written."""
    import hashlib

    def patch_image(*args, **kwargs):
        print("  MISMATCH 0x0012AB: found 00, expected 55")
        raise pb.PatchError("step failed", printed=True)
    monkeypatch.setattr(pb, "patch_image", patch_image)
    with pytest.raises(ValueError) as exc:
        bpf.build_image(b"MZ", True, True)
    assert "step failed" in str(exc.value)
    assert "MISMATCH 0x0012AB: found 00, expected 55" in str(exc.value)

    exe = tmp_path / "BeachLife-backup.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(bpf, "PRISTINE_MD5", hashlib.md5(b"MZ").hexdigest())
    out = tmp_path / "assets"
    monkeypatch.setattr(bpf, "ASSETS", out)
    capsys.readouterr()
    assert bpf.main(["--exe", str(exe)]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error:") and "MISMATCH 0x0012AB" in err, err
    assert not any(out.glob("*")) if out.exists() else True


# --- what the image depends on, and freshness --------------------------------

def test_variant_name_is_blps():
    assert bpf.variant_name is blp.variant_name
    assert bpf.variant_name(True, True) == "BeachLifeRemaster-c1k1.blp"


def _scripts_modules(run_patch):
    code = (
        "import sys, io, contextlib\n"
        f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "import patch_beachlife as pb\n"
        "from installer import steps\n"
        f"if {run_patch!r}:\n"
        f"    img = open({str(PRISTINE_EXE)!r}, 'rb').read()\n"
        "    with contextlib.redirect_stdout(io.StringIO()):\n"
        "        for c in (0, 1):\n"
        "            pb.patch_image(img, sea=(bytes(0x600), bytes(96)),\n"
        "                           **steps.patch_kwargs(c, c))\n"
        f"scripts = {str(ROOT / 'scripts')!r}.lower()\n"
        "import os\n"
        "for m in list(sys.modules.values()):\n"
        "    f = getattr(m, '__file__', None) or ''\n"
        "    if os.path.dirname(os.path.abspath(f)).lower() == scripts:\n"
        "        print(os.path.basename(f))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         cwd=ROOT)
    assert out.returncode == 0, out.stderr
    return set(out.stdout.split())


def test_patcher_sources_cover_the_patchers_imports():
    names = _scripts_modules(False)
    assert "patch_beachlife.py" in names
    assert names <= set(bpf.PATCHER_SOURCES)


@needs_game
def test_patcher_sources_cover_what_a_build_loads():
    names = _scripts_modules(True)
    assert "hud_tier.py" in names
    assert names <= set(bpf.PATCHER_SOURCES)


def _copy_inputs(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for n in bpf.PATCHER_SOURCES:
        shutil.copy2(bpf.SCRIPTS / n, scripts / n)
    monkeypatch.setattr(bpf, "SCRIPTS", scripts)
    for attr in ("BLP_SOURCE", "GENERATOR_SOURCE"):
        src = getattr(bpf, attr)
        dst = tmp_path / src.name
        shutil.copy2(src, dst)
        monkeypatch.setattr(bpf, attr, dst)
    assets = tmp_path / "loader"
    shutil.copytree(bpf.ASSETS, assets)
    monkeypatch.setattr(bpf, "ASSETS", assets)
    return scripts, assets


def _touch(path):
    path.write_bytes(path.read_bytes() + b"\n# changed\n")


def test_inputs_sha256_follows_every_input(tmp_path, monkeypatch):
    base = bpf.inputs_sha256()
    scripts, _ = _copy_inputs(tmp_path, monkeypatch)
    assert bpf.inputs_sha256() == base
    seen = {base}
    for p in [*(scripts / n for n in bpf.PATCHER_SOURCES), bpf.BLP_SOURCE,
              bpf.GENERATOR_SOURCE]:
        before = p.read_bytes()
        _touch(p)
        h = bpf.inputs_sha256()
        assert h not in seen, p.name
        seen.add(h)
        p.write_bytes(before)
    assert bpf.inputs_sha256() == base
    # CRLF reads as LF, as for the renderer's sources
    p = scripts / "hud_tier.py"
    p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert bpf.inputs_sha256() == base

    real = steps.patch_kwargs

    def changed(cursors, controls):
        kw = real(cursors, controls)
        if cursors and not controls:
            kw["loading_screens"] = 5
        return kw
    monkeypatch.setattr(steps, "patch_kwargs", changed)
    assert bpf.inputs_sha256() not in seen


def test_check_is_0_on_the_committed_assets():
    assert bpf.check() == 0
    rec = json.loads((bpf.ASSETS / "PATCH.json").read_text(encoding="ascii"))
    assert sorted(rec["files"]) == sorted(blp.variant_name(*v) for v in VARIANTS)


def test_the_committed_files_load(tmp_path):
    for c, k in VARIANTS:
        pf = blp.load((bpf.ASSETS / blp.variant_name(c, k)).read_bytes())
        assert pf.flags == (1 if c else 0) | (2 if k else 0)
        assert pf.block[:0x660] == bytes(0x660)


@pytest.mark.parametrize("what", ["patcher", "kwargs", "blp", "generator", "file",
                                  "missing", "manifest"])
def test_check_is_1_when_anything_changed(tmp_path, monkeypatch, what):
    scripts, assets = _copy_inputs(tmp_path, monkeypatch)
    assert bpf.check() == 0
    if what == "patcher":
        _touch(scripts / "patch_beachlife.py")
    elif what == "kwargs":
        real = steps.patch_kwargs
        monkeypatch.setattr(steps, "patch_kwargs",
                            lambda c, k: {**real(c, k), "photo_mode": False})
    elif what == "blp":
        _touch(bpf.BLP_SOURCE)
    elif what == "generator":
        _touch(bpf.GENERATOR_SOURCE)
    elif what == "file":
        p = assets / blp.variant_name(False, True)
        d = bytearray(p.read_bytes())
        d[-1] ^= 1
        p.write_bytes(bytes(d))
    elif what == "missing":
        (assets / blp.variant_name(True, False)).unlink()
    else:
        (assets / "PATCH.json").write_text("{}", encoding="ascii")
    assert bpf.check() == 1


def test_the_payload_build_refuses_stale_patch_files(tmp_path, monkeypatch):
    import build_payload
    _, assets = _copy_inputs(tmp_path, monkeypatch)
    build_payload.require_fresh_loader()                 # fresh: no exit
    (assets / blp.variant_name(True, True)).write_bytes(b"BLRP")
    with pytest.raises(SystemExit) as exc:
        build_payload.require_fresh_loader()
    assert exc.value.code not in (0, None)


def test_a_payload_build_carries_the_patch_files(tmp_path, monkeypatch):
    import build_payload
    out = tmp_path / "payload"
    monkeypatch.setattr(build_payload, "PAYLOAD", str(out))
    monkeypatch.setattr(sys, "argv", ["build_payload.py"])
    monkeypatch.chdir(ROOT)
    assert build_payload.main() == 0
    for name in [*(blp.variant_name(*v) for v in VARIANTS), "PATCH.json",
                 "ijl15.dll", "LOADER.json"]:
        assert (out / "loader" / name).read_bytes() == (bpf.ASSETS / name).read_bytes()
