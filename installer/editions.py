"""The six language editions, and how the English script patches reach them.

ONE EXE, SIX LANGUAGES
----------------------
There is one international build. `[Language] Language=N` in BeachLife.ini
is read at four switches in the exe:

    text      0x004E2625  jump table -> data/text_<x>.uni   (.ble on disk)
    MainMenu  0x004E8F50  jump table -> MainMenu[_xxx].PIS
    GUI       0x004E9CE8  == 5 -> GUI_Polish.PIS, else GUI.PIS
    gamewon   0x004E8788  == 5 -> gamewon_pol.pis, else gamewon.pis

Anything outside 1..5 is English (`ja` is unsigned, so negatives too).
`Intro.ble` is shared by every language.

HOW A LOCALISED SCRIPT IS PATCHED
---------------------------------
The remaster's script changes are forward-only patches built against the
ENGLISH scripts. A localised edition loads its own `MainMenu_xxx.ble` (and,
for Polish, `gamewon_pol.ble`), and those differ from English in two ways
that are known in advance, both measured on the English install, which
carries every language's assets:

* **Button sprites.** The archive holds every front-end button in six
  variants, `UI3_fe_mm_start_e/_f/_i/_g/_s/_p`. All six of every button are
  the SAME SIZE, stream for stream, so the remaster's 1080p layout -- which
  is positioned by sprite size -- carries over unchanged.
* **Polish fonts.** `Data/Fonts` ships a `GuiFontPol*` twin of every stock
  font. Those atlases are indexed by **CP1250** -- slot 0xB3 is `ł`, where
  the CP1252 atlases have `³` -- which is why the generated front-end fonts
  must be built from them, in CP1250, for Polish.

So a localised script is mapped onto its English names, the English patch is
applied with every replaced line verified by digest, and the result is
mapped back. The mapping is checked to be exactly reversible before it is
used. Lines the remaster does not touch may differ from English (that is
what a translation is) and are kept as the player's own -- `strict=False` in
`ble_diff.apply_diff`. Lines it DOES replace must match exactly, so a script
with a different layout is refused, never patched "near" the right place.

`check_scripts()` runs all of that on bytes in memory, which is how preflight
can say whether an edition is installable without writing anything.
"""
import re
from dataclasses import dataclass
from pathlib import Path

from installer import ble_diff

GUI_DIR = Path("Data") / "Script" / "GUI"

# Every front-end button the remaster's MainMenu patch names. Each exists in
# all six language variants, at identical sizes. tests/test_editions.py
# asserts this list covers every `_e` sprite in the shipped patch.
BUTTON_BASES = (
    "UI3_fe_mm_start", "UI3_fe_mm_sandbox", "UI3_fe_mm_load",
    "UI3_fe_mm_extras", "UI3_fe_mm_exit",
    "UI3_fe_ss_back", "UI3_fe_ss_letsgo",
    "UI3_fe_ex_credits", "UI3_fe_ex_reset", "UI3_fe_ex_back",
)

# The stock fonts that have a GuiFontPol* twin in Data/Fonts.
POLISH_FONTS = ("GuiFont7", "GuiFont8", "GuiFont8b", "GuiFont12b", "GuiFont14b")


@dataclass(frozen=True)
class Edition:
    index: int          # [Language] Language=
    name: str
    text: str           # Data/<text>
    main_menu: str      # Data/Script/GUI/<main_menu>
    gamewon: str        # Data/Script/GUI/<gamewon>
    suffix: str         # the button sprites' language letter
    codepage: str       # what the edition's font atlases are indexed by
    font_family: str    # "GuiFont" or "GuiFontPol" -- the generated fonts' source

    def script_for(self, english_name: str) -> str:
        """The file this edition loads in place of an English script."""
        return {"MainMenu.ble": self.main_menu,
                "gamewon.ble": self.gamewon}.get(english_name, english_name)

    def sprite(self, english_name: str) -> str:
        """`ui3_fe_ss_back_e` -> this edition's variant of it."""
        if not english_name.endswith("_e"):
            raise ValueError(f"{english_name} is not a language sprite")
        return english_name[:-1] + self.suffix

    @property
    def is_english(self) -> bool:
        return self.index == 0


