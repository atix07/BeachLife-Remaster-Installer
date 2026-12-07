"""The player's real disc, end to end. Skipped without the disc image."""
import pytest

from installer import disc, preflight, runner, steps
from tests.paths import DISC_IMAGE, GAME_ROOT, PAYLOAD, ROOT, have_disc

pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not have_disc(), reason="no Beach Life disc image")]
MANIFEST = ROOT / "installer" / "data" / "disc" / "english.json"


def test_the_real_disc_unpacks_to_a_clean_install(tmp_path):
    m = disc.load_manifest(MANIFEST)
    target = tmp_path / "game"
    with disc.open_source(DISC_IMAGE) as src:
        disc.unpack(src, target, m, lambda s: None, lambda *a: None)
    files = [p for p in target.rglob("*") if p.is_file()]
    assert len(files) == 214 and sum(p.stat().st_size for p in files) == 905_639_893
    for d in m.dirs:
        assert (target / d).is_dir()
    report = preflight.check(target)
    assert report.state is preflight.State.FRESH and report.edition == "English"


@pytest.mark.skipif(not (PAYLOAD / "disc" / "english.json").is_file(),
                    reason="payload not built: python tools/build_payload.py")
def test_a_disc_install_builds_the_same_exe_as_the_development_build(tmp_path):
    target = tmp_path / "game"
    ok = runner.install_from_disc(DISC_IMAGE, target, PAYLOAD, steps.Options(),
                                  lambda s: None, lambda *a: None)
    assert ok
    assert preflight.md5_of(target / "BeachLife.exe") == preflight.md5_of(GAME_ROOT / "BeachLife.exe")
    assert preflight.md5_of(target / "BeachLife-backup.exe") == preflight.PRISTINE_EXE_MD5
