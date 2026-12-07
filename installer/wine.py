"""Find, download, set up and start Wine for the remastered game (Linux).

Standard library only. Nothing here runs as root or through a shell, and the
player's own ~/.wine is never touched: the prefix is always <data>/prefix.
"""
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tarfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

MIN_VERSION = (10, 0)
CHUNK = 1 << 20
PREFIX_TIMEOUT = 900          # seconds; a first wineboot measured 140 s
_VERSION = re.compile(r"^wine-(\d+)\.(\d+)")
_REG_ADD = ["reg", "add", "HKCU\\Software\\Wine\\X11 Driver", "/v",
            "EmulateModeset", "/t", "REG_SZ", "/d", "Y", "/f"]


class WineError(Exception):
    pass


@dataclass(frozen=True)
class Pinned:
    version: str
    url: str
    size: int
    sha256: str
    folder: str


@dataclass(frozen=True)
class Wine:
    command: tuple
    version: tuple
    source: str          # "downloaded" or "system"


def default_pinned_path():
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "payload" / "wine.json"   # noqa: SLF001
    return Path(__file__).with_name("data") / "wine.json"


def load_pinned(path=None):
    path = Path(path) if path else default_pinned_path()
    try:
        raw = json.loads(path.read_bytes().decode("utf-8"))
        return Pinned(version=str(raw["version"]), url=str(raw["url"]),
                      size=int(raw["size"]), sha256=str(raw["sha256"]).lower(),
                      folder=str(raw["folder"]))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise WineError(f"the pinned Wine description {path} is unreadable: {exc}")


