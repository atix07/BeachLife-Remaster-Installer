"""The European v1.0 disc image (multi-language, SecuROM) is refused by name.

Skipped without the image (`BEACHLIFE_EURO_ISO`, default
`<game root>/Beachlife_PL.iso`). Reads the disc only; installs nothing.
"""
import pytest

from paths import EURO_DISC_IMAGE, ROOT, have_euro_disc

from installer import disc, preflight

pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not have_euro_disc(), reason="no European disc image")]


def test_the_real_european_disc_is_described():
    manifest = disc.load_manifest(ROOT / "installer" / "data" / "disc" / "english.json")
    with disc.open_source(EURO_DISC_IMAGE) as source:
        r = disc.recognise(source, manifest)
    assert not r.ok
    assert r.messages == [
        "This is the European Beach Life disc, version 1.0, copy-protected "
        "(SecuROM). " + disc.NEEDS_ENGLISH_CD,
        "Its languages: French, Italian, German, Spanish, Polish.",
        preflight.NEEDED_VERSION,
        preflight.PATCH_KEEPS_PROTECTION,
        preflight.OPENBEACH,
    ]