EDITIONS = (
    Edition(0, "English", "text_uk.ble", "MainMenu.ble", "gamewon.ble",
            "e", "cp1252", "GuiFont"),
    Edition(1, "French", "text_french.ble", "MainMenu_fre.ble", "gamewon.ble",
            "f", "cp1252", "GuiFont"),
    Edition(2, "Italian", "text_italian.ble", "MainMenu_ita.ble", "gamewon.ble",
            "i", "cp1252", "GuiFont"),
    Edition(3, "German", "text_german.ble", "MainMenu_ger.ble", "gamewon.ble",
            "g", "cp1252", "GuiFont"),
    Edition(4, "Spanish", "text_spanish.ble", "MainMenu_spa.ble", "gamewon.ble",
            "s", "cp1252", "GuiFont"),
    Edition(5, "Polish", "text_polish.ble", "MainMenu_pol.ble",
            "gamewon_pol.ble", "p", "cp1250", "GuiFontPol"),
)
ENGLISH = EDITIONS[0]
TEXT_FILES = tuple(e.text for e in EDITIONS)


def by_name(name: str | None) -> Edition:
    for edition in EDITIONS:
        if edition.name == name:
            return edition
    return ENGLISH


# --- the name mapping ------------------------------------------------------

def _token(name: str) -> re.Pattern:
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")


def _pairs(edition: Edition, text: str) -> list[tuple[str, str]]:
    """(localised name, English name) for every name this file must swap.

    Buttons are always swapped for a non-English edition. Fonts only when
    the file actually declares the Polish twins -- whether MainMenu_pol does
    is not known, so it is read from the file rather than assumed.
    """
    pairs = []
    if not edition.is_english:
        pairs += [(f"{b}_{edition.suffix}", f"{b}_e") for b in BUTTON_BASES]
    if edition.font_family == "GuiFontPol" and any(
            _token(f"GuiFontPol{f[len('GuiFont'):]}").search(text)
            for f in POLISH_FONTS):
        pairs += [(f"GuiFontPol{f[len('GuiFont'):]}", f) for f in POLISH_FONTS]
    return pairs


def _swap(text: str, pairs, forward: bool) -> str:
    for local, english in pairs:
        old, new = (local, english) if forward else (english, local)
        text = _token(old).sub(new, text)
    return text


def apply_patch(original: bytes, diff_text: str, edition: Edition
                ) -> tuple[bytes, bool]:
    """Patch an edition's script. Returns (result, exact).

    `exact` is True when the script, mapped to English names, was
    byte-for-byte the English original -- the strongest result there is.
    False means every replaced line still matched, but some untouched line
    differs from English and was kept as it is.

    English is always strict, exactly as before this module existed.
    Raises `ble_diff.DiffError` if the script cannot be patched safely.
    """
    text = ble_diff.decode(original)
    pairs = _pairs(edition, text)
    for local, english in pairs:
        if _token(english).search(text):
            # The swap back would also rename this, which was not ours to
            # rename -- the mapping would not be reversible.
            raise ble_diff.DiffError(
                f"{english} already appears in it alongside {local}, so its "
                f"names cannot be mapped to English and back safely")

    english = ble_diff.encode(_swap(text, pairs, forward=True))
    exact = ble_diff.matches_exactly(english, diff_text)
    patched = ble_diff.apply_diff(english, diff_text,
                                  strict=edition.is_english or exact)
    return ble_diff.encode(_swap(ble_diff.decode(patched), pairs,
                                 forward=False)), exact


# --- what preflight and the installer use ----------------------------------

def patch_names(patch_dir) -> list[str]:
    """The English script names the payload has patches for."""
    directory = Path(patch_dir)
    if not directory.is_dir():
        return []
    return sorted(p.name[:-len(".diff")] for p in directory.glob("*.diff"))


def check_scripts(game_dir, edition: Edition, patch_dir, gui_dir=None,
                  require=True) -> tuple[list[str], list[str]]:
    """Dry-run every script patch for this edition. Writes nothing.

    `gui_dir` is the folder of scripts the install will really patch (the
    installer backup's, on a reinstall); the game's own by default. With
    `require=False` a missing script is left for the install to report.

    Returns (problems, notes). Any problem means installing would break the
    game's menus, so the folder must be refused.
    """
    problems, notes = [], []
    names = patch_names(patch_dir)
    if not names:
        return [f"the installer's script patches are missing from {patch_dir}"], []
    scripts = Path(gui_dir) if gui_dir is not None else Path(game_dir) / GUI_DIR
    for name in names:
        target = edition.script_for(name)
        path = scripts / target
        if not path.is_file():
            if require:
                problems.append(f"Data\\Script\\GUI\\{target} is missing")
            continue
        diff = (Path(patch_dir) / (name + ".diff")).read_text(
            encoding="latin-1")
        try:
            _, exact = apply_patch(path.read_bytes(), diff, edition)
        except (ble_diff.DiffError, UnicodeError) as exc:
            problems.append(f"{target}: {exc}")
            continue
        if not exact:
            notes.append(
                f"{target} differs from the English {name} outside the lines "
                f"the remaster changes; those lines are kept as they are.")
    return problems, notes
