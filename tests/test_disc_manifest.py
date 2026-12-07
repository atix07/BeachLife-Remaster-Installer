"""The committed English disc manifest, and that the payload ships it."""
import json
import re

import pytest

from paths import DISC_IMAGE, ROOT, have_disc

from installer import disc

MANIFEST = ROOT / "installer" / "data" / "disc" / "english.json"


def test_the_committed_manifest_is_a_clean_english_install():
    m = disc.load_manifest(MANIFEST)
    assert m.title == "Beach Life, English disc"
    assert m.exe_md5 == "e1ba27d63a379b83093abc1c67a31bea"
    assert len(m.files) == 214 and m.total_bytes == 905_639_893
    assert m.dirs == ("Data/Temp", "Music", "Photos", "SaveGames")
    by_path = {p: (s, h) for p, s, h in m.files}
    assert by_path["BeachLife.exe"] == (1_617_920, m.exe_md5)
    assert by_path["BeachLife.ini"][0] == 109
    assert "Miles/Mss32.dll" in by_path and "Web Links/Eidos.url" in by_path
    assert [p for p, _, _ in m.files] == sorted(by_path, key=str.lower)


def test_the_manifest_carries_no_game_data():
    raw = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert set(raw) == {"title", "exe_md5", "files", "dirs"}
    assert all(len(f) == 3 and re.fullmatch(r"[0-9a-f]{32}", f[2]) for f in raw["files"])
    assert MANIFEST.stat().st_size < 40_000


def test_the_payload_builder_ships_it():
    source = (ROOT / "tools" / "build_payload.py").read_text(encoding="utf-8")
    assert "disc" in source and "english.json" in source


@pytest.mark.skipif(not have_disc(), reason="no Beach Life disc image")
def test_the_manifest_matches_the_real_disc():
    m = disc.load_manifest(MANIFEST)
    with disc.open_source(DISC_IMAGE) as src:
        assert disc.recognise(src, m).ok
        found = disc.layout(src)
    assert (found.files, found.dirs) == (m.files, m.dirs)
