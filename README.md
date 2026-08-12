# Beach Life Remaster

### ▶ **[beachlife-remaster.netlify.app](https://beachlife-remaster.netlify.app/)** — screenshots, before/after and the install guide

**Beach Life** (2002) was built for 800x600. This makes it run properly on a
modern screen — real widescreen, a remastered front end, and a few crashes
fixed along the way.

It patches **your own copy** of the game. Nothing from the game is
redistributed here; the installer works on the files you already have, and
backs them up first.

**[Download the latest release](https://github.com/atix07/BeachLife-Remaster-Installer/releases/tag/Download)**
· everything below is also on the site, with pictures.

---

## What changes

**Widescreen that actually works.** 1280x720, 1366x768, 1920x1080 or
2560x1440, with a genuine 16:9 view rather than a stretched 4:3 one.

**The menus, remastered.** All 17 screens redrawn at 1080p, every button and
label re-placed, and larger text generated from the game's own fonts.

**Bigger mouse cursors** — 48 px instead of 32, redrawn from the originals.

**Modern controls.** WASD scrolls, Q/E zoom, 1/2/3 set the speed, and the key
left of `1` pauses. Every original key still works; only the scenery hotkey
moves, from S to V.

**Two crashes fixed.** The camera used to escape the map at high resolutions,
and photo mode crashed outright at any widescreen size. Both were real bugs.

**A smooth framerate**, via DDrawCompat, installed and configured for you.

The in-game HUD is left alone on purpose. At 1080p it is already the right
size, and making it bigger without making its text bigger just makes it
bigger.

## Before you start

You need **Beach Life** (or *Virtual Resort: Spring Break*) **version 1.1**
installed. The installer checks your exe and refuses anything else:

```
md5   e1ba27d63a379b83093abc1c67a31bea
size  1,617,920 bytes
```

That refusal is deliberate. Every patch is applied at a fixed offset in that
exact binary, so running them against a different build would produce a
broken game that looks installed.

## Installing

1. Unzip the release and run `BeachLifeRemaster.exe`.
2. **Say yes to the administrator prompt.** The game usually lives in
   `C:\Program Files (x86)`, and nothing can write there without it.
3. Point it at the folder containing `BeachLife.exe`.
4. Pick your options and press **Install**.

Close the game first if it is running — Windows will not let files be replaced
while they are open.

Your originals are copied to `.remaster\backup\` inside the game folder before
anything is written, and your untouched exe is kept beside it as
`BeachLife-backup.exe`. If a step fails, everything is put back automatically.

Running the installer again is safe: it restores the originals first, so a
second install gives exactly the same result as the first.

## Uninstalling

Run it again and press **Restore original**. Everything goes back, including
removing `ddraw.dll` and the working folder the install created.

One thing stays: `BLSprite.dat` keeps a few MB of unused space at the end.
The game ignores it.

## About the security warnings

This is unsigned software and some anti-virus products will complain. Rather
than telling you to ignore that, here is exactly what is going on.

**SmartScreen** ("Windows protected your PC") appears because the installer is
not code-signed. *More info* → *Run anyway*. Asking for administrator rights
makes this more likely, not less; only a signing certificate removes it.

**Some scanners flag PyInstaller applications generically**, because enough
malware is packaged the same way that the shape itself looks suspicious.

Two things you can check instead of taking it on trust:

* **Verify what you downloaded.** Each release publishes the md5 of
  `BeachLifeRemaster.exe`:

  ```
  1.0   42b374bb04badc663ff0327464a302ce
  ```

* **Read the source.** All of it is in this repository under the MIT licence —
  the installer, the toolchain that does the patching, and the tests. Nothing
  is obfuscated or packed beyond PyInstaller, and the installer prints every
  step it takes as it runs.

The installer never touches the network. Everything it needs is in the
download, DDrawCompat included.

## Command line

The window is a shell over a headless entry point — useful for scripting, or
if the window will not open:

```
BeachLifeRemaster.exe --game-dir "C:\Games\Beach Life"
BeachLifeRemaster.exe --game-dir "..." --check          # report only, writes nothing
BeachLifeRemaster.exe --game-dir "..." --restore
BeachLifeRemaster.exe --game-dir "..." --res 2560x1440 --no-wrapper
BeachLifeRemaster.exe --game-dir "..." --log-file install.log
```

A windowed build has no console, so `--log-file` is how you see the output. It
is also the right thing to attach to a bug report.

## Building it yourself

```
pip install -r requirements-dev.txt
python -m pytest                                    # 177 tests
python tools/build_payload.py
python -m PyInstaller --clean --noconfirm BeachLifeRemaster.spec
python tools/build_release.py                       # prints the md5 to publish
```

**No copy of the game is needed.** Everything that ships is committed here —
the remastered screens in `assets/`, the script patches in
`installer/data/ble/`, DDrawCompat and its licence. Tests that do need a game
look for one at `..` (or `BEACHLIFE_DIR`) and skip without it, so a clean
clone runs green.

```
installer/   preflight, backup, the 41-step sequence, the GUI
scripts/     the toolchain — these do the actual work, driven unmodified
tools/       build the payload, author the script patches, cut a release
assets/      what ships: 21 screens, 2 charts, ddraw.dll, 2 ini files
tests/       177 fast, 5 slow (`-m slow`)
```

Three things in this build are load-bearing and should not be tidied away:

* **PyInstaller is onedir, not onefile.** A onefile build unpacks itself into
  a temp directory and runs from there, which is what a dropper does —
  Kaspersky deleted the first onefile build of this seconds after it was
  written.
* **`uac_admin=True`**, because the game lives in Program Files.
* **`.gitattributes` marks `*.diff` as `-text`.** Those patches are parsed
  byte-exactly; if git rewrote them to CRLF on checkout they would all fail.

`tools/make_ble_diffs.py` is the one thing that needs a development install —
producing a script patch requires the pristine original, which is game content
and is not in this repo. The generated patches are committed, so this only
matters if the front-end scripts change.

## How it avoids shipping the game

Worth stating plainly, since it shaped most of the design:

* the exe is **patched**, never distributed
* fonts, cursors and sprite art are **regenerated** on your machine from your
  own files
* the three changed game scripts ship as **forward-only patches** that carry
  our new lines and a digest of the originals — never the originals
* the screens and charts in `assets/` are **our own remasters**

## Credits and licences

**Beach Life** is by Deep Red Games, published by Eidos Interactive. This
project is not affiliated with either, distributes none of their work, and
needs you to own the game.

**DDrawCompat** is by [narzoul](https://github.com/narzoul/DDrawCompat), under
the ISC licence, shipped here with its text as `DDrawCompat-LICENSE.txt`.

The remaster's own code is **MIT licensed** and fully open source — see
`LICENSE.txt`. Read it, build it, fork it, or open an issue.

Arial is used to generate the menu fonts. It is not distributed; the installer
uses the copy already on your system.
