"""finder: where the game is, found before the player has to look.

The 2002 setup records its folder under `Eidos Interactive\\<game>` value
`PATH`; Windows' uninstall list may hold another copy. Only folders that
hold a BeachLife.exe count, and nothing here may raise: a registry the
installer cannot read just means "not found".
"""
from pathlib import Path

from installer import finder

EIDOS = r"SOFTWARE\Eidos Interactive"
UNINSTALL = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"


class FakeReg:
    """(view, path) -> {"subkeys": [...], "values": {...}}"""

    def __init__(self, tree, fail=False):
        self.tree, self.fail = tree, fail

    def subkeys(self, path, view):
        if self.fail:
            raise OSError("denied")
        return list(self.tree.get((view, path), {}).get("subkeys", []))

    def value(self, path, name, view):
        if self.fail:
            raise OSError("denied")
        return self.tree.get((view, path), {}).get("values", {}).get(name)


def game(tmp_path, name="game"):
    d = tmp_path / name
    d.mkdir()
    (d / "BeachLife.exe").write_bytes(b"")
    return d


def test_eidos_path_found(tmp_path):
    g = game(tmp_path)
    reg = FakeReg({
        ("32", EIDOS): {"subkeys": ["Beach Life"]},
        ("32", EIDOS + r"\Beach Life"): {"values": {"PATH": str(g)}},
    })
    assert finder.find_game_dirs(reg=reg, likely=[]) == [g]


def test_uninstall_entry_found(tmp_path):
    g = game(tmp_path)
    key = UNINSTALL + r"\{F9657EF6}"
    reg = FakeReg({
        ("64", UNINSTALL): {"subkeys": ["{F9657EF6}", "Other"]},
        ("64", key): {"values": {"DisplayName": "Virtual Resort: Spring Break",
                                 "InstallLocation": str(g)}},
        ("64", UNINSTALL + r"\Other"): {"values": {"DisplayName": "Paint",
                                                   "InstallLocation": str(tmp_path)}},
    })
    assert finder.find_game_dirs(reg=reg, likely=[]) == [g]


def test_dirs_without_the_exe_are_skipped(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    reg = FakeReg({
        ("32", EIDOS): {"subkeys": ["Beach Life"]},
        ("32", EIDOS + r"\Beach Life"): {"values": {"PATH": str(empty)}},
    })
    assert finder.find_game_dirs(reg=reg, likely=[str(tmp_path / "nowhere")]) == []


def test_duplicates_collapse(tmp_path):
    g = game(tmp_path)
    key = UNINSTALL + r"\BL"
    reg = FakeReg({
        ("32", EIDOS): {"subkeys": ["Beach Life"]},
        ("32", EIDOS + r"\Beach Life"): {"values": {"PATH": str(g)}},
        ("32", UNINSTALL): {"subkeys": ["BL"]},
        ("32", key): {"values": {"DisplayName": "Beach Life",
                                 "InstallLocation": str(g).upper() + "\\"}},
    })
    assert finder.find_game_dirs(reg=reg, likely=[str(g)]) == [g]


def test_order_is_eidos_then_uninstall_then_likely(tmp_path):
    a, b, c = game(tmp_path, "a"), game(tmp_path, "b"), game(tmp_path, "c")
    reg = FakeReg({
        ("64", EIDOS): {"subkeys": ["Beach Life"]},
        ("64", EIDOS + r"\Beach Life"): {"values": {"PATH": str(a)}},
        ("32", UNINSTALL): {"subkeys": ["x"]},
        ("32", UNINSTALL + r"\x"): {"values": {"DisplayName": "beach life",
                                               "InstallLocation": str(b)}},
    })
    assert finder.find_game_dirs(reg=reg, likely=[str(c)]) == [a, b, c]


def test_registry_errors_mean_nothing_found(tmp_path):
    g = game(tmp_path)
    assert finder.find_game_dirs(reg=FakeReg({}, fail=True), likely=[str(g)]) == [g]


def test_real_registry_does_not_raise():
    found = finder.find_game_dirs()
    assert isinstance(found, list)
    assert all(isinstance(p, Path) and (p / "BeachLife.exe").is_file() for p in found)


def test_likely_dirs_are_the_usual_places():
    assert any("Program Files (x86)" in d for d in finder.LIKELY_DIRS)


def test_only_admin_written_places_are_found_without_asking(tmp_path, monkeypatch):
    """The installer runs elevated. A folder anyone can create (C:\Games,
    C:\Beach Life) is never pre-selected; it only seeds the folder picker.
    The registry (HKLM, written by the game's setup as administrator) and
    Program Files are trusted (security review of v1.2)."""
    assert all(d.lower().startswith(r"c:\program files") for d in finder.AUTO_DIRS)
    trusted, planted = game(tmp_path, "trusted"), game(tmp_path, "planted")
    monkeypatch.setattr(finder, "AUTO_DIRS", [str(trusted)])
    monkeypatch.setattr(finder, "LIKELY_DIRS", [str(planted), str(trusted)])
    assert finder.find_game_dirs(reg=FakeReg({})) == [trusted]
