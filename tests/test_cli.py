"""The command line's language and patch-file choices (every-copy plan,
Task 7): `--language NAME` (an edition, any case) picks a disc's language
group, or the language a folder is remastered in; `--patch-file PATH` is the
official 1.1 patch the player has, handed to the fetcher (which checks its
md5) when the download fails. No network: the pinned patch has no source."""
import hashlib
import json

import pytest

from test_disc import FR_INI
from test_disc_install import PL_INI, euro_disc

from installer import cli, editions, patch_fetch, runner, steps

NAME = "p.zip"
BODY = b"PK\x03\x04" + bytes(range(256)) * 40


@pytest.fixture
def pinned(tmp_path, monkeypatch):
    """patch_fetch's list: one patch, `p.zip`, with no download source."""
    path = tmp_path / "patches.json"
    path.write_text(json.dumps({"patches": {NAME: {
        "size": len(BODY), "md5": hashlib.md5(BODY).hexdigest(),
        "sources": []}}}))
    monkeypatch.setattr(patch_fetch, "default_pinned_path", lambda: path)
    return patch_fetch.load_pinned()[NAME]


@pytest.fixture
def payload(tmp_path):
    folder = tmp_path / "payload"
    folder.mkdir()
    return folder


def _fetching_install(data, got):
    """runner.install as far as the fetch: the patch through
    patch_fetch.get with the CLI's pick_patch."""
    def install(game, payload, options, log, progress, on_refused=None,
                pick_patch=None):
        try:
            got.append(patch_fetch.get(NAME, data, log, pick_file=pick_patch))
        except patch_fetch.FetchError as exc:
            got.append(exc)
        return True
    return install


def test_cli_patch_file_is_used(tmp_path, monkeypatch, pinned, payload):
    good = tmp_path / "my copy of the patch.zip"
    good.write_bytes(BODY)
    data, got = tmp_path / "data", []
    monkeypatch.setattr(runner, "install", _fetching_install(data, got))
    assert cli.main(["--game-dir", str(tmp_path), "--payload-dir",
                     str(payload), "--patch-file", str(good), "--quiet"]) == 0
    (kept,) = got
    assert kept == data / "patches" / NAME and kept.read_bytes() == BODY


def test_cli_patch_file_is_checked(tmp_path, monkeypatch, pinned, payload):
    """The fetcher still checks the file's md5: a wrong one is named."""
    wrong = tmp_path / "other.zip"
    wrong.write_bytes(BODY[:-1] + b"x")
    data, got = tmp_path / "data", []
    monkeypatch.setattr(runner, "install", _fetching_install(data, got))
    cli.main(["--game-dir", str(tmp_path), "--payload-dir", str(payload),
              "--patch-file", str(wrong), "--quiet"])
    (exc,) = got
    assert str(exc) == patch_fetch.WRONG_PICK.format(file="other.zip", name=NAME)
    assert not (data / "patches" / NAME).exists()


OTHER = "q.zip"
OTHER_BODY = b"PK\x03\x04" + bytes(range(255, -1, -1)) * 40


@pytest.fixture
def two_pinned(tmp_path, monkeypatch):
    """Two patches, as a European copy's candidates: p.zip first, q.zip."""
    path = tmp_path / "patches.json"
    path.write_text(json.dumps({"patches": {
        name: {"size": len(body), "md5": hashlib.md5(body).hexdigest(),
               "sources": []}
        for name, body in ((NAME, BODY), (OTHER, OTHER_BODY))}}))
    monkeypatch.setattr(patch_fetch, "default_pinned_path", lambda: path)


def _both(data, got):
    """runner.install as far as the fetch of two candidates, in order."""
    def install(game, payload, options, log, progress, on_refused=None,
                pick_patch=None):
        for name in (NAME, OTHER):
            try:
                got.append(patch_fetch.get(name, data, log,
                                           pick_file=pick_patch))
            except patch_fetch.FetchError as exc:
                got.append(exc)
        return True
    return install


def test_the_patch_file_goes_only_to_its_own_candidate(
        tmp_path, monkeypatch, two_pinned, payload, capsys):
    """Pre-review Fix B: the file is hashed once and offered only to the
    candidate whose pinned md5 it has; the other is told nothing, so no
    wrong-file sentence is logged for it."""
    mine = tmp_path / "q copy.zip"
    mine.write_bytes(OTHER_BODY)
    data, got, hashed = tmp_path / "data", [], []
    real = cli._md5_of
    monkeypatch.setattr(cli, "_md5_of",
                        lambda path: hashed.append(path) or real(path))
    monkeypatch.setattr(runner, "install", _both(data, got))
    cli.main(["--game-dir", str(tmp_path), "--payload-dir", str(payload),
              "--patch-file", str(mine)])
    first, second = got
    assert str(first) == patch_fetch.DOWNLOAD_FAILED.format(name=NAME,
                                                           size=len(BODY))
    assert second == data / "patches" / OTHER
    assert second.read_bytes() == OTHER_BODY
    assert "is not the official patch" not in capsys.readouterr().out
    assert len(hashed) == 1


