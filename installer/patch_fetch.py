"""Fetch Eidos' official 1.1 patch for a v1.0 copy, or take the player's file.

The patches are Eidos' files: the remaster never ships, hosts or commits them.
`data/patches.json` holds only each one's name, size, md5 and the sources it
downloads from, tried in order:

* `scrolls`: patches-scrolls.de's two-step download. `download.php` answers a
  page and a session cookie; `get.php`, asked with that cookie, sends the file.
  The cookie stays with the source's own site: a page that ends on another
  site fails the source, and `net`'s opener drops the cookie on a redirect to
  another site and refuses a redirect from https to http.
* `direct`: one plain GET (a mirror, or a Wayback `id_` capture).

Every request names the launcher (`net.USER_AGENT`) and none poses as a
browser. A download is checked while it streams: an answer that is not a zip
(a web page) fails that source, and so does a zip that is larger, shorter or
of another md5 than the official file. Either way the next source is tried,
because a mirror can hold another file. The download lands as
`<data>/patches/<name>.partial` and becomes `<name>` (os.replace) only once
its size and md5 match. Anything else removes the `.partial`, so a cut-off
download leaves nothing and the next attempt starts clean.

When every source fails, `pick_file(pinned)` asks the player for the file;
its md5 decides. A verified cached file is used without the network.

urllib is imported inside `get` only (through `net`): the Windows window
imports this module and must not load network code at start.
"""
import contextlib
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from installer import lock

CHUNK = 1 << 16
TIMEOUT = 60                 # seconds, per request
PAGE_LIMIT = 1 << 20         # the most of download.php's page that is read
ZIP_MAGIC = b"PK\x03\x04"
KINDS = ("scrolls", "direct")
LOCK_NAME = "lock"
LOCK_WHAT = "downloading the 1.1 patch"
DOWNLOAD_FAILED = ("The official 1.1 patch could not be downloaded. "
                   "Choose the file {name} ({size} bytes) if you have it.")
WRONG_PICK = ("{file} is not the official patch {name}: "
              "its checksum does not match.")
_MD5 = re.compile(r"[0-9a-f]{32}")


class FetchError(Exception):
    """`str(exc)` is the sentence for the player; `reasons` says what each
    source did (also logged)."""

    def __init__(self, message, reasons=()):
        super().__init__(message)
        self.reasons = tuple(reasons)


@dataclass(frozen=True)
class Source:
    kind: Literal["scrolls", "direct"]
    url: str


@dataclass(frozen=True)
class Pinned:
    name: str
    size: int
    md5: str
    sources: tuple           # Source, tried in order
    # The v1.0 BeachLife.exe the patch updates: (the patch's own checksum of
    # it, its size), as the patch's directory records it; None if not pinned.
    # Preflight knows a v1.0 copy this patch takes by it, before any download.
    old_exe: tuple | None = None


def default_pinned_path():
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "payload" / "patches.json"   # noqa: SLF001
    return Path(__file__).with_name("data") / "patches.json"


def load_pinned(path=None):
    """{name: Pinned}. A patch may list no source (the player's file only)."""
    path = Path(path) if path else default_pinned_path()
    try:
        raw = json.loads(path.read_bytes().decode("utf-8"))
        pinned = {}
        for name, entry in raw["patches"].items():
            md5 = str(entry["md5"]).lower()
            if not _MD5.fullmatch(md5):
                raise ValueError(f"{name}: the md5 is not 32 hex digits")
            size = int(entry["size"])
            if size <= 0:
                raise ValueError(f"{name}: the size is not positive")
            sources = tuple(Source(str(s["kind"]), str(s["url"]))
                            for s in entry["sources"])
            for s in sources:
                if s.kind not in KINDS:
                    raise ValueError(f"{name}: unknown source kind {s.kind!r}")
            old_exe = entry.get("old_exe")
            if old_exe is not None:
                old_sum = int(str(old_exe["checksum"]), 16)
                old_size = int(old_exe["size"])
                if not (0 <= old_sum < 1 << 32 and old_size > 0):
                    raise ValueError(f"{name}: the old exe's checksum or size "
                                     f"is out of range")
                old_exe = (old_sum, old_size)
            pinned[str(name)] = Pinned(str(name), size, md5, sources, old_exe)
        return pinned
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise FetchError(f"the pinned patch list {path} is unreadable: {exc}")


def _remove(path):
    try:
        Path(path).unlink()
    except OSError:
        pass


def _md5():
    return hashlib.md5(usedforsecurity=False)


def _matches(path, pin):
    """The file at `path` is the official patch (size, then md5)."""
    try:
        if not path.is_file() or path.stat().st_size != pin.size:
            return False
        digest = _md5()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                digest.update(chunk)
        return digest.hexdigest() == pin.md5
    except OSError:
        return False


class _SourceFailed(Exception):
    """This source did not hand over the official file; the next may."""


def _write(resp, partial, pin, progress):
    """Stream `resp` into `partial`, checking it is a zip, its size and its
    md5 as it comes. Raises _SourceFailed; a disk error is a FetchError."""
    digest = _md5()
    done = 0
    head = b""
    try:
        out = open(partial, "wb")
    except OSError as exc:
        raise FetchError(f"could not write {partial}: {exc}")
    with out:
        while True:
            chunk = resp.read(CHUNK)
            if not chunk:
                break
            if len(head) < len(ZIP_MAGIC):
                head = (head + chunk)[:len(ZIP_MAGIC)]
                if not ZIP_MAGIC.startswith(head):
                    raise _SourceFailed("the answer is not a zip "
                                        "(a web page?)")
            done += len(chunk)
            if done > pin.size:
                raise _SourceFailed(f"the file is larger than the official "
                                    f"patch's {pin.size} bytes; stopped")
            digest.update(chunk)
            try:
                out.write(chunk)
            except OSError as exc:
                raise FetchError(f"could not write {partial}: {exc}")
            if progress:
                progress("download", done, pin.size)
    if 0 < done < len(ZIP_MAGIC):
        raise _SourceFailed("the answer is not a zip (a web page?)")
    if done != pin.size:
        raise _SourceFailed(f"the download is incomplete: got {done} of "
                            f"{pin.size} bytes")
    if digest.hexdigest() != pin.md5:
        raise _SourceFailed("the file's md5 does not match the official "
                            "patch's")


