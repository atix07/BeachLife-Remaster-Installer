# Beach Life Remaster

A **widescreen patch and remaster for Beach Life (2002)** — the Deep Red Games
beach resort sim, also released as ***Virtual Resort: Spring Break***.

The game was built for 800x600 screens. This makes it run properly on a modern
Windows PC: true widescreen up to 2560x1440, remastered menus, bigger cursors,
WASD controls, and two long-standing crashes fixed. It patches the copy you
already own — download it below and point it at your install.

### ▶ **[beachlife-remaster.netlify.app](https://beachlife-remaster.netlify.app/)** — screenshots and before/after pictures

### ⬇ **[Download the installer](https://github.com/atix07/BeachLife-Remaster-Installer/releases/tag/Download)**

---

## What you need

**1. The game, installed.** _Beach Life_ — also sold as _Virtual Resort: Spring
Break_ — **version 1.1**, in any of its languages: English, French, Italian,
German, Spanish or Polish. Your menus keep their own language.

> **Don't have it?** It's abandonware. The r/abandonware community wiki lists
> places to find old games like this one:
> **https://www.reddit.com/r/a:t5_7070cu/wiki/index/**

**2. Windows.** That's it. No Python, no extra downloads — everything the
installer needs is inside the zip.

**3. Five minutes.**

### Is my copy the right version?

The installer checks this for you and stops if it's wrong. If you want to check
first, right-click `BeachLife.exe` → Properties. It should be exactly
**1,617,920 bytes** (md5 `e1ba27d63a379b83093abc1c67a31bea`).

If the installer says your version is wrong, that's on purpose — the patches go
into exact spots in that exact file, so using them on a different version would
give you a broken game that _looks_ installed.

## How to install

1. **Close the game** if it's open.
2. Unzip the download anywhere and run **`BeachLifeRemaster.exe`**.
3. Click **Yes** on the "do you want to allow this app to make changes" prompt.
   The game usually sits in `C:\Program Files (x86)`, and nothing can write
   there without it.
4. Point it at the folder that contains **`BeachLife.exe`**.
5. Pick your options and press **Install**.

That's it. Launch the game and it's done.

**Your files are safe.** Everything gets copied to a backup folder before a
single change is made, and if anything goes wrong it all gets put back
automatically. You can run the installer as many times as you like — it always
starts from your original files.

## What you get

|                          |                                                                                                                                                         |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Real widescreen**      | 1280x720, 1366x768, 1920x1080 or 2560x1440 — a proper 16:9 view, not a stretched 4:3 one                                                                |
| **Remastered menus**     | All 17 screens redrawn at 1080p, with larger, cleaner text                                                                                              |
| **Bigger mouse cursors** | 48 px instead of 32, redrawn from the originals                                                                                                         |
| **Modern controls**      | WASD to scroll, Q/E to zoom, 1/2/3 for speed, the key left of `1` to pause. Every original key still works — only the scenery hotkey moves, from S to V |
| **Two crashes fixed**    | The camera used to run off the edge of the map at high resolutions, and photo mode crashed outright on any widescreen size                              |
| **Smooth framerate**     | DDrawCompat is installed and configured for you                                                                                                         |

The in-game HUD (the bar at the bottom during play) is deliberately left alone.
At 1080p it's already the right size.

## How to uninstall

Run the installer again and press **Restore original**. Everything goes back the
way it was, including removing `ddraw.dll` and the folder the install created.

One tiny thing stays behind: the game's sprite file keeps a few unused MB at the
end. The game ignores it completely.

## Common problems

**"Windows protected your PC"** — this appears because the installer isn't
code-signed (that costs money). Click **More info** → **Run anyway**.

**My anti-virus flagged it.** Some scanners flag _any_ app packaged with
PyInstaller, because a lot of malware happens to be packaged the same way. You
don't have to just trust me:

- **Read the code.** All of it is right here in this repository, MIT licensed,
  unobfuscated. The installer also prints every single thing it does as it runs.

The installer never uses the internet. Everything it needs is in the download.

