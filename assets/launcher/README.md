# The launcher's art

The launcher window (style B, `docs/superpowers/specs/2026-12-07-launcher-mockups/`
in the outer repo) is the sky, with the Beach Life logo on the left and the
figure on the right, under a frosted white dock, pills and panels.
`installer/gui_art.py` composites these layers at the window's size
(`scene`, `frosted`, `loading_scene`); `installer/gui_fonts.py` registers the
font in `fonts/` (its own README has the source and licence).

Every file here except `fonts/` is built by `tools/make_launcher_art.py`
from the remaster's own art in the outer repo, and
`python tools/make_launcher_art.py --check` confirms they still match their
sources byte for byte. The files are committed so the installer repo builds
with no game and no website present; a missing file falls back to the
gradient and never stops the window opening. All of it is the project's own
remaster art, the same art the website and the payload already ship; none of
it is original game data.

## The layers, the picks and why

Candidates were rendered composed as in the mockups and compared side by
side (the renders are outside both repos, in
`E:/BeachLife-launcher-screenshots/art-candidates/`).

| file | source | size | why this source |
|---|---|---|---|
| `sky.jpg` | `website/assets/hero/sky.png` (3344x1882) | 2240x1260, JPEG q88 | The website hero's sky, the backdrop the mockups were drawn on: palms and beach on the left, the sun high left of centre, open sky and sea on the right where the figure and panels go. The largest copy; `website/public/hero/sky.webp` is the same picture at 2560x1442, already recompressed. The remastered screens (`modding/screens_1080p_final/mainmenu.png` and others) have the logo and a figure painted in, so they cannot be layered. Cropped to 16:9 around the centre (one row). |
| `figure.png` | `website/assets/hero/woman.png` (2560x1440 RGBA) | cropped to its alpha, 1210 high (96%), RGBA | The figure the mockups use, cut out with alpha and with the soft fade into the water at the bottom. The `public/hero/woman.webp` copy is smaller (444x1013 opaque bounds against 773x1159). The figures on the remastered screens are flattened into their backgrounds. |
| `logo.png` | `website/assets/hero/simpleLogo.webp` (627x627 RGBA) | cropped to its alpha, 731 high (58%), RGBA | The brief named `hero/logo.png`, but that file's logo is only 461x500 inside a 2560x1440 canvas, and scaled to 731 high its edges went soft and stepped. `simpleLogo.webp` is the same logo at 529x622 and stays clean (compare `logo_logo_png_2x_crop.png` with `logo_simpleLogo_webp_2x_crop.png`). `public/hero/logo-mark.webp` is the same art at 520x610. |
| `logomark.png` | `website/assets/hero/simpleLogo.webp` | 128x128, RGBA, the mark centred | For the title bar and the chip of screens 1 and 2. Still reads as the Beach Life mark at 46 px, the chip's size. |
| `loading_1..6.jpg` | `modding/screens_1080p_final/loading_1..6.png` (1672x941) | same size, JPEG q88 | The installing backdrops (owner, 2026-12-07). The full-colour finals; the payload's `screens/loading_*.tga` are 256-colour. Without `../modding` the tool leaves these as they are. |

## Placement

The layers are cut for a 2240x1260 scene: the window body, 1120x630 (the
mockups' 1120x660 less the 30 px title bar), at 2x, so a high-DPI window
still scales down. `gui_art.scene(size, logo)` places them by the fractions
of `mockups.html`, which the art tool shares (`gui_art.LOGO_*`,
`gui_art.FIGURE_*`):

| layer | mockups.html | in the scene |
|---|---|---|
| sky | `.bl-body { background: url(sky.jpg) center/cover }` | scaled to cover, centred |
| logo (`logo="big"`, screens 3 and 4) | `.big-logo { left: 9%; top: 9%; height: 58% }` | left 9%, top 9%, 58% of the height |
| figure (every screen) | `.woman { right: 7%; bottom: 0; height: 96% }` | 96% of the height, on the bottom edge, its right edge 7% in |

Screens 1 and 2 (`logo="none"`) leave the big logo out: the window draws a
chip with `logomark.png` instead (`.chip`, left 3.4cqw, top 3.2cqw).

## Rebuilding

```
python tools/make_launcher_art.py            # from the installer root
python tools/make_launcher_art.py --check
python tools/build_payload.py                # copies this folder to payload/launcher
```
