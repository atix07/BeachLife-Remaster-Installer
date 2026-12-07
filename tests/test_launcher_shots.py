"""tools/launcher_shots.py: the owner's screenshots, one per launcher state.

The grab itself (the screen under the window) is replaced: these tests check
that each state is reached with the stand-ins, and that the stand-ins are
undone, not what the pixels look like (the owner reviews those)."""
import sys

import pytest

tk = pytest.importorskip("tkinter")

from paths import ROOT                                           # noqa: E402

sys.path.insert(0, str(ROOT / "tools"))
import launcher_shots as shots                                   # noqa: E402

from installer import gui                                        # noqa: E402


def test_the_states_are_the_briefs_in_order(capsys):
    assert shots.STATES == (
        "first-start-nothing", "first-start-found", "disc-chosen",
        "installing", "options-over-ready", "ready", "outdated",
        "failed-update", "refused-restart-admin")
    assert shots.main(["--list"]) == 0
    assert capsys.readouterr().out.split() == [
        f"{n}-{name}" for n, name in enumerate(shots.STATES, 1)]


def test_each_state_is_reached_and_the_stand_ins_undone(monkeypatch, tmp_path,
                                                        tk_root):
    seen = {}

    def grab(self, path):
        w = self.win
        main = w.named.get("main")
        title = w.dock_title_id if w.screen != "installing" else w.step_id
        seen[path.name] = (w.screen, w.panel, main.label if main else None,
                           w.canvas.itemcget(title, "text"))
        return w.width, w.height
    monkeypatch.setattr(shots.Shot, "grab", grab)
    real = (gui.platforms.current, gui.launcher_state.classify,
            gui.runner.install, gui._scale_for, gui._is_dir)
    assert shots.main(["--out", str(tmp_path)], master=tk_root) == 0
    assert (gui.platforms.current, gui.launcher_state.classify,
            gui.runner.install, gui._scale_for, gui._is_dir) == real
    assert seen == {
        "1-first-start-nothing.png": ("home", None, "INSTALL",
                                      "Where is your Beach Life?"),
        "2-first-start-found.png": ("home", None, "INSTALL REMASTER",
                                    "Not remastered yet"),
        "3-disc-chosen.png": ("home", None, "INSTALL", "Ready to install"),
        "4-installing.png": ("installing", None, None,
                             "Building the 1.25x HUD"),
        "5-options-over-ready.png": ("home", "options", "PLAY",
                                     "Ready to play"),
        "6-ready.png": ("home", None, "PLAY", "Ready to play"),
        "7-outdated.png": ("home", None, "UPDATE",
                           f"Remaster 1.1 installed; this launcher has "
                           f"{shots.VERSION}"),
        "8-failed-update.png": ("failed", None, "BACK", "The update failed."),
        "9-refused-restart-admin.png": ("home", None,
                                        "RESTART AS ADMINISTRATOR",
                                        "This folder cannot be written to…"),
    }
