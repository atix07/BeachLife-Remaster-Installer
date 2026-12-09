"""Install the game from a disc image, then remaster it."""
import shutil

import pytest

from discfix import build_disc
from paths import GAME_ROOT
from test_runner import make_payload, needs_pristine, quiet

from installer import cli, disc, manifest, preflight, runner, steps


def disc_and_payload(tmp_path):
    """A disc holding what `test_runner.make_installable` holds, plus
    Data/Temp, and a payload carrying the matching manifest."""
    exe = (GAME_ROOT / "BeachLife-backup.exe").read_bytes()
    files = {"BeachLife.exe": exe, "BeachLife.ini": b"[Video]\r\nResWidth=800\r\n",
             "Data/text_uk.ble": b"text", "Data/Sprites/BLSprite.hdr": b"hdr",
             "Data/Sprites/BLSprite.dat": b"dat"}
    iso, man = build_disc(tmp_path / "disc", files,
                          dirs=("Data/Temp", "Data/Screens", "Data/Fonts",
                                "Data/Script/GUI"))
    payload = make_payload(tmp_path)
    (payload / "disc").mkdir()
    shutil.copy2(man, payload / "disc" / "english.json")
    return iso, payload, files


def odd_disc(tmp_path):
    """A Beach Life disc in a layout the launcher does not know: refused."""
    iso, _ = build_disc(tmp_path / "other", {"BeachLife.exe": b"MZ", "Data/x": b"1"},
                        comp_group="Odd Comp", uncomp_group="Odd Uncomp",
                        extra_groups=[("Blanks", {"Music/x": b"x"})])
    return iso


@needs_pristine
def test_a_disc_becomes_a_remastered_game(tmp_path, monkeypatch):
    iso, payload, _ = disc_and_payload(tmp_path)
    ran = []
    monkeypatch.setattr(steps, "build",
                        lambda *a, **k: [steps.Step("one", lambda: ran.append(1))])
    seen = []
    ok = runner.install_from_disc(iso, tmp_path / "game", payload, steps.Options(),
                                  quiet, lambda i, n, label: seen.append((i, n, label)))
    assert ok and ran == [1]
    assert (tmp_path / "game" / "Data" / "Temp").is_dir()
    assert manifest.read(tmp_path / "game") is not None
    assert seen[0][2] == "Unpacking the game from your disc" and seen[0][1] == 9
    assert seen[-1] == (9, 9, "one")
    assert [i for i, _, _ in seen] == sorted(i for i, _, _ in seen)


@needs_pristine
def test_an_unrecognised_disc_writes_nothing(tmp_path):
    iso, payload, _ = disc_and_payload(tmp_path)
    other = odd_disc(tmp_path)
    logged = []
    assert runner.install_from_disc(other, tmp_path / "game", payload, steps.Options(),
                                    logged.append, lambda *a: None) is False
    assert not (tmp_path / "game").exists()
    assert any("in a layout the launcher cannot unpack" in m for m in logged)


@needs_pristine
def test_a_failed_remaster_leaves_the_original_game(tmp_path, monkeypatch):
    iso, payload, files = disc_and_payload(tmp_path)

    def boom():
        raise RuntimeError("step exploded")

    monkeypatch.setattr(steps, "build", lambda *a, **k: [steps.Step("bad", boom)])
    logged = []
    assert runner.install_from_disc(iso, tmp_path / "game", payload, steps.Options(),
                                    logged.append, lambda *a: None) is False
    assert (tmp_path / "game" / "BeachLife.exe").read_bytes() == files["BeachLife.exe"]
    assert preflight.check(tmp_path / "game", steps.ble_dir(payload)).ok
    assert any("only the remaster step failed" in m for m in logged)


def test_a_payload_without_the_manifest_says_so(tmp_path):
    iso, _ = build_disc(tmp_path / "d", {"BeachLife.exe": b"MZ"})
    logged = []
    assert runner.install_from_disc(iso, tmp_path / "game", make_payload(tmp_path),
                                    steps.Options(), logged.append,
                                    lambda *a: None) is False
    assert any("disc/english.json" in m for m in logged)
    assert not (tmp_path / "game").exists()


def test_a_disc_refused_before_the_unpack_is_a_refusal(tmp_path):
    iso, _ = build_disc(tmp_path / "d", {"BeachLife.exe": b"MZ"})
    got = []
    assert runner.install_from_disc(iso, tmp_path / "game", make_payload(tmp_path),
                                    steps.Options(), quiet, lambda *a: None,
                                    on_refused=got.append) is False
    assert [r.code for r in got] == ["refused"]
    assert "disc/english.json" in got[0].reason