**"…its menu scripts are not laid out the way the remaster expects".** Each language has its own menu script
(`MainMenu_pol.ble`, `MainMenu_ger.ble` and so on). Before changing anything,
the installer test-patches yours in memory and checks every line it would
change. If any of them isn't what it expects, it stops rather than guess,
because a half-patched menu crashes the game. Nothing has been changed when you
see this. [Open an issue](https://github.com/atix07/BeachLife-Remaster-Installer/issues)
and paste what the installer printed. Support for the other languages was built
without a copy of those editions to test on, so this is where a problem would
show up.

**"Files are in use" / the install fails.** The game (or its launcher) is still
running. Close it and try again.

**Nothing happens when I run it.** Try the command line version below with
`--log-file`, and attach that log to a bug report.

**Where's my game folder?** It's the folder containing `BeachLife.exe`. Usually
`C:\Program Files (x86)\Beach Life\` or wherever you unpacked it.

---

# Advanced

Everything below is for people who want to script the install, build it
themselves, or understand how it works. **You do not need any of it to play the
game.**

## Command line

The window is just a shell over a headless entry point:

```
BeachLifeRemaster.exe --game-dir "C:\Games\Beach Life"
BeachLifeRemaster.exe --game-dir "..." --check          # report only, writes nothing
BeachLifeRemaster.exe --game-dir "..." --restore
BeachLifeRemaster.exe --game-dir "..." --res 2560x1440 --no-wrapper
BeachLifeRemaster.exe --game-dir "..." --log-file install.log
```

| flag            | what it does                                                                                            |
| --------------- | ------------------------------------------------------------------------------------------------------- |
| `--game-dir`    | the folder `BeachLife.exe` is in (required)                                                             |
| `--res`         | in-game resolution: `1280x720`, `1366x768`, `1920x1080`, `2560x1440`. The front end is always 1920x1080 |
| `--no-controls` | keep the original keys only — no WASD/QE/123                                                            |
| `--no-cursors`  | keep the original 32 px mouse cursors                                                                   |
| `--no-wrapper`  | don't install `ddraw.dll` (DDrawCompat)                                                                 |
| `--restore`     | undo a previous install and exit                                                                        |
| `--check`       | report what would happen, writing nothing                                                               |
| `--log-file`    | also write the log to a file                                                                            |
| `--payload-dir` | override the bundled payload (development)                                                              |

A windowed build has no console, so `--log-file` is the only way to see the
output — and the right thing to attach to a bug report.

## What the backup actually is

Before anything is written, your originals go to `.remaster\backup\` inside the
game folder, and your untouched exe is kept beside it as `BeachLife-backup.exe`.
Every patch is applied from _that_ pristine copy, never from the current file,
which is why re-running the installer always produces an identical result rather
than stacking changes on top of each other.

If any step fails, the whole install rolls back automatically.

## Building it yourself

```
pip install -r requirements-dev.txt
python -m pytest                                    # 214 tests
python tools/build_payload.py
python -m PyInstaller --clean --noconfirm BeachLifeRemaster.spec
python tools/build_release.py                       # prints the md5 to publish
```

**No copy of the game is needed.** Everything that ships is committed here — the
remastered screens in `assets/`, the script patches in `installer/data/ble/`,
DDrawCompat and its licence. Tests that do need a game look for one at `..` (or
`BEACHLIFE_DIR`) and skip without it, so a clean clone runs green.

```
installer/   preflight, backup, the step sequence, the GUI
scripts/     the toolchain — these do the actual work, driven unmodified
tools/       build the payload, author the script patches, cut a release
assets/      what ships: 21 screens, 2 charts, ddraw.dll, 2 ini files
tests/       214 fast, 7 slow (`-m slow`)
```

Three things in this build are load-bearing and should not be tidied away:

- **PyInstaller is onedir, not onefile.** A onefile build unpacks itself into a
  temp directory and runs from there, which is what a dropper does — Kaspersky
  deleted the first onefile build of this seconds after it was written.
- **`uac_admin=True`**, because the game lives in Program Files.
- **`.gitattributes` marks `*.diff` as `-text`.** Those patches are parsed
  byte-exactly; if git rewrote them to CRLF on checkout they would all fail.

`tools/make_ble_diffs.py` is the one thing that needs a development install —
producing a script patch requires the pristine original, which is game content
and is not in this repo. The generated patches are committed, so this only
matters if the front-end scripts change.

## How it avoids shipping the game

Worth stating plainly, since it shaped most of the design:

- the exe is **patched**, never distributed
- fonts, cursors and sprite art are **regenerated** on your machine from your
  own files
- the three changed game scripts ship as **forward-only patches** that carry our
  new lines and a digest of the originals — never the originals themselves
- the screens and charts in `assets/` are **our own remasters**

---

## Credits and licences

**Beach Life** is by Deep Red Games, published by Eidos Interactive. This project
is not affiliated with either and distributes none of their work — it patches a
copy you supply yourself.

**DDrawCompat** is by [narzoul](https://github.com/narzoul/DDrawCompat), under
the ISC licence, shipped here with its text as `DDrawCompat-LICENSE.txt`.

The remaster's own code is **MIT licensed** and fully open source — see
`LICENSE.txt`. Read it, build it, fork it, or open an issue.

Arial is used to generate the menu fonts. It is not distributed; the installer
uses the copy already on your system.
