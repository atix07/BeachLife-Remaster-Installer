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

from installer import lock

MIN_VERSION = (10, 0)
CHUNK = 1 << 20
PREFIX_TIMEOUT = 900          # seconds; a first wineboot measured 140 s
_SECTION = "[Software\\\\Wine\\\\X11 Driver]"
_VERSION = re.compile(r"^wine-(\d+)\.(\d+)")
_REG_ADD = ["reg", "add", "HKCU\\Software\\Wine\\X11 Driver", "/v",
            "EmulateModeset", "/t", "REG_SZ", "/d", "Y", "/f"]


class WineError(Exception):
    pass


@dataclass(frozen=True)
class Pinned:
    version: str
    urls: tuple          # mirrors, tried in order
    size: int
    sha256: str
    folder: str

    @property
    def url(self):
        return self.urls[0]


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
        urls = raw["urls"] if "urls" in raw else [raw["url"]]
        if isinstance(urls, str) or not urls:
            raise ValueError("urls must be a non-empty list")
        return Pinned(version=str(raw["version"]),
                      urls=tuple(str(u) for u in urls),
                      size=int(raw["size"]), sha256=str(raw["sha256"]).lower(),
                      folder=str(raw["folder"]))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise WineError(f"the pinned Wine description {path} is unreadable: {exc}")


