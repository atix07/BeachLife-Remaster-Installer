# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Beach Life Remaster installer.

    python tools/make_ble_diffs.py     # if any .ble changed
    python tools/build_payload.py
    pyinstaller --clean --noconfirm BeachLifeRemaster.spec

ONEDIR, not onefile, and that is a deliberate anti-virus decision.

A PyInstaller *onefile* build unpacks itself into a temp directory and
executes from there, which is precisely what a dropper does. Kaspersky
deleted the first onefile build of this installer within seconds of it being
written, before it could be run once. Every player would hit the same thing,
and "download this and turn off your anti-virus" is not an install
instruction anyone should follow.

A onedir build ships as a small launcher next to an `_internal/` folder with
no self-extraction, and is flagged far less often. It is distributed as a zip,
so it is still one download.

`installer.cli.default_payload_dir()` handles both: `sys._MEIPASS` is the
unpack directory under onefile and the program directory under onedir.

`PIL._tkinter_finder` is a hidden import: Pillow reaches tkinter through it
lazily, so the analysis does not see it and a frozen build fails at the first
ImageTk use without it.

numpy and Pillow ARE required -- they are what regenerate the fonts, cursors
and sprite art on the player's machine. Everything excluded below is a
development dependency that would otherwise be dragged in through them.
"""

import sys

ON_LINUX = sys.platform.startswith("linux")

# The window's imports are the same on both systems. Linux adds what the Wine
# download needs: `ssl` and `lzma` (the tar.xz) are only imported when the
# player presses the button, so the analysis does not see them. Windows adds
# nothing: its window carries no network code.
hidden = [
    "PIL._tkinter_finder",
    "PIL.Image", "PIL.ImageFont", "PIL.ImageDraw",
    "numpy",
]
if ON_LINUX:
    hidden += ["_lzma", "lzma", "ssl"]

# Windows-only EXE options (this spec has no .ico or version resource; they
# would go here too). On Linux the binary is BeachLifeRemaster, no .exe, and
# there is no UAC.
windows_only = {}
if not ON_LINUX:
    # No administrator at start. The launcher is opened every time the player
    # plays, and a UAC prompt each time is wrong for a launcher. The game
    # often lives in Program Files, where writing needs elevation: the window
    # checks the folder first (launcher_state.classify, preflight's write
    # probe) and offers "Restart as administrator" only for an action that
    # must write there, so an install never fails half-way on WinError 5.
    # A remastered game in Program Files still plays un-elevated.
    windows_only.update(
        uac_admin=False,
    )

a = Analysis(
    ["installer/gui.py"],
    pathex=["."],
    binaries=[],
    # payload/ whole: the tools and data the install needs, and
    # payload/launcher (the window's art and the Nunito font, built by
    # tools/build_payload.py from assets/launcher).
    datas=[("payload", "payload")],
    # The 12 tools in payload/scripts/ are DATA, loaded at run time with
    # importlib. PyInstaller never analyses them, and installer/ itself
    # imports neither Pillow nor numpy -- so without these the frozen build
    # gets as far as "Pillow is required: pip install Pillow" and rolls back.
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "matplotlib", "scipy", "pandas", "pytest", "IPython", "notebook",
        "PyQt5", "PyQt6", "PySide2", "PySide6", "wx",
        "numpy.distutils", "setuptools", "pip",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,     # onedir: the rest goes in COLLECT below
    name="BeachLifeRemaster",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                 # UPX-packed executables trip AV heuristics hard
    console=False,             # a GUI app; pass arguments for the headless path
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    **windows_only,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="BeachLifeRemaster",
)
