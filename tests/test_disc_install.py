"""Install the game from a disc image, then remaster it."""
import shutil

from discfix import build_disc
from paths import GAME_ROOT
from test_runner import make_payload, needs_pristine, quiet

from installer import cli, manifest, preflight, runner, steps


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
    other, _ = build_disc(tmp_path / "other", {"BeachLife.exe": b"MZ", "Data/x": b"1"})
    logged = []
    assert runner.install_from_disc(other, tmp_path / "game", payload, steps.Options(),
                                    logged.append, lambda *a: None) is False
    assert not (tmp_path / "game").exists()
    assert any("another version of Beach Life" in m for m in logged)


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
def test_cli_installs_from_a_disc(tmp_path, monkeypatch):
    iso, payload, _ = disc_and_payload(tmp_path)
    monkeypatch.setattr(steps, "build", lambda *a, **k: [])
    rc = cli.main(["--from-disc", str(iso), "--game-dir", str(tmp_path / "game"),
                   "--payload-dir", str(payload), "--quiet"])
    assert rc == 0 and (tmp_path / "game" / "BeachLife.exe").is_file()
