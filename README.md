<div align="center">

<img src="docs/images/banner.png" alt="Beach Life Remaster" width="100%">

# Beach Life Remaster

**Play the 2002 beach resort sim in true widescreen on a modern PC.**<br>
_Beach Life_ — also released as _Virtual Resort: Spring Break_ — rebuilt for
today's screens, with remastered menus, modern controls and its crashes fixed.

<br>

<a href="https://github.com/atix07/BeachLife-Remaster/releases/latest"><img src="https://img.shields.io/badge/Download-Windows-2ea44f?style=for-the-badge&logo=github&logoColor=white" alt="Download the launcher for Windows" height="40"></a>
&nbsp;
<a href="https://github.com/atix07/BeachLife-Remaster/releases/latest"><img src="https://img.shields.io/badge/Download-Linux_(experimental)-8a8a8a?style=for-the-badge&logo=linux&logoColor=white" alt="Download the launcher for Linux (experimental)" height="40"></a>
&nbsp;
<a href="https://beachlife-remaster.netlify.app/"><img src="https://img.shields.io/badge/See_it-Screenshots-0a84ff?style=for-the-badge&logo=googlechrome&logoColor=white" alt="Screenshots and before/after pictures" height="40"></a>

<br><br>

<a href="https://github.com/atix07/BeachLife-Remaster/releases/latest"><img src="https://img.shields.io/badge/latest-v2.0-ff7a59?style=flat-square" alt="Latest release: v2.0"></a>
<img src="https://img.shields.io/github/downloads/atix07/BeachLife-Remaster/total?style=flat-square&label=downloads&color=2ea44f&cacheSeconds=21600" alt="Downloads">
<img src="https://img.shields.io/badge/platform-Windows-0078d4?style=flat-square&logo=windows&logoColor=white" alt="Windows">
<img src="https://img.shields.io/badge/platform-Linux_(experimental)-8a8a8a?style=flat-square&logo=linux&logoColor=white" alt="Linux (experimental)">
<img src="https://img.shields.io/github/license/atix07/BeachLife-Remaster?style=flat-square&color=8250df" alt="MIT licence">

</div>

---

