"""The 1.1 patch fetcher: its sources, the cache and the player's own file.

A fake opener serves bytes, so nothing here goes on the network. The real
patches are Eidos' files and never come near the repo: the pinned names,
sizes and md5s in `installer/data/patches.json` are all it holds."""
import email.message
import hashlib
import http.client
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from installer import lock, net, patch_fetch, wine
from installer.patch_fetch import FetchError, Pinned, Source

ROOT = Path(__file__).resolve().parents[1]
NAME = "p.zip"
BODY = b"PK\x03\x04" + bytes(range(256)) * 40          # zip-looking, 10244 bytes
SCROLLS = "https://www.patches-scrolls.de/download.php?g=Beach%2BLife&f=p.zip"
GET_PHP = "https://www.patches-scrolls.de/get.php"


def _md5(data):
    return hashlib.md5(data).hexdigest()


def _header(request, name):
    """A header of a urllib Request, which stores names capitalized."""
    return request.get_header(name.capitalize())


class _Response:
    """What urlopen gives back: `read(n)`, `headers`, a context manager.
    `cut`: after that many bytes, the connection drops."""

    def __init__(self, body, headers=(), cut=None, url=None):
        self._body, self._pos, self._cut = body, 0, cut
        self.url = url              # where it ended; the request's when None
        self.status = 200
        self.headers = email.message.Message()
        for key, value in headers:
            self.headers[key] = value

    def read(self, n=-1):
        if self._cut is not None and self._pos >= self._cut:
            raise http.client.IncompleteRead(b"", len(self._body) - self._pos)
        end = len(self._body) if n is None or n < 0 else self._pos + n
        if self._cut is not None:
            end = min(end, self._cut)
        chunk = self._body[self._pos:end]
        self._pos += len(chunk)
        return chunk

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Opener:
    """Serves `routes` (url -> bytes, _Response or an exception) and records
    every request it is given."""

    def __init__(self, routes):
        self.routes = dict(routes)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        url = request.full_url if isinstance(request, urllib.request.Request) else request
        what = self.routes.get(url, urllib.error.HTTPError(url, 404, "Not Found",
                                                           None, None))
        if isinstance(what, BaseException):
            raise what
        if isinstance(what, bytes):
            what = _Response(what)
        if what.url is None:
            what.url = url
        return what

    @property
    def urls(self):
        return [r.full_url for r in self.requests]


def _never(request, timeout=None):
    pytest.fail(f"the opener was called: {request}")


@pytest.fixture
def pinned(tmp_path, monkeypatch):
    """Point patch_fetch at a patches.json of `p.zip` with the given sources."""
    def make(*sources, body=BODY):
        path = tmp_path / "patches.json"
        path.write_text(json.dumps({"patches": {NAME: {
            "size": len(body), "md5": _md5(body),
            "sources": [{"kind": k, "url": u} for k, u in sources]}}}))
        monkeypatch.setattr(patch_fetch, "default_pinned_path", lambda: path)
        return patch_fetch.load_pinned()[NAME]
    return make


def _leftovers(data):
    folder = Path(data) / "patches"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def _get(data, lines=None, **kw):
    return patch_fetch.get(NAME, data, (lines if lines is not None else []).append,
                           **kw)


# --- the sources -----------------------------------------------------------

