"""The launcher's art and font ride in the payload, and the committed art is
what the art tool builds from the website's hero layers."""
import subprocess
import sys

import pytest

from paths import PAYLOAD, ROOT

sys.path.insert(0, str(ROOT / "tools"))
import build_payload                                            # noqa: E402

ASSETS = ROOT / "assets" / "launcher"
WEBSITE_HERO = ROOT.parent / "website" / "assets" / "hero"
REQUIRED = ["sky.jpg", "figure.png", "logo.png", "logomark.png",
            "fonts/Nunito-Regular.ttf", "fonts/Nunito-Bold.ttf",
            "fonts/Nunito-ExtraBold.ttf", "fonts/OFL.txt", "README.md"]


def _files(d):
    return {str(p.relative_to(d)).replace("\\", "/"): p
            for p in d.rglob("*") if p.is_file()}


def test_the_assets_hold_the_launcher_art():
    have = _files(ASSETS)
    for name in REQUIRED:
        assert name in have, name


def test_payload_ships_the_launcher_art(tmp_path):
    n = build_payload.copy_launcher(str(tmp_path))
    out = _files(tmp_path / "launcher")
    src = _files(ASSETS)
    assert n == len(src)
    assert set(out) == set(src)
    for name in REQUIRED:
        assert out[name].read_bytes() == src[name].read_bytes(), name


def test_the_copy_replaces_a_stale_folder(tmp_path):
    stale = tmp_path / "launcher" / "old.png"
    stale.parent.mkdir()
    stale.write_bytes(b"x")
    build_payload.copy_launcher(str(tmp_path))
    assert not stale.exists()


def test_the_built_payload_carries_it():
    if not (PAYLOAD / "launcher").is_dir():
        pytest.skip("no payload/launcher -- run tools/build_payload.py")
    assert set(_files(PAYLOAD / "launcher")) == set(_files(ASSETS))


@pytest.mark.skipif(not WEBSITE_HERO.is_dir(), reason="no ../website")
def test_launcher_art_is_up_to_date():
    import make_launcher_art
    if make_launcher_art.codecs() != make_launcher_art.BUILT_WITH:
        pytest.skip(f"the art was encoded with {make_launcher_art.BUILT_WITH}")
    out = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "make_launcher_art.py"), "--check"],
        cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr


def test_the_art_tool_skips_without_the_website(tmp_path):
    out = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "make_launcher_art.py"),
         "--website", str(tmp_path / "nope"), "--modding", str(tmp_path / "nope"),
         "--out", str(tmp_path / "out")],
        cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "skip" in out.stdout.lower()
    assert not (tmp_path / "out").exists()