> ### 🆕 New in 2.0
> - **Your `BeachLife.exe` stays the original.** The launcher no longer
>   changes the exe. It puts a small loader in place of the game's JPEG
>   library (`ijl15.dll`; the game's own is kept as `ijl15_game.dll`) and adds
>   a patch file, `BeachLifeRemaster.blp`: the remaster is applied in memory
>   when the game starts. An install of 1.2, 1.3 or 1.4 updates in place (run
>   the new launcher and press **UPDATE**; it puts your original exe back
>   first), and **Uninstall remaster** puts back the game's own files.
> - **More copies.** Besides **the English v1.1 CD**, which has **no copy
>   protection** (the reference copy, and the one the remaster has been played
>   on most), the launcher now remasters **the European multi-language
>   pressing**, in French, Italian, German, Spanish and Polish, as **version
>   1.0 or 1.1**, from a game folder or from its disc image. It is the pressing
>   Eidos' Polish 1.1 patch updates.
> - **A version 1.0 copy is updated for you.** It is updated to 1.1 first
>   with **Eidos' official Polish 1.1 patch** (`blife11pl.zip`, which updates
>   every language of that pressing), applied by the launcher itself. The
>   launcher downloads it from patches-scrolls.de, so **the internet is
>   needed**, or you choose the zip you already have. The remaster never hosts
>   the patch. The update stays: uninstalling the remaster leaves the game at
>   version 1.1.
> - **Copy-protected copies.** The European pressing's exe is copy-protected
>   (SecuROM). The launcher accepts it and never asks for or checks the disc:
>   **the game asks for its disc when it starts**, as it always did. Nothing
>   removes or bypasses the protection. Copy-protected copies **have not been
>   seen running past their disc check** (see
>   [What has been tested](#what-has-been-tested)).
> - **Every language remastered.** Every language the copy holds gets the
>   remastered menus, their buttons, the version badge and the HUD, including
>   the Polish letters, which got new front-end fonts. Installing from a disc,
>   you choose the language; afterwards **Options → Language** switches it at
>   any time. If `BeachLife.ini` is set by hand to a language the install did
>   not remaster, **PLAY** refuses and says so.
> - **What does not work:** a modified `BeachLife.exe` (changed by another
>   tool or another patch, or with its copy protection removed), the first
>   English disc (UK version 1.0), and the European pressings that Eidos'
>   **European** 1.1 patch updates. See [What you need](#-what-you-need).
>
> 1.4 made the launcher clear about which copies it supports, and 1.3 brought
> the launcher, installing from your disc, multi-core rendering and Linux
> (experimental).

## ✨ What you get

Everything that made Beach Life fun, now at the resolution your screen actually has.

<table>
<tr>
<td width="50%" valign="top">

### 🖥️ Widescreen, all the way out
Play at **1280×720, 1366×768, 1920×1080 or 2560×1440** with a true 16:9
view, nothing stretched. The furthest zoom works on wide screens too: your
island sits in the middle and the sea carries on past the edge of the map.
The camera no longer runs off it, and **photo mode** no longer crashes.

</td>
<td width="50%" valign="top">

### 🎨 Remastered menus and HUD
All **17 menu screens redrawn in sharp 1080p**, with every button re-placed
and easier-to-read text. In the game the toolbar, panels and text grow with
your resolution: **1.25×** at 1080p and **1.75×** at 1440p. Prefer it
smaller? Pick a size in the launcher.

</td>
</tr>
<tr>
<td valign="top">

### 🎮 Modern controls
**WASD** to scroll, **Q** and **E** to zoom, **1-2-3** for game speed. Every
original key still works too. Crisp **48px** colour mouse cursors replace
the old blocky ones, and the stutter old games get on Windows 10 and 11 is
gone.

</td>
<td valign="top">

### 💿 Straight from your disc
Point the launcher at your **English v1.1 CD** or your **European disc**
(the one Eidos' Polish patch updates, where you choose the language), or at
its `.iso`, and it installs the game and the remaster in one go.

</td>
</tr>
<tr>
<td valign="top">

### ⚡ Faster on every core
Rendering is spread across your CPU's cores for **2x to 3x the frame rate**,
so big screens stay smooth.

</td>
<td valign="top">

### 🛡️ Safe to install
The launcher finds your game by itself, backs everything up first and
never changes `BeachLife.exe`. **Uninstall remaster** puts your original
game back.

</td>
</tr>
</table>

## 📸 Before and after

<table>
<tr>
<th width="40%">Original (800×600)</th>
<th width="60%">Remaster (1920×1080)</th>
</tr>
<tr>
<td><img src="docs/images/gameplay-before.webp" alt="Original gameplay at 800x600"></td>
<td><img src="docs/images/gameplay-after.webp" alt="Remastered gameplay at 1920x1080"></td>
</tr>
<tr>
<td><img src="docs/images/mainmenu-before.webp" alt="Original main menu"></td>
<td><img src="docs/images/mainmenu-after.webp" alt="Remastered main menu"></td>
</tr>
<tr>
<td><img src="docs/images/scenarioscreen-before.webp" alt="Original scenario select"></td>
<td><img src="docs/images/scenarioscreen-after.webp" alt="Remastered scenario select"></td>
</tr>
</table>

<p align="center"><b><a href="https://beachlife-remaster.netlify.app/">More side-by-side comparisons on the website →</a></b></p>

## 📋 What you need

| | |
| --- | --- |
| 🏝️ **The game** | _Beach Life_, installed or the disc itself (.iso or the drive), as one of: **the English v1.1 CD** (the later English CD, with **no copy protection**; its `BeachLife.exe` is **1,617,920 bytes**, dated 22 October 2002, and the main menu shows a version number), or **the European multi-language pressing that Eidos' Polish 1.1 patch updates**, version 1.1 or **1.0**, in French, Italian, German, Spanish or Polish. The launcher tells you which you have |
| 🔄 **Version 1.0** | Of that European pressing: the launcher updates it to 1.1 with Eidos' Polish patch, which it downloads from patches-scrolls.de, so **it needs the internet**, unless you give it the patch file (the window asks, or `--patch-file`). The patch is never shipped with the launcher or hosted by the remaster. The update stays: uninstalling the remaster leaves the game at version 1.1 |
| 🔒 **Copy-protected copies** | That European pressing's `BeachLife.exe` is wrapped in SecuROM. The launcher installs and remasters it and says so: "This copy is copy-protected (SecuROM): the game asks for its disc when it starts." It never asks for or checks the disc, and nothing removes or bypasses the protection. **Not seen running past its disc check yet** (see the note below) |
| 🚫 **Modified exes** | Not supported. The remaster patches the game's code at exact addresses, so it works only on the exact builds it was made for. The launcher checks `BeachLife.exe` and refuses one that does not match, before it changes anything: an exe changed by another tool or another patch, or with its copy protection removed, is refused |
| 🔖 **Not supported** | **The first English disc** (UK version 1.0, or updated to 1.1 with Eidos' UK patch) and **the European pressings Eidos' European 1.1 patch updates**: their official version 1.1 is a different build of the game, which the remaster does not fit (covering it would take a second patch file, made for that build); the launcher refuses their version 1.0 before it changes anything. Also the US _Virtual Resort: Spring Break_ release, which has a different exe, and a disc of another layout. The launcher tells you which one you have, before it changes anything |
| 🪟 **Windows** | That's all. No Python, nothing else to install — everything is in the zip (a version 1.0 copy also needs Eidos' patch, above) |
| 🐧 **Or Linux** | Experimental, see [Linux](#-linux-experimental) below. Wine 10.0 or newer, which the launcher can download for you |
| ⏱️ **Five minutes** | Most of it is a one-time backup of the game's sprite file |

<a id="what-has-been-tested"></a>

> **What has been tested.** The English v1.1 CD is the reference copy, and the
> one the remaster has been played on most. For the European pressing, the
> update to 1.1, the install and the launcher's checks are tested against a
> real European disc. **Copy-protected copies have not been seen running past
> their disc check:** nobody working on the remaster has their disc. If
> something does not fit, the loader that applies the remaster checks the
> game's code in memory and refuses with a message, never half-way.
>
> **A copy the launcher cannot use** (the US _Virtual Resort: Spring Break_
> release, say) plays in [OpenBeach](https://openbeach.app), a free,
> open-source remake of the game with built-in mod support. It reads your own
> disc or `.iso`, in the browser or on your PC.

## 🚀 How to install

1. **Close the game** if it's running.
2. **[Download the launcher](https://github.com/atix07/BeachLife-Remaster/releases/latest)**,
   unzip it anywhere you like to keep it, and run **`BeachLifeRemaster.exe`**.
3. The launcher finds your game by itself in most cases ("✓ Found it").
   If it doesn't, click **Choose game folder…** and pick the folder that
   contains **`BeachLife.exe`**. No installed game, only the disc? Use the
   right-hand tile: **Choose disc image…** (or a disc drive or folder) unpacks
   the game and remasters it in one go. A disc with several languages (the
   European one) shows a **Language** row: pick yours there.
   A version 1.0 copy shows a note that it is updated to 1.1 first
   (the internet is needed).
4. Press **INSTALL REMASTER**, or first open **Options** to pick your
   resolution, the HUD size and the picture scaling.
5. If the game is in `Program Files`, the launcher says it cannot write there
   and offers **RESTART AS ADMINISTRATOR**: click it, then **Yes** when Windows
   asks. It only asks when it has to change files there.

<p align="center"><img src="docs/images/installer.webp" alt="The launcher's main screen" width="80%"></p>

That's it — press **PLAY**. 🎉 From then on, start the game from the launcher
(it puts a **Beach Life Remaster** shortcut in the Start menu): it checks the
game is ready, starts it, and offers **UPDATE** when you run a newer
launcher. Your saves and your in-game settings are kept.

**Check your download.** The files on the release page have these md5 sums
(`certutil -hashfile <file> MD5` on Windows, `md5sum <file>` on Linux):

| file | md5 |
| --- | --- |
| `Beach-Life-Remaster-Windows.zip` (Windows) | `fd72fad4e0ecf013da0a4e3c18d44584` |
| `Beach-Life-Remaster-Linux.tar.gz` (Linux) | `8b60b70947ce6c0258df19a4fdc1810e` |

> 🛟 **Your files are safe.** Everything is backed up before a single change is
> made, and if anything goes wrong it is all put back automatically, and the
> launcher says so. You can install as often as you like; it always starts from
> your original files.

**No installed game, only the disc?** The window's disc tile does it (above),
with the English version 1.1 disc or the European disc Eidos' Polish patch
updates; the first English disc, another European pressing, a disc of
another layout, or the US release is refused with the reason, before
anything is unpacked. The command line can too (see
**Command line** below): it builds the game from your own Beach Life disc (an
.iso image, or the folder or drive that holds the disc's files):
`BeachLifeRemaster.exe --from-disc Beachlife.iso --game-dir C:\Games\BeachLife`,
and for the European disc `--language Polish` (or French, Italian, German,
Spanish). The folder must not exist yet or be empty; add `--check` to only
test the disc.

**Another language later.** Once installed, **Options → Language** lists the
languages your copy holds and switches between them (press **Apply**). The
European disc holds five, and the install remasters all of them. If a
language's files do not fit the remaster, the launcher names it as left out
and the others still install.

## ⌨️ Controls

| Key | Does |
| --- | --- |
| **W A S D** or arrow keys | Scroll the camera |
| **Q / E** or Page Up / Page Down | Zoom in / out |
| **1 / 2 / 3** | Game speed |
| **The key left of `1`** or **P** | Pause |
| **V** | Scenery panel _(was S — S now scrolls)_ |
| **Space** or mouse wheel | Rotate a building while placing it |
| **M** · **F2** · **F4** · **F5** | Music player · Options · Save · Load |

Don't want the new keys? Untick **Modern controls** in the launcher's
**Options** and press **Apply**: the original layout stays exactly as it was.

## 🐧 Linux (experimental)

**Experimental: proven in a test environment only.** The launcher has been run
on Ubuntu 26.04 under WSL, on a private X server, and nowhere else: not on a
real Linux desktop, not on a real graphics card (so no frame rates), not with
gamescope, not with sound, not with someone playing by keyboard. It is not
tested on a Steam Deck. It should work there: the Deck's 1280x800 screen is
under the 1920x1080 the menus need, so the launcher starts the game through
gamescope, which every Deck already has. But nobody has tried it yet. If you
do, [tell me how it went](https://github.com/atix07/BeachLife-Remaster/issues).

The game is a 2002 Windows program; on Linux it runs through Wine. The same
launcher window opens:

1. **[Download the Linux launcher](https://github.com/atix07/BeachLife-Remaster/releases/latest)**
   (`Beach-Life-Remaster-Linux.tar.gz`), unpack it anywhere, and run
   `BeachLifeRemaster` from the unpacked folder. It is built on Ubuntu 22.04,
   so it needs a distribution with glibc 2.35 or newer and an X11 or XWayland
   display.
2. Install from your disc image or from a game folder, as on Windows. Without
   a choice the game goes in `~/Games/beach-life`.
3. **Wine 10.0 or newer is needed.** The launcher uses a `wine` on your `PATH`
   if it is new enough. Otherwise the dock offers **DOWNLOAD WINE** (about
   70 MB, the pinned build, checked before it is used). It is fetched only when
   you press that button, and the launcher keeps its own Wine prefix: your
   `~/.wine` is never read or written.
4. Press **PLAY**. The first start makes the prefix and can take a few minutes.

The launcher writes an application-menu entry (**Beach Life Remaster**) and
follows the folder if you move it; **Game files** has **Remove menu entry**.
Its settings are in `$XDG_CONFIG_HOME/beachlife-remaster/` and its Wine, prefix
and logs in `$XDG_DATA_HOME/beachlife-remaster/` (`~/.config` and
`~/.local/share` when those are unset). Nothing runs as root.

On a screen smaller than 1920x1080 the game needs **gamescope**, which you
install yourself: the dock says "This screen needs gamescope" and the link
beside it shows the commands. The command line works too, from the unpacked
folder, with the same steps:

```
./BeachLifeRemaster --from-disc /path/to/Beachlife.iso    # install from your disc
./BeachLifeRemaster --get-wine                            # download Wine (about 70 MB)
./BeachLifeRemaster --play                                # start the game
```

## ↩️ How to uninstall

Open the launcher, then **Game files** → **Uninstall remaster**. Everything
goes back to how it was: the game's own `ijl15.dll` is put back, and
`ddraw.dll`, the loader's files and the folders the install created are
removed. A European copy that was updated from version 1.0 stays at 1.1.
(The command line's `--restore` does the same.)

## ❓ Common problems

<details>
<summary><b>"Windows protected your PC"</b></summary>

<br>

The launcher isn't code-signed (that costs money). Click **More info** →
**Run anyway**.

</details>

<details>
<summary><b>My anti-virus flagged it</b></summary>

<br>

Some scanners flag _any_ app packaged with PyInstaller, because some malware is
packaged the same way. You don't have to just trust me: all of the code is in
this repository, MIT licensed and unobfuscated, and the launcher prints every
single thing it does as it runs. It uses the internet only when it has to:
to download Eidos' official 1.1 patch for a version 1.0 copy (and it names
itself in the request, `BeachLifeRemaster/<version>`, never a browser), and,
on Linux, when you press **DOWNLOAD WINE**. At release, the big
scanners on VirusTotal (Microsoft, Kaspersky, ESET, BitDefender) report the
launcher, its zip and the renderer DLL clean; a few small heuristic engines
flag one or more of them.

</details>

<details>
<summary><b>"This BeachLife.exe is not the build this remaster supports"</b></summary>

<br>

The remaster's changes go into exact spots in one exact build of the game, so
on any other exe they would produce a broken game that _looks_ installed — the
launcher stops instead, and the loader checks the same thing again each time
the game starts. That build is the English version 1.1 exe, exactly
**1,617,920 bytes** (right-click `BeachLife.exe` → Properties), and the same
build copy-protected, as Eidos' Polish 1.1 patch makes it on the European
pressing (2,325,971 bytes). So this means another build: a copy updated with
Eidos' UK or European patch, the US release, or a modified exe (changed by
another tool or another patch, or with its copy protection removed), which
is not supported.

</details>

<details>
<summary><b>"This copy is version 1.0, but its BeachLife.exe is not the original v1.0 exe the official 1.1 update accepts"</b></summary>

<br>

The launcher updates a version 1.0 copy only with Eidos' Polish 1.1 patch,
because that is the patch whose result is the build the remaster fits. It
knows such a copy by its `BeachLife.exe` before it downloads or changes
anything. The first English disc (version 1.0) and the European pressings
that Eidos' European patch updates become another build of the game at 1.1,
so the launcher stops here and **nothing has been changed**. A v1.0 exe that
has been changed is refused with this same text, because it is not the
original exe the official update accepts.

</details>

<details>
<summary><b>"This copy is copy-protected (SecuROM): the game asks for its disc when it starts."</b></summary>

<br>

The European retail discs install a `BeachLife.exe` wrapped in SecuROM copy
protection, which encrypts most of its code. On the European pressing that
Eidos' Polish 1.1 patch updates, this is a note, not a refusal: the launcher
installs and remasters the copy. It never changes the exe (a small loader is
meant to apply the remaster in memory once the protection has done its own
start-up), it does not remove, skip or work around the protection, and it
never asks for, looks for or checks a disc: the game asks for its disc, as it
always did, when it starts.

**A protected copy has not been seen running past its disc check.** Nobody
working on the remaster has its disc; the update, the install and the
launcher's checks are tested. If something does not fit, the
loader changes nothing and shows a message saying why instead of starting a
half-remastered game, and **Uninstall remaster** gives everything back. If you
try it, [tell me how it went](https://github.com/atix07/BeachLife-Remaster/issues).

</details>

<details>
<summary><b>"The official 1.1 patch could not be downloaded."</b></summary>

<br>

A version 1.0 copy of the European pressing is updated to 1.1 with Eidos'
official patch before the remaster goes on. The launcher downloads it from patches-scrolls.de, checks
its size and checksum, and keeps it in its own data folder. When that fails
(no internet, the site down), the launcher names the file it wants and its
size ("Choose the file blife11pl.zip (602568 bytes) if you have it.") and
opens a file dialog; on the command line, add `--patch-file PATH`. Any copy of
the file will do, from wherever you have it, because its checksum decides.
The file is always `blife11pl.zip`, Eidos' Polish patch, which updates every
language of that pressing. (Eidos' European and UK patches,
`eubeachlifep1.zip` and `ukbeachlifep1.zip`, make another build of the game,
so the launcher never uses them.) The launcher does not ship or host the
patch and has no other source for it. Nothing has been changed when the
download fails.

</details>

<details>
<summary><b>"… is not the version the official patch updates, so nothing was changed."</b></summary>

<br>

One of the game's other files is not the version Eidos' patch expects (a fan
fix or a mod; a changed v1.0 exe is refused with the "version 1.0" text above
instead). The update is all or nothing, as the official updater
is, so the launcher stops before it writes anything. Put the original file
back, or use a clean copy.

</details>

<details>
<summary><b>"… is left out"</b></summary>

<br>

The launcher test-patches every language's menu scripts and fonts before
installing, and stops rather than guess, because a half-patched menu crashes
the game. A language whose files do not fit is **left out**: the install
remasters the other languages and Details says why. If the language the game
is set to is the one that does not fit, the launcher refuses the copy and
**nothing has been changed** (a version 1.0 copy keeps the update, which stays
in place and says so).

</details>

<details>
<summary><b>"This language is not remastered"</b></summary>

<br>

PLAY refuses when `BeachLife.ini` sets `Language=` to a language the install
did not remaster (set by hand, or its files were removed), because the game
would start with unpatched menus and crash. Choose a language in **Options →
Language**, or put the original `Language=` back.

</details>

<details>
<summary><b>"Files are in use" / the install fails part way</b></summary>

<br>

The game or its launcher is still running. Close it and try again — a failed
install has already put your files back.

</details>

<details>
<summary><b>Nothing happens when I run it</b></summary>

<br>

Run it from a command prompt with a log file, and attach the log to a
[bug report](https://github.com/atix07/BeachLife-Remaster/issues):

```
BeachLifeRemaster.exe --game-dir "C:\Program Files (x86)\Beach Life" --log-file install.log
```

</details>

<details>
<summary><b>Where's my game folder?</b></summary>

<br>

It's the folder containing `BeachLife.exe` — usually
`C:\Program Files (x86)\Beach Life\`, or wherever you unpacked the game.

</details>

<details>
<summary><b>The HUD is too big (or too small)</b></summary>

<br>

In the launcher's **Options**, **HUD size** sets the largest size the HUD may
use. **Auto** (the default) gives 1× below 1920×1080, 1.25× at 1920×1080 and
1.75× at 2560×1440. **Up to 1.25×** and **Classic (1×)** keep it smaller. You
can also set `HudScale=` under `[Video]` in `BeachLife.ini` to `auto`, `1.25`
or `1`, with the game closed: the game rewrites that file when it exits.

</details>

<details>
<summary><b>The picture looks soft (or I want it sharper)</b></summary>

<br>

When your screen isn't the resolution the game runs at, DDrawCompat scales the
picture to fit. In the launcher's **Options**, **Picture scaling** chooses
how: **Smooth** (the default), **Sharp**, or **Pixel-perfect**, which never
blurs but leaves black borders unless your screen is an exact multiple of the
game's resolution.

</details>

---

## 🧑‍💻 For developers

Everything below is for people who want to script the install, build it
themselves, or see how it works. **You don't need any of it to play.**

<details>
<summary><b>Command line</b></summary>

<br>

The launcher window is a thin shell over a headless entry point. With no
argument (or `--window [--game-dir DIR]`, what "Restart as administrator"
passes) the window opens; any other argument runs the command line:

```
BeachLifeRemaster.exe --game-dir "C:\Games\Beach Life"
BeachLifeRemaster.exe --game-dir "..." --check          # report only, writes nothing
BeachLifeRemaster.exe --game-dir "..." --restore
BeachLifeRemaster.exe --game-dir "..." --res 2560x1440 --no-wrapper
BeachLifeRemaster.exe --game-dir "..." --hud-scale 1.25 --scaling sharp
BeachLifeRemaster.exe --game-dir "..." --log-file install.log
```

| flag | what it does |
| --- | --- |
| `--game-dir` | the folder `BeachLife.exe` is in. Required, except: with `--from-disc` it defaults to the system's game folder, with `--play` to the game found there, and `--get-wine` alone needs none |
| `--res` | in-game resolution: `1280x720`, `1366x768`, `1920x1080`, `2560x1440`. The menus are always 1920×1080 |
| `--no-controls` | keep the original keys only — no WASD/QE/123 |
| `--no-cursors` | keep the original 32 px mouse cursors |
| `--no-wrapper` | don't install `ddraw.dll` (DDrawCompat) |
| `--hud-scale` | the largest in-game HUD size: `auto`, `1.25` or `1`. Left out: the value `BeachLife.ini` had before the remaster was installed, else `auto` |
| `--no-multicore` | do not install the multi-core renderer; the game runs single-core as before |
| `--scaling` | how the picture is scaled to your screen: `smooth` (default), `sharp` or `pixel` |
| `--target` | `windows` (with DDrawCompat) or `wine` (without it); the default follows your system |
| `--from-disc` | install the game from your own disc (`.iso`, or the folder or drive holding its files) into `--game-dir` first |
| `--language` | the game's language: `English`, `French`, `Italian`, `German`, `Spanish` or `Polish` (any case). With `--from-disc`: the language the disc's files are installed in (left out: your system's when the disc has it, else its first). Otherwise: the language the remastered game is set to (left out: the one it has now) |
| `--patch-file` | a version 1.0 copy: Eidos' official 1.1 patch (the zip), used when it cannot be downloaded. Its checksum is checked |
| `--play` | start the remastered game (Linux: through Wine) |
| `--get-wine` | Linux: download the Wine build the game runs on |
| `--restore` | undo a previous install and exit |
| `--check` | report what would happen, writing nothing |
| `--log-file` | also write the log to a file |
| `--payload-dir` | override the bundled payload (development) |

`--play` cannot be combined with `--check`, `--restore` or `--from-disc`, and
`--get-wine` only alone or with `--play` (not with `--game-dir` on its own,
which would download Wine and never install); the command refuses those
combinations.

A windowed build has no console, so `--log-file` is the only way to see the
output — and the right thing to attach to a bug report.

</details>

<details>
<summary><b>Building it yourself</b></summary>

<br>

```
pip install -r requirements-dev.txt
python -m pytest                                    # about 4210 tests
python tools/build_payload.py
python -m PyInstaller --clean --noconfirm BeachLifeRemaster.spec
python tools/build_release.py                       # prints the md5 to publish
```

`build_release.py` writes `dist/Beach-Life-Remaster-Windows.zip` on Windows
and `dist/Beach-Life-Remaster-Linux.tar.gz` on Linux, each from that system's
own PyInstaller build. Build the Linux one on an older distribution (Ubuntu
22.04) so it runs on the newer ones.

**No copy of the game is needed.** Everything that ships is committed here: the
remastered screens in `assets/`, the script patches in `installer/data/ble/`,
DDrawCompat and its licence. Tests that do need the game look for one at `..`
(or `BEACHLIFE_DIR`) and skip without it, so a clean clone runs green.

```
installer/   preflight, backup, editions, the step sequence, the launcher window, Wine and Linux
scripts/     the toolchain -- these do the actual work, driven unmodified
tools/       build the payload, author the script patches, cut a release
assets/      what ships: the screens and charts, ddraw.dll, the renderer DLL, the launcher's art, the Linux stand-in fonts
docs/        the pictures on this page
tests/       about 4210 fast, 28 slow (`-m slow`)
```

Three things in this build are load-bearing and should not be tidied away:

- **PyInstaller is onedir, not onefile.** A onefile build unpacks itself into a
  temp directory and runs from there, which is what a dropper does — Kaspersky
  deleted the first onefile build of this seconds after it was written.
- **`uac_admin=False`**: the launcher opens on every play, so it never asks
  for administrator at start. When the game is in a folder it cannot write to
  (Program Files), the window offers "Restart as administrator" for the action
  that must write there; PLAY works un-elevated.
- **`.gitattributes` marks `*.diff` as `-text`.** Those patches are parsed
  byte-exactly; if git rewrote them to CRLF on checkout they would all fail.

`tools/make_ble_diffs.py` is the one thing that needs a development install —
producing a script patch requires the pristine original, which is game content
and is not in this repo. The generated patches are committed, so this only
matters if the front-end scripts change. The five localised menus' patches
(`installer/data/ble/localised/`) are rebuilt from a European copy's files
with `python tools/make_ble_diffs.py --localised <folder at v1.1>`, after any
change to the English menu patch (a test fails until they are).

</details>

<details>
<summary><b>How the install works</b></summary>

<br>

- **Backup first.** Your originals go to `.remaster\backup\` inside the game
  folder. Every change is made from those originals, never from the current
  files, so re-running always gives an identical result instead of stacking
  changes. If any step fails, the whole install rolls back.
- **Your `BeachLife.exe` is never changed.** The remaster's exe changes are
  applied in memory each time the game starts, by a small loader that takes
  the place of the game's JPEG library (`ijl15.dll`; the game's own is kept
  beside it as `ijl15_game.dll` and still does the JPEG work) and reads
  `BeachLifeRemaster.blp`. Before it writes anything, it checks the original
  bytes at every place it will change; if anything differs, it changes
  nothing and the game does not start, with a message saying so. An install
  made by an earlier version, which patched the exe on disk, gets its
  original exe back from `BeachLife-backup.exe` on the next update.
- **One exe, six languages, all remastered.** `[Language]` in `BeachLife.ini`
  picks which text and menu scripts the game loads, and the install
  remasters every language the copy holds. Each language's menu script gets
  its own forward-only patch (the real files differ from English's by a
  banner, a moved box and whitespace), every replaced line is verified, and
  the whole thing is dry-run in memory first; a language that does not fit is
  left out, and one that does is switched in **Options → Language**. The
  Polish fonts are their own family (CP1250). Details: `docs/reference/` in
  the project's main repository.
- **Version 1.0 is updated first, in Python.** Eidos' official 1.1 patch is
  an updater exe with a packed payload; the launcher reads it (`v11patch.py`:
  records, a modified deflate, a directory, copy/insert deltas) and applies it
  itself, with no updater run, no registry write and no administrator prompt.
  Every file is checked against the version the patch accepts before anything
  is written, every new file against its checksum before it replaces the old
  one, and the whole set swaps in or none of it does. Before the swap, the
  exe the update would leave is rebuilt in memory and must hash to the patch
  file's build hash. Only Eidos' Polish patch is used: its old exe is pinned
  (the patch's own checksum and the size), so a v1.0 copy it does not take
  is refused before anything is fetched; the European and UK patches make
  another build. The patch is fetched by `patch_fetch.py` from the sources
  in `installer/data/patches.json` (name, size, md5, old exe; the patch
  itself is not in this repository), checked against the pinned md5, and
  cached in the launcher's data folder.
- **Copy-protected exes.** The exe is never written, and the loader is meant
  to apply the remaster in memory after the protection's start-up (untested
  in the game), so a wrapped exe is accepted when its `.rdata` and `.data`
  hash to the patch file's build hash (located through the PE section
  headers). Nothing touches the wrapper's sections, and the launcher never
  asks for or checks a disc.

</details>

<details>
<summary><b>How it avoids shipping the game</b></summary>

<br>

- the exe is **patched in memory**, never distributed: the patch files carry
  the remaster's own code, and the original bytes only as hashes
- fonts, cursors and sprite art are **regenerated** on your machine from your
  own files
- the changed game scripts (the three English ones and the five localised
  menus) ship as **forward-only patches** that carry our new lines and a
  digest of the originals — never the originals themselves
- Eidos' official 1.1 patch is **not shipped or hosted**: the launcher
  downloads it only when a version 1.0 copy needs it, or uses the file you
  choose
- the screens and charts in `assets/` are **our own remasters**

</details>

---

## 🙏 Credits and licences

**Beach Life** is by Deep Red Games, published by Eidos Interactive. This project
is not affiliated with either and distributes none of the game's files — it
patches a copy you supply yourself.

**[DDrawCompat](https://github.com/narzoul/DDrawCompat)** is by narzoul, under
the ISC licence, shipped with its text as `DDrawCompat-LICENSE.txt`.

**[unshield](https://github.com/twogood/unshield)** is under the MIT licence. Its source documents the InstallShield cabinet
format that `installer/iscab.py` reads; no unshield code is shipped.

The remaster's own code is **MIT licensed** — see `LICENSE` (the notices for
everything else are in `NOTICE.txt`, which ships in both downloads). Read it, build it,
fork it, or [open an issue](https://github.com/atix07/BeachLife-Remaster/issues).

Arial is used to generate the menu fonts on Windows. It isn't distributed; the
launcher uses the copy already on your system.

**Nunito** is the launcher's font, under the SIL Open Font License. On Linux
there is no Arial, so **Liberation Sans** (OFL, metric-compatible with Arial)
stands in for it when the menu fonts are generated, and Wine's own **Tahoma
Bold** (LGPL) is used as is; both licences ship in the Linux download.
**[Wine](https://www.winehq.org/)** is under the LGPL; on Linux the launcher
downloads it only when you ask.

<div align="center">
<br>
<sub>Made for everyone who spent 2002 building the perfect beach. 🌴</sub>
</div>