def _cookies(headers):
    """The `Cookie` value for the cookies a response set ("" for none)."""
    lines = headers.get_all("Set-Cookie") if headers is not None else None
    pairs = [line.split(";", 1)[0].strip() for line in lines or ()]
    return "; ".join(p for p in pairs if "=" in p)


def _fetch(source, pin, partial, progress, opener):
    import http.client
    import urllib.parse
    from urllib.request import Request

    from installer import net
    headers = {"User-Agent": net.USER_AGENT}
    url = source.url
    try:
        if source.kind == "scrolls":
            with opener(Request(url, headers=headers), timeout=TIMEOUT) as page:
                landed = page.geturl()
                if not net.same_origin(landed, url):
                    # its cookies belong to that site, not to the source's
                    raise _SourceFailed(f"the download page moved to another "
                                        f"site ({landed}); not followed")
                cookie = _cookies(page.headers)
                page.read(PAGE_LIMIT)
            url = urllib.parse.urljoin(url, "get.php")
            if cookie:
                headers["Cookie"] = cookie
        with opener(Request(url, headers=headers), timeout=TIMEOUT) as resp:
            _write(resp, partial, pin, progress)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise _SourceFailed(f"the download failed: {exc}")


def _download(pin, partial, log, progress, opener):
    """Try every source; None once `partial` holds the official file, else
    the list of what each source did."""
    if not pin.sources:
        return [f"no download source is known for {pin.name}"]
    if opener is None:
        from installer import net
        try:
            opener = net.default_opener()
        except net.NoCertificates as exc:
            log(str(exc))
            return [str(exc)]
    log(f"Downloading the official 1.1 patch {pin.name} ({pin.size} bytes)")
    reasons = []
    for source in pin.sources:
        _remove(partial)
        try:
            _fetch(source, pin, partial, progress, opener)
            log(f"{pin.name} downloaded from {source.url} and checked")
            return None
        except _SourceFailed as exc:
            reason = f"{source.url}: {exc}"
            reasons.append(reason)
            log(reason)
            _remove(partial)
    return reasons


def _copy_picked(picked, partial, pin):
    """Copy the player's file into `partial`; whether it is the official
    patch. OSError when it cannot be read or written."""
    digest = _md5()
    done = 0
    with open(picked, "rb") as src, open(partial, "wb") as out:
        for chunk in iter(lambda: src.read(CHUNK), b""):
            done += len(chunk)
            if done > pin.size:
                return False
            digest.update(chunk)
            out.write(chunk)
    return done == pin.size and digest.hexdigest() == pin.md5


def _keep(partial, final):
    try:
        os.replace(partial, final)
    except OSError as exc:
        raise FetchError(f"could not keep the patch as {final}: {exc}")
    return final


def cached(name, data_dir):
    """The official patch `name` when the launcher's cache already holds it
    (size and md5 checked), else None. No network, no question, no lock: the
    cached file only ever appears whole (os.replace), so reading it is safe
    while another launcher downloads."""
    pin = load_pinned().get(name)
    if pin is None:
        return None
    final = Path(data_dir) / "patches" / name
    return final if _matches(final, pin) else None


def get(name, data_dir, log, progress=None, opener=None, pick_file=None):
    """The official patch `name`, verified, at `<data_dir>/patches/<name>`:
    the cached file, else downloaded, else the file `pick_file(pinned)`
    returns (None: the player chose none). `progress("download", done,
    total)` counts bytes. Raises FetchError, or lock.Busy when another
    launcher holds `<data_dir>/patches/lock`."""
    pin = load_pinned().get(name)
    if pin is None:
        raise FetchError(f"{name} is not an official patch the launcher knows")
    folder = Path(data_dir) / "patches"
    final = folder / name
    partial = folder / (name + ".partial")
    with contextlib.ExitStack() as held:
        try:
            held.enter_context(lock.hold(folder / LOCK_NAME, LOCK_WHAT))
        except OSError as exc:      # the lock's folder cannot be made or written
            raise FetchError(f"could not make the folder {folder}: {exc}")
        try:
            if _matches(final, pin):
                return final
            _remove(final)
            reasons = _download(pin, partial, log, progress, opener)
            if reasons is None:
                return _keep(partial, final)
            message = DOWNLOAD_FAILED.format(name=pin.name, size=pin.size)
            log(message)
            picked = pick_file(pin) if pick_file else None
            if picked is None:
                raise FetchError(message, reasons)
            picked = Path(picked)
            try:
                good = _copy_picked(picked, partial, pin)
            except OSError as exc:
                raise FetchError(f"could not copy {picked.name}: {exc}",
                                 reasons)
            if not good:
                raise FetchError(WRONG_PICK.format(file=picked.name,
                                                   name=pin.name), reasons)
            log(f"Using {picked}, the official patch {pin.name}")
            return _keep(partial, final)
        finally:
            _remove(partial)
