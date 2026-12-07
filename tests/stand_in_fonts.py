r"""The font tools on Linux: Liberation Sans and Tahoma Bold for Arial.

`gen_fonts` and `make_hud_tier` render from `%WINDIR%\Fonts\arial.ttf`,
`arialbd.ttf` and `tahomabd.ttf`. A Linux install points WINDIR at the
payload's `fonts/` folder, whose `Fonts/` holds free stand-ins under those
names (`build_payload.copy_fonts`). A test of the font tools' structure
(fit, placement, repeatability) can run on those: `use()` makes the tools
read them. On Windows nothing changes, the real Arial is used, and the tests
that compare with Arial-built output keep `windows_only`.
"""
import os
import sys

from paths import ROOT


def build(folder):
    """Copy the stand-ins into `folder` the way a payload carries them; the
    WINDIR to use is `folder/fonts`."""
    tools = str(ROOT / "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import build_payload
    build_payload.copy_fonts(str(folder))
    return folder / "fonts"


def use(monkeypatch, windir):
    """Point the font tools at `windir` (None on Windows: the real fonts).

    WINDIR for the tools run as processes, and the two paths the tools fix
    when they are imported for the ones run in-process."""
    if windir is None:
        return
    import gen_fonts
    import make_hud_tier
    monkeypatch.setenv("WINDIR", str(windir))
    monkeypatch.setattr(gen_fonts, "DEFAULT_TTF", {
        False: gen_fonts.windows_font("arial.ttf"),
        True: gen_fonts.windows_font("arialbd.ttf")})
    monkeypatch.setattr(make_hud_tier, "BOLD_TTF",
                        os.path.join(str(windir), "Fonts", "tahomabd.ttf"))
