"""The owner's European v1.0 disc image (multi-language, SecuROM): recognised,
unpacked in one language, and installed through the update to a remastered
v1.1 game.

Skipped without the image (`BEACHLIFE_EURO_ISO`, default
`<game root>/Beachlife_PL.iso`); the installs also need the payload and the
official patches (`PATCH_ZIPS`). The image is only read. No test touches the
network: the fetcher's cache is seeded from the owner's zips and every
opener fails.
"""
import hashlib
import shutil

import pytest

from paths import EURO_DISC_IMAGE, PATCH_ZIPS, PAYLOAD, ROOT, have_euro_disc, have_patch

from installer import disc, manifest, net, platforms, preflight, runner, steps

pytestmark = pytest.mark.skipif(not have_euro_disc(), reason="no European disc image")

ENGLISH = ROOT / "installer" / "data" / "disc" / "english.json"
EUROPEAN = ["French", "Italian", "German", "Spanish", "Polish"]
WRAPPED_V10 = (2_211_279, "6d6d52e549aecae580c1c8e44ecc95c6")
WRAPPED_V11_MD5 = "0a79e6487d1a564fc40b60bc5161b049"
PL = "blife11pl.zip"
# Each language's own folder of web links, in its Ess_ group.
LINKS = {"French": "Liens Web", "Italian": "Collegamenti web", "German": "Internet Links",
         "Spanish": "enlaces de Internet", "Polish": "Web Links"}


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for piece in iter(lambda: fh.read(1 << 20), b""):
            h.update(piece)
    return h.hexdigest()


def recognised():
    with disc.open_source(EURO_DISC_IMAGE) as source:
        return disc.recognise(source, disc.load_manifest(ENGLISH))


def test_the_european_disc_is_recognised():
    r = recognised()
    assert r.ok, r.messages
    assert (r.layout.name, r.version, r.protected) == ("euro", "1.0", True)
    assert r.languages == EUROPEAN
    assert r.messages == ["Beach Life, European disc, version 1.0",
                          "Its languages: French, Italian, German, Spanish, Polish.",
                          preflight.V10_NOTICE, preflight.PROTECTED_ADVISORY]
    for name in EUROPEAN:
        files = {p: (s, m) for p, s, m in r.files[name].files}
        assert files["BeachLife.exe"] == WRAPPED_V10, name
        assert f"{LINKS[name]}/Eidos.url" in files, name
        assert not any(p.split("/")[0] in set(LINKS.values()) - {LINKS[name]}
                       for p in files), name
        assert not any(p.lower().startswith("autorun.") for p in files), name


@pytest.mark.slow
def test_the_european_unpack_takes_one_language(tmp_path):
    """Polish only, every file checked; only the cabinet is read."""
    target = tmp_path / "game"
    read = []
    with disc.open_source(EURO_DISC_IMAGE) as source:
        r = disc.recognise(source, disc.load_manifest(ENGLISH))
        real = source.read

        def recording(name, offset=0, length=None):
            read.append(name)
            return real(name, offset, length)
        source.read = recording
        disc.unpack(source, target, r, "Polish", lambda m: None, lambda *a: None)
    ini = (target / "BeachLife.ini").read_bytes()
    assert b"Language=5" in ini
    for name, folder in LINKS.items():
        assert (target / folder).is_dir() == (name == "Polish"), folder
    assert not (target / "autorun.inf").exists() and not (target / "autorun.exe").exists()
    assert (md5(target / "BeachLife.exe"), (target / "BeachLife.exe").stat().st_size) == \
        (WRAPPED_V10[1], WRAPPED_V10[0])
    files = [p for p in target.rglob("*") if p.is_file()]
    assert len(files) == len(r.files["Polish"].files)
    # Every path read is the cabinet's: its header, its volumes, or a loose
    # file one of the unpacked groups names.
    named = {p.lower() for p, _, _ in r.files["Polish"].files}
    for name in set(read):
        assert (name in ("data1.hdr",) or (name.startswith("data") and name.endswith(".cab"))
                or name.lower() in named), name
    assert preflight.check(target, PAYLOAD / "ble").needs_update


def no_network(*_a, **_k):
    raise OSError("no network in the tests")


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """The launcher's data folder in tmp with the official patch in its
    cache, an opener that always fails, the game never running."""
    if not PAYLOAD.is_dir():
        pytest.skip("no payload/ -- run tools/build_payload.py")
    if not have_patch(PL):
        pytest.skip(f"needs {PL} in {PATCH_ZIPS} (BEACHLIFE_PATCH_ZIPS)")
    data = tmp_path / "launcher-data"
    (data / "patches").mkdir(parents=True)
    shutil.copy2(PATCH_ZIPS / PL, data / "patches" / PL)
    monkeypatch.setattr(platforms.current(), "data_dir", lambda *a, **k: data,
                        raising=False)
    monkeypatch.setattr(net, "default_opener", lambda: no_network)
    monkeypatch.setattr(platforms.current(), "game_running",
                        lambda game_dir, processes=None: False, raising=False)
    return data


def install_from_the_disc(tmp_path, language):
    game = tmp_path / "game"
    log = []
    asked = []
    ok = runner.install_from_disc(EURO_DISC_IMAGE, game, PAYLOAD, steps.Options(),
                                  log.append, lambda *a: None, language=language,
                                  pick_patch=lambda pinned: asked.append(pinned.name))
    return ok, game, log, asked


@pytest.mark.slow
def test_euro_disc_to_remastered(tmp_path, offline):
    ok, game, log, asked = install_from_the_disc(tmp_path, "Polish")
    assert ok, "\n".join(log[-40:])
    made = manifest.read(game)
    assert made.edition == "Polish"
    assert md5(game / "BeachLife.exe") == WRAPPED_V11_MD5
    assert asked == []
    assert any(f"official patch {PL}" in m for m in log), log
    print("languages:", made.languages)


@pytest.mark.slow
def test_euro_disc_french_to_remastered(tmp_path, offline):
    """A French unpack: the Polish patch, the one candidate, updates it (it
    covers every language's files of this pressing)."""
    ok, game, log, asked = install_from_the_disc(tmp_path, "French")
    assert ok, "\n".join(log[-40:])
    made = manifest.read(game)
    assert made.edition == "French"
    assert md5(game / "BeachLife.exe") == WRAPPED_V11_MD5
    assert asked == []
    print("languages:", made.languages)
    print("\n".join(m for m in log if "patch" in m))