def parse_version(text):
    m = _VERSION.match(str(text).strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def _dotted(version):
    return f"{version[0]}.{version[1]}"


def find_wine(data_dir, which=shutil.which, run=None, pinned=None):
    """(Wine, "") or (None, reason). The own downloaded build wins."""
    try:
        pinned = pinned or load_pinned()
    except WineError as exc:
        return None, str(exc)
    exe = Path(data_dir) / "wine" / pinned.folder / "bin" / "wine"
    if exe.is_file():
        return Wine((str(exe),), parse_version("wine-" + pinned.version)
                    or MIN_VERSION, "downloaded"), ""
    path = which("wine")
    if not path:
        return None, "no Wine found"
    run = run or subprocess.run
    try:
        out = run([path, "--version"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None, f"{path} does not run"
    version = parse_version(out.stdout) if out.returncode == 0 else None
    if version is None:
        return None, f"{path} did not report a Wine version"
    if version < MIN_VERSION:
        return None, (f"Wine {_dotted(version)} is too old; "
                      f"{_dotted(MIN_VERSION)} or newer is needed")
    return Wine((path,), version, "system"), ""


def _clean(*paths):
    for p in paths:
        p = Path(p)
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            try:
                p.unlink()
            except OSError:
                pass


def download(data_dir, pinned, log, progress=None, opener=urllib.request.urlopen):
    root = Path(data_dir) / "wine"
    downloads = root / "downloads"
    name = pinned.url.rsplit("/", 1)[-1]
    partial_file = downloads / (name + ".partial")
    partial_dir = root / ".partial"
    final = root / pinned.folder
    aside = root / (pinned.folder + ".old")
    try:
        _clean(partial_file, partial_dir)
        try:
            downloads.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WineError(f"could not make the folder for Wine: {exc}")
        log(f"Downloading Wine {pinned.version} ({pinned.size // (1 << 20)} MB)")
        digest = hashlib.sha256()
        done = 0
        try:
            with opener(pinned.url, timeout=60) as resp, open(partial_file, "wb") as out:
                while True:
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    if done > pinned.size:
                        raise WineError("the Wine download is larger than "
                                        f"expected ({pinned.size} bytes); stopped")
                    if progress:
                        progress(done, pinned.size)
        except (OSError, http.client.HTTPException) as exc:
            raise WineError(f"the Wine download failed: {exc}")
        if done != pinned.size:
            raise WineError(f"the Wine download is incomplete: got {done} of "
                            f"{pinned.size} bytes")
        if digest.hexdigest() != pinned.sha256.lower():
            raise WineError("the Wine download does not match its checksum")
        log("Unpacking Wine")
        try:
            with tarfile.open(partial_file, "r:xz") as tar:
                tar.extractall(partial_dir, filter="data")
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise WineError(f"the Wine archive could not be unpacked: {exc}")
        built = partial_dir / pinned.folder
        if not (built / "bin" / "wine").is_file():
            raise WineError(f"the Wine archive has no {pinned.folder}/bin/wine")
        moved = False
        if final.exists():
            # A working build stays until the new one is in place.
            _clean(aside)
            try:
                final.rename(aside)
            except OSError as exc:
                raise WineError(f"could not replace the installed Wine: {exc}")
            moved = True
        try:
            built.rename(final)
        except OSError as exc:
            if moved:
                try:
                    aside.rename(final)
                except OSError:
                    pass
            raise WineError(f"could not install Wine: {exc}")
        _clean(aside)
    finally:
        # any exit, including a cancelled progress callback or Ctrl-C
        _clean(partial_file, partial_dir)
    return Wine((str(final / "bin" / "wine"),),
                parse_version("wine-" + pinned.version) or MIN_VERSION, "downloaded")


def wine_env(wine, data_dir, base=None):
    env = dict(os.environ if base is None else base)
    env.pop("WINDIR", None)
    env["WINEPREFIX"] = str(Path(data_dir) / "prefix")
    env["WINEDLLOVERRIDES"] = "mscoree=;mshtml=;winemenubuilder.exe=d"
    # fixme-all keeps Wine's err: lines for wine.log; the player's own wins
    env["WINEDEBUG"] = env.get("WINEDEBUG") or "fixme-all"
    if wine.source == "downloaded":
        bindir = str(Path(wine.command[0]).parent)
        old = env.get("PATH")
        env["PATH"] = bindir + os.pathsep + old if old else bindir
    return env


def _tail(out):
    text = ((out.stdout or "") + (out.stderr or "")).strip()
    return "\n".join(text.splitlines()[-10:])


def ensure_prefix(wine, data_dir, log, run=subprocess.run):
    env = wine_env(wine, data_dir)
    prefix = Path(data_dir) / "prefix"
    steps = []
    if not (prefix / "system.reg").is_file():
        steps.append(("create the Wine prefix (the first time can take a few "
                      "minutes)", [*wine.command, "wineboot", "--init"]))
    steps.append(("set the display mode", [*wine.command, *_REG_ADD]))
    for what, argv in steps:
        log(f"Wine: {what}")
        try:
            out = run(argv, env=env, capture_output=True, text=True,
                      errors="replace", timeout=PREFIX_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise WineError(f"Wine did not finish trying to {what} in "
                            f"{PREFIX_TIMEOUT // 60} minutes; it may be stuck. "
                            f"Try again, or remove the folder {prefix} and "
                            "start over.")
        except OSError as exc:
            raise WineError(f"could not {what}: {exc}")
        if out.returncode != 0:
            raise WineError(f"could not {what} (exit {out.returncode}):\n{_tail(out)}")


def start(wine, game_dir, data_dir, gamescope=None, popen=subprocess.Popen):
    argv = []
    if gamescope:
        w, h = gamescope
        argv += ["gamescope", "-w", "1920", "-h", "1080", "-W", str(w),
                 "-H", str(h), "-f", "--"]
    argv += [*wine.command, "BeachLife.exe"]
    logs = Path(data_dir) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    logfile = open(logs / "wine.log", "ab")
    try:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        logfile.write(f"--- {stamp} start: {argv}\n".encode("utf-8", "replace"))
        logfile.flush()
        return popen(argv, env=wine_env(wine, data_dir), cwd=str(game_dir),
                     stdin=subprocess.DEVNULL, stdout=logfile, stderr=logfile,
                     start_new_session=True)
    finally:
        logfile.close()