@needs_pristine
def test_an_unrecognised_disc_is_a_refusal(tmp_path):
    iso, payload, _ = disc_and_payload(tmp_path)
    other = odd_disc(tmp_path)
    got = []
    assert runner.install_from_disc(other, tmp_path / "game", payload,
                                    steps.Options(), quiet, lambda *a: None,
                                    on_refused=got.append) is False
    assert [r.code for r in got] == ["refused"]


@needs_pristine
def test_a_remaster_refused_after_the_unpack_is_a_failure(tmp_path,
                                                         monkeypatch):
    """The unpack changed the target (the game is there now), so the
    remaster step's own refusal is not "nothing changed"."""
    iso, payload, _ = disc_and_payload(tmp_path)
    monkeypatch.setattr(runner.platforms.current(), "game_running",
                        lambda g, processes=None: True)
    got, logged = [], []
    assert runner.install_from_disc(iso, tmp_path / "game", payload,
                                    steps.Options(), logged.append,
                                    lambda *a: None,
                                    on_refused=got.append) is False
    assert got == []
    assert (tmp_path / "game" / "BeachLife.exe").is_file()
    assert any("only the remaster step failed" in m for m in logged)


def test_a_non_empty_target_is_refused_before_writing(tmp_path):
    iso, man = build_disc(tmp_path / "d", {"BeachLife.exe": b"MZ", "Data/a": b"1"})
    payload = make_payload(tmp_path)
    (payload / "disc").mkdir()
    shutil.copy2(man, payload / "disc" / "english.json")
    game = tmp_path / "game"
    game.mkdir()
    (game / "mine.txt").write_bytes(b"keep")
    logged = []
    assert runner.install_from_disc(iso, game, payload, steps.Options(),
                                    logged.append, lambda *a: None) is False
    assert [p.name for p in game.iterdir()] == ["mine.txt"]
    assert (game / "mine.txt").read_bytes() == b"keep"
    assert any("not empty" in m for m in logged)
    assert any("Nothing has been installed." in m for m in logged)


@needs_pristine
def test_cli_check_reports_recognition_only(tmp_path, capsys):
    iso, payload, _ = disc_and_payload(tmp_path)
    rc = cli.main(["--from-disc", str(iso), "--game-dir", str(tmp_path / "game"),
                   "--payload-dir", str(payload), "--check"])
    assert rc == 0 and "state: disc-ok" in capsys.readouterr().out
    assert not (tmp_path / "game").exists()
    junk = tmp_path / "junk.iso"
    junk.write_bytes(b"z" * 100000)
    rc = cli.main(["--from-disc", str(junk), "--game-dir", str(tmp_path / "game"),
                   "--payload-dir", str(payload), "--check"])
    assert rc == 1 and "state: disc-refused" in capsys.readouterr().out


@needs_pristine
def test_cli_says_how_to_retry_a_failed_remaster(tmp_path, monkeypatch, capsys):
    iso, payload, _ = disc_and_payload(tmp_path)

    def boom():
        raise RuntimeError("step exploded")

    monkeypatch.setattr(steps, "build", lambda *a, **k: [steps.Step("bad", boom)])
    rc = cli.main(["--from-disc", str(iso), "--game-dir", str(tmp_path / "game"),
                   "--payload-dir", str(payload)])
    out = capsys.readouterr().out
    assert rc == 1 and (tmp_path / "game" / "BeachLife.exe").is_file()
    assert out.rstrip().endswith("Run again without --from-disc to retry the remaster.")