def test_a_patch_file_of_no_candidate_is_named_wrong_for_the_first(
        tmp_path, monkeypatch, two_pinned, payload):
    wrong = tmp_path / "other.zip"
    wrong.write_bytes(b"PK\x03\x04 not a patch")
    data, got = tmp_path / "data", []
    monkeypatch.setattr(runner, "install", _both(data, got))
    cli.main(["--game-dir", str(tmp_path), "--payload-dir", str(payload),
              "--patch-file", str(wrong), "--quiet"])
    first, second = got
    assert str(first) == patch_fetch.WRONG_PICK.format(file="other.zip",
                                                       name=NAME)
    assert str(second) == patch_fetch.DOWNLOAD_FAILED.format(
        name=OTHER, size=len(OTHER_BODY))
    assert not (data / "patches" / NAME).exists()


def test_without_a_patch_file_the_cli_says_how_to_give_one(
        tmp_path, monkeypatch, pinned, payload, capsys):
    data, got = tmp_path / "data", []
    monkeypatch.setattr(runner, "install", _fetching_install(data, got))
    cli.main(["--game-dir", str(tmp_path), "--payload-dir", str(payload)])
    (exc,) = got
    assert str(exc) == patch_fetch.DOWNLOAD_FAILED.format(name=NAME,
                                                          size=len(BODY))
    assert f"If you have {NAME}, run again with --patch-file" in (
        capsys.readouterr().out)


def test_every_install_gets_pick_patch(tmp_path, monkeypatch, payload):
    seen = []
    monkeypatch.setattr(runner, "install",
                        lambda *a, pick_patch=None, **k: seen.append(pick_patch)
                        or True)
    monkeypatch.setattr(runner, "install_from_disc",
                        lambda *a, pick_patch=None, **k: seen.append(pick_patch)
                        or True)
    cli.main(["--game-dir", str(tmp_path), "--payload-dir", str(payload),
              "--quiet"])
    cli.main(["--game-dir", str(tmp_path / "new"), "--payload-dir",
              str(payload), "--from-disc", "d.iso", "--quiet"])
    assert len(seen) == 2 and all(callable(p) for p in seen)


@pytest.mark.parametrize("given, ini", [("polish", PL_INI), ("FRENCH", FR_INI)])
def test_cli_language_selects_the_group(tmp_path, monkeypatch, given, ini):
    """The real unpack of a European disc: the language's own group (its
    BeachLife.ini) is what lands in the folder."""
    iso, payload = euro_disc(tmp_path)
    calls = []
    monkeypatch.setattr(runner, "install",
                        lambda game, payload, options, *a, **k:
                        calls.append(options) or True)
    game = tmp_path / "game"
    assert cli.main(["--from-disc", str(iso), "--game-dir", str(game),
                     "--payload-dir", str(payload), "--language", given,
                     "--quiet"]) == 0
    assert (game / "BeachLife.ini").read_bytes() == ini
    # the unpacked INI says the language; the remaster keeps it
    assert [o.language for o in calls] == [""]


def test_cli_language_is_passed_to_the_disc_install(tmp_path, monkeypatch,
                                                    payload):
    seen = []
    monkeypatch.setattr(runner, "install_from_disc",
                        lambda *a, language="", **k: seen.append(language) or True)
    cli.main(["--game-dir", str(tmp_path / "new"), "--payload-dir",
              str(payload), "--from-disc", "d.iso", "--language", "gErMaN",
              "--quiet"])
    cli.main(["--game-dir", str(tmp_path / "new2"), "--payload-dir",
              str(payload), "--from-disc", "d.iso", "--quiet"])
    assert seen == ["German", ""]


def test_cli_language_sets_a_folders_language(tmp_path, monkeypatch, payload):
    seen = []
    monkeypatch.setattr(runner, "install",
                        lambda game, payload, options, *a, **k:
                        seen.append(options.language) or True)
    cli.main(["--game-dir", str(tmp_path), "--payload-dir", str(payload),
              "--language", "polish", "--quiet"])
    cli.main(["--game-dir", str(tmp_path), "--payload-dir", str(payload),
              "--quiet"])
    assert seen == ["Polish", ""]


def test_an_unknown_language_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.parse_args(["--game-dir", "X", "--language", "Klingon"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "Klingon" in err
    for edition in editions.EDITIONS:
        assert edition.name in err


def test_the_help_names_both_options():
    text = cli.build_parser().format_help()
    assert "--language" in text and "--patch-file" in text
    assert steps.Options().language == ""
