# The launcher's font: Nunito

The launcher draws all its text in Nunito, a rounded sans by Vernon Adams,
Cyreal and Jacques Le Bailly, so the Windows and Linux builds look the same
and neither depends on a system font. `installer/gui_fonts.py` registers
these files for the launcher's own process only (Windows:
`AddFontResourceExW(path, FR_PRIVATE, 0)`); nothing is installed.

| file | weight | SHA-256 |
|---|---|---|
| `Nunito-Regular.ttf` | 400 | `f77f63d124acdb5621049775de8a56fe8cca1dda264bb53926b4c3e95caf8bad` |
| `Nunito-Bold.ttf` | 700 | `9a580061c1993a96965a02550ba408092145b700ae8af4fa192e5c9ce6f28b76` |
| `Nunito-ExtraBold.ttf` | 800 | `27c38af8199cb0cee9f19c455ea86aaaf0c97cf406eeea424046ab8239de5526` |
| `OFL.txt` | the licence | `580df76c95a1ec5ab878ceb25bb3d85c6a076804e9c970c8c6972aea775fdf65` |

## Source

Upstream, https://github.com/googlefonts/nunito, ships only the variable
font (`fonts/variable/`); it has no static TTFs and no releases. So the three
static files here are instances of the official variable font, made with
fontTools' instancer. Downloaded 2026-12-07, pinned to commit
`8c6a9bb9732545b9ed53f29ec5e1ab0ff53c4e6f`:

| file | URL | SHA-256 |
|---|---|---|
| `Nunito[wght].ttf` (Version 3.602) | https://raw.githubusercontent.com/googlefonts/nunito/8c6a9bb9732545b9ed53f29ec5e1ab0ff53c4e6f/fonts/variable/Nunito%5Bwght%5D.ttf | `bb55a5ca5c2042335b3991af27c4d0705d0ef41cac6164ac737fd8f2a1e85207` |
| `OFL.txt` | https://raw.githubusercontent.com/googlefonts/nunito/8c6a9bb9732545b9ed53f29ec5e1ab0ff53c4e6f/OFL.txt | `580df76c95a1ec5ab878ceb25bb3d85c6a076804e9c970c8c6972aea775fdf65` |

The same variable font is the one Google Fonts serves (`google/fonts`,
`ofl/nunito/Nunito[wght].ttf`, same size and git blob
`2ec1f4b0676c83ef33049db87b311171699e9192`).

The instances, with fontTools 4.69.1. `SOURCE_DATE_EPOCH` is the variable
font's own `head.modified` (1645016245, 2022-02-16), which makes the output
byte-for-byte reproducible; without it the instancer stamps the current time:

```
SOURCE_DATE_EPOCH=1645016245 python -m fontTools.varLib.instancer --static --update-name-table -o Nunito-Regular.ttf   "Nunito[wght].ttf" wght=400
SOURCE_DATE_EPOCH=1645016245 python -m fontTools.varLib.instancer --static --update-name-table -o Nunito-Bold.ttf      "Nunito[wght].ttf" wght=700
SOURCE_DATE_EPOCH=1645016245 python -m fontTools.varLib.instancer --static --update-name-table -o Nunito-ExtraBold.ttf "Nunito[wght].ttf" wght=800
```

`--update-name-table` gives each instance its static names. Regular and Bold
share the family "Nunito"; ExtraBold's family (name ID 1) is
"Nunito ExtraBold", with "Nunito" as its typographic family (ID 16), which
is how GDI and Tk see it. `gui_fonts.heavy()` asks for it by that name.

## Licence

SIL Open Font License 1.1, `OFL.txt` (Copyright 2014 The Nunito Project
Authors). The OFL allows bundling and redistribution with software. These
are modified versions in the OFL's sense (instanced from the variable
font); Nunito declares no Reserved Font Name, so the name is kept.
`tools/build_payload.py` copies this whole folder, licence included, into
`payload/launcher/fonts/`.
