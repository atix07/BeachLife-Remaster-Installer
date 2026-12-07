# Stand-in fonts

The font tools in `scripts/` (`gen_fonts.py`, `make_hud_tier.py`) read three
Windows fonts from `%WINDIR%\Fonts`: `arial.ttf`, `arialbd.ttf` and
`tahomabd.ttf`. Linux has none of them. These free fonts stand in for them
there, under the Windows file names. Windows installs keep using the system
fonts and never read these.

| file | what it is | source | licence |
|---|---|---|---|
| `LiberationSans-Regular.ttf` | stands in for `arial.ttf` | Liberation Fonts 2.1.5, https://github.com/liberationfonts/liberation-fonts/releases/download/2.1.5/liberation-fonts-ttf-2.1.5.tar.gz | SIL Open Font License 1.1, `LICENSE-Liberation.txt` |
| `LiberationSans-Bold.ttf` | stands in for `arialbd.ttf` | the same archive | the same |
| `tahomabd.ttf` | Tahoma Bold, as shipped by Wine, used as is | Wine 11.0 (`share/wine/fonts/tahomabd.ttf`), https://gitlab.winehq.org/wine/wine/-/tree/wine-11.0/fonts | GNU LGPL 2.1, `COPYING.LIB-Wine.txt` |

Liberation Sans is metric-compatible with Arial. The Wine Tahoma Bold is
Wine's own free font, not Microsoft's.

Why they are here: `tools/build_payload.py` copies them into
`payload/fonts/Fonts/` under the Windows names, and the Linux install points
`WINDIR` at `payload/fonts` so the font tools find them.
