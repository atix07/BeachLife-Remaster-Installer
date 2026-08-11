"""Restoring only BLSprite.hdr must fully undo a sprite import.

This gates a design decision for the installer. `blsprite.py --import`
*appends* new blocks to the 467 MB `.dat` and rewrites the offsets in the
1.3 MB `.hdr`; the original blocks are never touched. If that holds, the
installer's uninstall only has to keep the `.hdr` -- 1.3 MB instead of
467 MB. If it does not, the disk budget changes and Task 8 changes with it.

The proof here is structural rather than statistical, which matters because
sampling a few sprites would not distinguish "append-only" from "mostly
append-only". An archive is completely determined by the `.hdr` plus the
bytes it points into, so restoring the `.hdr` is a perfect restore exactly
when two things hold:

    1. every block the pristine `.hdr` references lies below the pristine
       `.dat` length -- so the restored header only ever reads original bytes
    2. those bytes are unchanged -- `.dat[:pristine_len]` is byte-identical

Together those are a proof, not a sample. `test_full_roundtrip_after_hdr_restore`
then confirms it end to end over all 584,564 frames; it takes about seven
minutes, so it is marked `slow` and skipped by default.
"""
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from paths import GAME_BACKUP, ROOT

PRISTINE = GAME_BACKUP / "Sprites"
SPRITE = "ui3_fe_ex_back_e"          # small: 1 stream, 3 chunks, 1 frame

pytestmark = pytest.mark.skipif(
    not (PRISTINE / "BLSprite.dat").is_file(),
    reason=f"no pristine sprite archive in {PRISTINE}")


def run(args, cwd):
    """Run a scripts/ tool the way the installer will: same interpreter, CWD set."""
    res = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / args[0]), *args[1:]],
        cwd=cwd, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    return res.stdout


def digest(path, length=None):
    """sha256 of a file, or of its first `length` bytes."""
    h = hashlib.sha256()
    remaining = length if length is not None else float("inf")
    with open(path, "rb") as fh:
        while remaining > 0:
            chunk = fh.read(min(1 << 20, remaining) if length is not None else 1 << 20)
            if not chunk:
                break
            h.update(chunk)
            remaining -= len(chunk)
    assert length is None or remaining == 0, f"{path} shorter than {length} bytes"
    return h.hexdigest()


@pytest.fixture(scope="module")
def imported(tmp_path_factory):
    """A game folder whose archive has had one sprite re-imported.

    Module-scoped: this copies 467 MB, and every test below asks a different
    question about the same result.
    """
    tmp = tmp_path_factory.mktemp("blsprite")
    game = tmp / "game"
    sprites = game / "Data" / "Sprites"
    sprites.mkdir(parents=True)
    shutil.copy2(PRISTINE / "BLSprite.hdr", sprites / "BLSprite.hdr")
    shutil.copy2(PRISTINE / "BLSprite.dat", sprites / "BLSprite.dat")

    dat_len_before = (sprites / "BLSprite.dat").stat().st_size
    dat_digest_before = digest(sprites / "BLSprite.dat")

    png = tmp / "png"
    run(["blsprite.py", "--export", SPRITE, "--outdir", str(png)], game)
    assert list(png.glob("*.png")), "export produced no PNGs"

    run(["blsprite.py", "--import", SPRITE, "--indir", str(png)], game)

    return {
        "game": game,
        "hdr": sprites / "BLSprite.hdr",
        "dat": sprites / "BLSprite.dat",
        "dat_len_before": dat_len_before,
        "dat_digest_before": dat_digest_before,
    }


def test_import_appends_and_rewrites_the_header(imported):
    """The premise: new blocks go on the end, the header is re-pointed."""
    assert imported["dat"].stat().st_size > imported["dat_len_before"], (
        "import did not append -- it must have rewritten the archive in place")
    assert imported["hdr"].read_bytes() != (PRISTINE / "BLSprite.hdr").read_bytes(), (
        "import did not rewrite the header, so this test proves nothing")


def test_import_overwrites_nothing(imported):
    """Condition 2: every original byte survives the import untouched."""
    after = digest(imported["dat"], imported["dat_len_before"])
    assert after == imported["dat_digest_before"], (
        "the first %d bytes of the .dat changed; the import is NOT append-only "
        "and restoring the .hdr alone would leave a corrupt archive"
        % imported["dat_len_before"])


def test_every_pristine_block_lies_below_the_original_length(imported):
    """Condition 1: the restored header never reads into appended space."""
    import blsprite

    ar = blsprite.Archive(hdr=str(PRISTINE / "BLSprite.hdr"),
                          dat=str(PRISTINE / "BLSprite.dat"))
    limit = imported["dat_len_before"]
    overruns = []
    for sp in ar.sprites:
        for st in sp.streams:
            end = st.off + st.frames * st.chunks * 2 + st.noffsets * 4 + st.size
            if st.off < 0 or end > limit:
                overruns.append(f"{sp.name}/{st.name} [{st.off}, {end})")
    assert not overruns, (
        f"{len(overruns)} block(s) fall outside the pristine .dat: "
        + ", ".join(overruns[:5]))


def test_hdr_only_restore_passes_the_integrity_check(imported):
    """Restore just the 1.3 MB header, then let blsprite audit the archive.

    `--check` re-serialises the header and requires it to be byte-identical
    to disk, and asserts every inter-block gap equals the index-table size --
    which is what proves the layout is being read correctly.
    """
    shutil.copy2(PRISTINE / "BLSprite.hdr", imported["hdr"])
    out = run(["blsprite.py", "--check"], imported["game"])
    assert "FAIL" not in out.upper(), out


def test_hdr_only_restore_round_trips_the_modified_sprite(imported):
    """The sprite that was re-imported decodes to its original bytes again."""
    shutil.copy2(PRISTINE / "BLSprite.hdr", imported["hdr"])
    out = run(["blsprite.py", "--roundtrip", "--filter", SPRITE], imported["game"])
    assert "0 mismatches" in out, out


@pytest.mark.slow
def test_full_roundtrip_after_hdr_restore(imported):
    """End-to-end, all 584,564 frames. Roughly seven minutes."""
    shutil.copy2(PRISTINE / "BLSprite.hdr", imported["hdr"])
    out = run(["blsprite.py", "--roundtrip"], imported["game"])
    assert "0 mismatches" in out, out