def test_first_working_source_wins(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"), ("direct", "https://b.example/p.zip"))
    opener = _Opener({"https://a.example/p.zip": urllib.error.URLError("refused"),
                      "https://b.example/p.zip": BODY})
    lines, progress = [], []
    got = _get(tmp_path / "data", lines, opener=opener,
               progress=lambda *a: progress.append(a))
    assert got == tmp_path / "data" / "patches" / NAME
    assert _md5(got.read_bytes()) == _md5(BODY)
    assert opener.urls == ["https://a.example/p.zip", "https://b.example/p.zip"]
    assert any("a.example" in line and "refused" in line for line in lines)
    assert progress[-1] == ("download", len(BODY), len(BODY))
    assert _leftovers(tmp_path / "data") == [NAME]


def test_scrolls_source_sends_the_cookie_to_get_php(tmp_path, pinned):
    pinned(("scrolls", SCROLLS))
    page = _Response(b"<div>download starts</div>",
                     headers=[("Set-Cookie", "SESSab12=cd34; path=/; HttpOnly"),
                              ("Content-Type", "text/html")])
    opener = _Opener({SCROLLS: page, GET_PHP: BODY})
    got = _get(tmp_path / "data", opener=opener)
    assert got.read_bytes() == BODY
    assert opener.urls == [SCROLLS, GET_PHP]
    first, second = opener.requests
    assert _header(first, "Cookie") is None
    assert _header(second, "Cookie") == "SESSab12=cd34"
    assert [_header(r, "User-Agent") for r in opener.requests] == [net.USER_AGENT] * 2


def test_scrolls_without_a_cookie_still_asks_get_php(tmp_path, pinned):
    pinned(("scrolls", SCROLLS))
    opener = _Opener({SCROLLS: b"<html></html>", GET_PHP: BODY})
    assert _get(tmp_path / "data", opener=opener).read_bytes() == BODY
    assert _header(opener.requests[1], "Cookie") is None


def test_a_wrong_file_is_never_kept(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"))
    other = b"PK\x03\x04" + b"\x00" * (len(BODY) - 4)      # same size, other bytes
    opener = _Opener({"https://a.example/p.zip": other})
    lines = []
    with pytest.raises(FetchError) as exc:
        _get(tmp_path / "data", lines, opener=opener)
    assert any("md5" in r and "a.example" in r for r in exc.value.reasons)
    assert any("md5" in line for line in lines)
    assert _leftovers(tmp_path / "data") == []


def test_a_larger_file_is_stopped_and_never_kept(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"))
    opener = _Opener({"https://a.example/p.zip": BODY + b"more"})
    with pytest.raises(FetchError) as exc:
        _get(tmp_path / "data", opener=opener)
    assert any("larger" in r for r in exc.value.reasons)
    assert _leftovers(tmp_path / "data") == []


def test_a_mismatch_moves_on_to_the_next_source(tmp_path, pinned):
    """A mirror can hold a different file: the next source is tried."""
    pinned(("direct", "https://a.example/p.zip"), ("direct", "https://b.example/p.zip"))
    other = b"PK\x03\x04" + b"\x01" * (len(BODY) - 4)      # same size, other md5
    opener = _Opener({"https://a.example/p.zip": other,
                      "https://b.example/p.zip": BODY})
    lines = []
    got = _get(tmp_path / "data", lines, opener=opener)
    assert got.read_bytes() == BODY
    assert any("a.example" in line and "md5" in line for line in lines)


def test_a_web_page_is_a_failed_source_not_a_file(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"), ("direct", "https://b.example/p.zip"))
    opener = _Opener({"https://a.example/p.zip": b"<!DOCTYPE html><html>gone</html>",
                      "https://b.example/p.zip": BODY})
    lines = []
    assert _get(tmp_path / "data", lines, opener=opener).read_bytes() == BODY
    assert any("a.example" in line and "not a zip" in line for line in lines)


def test_a_cut_off_download_leaves_nothing(tmp_path, pinned):
    """Review Focus 2: the connection drops half-way."""
    pinned(("direct", "https://a.example/p.zip"))
    data = tmp_path / "data"
    cut = _Opener({"https://a.example/p.zip": _Response(BODY, cut=len(BODY) // 2)})
    with pytest.raises(FetchError) as exc:
        _get(data, opener=cut)
    assert exc.value.reasons and "a.example" in exc.value.reasons[0]
    assert _leftovers(data) == []
    again = _Opener({"https://a.example/p.zip": BODY})
    assert _get(data, opener=again).read_bytes() == BODY
    assert again.urls == ["https://a.example/p.zip"]
    assert _leftovers(data) == [NAME]


def test_a_short_answer_is_incomplete_and_leaves_nothing(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"))
    opener = _Opener({"https://a.example/p.zip": BODY[:1000]})
    with pytest.raises(FetchError) as exc:
        _get(tmp_path / "data", opener=opener)
    assert any("incomplete" in r for r in exc.value.reasons)
    assert _leftovers(tmp_path / "data") == []


def test_a_stale_partial_is_cleared_first(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"))
    folder = tmp_path / "data" / "patches"
    folder.mkdir(parents=True)
    (folder / (NAME + ".partial")).write_bytes(b"left over by a killed launcher")
    opener = _Opener({"https://a.example/p.zip": BODY})
    assert _get(tmp_path / "data", opener=opener).read_bytes() == BODY
    assert _leftovers(tmp_path / "data") == [NAME]


def test_a_cancelled_download_leaves_nothing(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"))
    opener = _Opener({"https://a.example/p.zip": BODY})

    def cancel(*a):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        _get(tmp_path / "data", opener=opener, progress=cancel)
    assert _leftovers(tmp_path / "data") == []


@pytest.fixture
def no_proxy(monkeypatch):
    """The real urllib must go straight to the local servers."""
    import os
    for var in list(os.environ):
        if var.lower().endswith("_proxy"):
            monkeypatch.delenv(var)
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")


class _Server:
    """A web server on 127.0.0.1 (a free port). `answer(path, headers)` ->
    (status, [(header, value)], body); every request is recorded in `seen`
    as (path, User-Agent, Cookie)."""

    def __init__(self, answer):
        import http.server
        import threading
        seen = self.seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("User-Agent"),
                             self.headers.get("Cookie")))
                status, headers, body = answer(self.path, self.headers)
                self.send_response(status)
                for key, value in headers:
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


def _scrolls_site(get_php):
    """patches-scrolls.de's two steps: download.php sets SESSx=42;
    `get_php(headers)` answers get.php."""
    def answer(path, headers):
        if path.startswith("/download.php"):
            return 200, [("Set-Cookie", "SESSx=42; path=/")], b"<html>wait</html>"
        if path == "/get.php":
            return get_php(headers)
        return 404, [], b""
    return answer


def test_the_scrolls_flow_over_a_real_http_connection(tmp_path, pinned, no_proxy):
    """No opener is passed: `net.default_opener` and urllib do the two steps
    against a server on 127.0.0.1 that sends the file only with its cookie."""
    def get_php(headers):
        if headers.get("Cookie") == "SESSx=42":
            return 200, [], BODY
        return 403, [], b""
    with _Server(_scrolls_site(get_php)) as site:
        pinned(("scrolls", site.base + "/download.php?g=Beach%2BLife&f=p.zip"))
        got = _get(tmp_path / "data")
    assert got.read_bytes() == BODY
    assert site.seen == [("/download.php?g=Beach%2BLife&f=p.zip", net.USER_AGENT, None),
                         ("/get.php", net.USER_AGENT, "SESSx=42")]


def test_the_cookie_does_not_follow_a_redirect_to_another_host(tmp_path, pinned,
                                                                no_proxy):
    """get.php sends the download elsewhere (another port: another origin):
    the file is fetched there, but the site's session cookie stays behind."""
    with _Server(lambda path, headers: (200, [], BODY)) as cdn:
        def get_php(headers):
            return 302, [("Location", cdn.base + "/files/p.zip")], b""
        with _Server(_scrolls_site(get_php)) as site:
            pinned(("scrolls", site.base + "/download.php?g=Beach%2BLife&f=p.zip"))
            got = _get(tmp_path / "data")
    assert got.read_bytes() == BODY
    assert site.seen[1] == ("/get.php", net.USER_AGENT, "SESSx=42")
    assert cdn.seen == [("/files/p.zip", net.USER_AGENT, None)]


def test_the_cookie_follows_a_redirect_on_the_same_site(tmp_path, pinned, no_proxy):
    def answer(path, headers):
        if path == "/get.php":
            return 302, [("Location", "/files/p.zip")], b""
        if path == "/files/p.zip":
            return 200, [], BODY
        return _scrolls_site(None)(path, headers)
    with _Server(answer) as site:
        pinned(("scrolls", site.base + "/download.php?g=Beach%2BLife&f=p.zip"))
        _get(tmp_path / "data")
    assert site.seen[2] == ("/files/p.zip", net.USER_AGENT, "SESSx=42")


def _redirect(old, new, cookie="SESSx=42"):
    """What the opener's redirect handler makes of a 302 from `old` to `new`."""
    handler = [h for h in net._director(None).handlers
               if isinstance(h, urllib.request.HTTPRedirectHandler)]
    assert len(handler) == 1
    request = urllib.request.Request(old, headers={"User-Agent": net.USER_AGENT,
                                                   "Cookie": cookie})
    return handler[0].redirect_request(request, None, 302, "Found",
                                       email.message.Message(), new)


def test_a_redirect_from_https_to_http_is_refused():
    with pytest.raises(urllib.error.HTTPError, match="https"):
        _redirect("https://www.patches-scrolls.de/get.php",
                  "http://www.patches-scrolls.de/get.php")


@pytest.mark.parametrize("new,cookie", [
    ("https://www.patches-scrolls.de/files/p.zip", "SESSx=42"),
    ("https://cdn.example/p.zip", None),
    ("https://www.patches-scrolls.de:8443/p.zip", None),
])
def test_the_redirect_handler_keeps_the_cookie_on_its_own_site(new, cookie):
    request = _redirect("https://www.patches-scrolls.de/get.php", new)
    assert request.full_url == new
    assert _header(request, "Cookie") == cookie
    assert _header(request, "User-Agent") == net.USER_AGENT


def test_a_download_page_on_another_site_fails_the_scrolls_source(tmp_path, pinned):
    """download.php redirected elsewhere: that site's cookies are never
    carried back to the source's own get.php."""
    pinned(("scrolls", SCROLLS), ("direct", "https://b.example/p.zip"))
    page = _Response(b"<html></html>", url="https://elsewhere.example/landing",
                     headers=[("Set-Cookie", "THEIRS=1")])
    opener = _Opener({SCROLLS: page, "https://b.example/p.zip": BODY})
    lines = []
    assert _get(tmp_path / "data", lines, opener=opener).read_bytes() == BODY
    assert opener.urls == [SCROLLS, "https://b.example/p.zip"]
    assert any("elsewhere.example" in line for line in lines)


# --- the cache -------------------------------------------------------------

def test_the_cache_is_used_without_network(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"))
    cached = tmp_path / "data" / "patches" / NAME
    cached.parent.mkdir(parents=True)
    cached.write_bytes(BODY)
    assert _get(tmp_path / "data", opener=_never) == cached
    assert cached.read_bytes() == BODY


def test_a_bad_cached_file_is_downloaded_again(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"))
    cached = tmp_path / "data" / "patches" / NAME
    cached.parent.mkdir(parents=True)
    cached.write_bytes(BODY[:-1] + b"!")
    opener = _Opener({"https://a.example/p.zip": BODY})
    assert _get(tmp_path / "data", opener=opener).read_bytes() == BODY
    assert opener.urls == ["https://a.example/p.zip"]


def test_another_launcher_downloading_is_busy(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"))
    with lock.hold(tmp_path / "data" / "patches" / "lock", "downloading the 1.1 patch"):
        with pytest.raises(lock.Busy):
            _get(tmp_path / "data", opener=_never)


# --- the player's own file -------------------------------------------------

def test_all_sources_fail_then_the_picked_file_is_used(tmp_path, pinned):
    pin = pinned(("direct", "https://a.example/p.zip"))
    mine = tmp_path / "Downloads" / "blife (1).zip"
    mine.parent.mkdir()
    mine.write_bytes(BODY)
    asked = []

    def pick(p):
        asked.append(p)
        return mine
    opener = _Opener({"https://a.example/p.zip": urllib.error.URLError("offline")})
    lines = []
    got = _get(tmp_path / "data", lines, opener=opener, pick_file=pick)
    assert asked == [pin]
    assert got == tmp_path / "data" / "patches" / NAME
    assert got.read_bytes() == BODY
    assert mine.read_bytes() == BODY                 # copied, not moved
    assert patch_fetch.DOWNLOAD_FAILED.format(name=NAME, size=len(BODY)) in lines
    assert _leftovers(tmp_path / "data") == [NAME]


def test_a_wrong_picked_file_is_refused_with_its_name(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"))
    wrong = tmp_path / "other.zip"
    wrong.write_bytes(b"PK\x03\x04 not the patch")
    opener = _Opener({})
    with pytest.raises(FetchError) as exc:
        _get(tmp_path / "data", opener=opener, pick_file=lambda p: wrong)
    assert str(exc.value) == ("other.zip is not the official patch p.zip: "
                              "its checksum does not match.")
    assert _leftovers(tmp_path / "data") == []
    assert wrong.is_file()


def test_no_pick_says_the_download_failed(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"))
    for pick in (None, lambda p: None):
        with pytest.raises(FetchError) as exc:
            _get(tmp_path / "data", opener=_Opener({}), pick_file=pick)
        assert str(exc.value) == (
            f"The official 1.1 patch could not be downloaded. Choose the file "
            f"p.zip ({len(BODY)} bytes) if you have it.")
        assert _leftovers(tmp_path / "data") == []


def test_no_ca_certificates_still_offers_the_picked_file(tmp_path, pinned, monkeypatch):
    pinned(("direct", "https://a.example/p.zip"))

    def no_certs():
        raise net.NoCertificates("No CA certificates found on this system")
    monkeypatch.setattr(net, "default_opener", no_certs)
    mine = tmp_path / "p.zip"
    mine.write_bytes(BODY)
    lines = []
    got = _get(tmp_path / "data", lines, pick_file=lambda p: mine)
    assert got.read_bytes() == BODY
    assert any("No CA certificates" in line for line in lines)


def test_an_error_of_the_picker_is_not_called_a_folder_error(tmp_path, pinned):
    """Only taking the lock is "could not make the folder"; an OSError of
    the player's dialog passes through as itself, and nothing is left."""
    pinned(("direct", "https://a.example/p.zip"))

    def broken(pin):
        raise PermissionError("the dialog could not open")
    with pytest.raises(PermissionError, match="the dialog could not open"):
        _get(tmp_path / "data", opener=_Opener({}), pick_file=broken)
    assert _leftovers(tmp_path / "data") == []


def test_a_data_folder_that_cannot_be_made_is_a_fetch_error(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"))
    blocked = tmp_path / "data"
    blocked.write_bytes(b"a file where the folder should be")
    with pytest.raises(FetchError, match="could not make the folder"):
        _get(blocked, opener=_never)


def test_an_unknown_patch_name_is_an_error(tmp_path, pinned):
    pinned(("direct", "https://a.example/p.zip"))
    with pytest.raises(FetchError, match="nope.zip"):
        patch_fetch.get("nope.zip", tmp_path / "data", print, opener=_never)


# --- the pinned list -------------------------------------------------------

def test_only_the_polish_patch_is_pinned():
    """C1: Eidos' European and UK patches write another 1.1 build, which the
    remaster does not fit; they are not listed, so nothing downloads them or
    asks for them."""
    pinned = patch_fetch.load_pinned()
    assert set(pinned) == {"blife11pl.zip"}
    for name, pin in pinned.items():
        assert isinstance(pin, Pinned) and pin.name == name
        assert re.fullmatch(r"[0-9a-f]{32}", pin.md5)
        assert pin.size > 0
        assert pin.sources and all(isinstance(s, Source) for s in pin.sources)
        assert all(s.kind in ("scrolls", "direct") for s in pin.sources)
        assert all(s.url.startswith("https://") for s in pin.sources)


def test_the_polish_patch_is_pinned_as_measured():
    pin = patch_fetch.load_pinned()["blife11pl.zip"]
    assert (pin.size, pin.md5) == (602568, "454898ed6b245a6defcd3b8b269f0abb")
    assert pin.sources[0] == Source("scrolls", "https://www.patches-scrolls.de/"
                                    "download.php?g=Beach%2BLife&f=blife11pl.zip")
    assert pin.old_exe == (0x6F557E88, 2_211_279)


def test_the_pinned_old_exe_is_the_one_the_patch_updates():
    """The pin is the patch's own record of the v1.0 exe it accepts (its
    directory entry: the un-keyed checksum and the size)."""
    from installer import v11patch
    from paths import PATCH_ZIPS, have_patch
    if not have_patch("blife11pl.zip"):
        pytest.skip(f"needs blife11pl.zip in {PATCH_ZIPS}")
    patch = v11patch.read_zip(PATCH_ZIPS / "blife11pl.zip")
    exe = next(e for e in patch.entries if e.name.lower() == "beachlife.exe")
    pin = patch_fetch.load_pinned()["blife11pl.zip"]
    assert [row[:2] for row in exe.sources] == [pin.old_exe]


def test_the_owners_v10_exe_matches_the_pin():
    from installer import v11patch
    from paths import V10_DIR
    exe = V10_DIR / "BeachLife.exe"
    if not exe.is_file():
        pytest.skip(f"needs {V10_DIR}")
    data = exe.read_bytes()
    pin = patch_fetch.load_pinned()["blife11pl.zip"]
    assert (v11patch.checksum(data), len(data)) == pin.old_exe


@pytest.mark.parametrize("old_exe", ['{"checksum": "zz", "size": 1}',
                                     '{"checksum": "100000000", "size": 1}',
                                     '{"checksum": "1", "size": 0}',
                                     '{"size": 1}'])
def test_a_bad_old_exe_pin_is_a_fetch_error(tmp_path, old_exe):
    path = tmp_path / "patches.json"
    path.write_text('{"patches": {"p.zip": {"size": 1, "md5": "' + "a" * 32
                    + '", "sources": [], "old_exe": ' + old_exe + '}}}')
    with pytest.raises(FetchError, match="unreadable"):
        patch_fetch.load_pinned(path)


def test_an_old_exe_pin_is_optional(tmp_path):
    path = tmp_path / "patches.json"
    path.write_text('{"patches": {"p.zip": {"size": 1, "md5": "' + "a" * 32
                    + '", "sources": []}}}')
    assert patch_fetch.load_pinned(path)["p.zip"].old_exe is None


@pytest.mark.parametrize("raw", [
    "{",
    '{"patches": {"p.zip": {"size": 1, "md5": "xyz", "sources": []}}}',
    '{"patches": {"p.zip": {"size": 1, "md5": "' + "a" * 32 + '", '
    '"sources": [{"kind": "ftp", "url": "https://x"}]}}}',
    '{"patches": {"p.zip": {"md5": "' + "a" * 32 + '", "sources": []}}}',
])
def test_an_unreadable_pinned_list_is_a_fetch_error(tmp_path, raw):
    path = tmp_path / "patches.json"
    path.write_text(raw)
    with pytest.raises(FetchError, match="unreadable"):
        patch_fetch.load_pinned(path)


def test_the_user_agent_names_the_launcher_and_its_page():
    assert net.USER_AGENT == ("BeachLifeRemaster/2.0 "
                              "(+https://github.com/atix07/BeachLife-Remaster)")


def test_importing_patch_fetch_loads_no_network_code():
    code = ("import sys, installer.patch_fetch\n"
            "print(','.join(m for m in ('urllib.request', 'http.client', 'ssl',"
            " 'installer.net') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


# --- the shared opener -----------------------------------------------------

def _record_urlopen(monkeypatch):
    """Every request the default opener's urllib director is asked for."""
    seen = []

    def fake(self, request, data=None, timeout=None):
        seen.append(request)
        raise urllib.error.URLError("offline")
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fake)
    return seen


def test_wine_download_sends_the_user_agent(tmp_path, monkeypatch):
    seen = _record_urlopen(monkeypatch)
    pin = wine.Pinned(version="11.0", urls=("https://example.invalid/w.tar.xz",),
                      size=1, sha256="0" * 64, folder="wine-11.0")
    with pytest.raises(wine.WineError):
        wine.download(tmp_path / "data", pin, lambda m: None)
    assert len(seen) == 1
    assert seen[0].full_url == "https://example.invalid/w.tar.xz"
    assert _header(seen[0], "User-Agent") == net.USER_AGENT


def test_the_default_opener_overrides_a_requests_own_user_agent(monkeypatch):
    seen = _record_urlopen(monkeypatch)
    request = urllib.request.Request("https://example.invalid/",
                                     headers={"User-Agent": "Mozilla/5.0"})
    with pytest.raises(urllib.error.URLError):
        net.default_opener()(request, timeout=5)
    assert _header(seen[0], "User-Agent") == net.USER_AGENT
