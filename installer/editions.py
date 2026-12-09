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

THE REAL LOCALISED MENUS HAVE THEIR OWN PATCHES
-----------------------------------------------
The real `MainMenu_fre/ita/ger/spa/pol.ble` (v1.1, read from a European copy)
differ from English in more than the names: a three-line `/// <LANGUAGE>`
banner after the font lines (245 lines against 242), a wider
`SANDBOX_TITLE` box for the wider localised sandbox labels, and whitespace
(one tab, trailing spaces) inside lines the remaster replaces. A name mapping
cannot verify those replaced lines without carrying the English original
text, so each real localised menu has its own forward-only patch, in
`<patch dir>/localised/<file>.diff`, authored from the real file by
`tools/make_ble_diffs.py --localised` and applied exactly like English's:
whole-file sha256 both ways when the file is that one, else every replaced
line by digest with untouched lines kept. Its result is the English remaster
in the edition's names, its own banner kept, and the sandbox label in a 1080p
box sized for the localised sprites. A script without a patch of its own
(Polish's `gamewon_pol.ble`) takes the mapping.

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

# (English font, its Polish twin): the stock fonts' GuiFontPol* twins in
# Data/Fonts, and the generated front-end fonts, which Polish takes from its
# own CP1250 atlases (GuiFontPol8/8b) under its own names, so that the other
# languages' FeFont16/16b, from GuiFont8/8b, can sit beside them.
POLISH_FONTS = (
    ("GuiFont7", "GuiFontPol7"), ("GuiFont8", "GuiFontPol8"),
    ("GuiFont8b", "GuiFontPol8b"), ("GuiFont12b", "GuiFontPol12b"),
    ("GuiFont14b", "GuiFontPol14b"), ("Photo16", "PhotoPol16"),
    ("FeFont16", "FeFontPol16"), ("FeFont16b", "FeFontPol16b"),
)
# The generated ones among them: made by the install, not in a stock folder.
GENERATED_FONTS = ("FeFont16", "FeFont16b")

# The folder, beside the English patches, of the patches made for one
# edition's own script (`MainMenu_fre.ble.diff`, ...).
LOCALISED_DIR = "localised"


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

    def font(self, english_name: str) -> str:
        """The font this edition's scripts name in place of an English one:
        `FeFont16` -> `FeFontPol16` for Polish, unchanged otherwise."""
        if self.font_family == "GuiFontPol":
            return dict(POLISH_FONTS).get(english_name, english_name)
        return english_name

    @property
    def hud(self) -> str:
        """The in-game HUD script this edition loads (the exe's `== 5`)."""
        return "GUI_Polish.ble" if self.index == 5 else "GUI.ble"

    @property
    def own_fonts(self) -> tuple[str, ...]:
        """The stock fonts this edition's scripts name that an English folder
        may not have: Polish's twins (PhotoPol16 is not in an English
        install). Each is three files in Data/Fonts."""
        if self.font_family != "GuiFontPol":
            return ()
        return tuple(polish for english, polish in POLISH_FONTS
                     if english not in GENERATED_FONTS)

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


def present(game_dir) -> list[Edition]:
    """The editions this folder holds: those whose `Data/<text>` exists, in
    `EDITIONS` order. A European copy holds the five localised ones, an
    English copy English."""
    data = Path(game_dir) / "Data"
    return [e for e in EDITIONS if (data / e.text).is_file()]


# --- the name mapping ------------------------------------------------------

def _token(name: str) -> re.Pattern:
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")


def _pairs(edition: Edition, text: str) -> list[tuple[str, str]]:
    """(localised name, English name) for every name this file must swap.

    Buttons are always swapped for a non-English edition. Fonts only when
    the file actually declares a Polish twin (the real MainMenu_pol.ble and
    gamewon_pol.ble do), read from the file rather than assumed; the
    generated FeFont16/16b then come back as FeFontPol16/16b.
    """
    pairs = []
    if not edition.is_english:
        pairs += [(f"{b}_{edition.suffix}", f"{b}_e") for b in BUTTON_BASES]
    if edition.font_family == "GuiFontPol" and any(
            _token(polish).search(text) for _, polish in POLISH_FONTS):
        pairs += [(polish, english) for english, polish in POLISH_FONTS]
    return pairs


def _swap(text: str, pairs, forward: bool) -> str:
    for local, english in pairs:
        old, new = (local, english) if forward else (english, local)
        text = _token(old).sub(new, text)
    return text


def _patched_file(diff_text: str) -> str | None:
    """The `# file:` a patch names, or None for an empty patch."""
    if not diff_text.strip():
        return None
    headers, _ = ble_diff._parse(diff_text)   # noqa: SLF001
    return headers.get("file")


# Every script name that belongs to one localised edition only.
_OWN_SCRIPTS = {name: e for e in EDITIONS[1:]
                for name in (e.main_menu, e.gamewon)
                if name not in (ENGLISH.main_menu, ENGLISH.gamewon)}


def apply_patch(original: bytes, diff_text: str, edition: Edition
                ) -> tuple[bytes, bool]:
    """Patch an edition's script. Returns (result, exact).

    `diff_text` is the English script's patch, or the edition's own patch
    for its own script (`diff_for` picks). An own patch is applied as it is,
    in the edition's names; an English one through the name mapping.

    `exact` is True when the script (for an English patch: mapped to English
    names) was byte-for-byte the file the patch was built on -- the strongest
    result there is. False means every replaced line still matched, but some
    untouched line differs and was kept as it is.

    English is always strict, exactly as before this module existed.
    Raises `ble_diff.DiffError` if the script cannot be patched safely.
    """
    target = _patched_file(diff_text)
    if target in _OWN_SCRIPTS:
        if _OWN_SCRIPTS[target] is not edition:
            raise ble_diff.DiffError(
                f"the patch is for {target}, which is not a "
                f"{edition.name} script")
        exact = ble_diff.matches_exactly(original, diff_text)
        return ble_diff.apply_diff(original, diff_text, strict=exact), exact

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


def diff_for(patch_dir, english_name: str, edition: Edition) -> str:
    """The patch to apply to this edition's copy of English script
    `english_name`: the edition's own patch for its own script when the
    payload has one (`localised/MainMenu_fre.ble.diff`), else the English
    one. Read as bytes-for-characters (latin-1, no newline translation)."""
    own = (Path(patch_dir) / LOCALISED_DIR
           / (edition.script_for(english_name) + ".diff"))
    path = own if not edition.is_english and own.is_file() else \
        Path(patch_dir) / (english_name + ".diff")
    with open(path, encoding="latin-1", newline="") as f:
        return f.read()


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
    live = Path(game_dir) / GUI_DIR
    scripts = Path(gui_dir) if gui_dir is not None else live
    for name in names:
        target = edition.script_for(name)
        path = scripts / target
        if not path.is_file() and (live / target).is_file():
            # Not in the backup, but in the folder: added by the player after
            # the install. The reinstall adopts it as found and patches it
            # (backup.adopt), so the folder's copy is the one to dry-run.
            path = live / target
        if not path.is_file():
            if require:
                problems.append(f"Data\\Script\\GUI\\{target} is missing")
            continue
        diff = diff_for(patch_dir, name, edition)
        try:
            _, exact = apply_patch(path.read_bytes(), diff, edition)
        except (ble_diff.DiffError, UnicodeError) as exc:
            problems.append(f"{target}: {exc}")
            continue
        if not exact:
            notes.append(
                f"{target} differs from the script the remaster's patch was "
                f"made for, outside the lines the remaster changes; those "
                f"lines are kept as they are.")
    return problems, notes


FONT_FILES = (".dat", ".tiff", "TexCoord.dat")


def missing_fonts(game_dir, edition: Edition) -> list[str]:
    """The edition's own stock fonts (`Edition.own_fonts`) missing from
    Data/Fonts, one problem per font, named by its first missing file.
    Looked up without regard to case, as the game (and Wine) open them."""
    fonts = Path(game_dir) / "Data" / "Fonts"
    try:
        have = {p.name.lower() for p in fonts.iterdir()}
    except OSError:
        have = set()
    problems = []
    for font in edition.own_fonts:
        gone = [font + ext for ext in FONT_FILES
                if (font + ext).lower() not in have]
        if gone:
            problems.append(f"Data\\Fonts\\{gone[0]} is missing (the "
                            f"{edition.name} scripts use the {font} font)")
    return problems
