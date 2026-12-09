#!/usr/bin/env python3
"""Find out what each download source of Eidos' official 1.1 patches serves.

Run from the installer root, with network access the owner has approved:

    python tools/probe_patch_sources.py [--out DIR] [NAME ...]

For each patch (`blife11pl.zip`, `eubeachlifep1.zip`, `ukbeachlifep1.zip`
unless NAMEs are given) it tries, once each and as the launcher does (it
sends `net.USER_AGENT` and nothing that poses as a browser):

  (a) patches-scrolls.de's two-step download: `download.php?g=Beach%2BLife&f=
      <name>`, keeping its cookies, then `get.php` with them;
  (b) the Wayback Machine's raw capture (`<timestamp>id_`) of the same
      download link, the timestamp from archive.org's `wayback/available`.

It prints each response's status, type, cookies, size, md5 and whether it
is a zip, and saves a zip to DIR (default `E:\\BeachLife-dllspike\\patch`):
as `<name>` when that is not there yet, else as `<source>-<name>` when it
differs from it. The patches are Eidos' files: they are never committed and
never hosted by the remaster; `installer/data/patches.json` holds only the
Polish patch's name, size, md5, source URL and accepted old exe. The European
and UK patches are probed for the record only: they make another 1.1 build of
the game, which the remaster does not fit, so the launcher never uses them.
"""
import argparse
import hashlib
import http.client
import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from installer import net  # noqa: E402

NAMES = ("blife11pl.zip", "eubeachlifep1.zip", "ukbeachlifep1.zip")
SCROLLS = "https://www.patches-scrolls.de/download.php?g=Beach%2BLife&f={name}"
SCROLLS_GET = "https://www.patches-scrolls.de/get.php"
CAPTURED = "http://patches-scrolls.de/download.php?g=Beach%2BLife&f={name}"
AVAILABLE = "https://archive.org/wayback/available?url={url}"
WAYBACK = "https://web.archive.org/web/{ts}id_/{url}"
ZIP_MAGIC = b"PK\x03\x04"
DEFAULT_OUT = r"E:\BeachLife-dllspike\patch"


def _opener():
    """urllib with a cookie jar of its own, sending only net.USER_AGENT."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", net.USER_AGENT)]
    return opener, jar


def _get(opener, url):
    """(status, final url, headers, body); status is the error text when the
    request did not get an answer at all."""
    try:
        with opener.open(url, timeout=60) as resp:
            return resp.status, resp.geturl(), resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except (OSError, http.client.HTTPException):
            body = b""
        return exc.code, url, exc.headers, body
    except (OSError, http.client.HTTPException, ValueError) as exc:
        return f"no answer: {exc}", url, None, b""


def _show(label, url, status, final, headers, body):
    print(f"  {label}: GET {url}")
    print(f"    status {status}" + (f", ended at {final}" if final != url else ""))
    if headers is not None:
        print(f"    type {headers.get('Content-Type')!r}, length header "
              f"{headers.get('Content-Length')!r}")
        for cookie in headers.get_all("Set-Cookie") or []:
            print(f"    set-cookie {cookie.split(';', 1)[0].split('=', 1)[0]}=...")
    is_zip = body.startswith(ZIP_MAGIC)
    print(f"    {len(body)} bytes, md5 {hashlib.md5(body).hexdigest()}, "
          f"{'a zip' if is_zip else 'not a zip'}")
    if body and not is_zip:
        text = body[:300].decode("latin-1").replace("\r", " ").replace("\n", " ")
        print(f"    starts: {text!r}")
    return is_zip


def _save(out, name, source, body):
    os.makedirs(out, exist_ok=True)
    target = os.path.join(out, name)
    md5 = hashlib.md5(body).hexdigest()
    if os.path.isfile(target):
        with open(target, "rb") as f:
            if hashlib.md5(f.read()).hexdigest() == md5:
                print(f"    equals the {name} already in {out}")
                return
        target = os.path.join(out, f"{source}-{name}")
    with open(target, "wb") as f:
        f.write(body)
    print(f"    saved to {target}")


def probe_scrolls(name, out):
    opener, _ = _opener()
    first = SCROLLS.format(name=name)
    status, final, headers, body = _get(opener, first)
    _show("scrolls step 1", first, status, final, headers, body)
    if body.startswith(ZIP_MAGIC):          # the file came at once
        _save(out, name, "scrolls", body)
        return
    if status != 200:
        print("    step 1 refused: step 2 not tried")
        return
    status, final, headers, body = _get(opener, SCROLLS_GET)
    if _show("scrolls step 2", SCROLLS_GET, status, final, headers, body):
        _save(out, name, "scrolls", body)


def probe_wayback(name, out):
    opener, _ = _opener()
    captured = CAPTURED.format(name=name)
    ask = AVAILABLE.format(url=urllib.parse.quote(captured, safe=""))
    status, final, headers, body = _get(opener, ask)
    print(f"  wayback lookup: GET {ask}")
    print(f"    status {status}")
    try:
        closest = json.loads(body.decode("utf-8"))["archived_snapshots"]["closest"]
    except (ValueError, KeyError, TypeError):
        print(f"    no capture listed: {body[:300]!r}")
        return
    print(f"    closest capture {closest.get('timestamp')} "
          f"(status {closest.get('status')}, available {closest.get('available')})")
    raw = WAYBACK.format(ts=closest["timestamp"], url=captured)
    status, final, headers, body = _get(opener, raw)
    if _show("wayback raw", raw, status, final, headers, body):
        _save(out, name, "wayback", body)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("names", nargs="*", default=list(NAMES))
    args = ap.parse_args(argv)
    print(f"User-Agent: {net.USER_AGENT}")
    for name in args.names:
        print(f"{name}")
        probe_scrolls(name, args.out)
        probe_wayback(name, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
