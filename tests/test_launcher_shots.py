"""tools/launcher_shots.py: the owner's screenshots, one per launcher state.

The grab itself (the screen under the window) is replaced: these tests check
that each state is reached, that what it shows is the product's own text
(the real preflight, classify and runner, M12), and that the stand-ins are
undone, not what the pixels look like (the owner reviews those)."""
import sys

import pytest

tk = pytest.importorskip("tkinter")

from paths import ROOT                                           # noqa: E402

sys.path.insert(0, str(ROOT / "tools"))
import launcher_shots as shots                                   # noqa: E402

from installer import gui, launcher_state, preflight, steps      # noqa: E402
from installer import gui_layout  # noqa: E402
from installer import runner  # noqa: E402


def test_the_states_are_the_briefs_in_order(capsys):
    assert shots.STATES == (
        "first-start-nothing", "first-start-found", "disc-chosen",
        "installing", "options-over-ready", "ready", "outdated",
        "failed-update", "refused-restart-admin", "disc-languages",
        "first-start-v10", "options-language")
    assert shots.main(["--list"]) == 0
    assert capsys.readouterr().out.split() == [
        f"{n}-{name}" for n, name in enumerate(shots.STATES, 1)]


def _tile(w):
    c = w.canvas
    return "".join(c.itemcget(i, "text") for i in c.find_withtag("tile-folder")
                   if c.type(i) == "text")


def _real():
    return (gui.platforms.current, gui.launcher_state.classify,
            gui.launcher_state.check_run, runner.install, gui._scale_for,
            gui_layout._is_dir, steps.build, preflight.writable,
            launcher_state.disc.open_source, launcher_state.disc.recognise)


@pytest.mark.skipif(not shots.PRISTINE.is_file(),
                    reason="no pristine exe to build the shots' folders")
def test_each_state_is_reached_from_the_products_own_text(monkeypatch,
                                                          tmp_path, tk_root):
    seen, tiles, logs, docks, languages = {}, {}, {}, {}, {}

    def grab(self, path):
        w = self.win
        main = w.named.get("main")
        row = w.named.get("disc-language") or w.named.get("language")
        if row is not None:
            languages[path.name] = list(row.values)
        if w.dock_detail_id is not None:
            docks[path.name] = w.canvas.itemcget(w.dock_detail_id, "text")
        title = w.dock_title_id if w.screen != "installing" else w.step_id
        seen[path.name] = (w.screen, w.panel, main.label if main else None,
                           w.canvas.itemcget(title, "text"))
        tiles[path.name] = _tile(w)
        logs[path.name] = list(w.log_lines)
        return w.width, w.height
    monkeypatch.setattr(shots.Shot, "grab", grab)
    work = tmp_path / "work"
    work.mkdir()
    def mkdtemp(prefix=""):
        made = work / f"{prefix}{len(seen)}"
        made.mkdir()
        return str(made)
    monkeypatch.setattr(shots.tempfile, "mkdtemp", mkdtemp)
    real = _real()
    assert shots.main(["--out", str(tmp_path / "out")], master=tk_root) == 0
    assert _real() == real
    assert list(work.iterdir()) == []            # the game folders are gone
    plan = shots.real_plan(shots.make_game(tmp_path / "plan", shots.GAME),
                           gui.cli.default_payload_dir())
    restart = ("RESTART AS ADMINISTRATOR"
               if gui.platforms.current().can_elevate()
               else "CHOOSE ANOTHER FOLDER")
    assert seen == {
        "1-first-start-nothing.png": ("home", None, "INSTALL",
                                      "Where is your Beach Life?"),
        "2-first-start-found.png": ("home", None, "INSTALL REMASTER",
                                    "Not remastered yet"),
        "3-disc-chosen.png": ("home", None, "INSTALL", "Ready to install"),
        "4-installing.png": ("installing", None, None,
                             plan[shots.INSTALLING_AT - 1]),
        "5-options-over-ready.png": ("home", "options", "PLAY",
                                     "Ready to play"),
        "6-ready.png": ("home", None, "PLAY", "Ready to play"),
        "7-outdated.png": ("home", None, "UPDATE",
                           f"Remaster 1.1 installed; this launcher has "
                           f"{shots.VERSION}"),
        "8-failed-update.png": ("failed", None, "BACK", "The update failed."),
        "9-refused-restart-admin.png": ("home", None, restart,
                                        "This folder cannot be written to…"),
        "10-disc-languages.png": ("home", None, "INSTALL", "Ready to install"),
        "11-first-start-v10.png": ("home", None, "INSTALL REMASTER",
                                   "Not remastered yet"),
        "12-options-language.png": ("home", "options", "PLAY",
                                    "Ready to play"),
    }
    # the new shots' own words: the European disc's languages, preflight's
    # v1.0 notice (whole) and the protected line, Options -> Language
    assert languages["10-disc-languages.png"] == (
        ["French", "Italian", "German", "Spanish", "Polish"])
    assert tiles["11-first-start-v10.png"].endswith(preflight.V10_NOTICE)
    assert docks["11-first-start-v10.png"] == preflight.PROTECTED_ADVISORY
    assert languages["12-options-language.png"] == (
        ["French", "Italian", "German", "Spanish", "Polish"])
    assert shots.INSTALLING_AT and plan[shots.INSTALLING_AT - 1] == (
        "Building the 1.25x HUD")
    # preflight's own lines, not the tool's
    assert "Beach Life v1.1, original and unmodified." in tiles[
        "2-first-start-found.png"]
    assert "✓ Found it: " + shots.FOUND in tiles["2-first-start-found.png"]
    nine = tiles["9-refused-restart-admin.png"]
    assert nine.endswith("move the game out of Program Files.")
    assert "original and unmodified" not in nine
    # the real runner's words for the failed update, the folder as shown
    eight = logs["8-failed-update.png"]
    assert "Rolled back. Your game is as it was." in eight
    assert f"FAILED at step {shots.FAIL_AT}: {plan[shots.FAIL_AT - 1]}" in eight
    assert not any("blr-shots-" in line for line in eight)


def test_the_shots_never_touch_the_real_settings(tmp_path):
    """M7: `data_dir` was faked but not `config_dir`, so the tool read (and
    could overwrite) the developer's real launcher.json."""
    fake = shots._platform(None, tmp_path)
    assert fake.data_dir() == tmp_path
    assert fake.config_dir() == tmp_path