def parse_version(text):
    m = _VERSION.match(str(text).strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def _dotted(version):
    return f"{version[0]}.{version[1]}"


def explain(code):
    """The sentence for a find_wine code. An unknown text passes through."""
    if code == "none":
        return "no Wine found"
    kind, _, rest = (code or "").partition(":")
    if kind == "too-old":
        return (f"Wine {rest} is too old; "
                f"{_dotted(MIN_VERSION)} or newer is needed")
    if kind == "unrunnable":
        return f"{rest} does not run"
    if kind == "no-version":
        return f"{rest} did not report a Wine version"
    if kind == "pinned-unreadable":
        return rest
    return code or ""


def find_wine(data_dir, which=shutil.which, run=None, pinned=None):
    """(Wine, None) or (None, code): "none", "too-old:<x.y>",
    "unrunnable:<path>", "no-version:<path>" or "pinned-unreadable:<message>"
    (the kind is the text before the first colon; `explain` words them). The own downloaded build wins."""
    try:
        pinned = pinned or load_pinned()
    except WineError as exc:
        return None, f"pinned-unreadable:{exc}"
    root = Path(data_dir) / "wine"
    final = root / pinned.folder
    aside = root / (pinned.folder + ".old")
    if (not final.exists() and aside.is_dir()
            and not lock.held(root / "lock")):
        # a swap that was cut off: the build that worked goes back. Not
        # while a download holds the lock: the swap is then still running.
        try:
            aside.rename(final)
        except OSError:
            pass
    exe = final / "bin" / "wine"
    if exe.is_file():
        return Wine((str(exe),), parse_version("wine-" + pinned.version)
                    or MIN_VERSION, "downloaded"), None
    path = which("wine")
    if not path:
        return None, "none"
    run = run or subprocess.run
    try:
        out = run([path, "--version"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None, f"unrunnable:{path}"
    version = parse_version(out.stdout) if out.returncode == 0 else None
    if version is None:
        return None, f"no-version:{path}"
    if version < MIN_VERSION:
        return None, f"too-old:{_dotted(version)}"
    return Wine((path,), version, "system"), None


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


class _Mismatch(WineError):
    """A wrong checksum or size: another mirror would not help."""


class _Network(WineError):
    """The fetch failed; the next mirror may work."""


def _fetch(url, partial_file, pinned, progress, opener):
    digest = hashlib.sha256()
    done = 0
    try:
        with opener(url, timeout=60) as resp, open(partial_file, "wb") as out:
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if done > pinned.size:
                    raise _Mismatch("the Wine download is larger than "
                                    f"expected ({pinned.size} bytes); stopped")
                if progress:
                    progress("download", done, pinned.size)
    except (OSError, http.client.HTTPException) as exc:
        raise _Network(f"the Wine download failed: {exc}")
    if done != pinned.size:
        raise _Network(f"the Wine download is incomplete: got {done} of "
                       f"{pinned.size} bytes")
    if digest.hexdigest() != pinned.sha256.lower():
        raise _Mismatch("the Wine download does not match its checksum")


def _unpack(partial_file, partial_dir, progress):
    try:
        with tarfile.open(partial_file, "r:xz") as tar:
            members = tar.getmembers()
            total = len(members)

            def counted():
                for n, member in enumerate(members, 1):
                    yield member
                    if progress:
                        progress("unpack", n, total)
            tar.extractall(partial_dir, members=counted(), filter="data")
            if progress and not total:
                progress("unpack", 0, 0)
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise WineError(f"the Wine archive could not be unpacked: {exc}")


def _sweep_old_builds(root, keep):
    """Older pinned builds (wine-*) go; other folders stay."""
    try:
        entries = list(root.iterdir())
    except OSError:
        return
    for p in entries:
        if p.is_dir() and p.name.startswith("wine-") and p.name != keep:
            _clean(p)


# Where Linux distributions keep their CA bundle. A frozen build's OpenSSL may
# look in the build machine's place, which another distribution does not have.
CA_BUNDLES = ("/etc/ssl/certs/ca-certificates.crt",
              "/etc/pki/tls/certs/ca-bundle.crt",
              "/etc/ssl/ca-bundle.pem",
              "/etc/ssl/cert.pem")


def _default_opener():
    """urlopen, unless a frozen Linux build cannot find its CA file: then it
    checks against the first system bundle that exists."""
    if not (getattr(sys, "frozen", False) and sys.platform.startswith("linux")):
        return urllib.request.urlopen
    import ssl
    if os.path.isfile(ssl.get_default_verify_paths().cafile or ""):
        return urllib.request.urlopen
    for bundle in CA_BUNDLES:
        if os.path.isfile(bundle):
            context = ssl.create_default_context(cafile=bundle)
            return lambda url, timeout=None: urllib.request.urlopen(
                url, timeout=timeout, context=context)
    raise WineError("No CA certificates found on this system to check "
                    "the download with.")


def download(data_dir, pinned, log, progress=None, opener=None):
    """Fetch, verify and unpack the pinned Wine. `progress(phase, done,
    total)`: phase "download" counts bytes, "unpack" counts archive members."""
    if opener is None:
        opener = _default_opener()
    root = Path(data_dir) / "wine"
    downloads = root / "downloads"
    partial_dir = root / ".partial"
    final = root / pinned.folder
    aside = root / (pinned.folder + ".old")
    partial_file = None
    try:
        try:
            downloads.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WineError(f"could not make the folder for Wine: {exc}")
        log(f"Downloading Wine {pinned.version} ({pinned.size // (1 << 20)} MB)")
        failure = None
        for url in pinned.urls:
            partial_file = downloads / (url.rsplit("/", 1)[-1] + ".partial")
            _clean(partial_file, partial_dir)
            try:
                _fetch(url, partial_file, pinned, progress, opener)
                failure = None
                break
            except _Network as exc:
                failure = exc
                log(f"{exc}")
                _clean(partial_file)
        if failure is not None:
            raise WineError(str(failure))
        log("Unpacking Wine")
        _unpack(partial_file, partial_dir, progress)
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
        _sweep_old_builds(root, pinned.folder)
    finally:
        # any exit, including a cancelled progress callback or Ctrl-C
        if partial_file is not None:
            _clean(partial_file)
        _clean(partial_dir)
    return Wine((str(final / "bin" / "wine"),),
                parse_version("wine-" + pinned.version) or MIN_VERSION, "downloaded")


def wine_env(wine, data_dir, base=None):
    env = dict(os.environ if base is None else base)
    for name in ("WINDIR", "WINEARCH", "WINESERVER", "WINELOADER", "WINEDLLPATH"):
        env.pop(name, None)
    if getattr(sys, "frozen", False):
        # the bundle's libraries are for the launcher, not for Wine
        orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if orig is None:
            env.pop("LD_LIBRARY_PATH", None)
        else:
            env["LD_LIBRARY_PATH"] = orig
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


def _has_modeset(prefix):
    """True when user.reg already holds EmulateModeset=Y."""
    try:
        text = (prefix / "user.reg").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    inside = False
    for line in text.splitlines():
        if line.startswith("["):
            inside = line.startswith(_SECTION)
        elif inside and line.strip() == '"EmulateModeset"="Y"':
            return True
    return False


def _wineserver(wine):
    if wine.source == "downloaded":
        return str(Path(wine.command[0]).with_name("wineserver"))
    return "wineserver"


def ensure_prefix(wine, data_dir, log, run=subprocess.run):
    try:
        # wineboot cannot make the prefix's parent itself (it chdirs to it)
        Path(data_dir).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise WineError(f"could not make the folder {data_dir}: {exc}")
    env = wine_env(wine, data_dir)
    prefix = Path(data_dir) / "prefix"
    steps = []    # (the progress line, the step in an error, argv)
    if not (prefix / "system.reg").is_file():
        steps.append(("create the Wine prefix (the first time can take a few "
                      "minutes)", "create the Wine prefix",
                      [*wine.command, "wineboot", "--init"]))
    if not _has_modeset(prefix):
        steps.append(("set the display mode", "set the display mode",
                      [*wine.command, *_REG_ADD]))
    for doing, what, argv in steps:
        log(f"Wine: {doing}")
        try:
            out = run(argv, env=env, capture_output=True, text=True,
                      errors="replace", timeout=PREFIX_TIMEOUT)
        except subprocess.TimeoutExpired:
            try:   # a stuck wineboot leaves its wineserver running
                run([_wineserver(wine), "-k"], env=env, capture_output=True,
                    text=True, errors="replace", timeout=60)
            except (OSError, subprocess.SubprocessError):
                pass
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