def test_cli_points_a_folder_that_holds_the_game_at_the_plain_install(
        tmp_path, monkeypatch, capsys):
    game = tmp_path / "game"
    game.mkdir()
    (game / "beachlife.EXE").write_bytes(b"MZ")
    (game / "BeachLife.ini").write_bytes(b"")
    called = []
    monkeypatch.setattr(runner, "install_from_disc", lambda *a, **k: called.append(a))
    rc = cli.main(["--from-disc", str(tmp_path / "disc.iso"), "--game-dir", str(game),
                   "--payload-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert rc == 1 and called == []
    assert f"Beach Life is already in {game}. Leave out --from-disc to remaster it." in out
    assert "not empty" not in out and "Run again" not in out


def test_cli_still_calls_a_non_empty_folder_without_the_game_not_empty(tmp_path, capsys):
    iso, man = build_disc(tmp_path / "d", {"BeachLife.exe": b"MZ", "Data/a": b"1"})
    payload = make_payload(tmp_path)
    (payload / "disc").mkdir()
    shutil.copy2(man, payload / "disc" / "english.json")
    game = tmp_path / "game"
    game.mkdir()
    (game / "mine.txt").write_bytes(b"keep")
    rc = cli.main(["--from-disc", str(iso), "--game-dir", str(game),
                   "--payload-dir", str(payload)])
    out = capsys.readouterr().out
    assert rc == 1 and "not empty" in out
    assert "already in" not in out and "Run again" not in out


def test_the_help_names_what_from_disc_accepts(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert cli.DISC_PATH_IS in help_text and ".bin" not in help_text


@needs_pristine
def test_cli_installs_from_a_disc(tmp_path, monkeypatch):
    iso, payload, _ = disc_and_payload(tmp_path)
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])
    rc = cli.main(["--from-disc", str(iso), "--game-dir", str(tmp_path / "game"),
                   "--payload-dir", str(payload), "--quiet"])
    assert rc == 0 and (tmp_path / "game" / "BeachLife.exe").is_file()


# --- a European disc: one language, then the install (and its update) -------

PL_INI = b"[Language]\r\nLanguage=5\r\n"


def euro_disc(tmp_path):
    """A synthetic European disc (Polish and French) and a payload whose
    English manifest it is not."""
    from test_disc import _euro
    iso = _euro(tmp_path / "euro")
    _, man = build_disc(tmp_path / "en", {"BeachLife.exe": b"MZ" + b"e" * 100})
    payload = make_payload(tmp_path)
    (payload / "disc").mkdir()
    shutil.copy2(man, payload / "disc" / "english.json")
    return iso, payload


def test_a_european_disc_unpacks_the_chosen_language_then_installs(tmp_path, monkeypatch):
    iso, payload = euro_disc(tmp_path)
    calls = []

    def install(game_dir, payload_dir, options, log, progress, on_refused=None,
                pick_patch=None, on_updated=None):
        calls.append((game_dir, pick_patch, on_updated))
        return True
    monkeypatch.setattr(runner, "install", install)
    pick, told = object(), object()
    logged = []
    assert runner.install_from_disc(iso, tmp_path / "game", payload, steps.Options(),
                                    logged.append, lambda *a: None,
                                    language="Polish", pick_patch=pick,
                                    on_updated=told) is True
    assert calls == [(tmp_path / "game", pick, told)]
    assert (tmp_path / "game" / "BeachLife.ini").read_bytes() == PL_INI
    assert not (tmp_path / "game" / "Liens Web").exists()
    assert "Beach Life, European disc" in logged


def test_a_language_the_disc_lacks_is_refused_before_writing(tmp_path):
    iso, payload = euro_disc(tmp_path)
    got = []
    assert runner.install_from_disc(iso, tmp_path / "game", payload, steps.Options(),
                                    quiet, lambda *a: None, on_refused=got.append,
                                    language="German") is False
    assert [r.code for r in got] == ["refused"]
    assert "German is not one of this disc's languages" in got[0].reason
    assert not (tmp_path / "game").exists()


def test_a_bad_language_group_fails_cleanly_through_the_runner(tmp_path, monkeypatch):
    """Review Focus 5, end to end: the reason names the file, nothing is
    installed, and the target is as it was found."""
    iso, payload = euro_disc(tmp_path)
    real_open = disc.open_source

    def failing_source(path):
        src = real_open(path)
        real = src.read
        start = min(f.offset for f in disc.Cabinet(real("data1.hdr")).groups["Ess_Polish"])

        def read(name, offset=0, length=None):
            if name == "data1.cab" and offset >= start:
                raise OSError("the drive stopped reading")
            return real(name, offset, length)
        src.read = read
        return src
    monkeypatch.setattr(disc, "open_source", failing_source)
    monkeypatch.setattr(runner, "install", lambda *a, **k: pytest.fail("installed"))
    game = tmp_path / "game"
    game.mkdir()
    before = sorted(p.name for p in tmp_path.iterdir())
    logged = []
    assert runner.install_from_disc(iso, game, payload, steps.Options(), logged.append,
                                    lambda *a: None, language="Polish") is False
    assert any("the drive stopped reading" in m and
               ("BeachLife.ini" in m or "Web Links/Eidos.url" in m) for m in logged), logged
    assert "Nothing has been installed." in logged
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    assert game.is_dir() and not any(game.iterdir())
