"""The launcher's one way onto the network: an honest opener.

Every request names the launcher (`USER_AGENT`, with the project's public
page) and none poses as a browser. A source that answers only a browser is
dropped from the lists, not imitated.

This module loads urllib, so it is imported lazily, inside the functions that
download (`wine.download`, `patch_fetch.get`): the Windows window must not
load network code at start.
"""
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

from installer.steps import REMASTER_VERSION

USER_AGENT = (f"BeachLifeRemaster/{REMASTER_VERSION} "
              "(+https://github.com/atix07/BeachLife-Remaster)")

# Where Linux distributions keep their CA bundle. A frozen build's OpenSSL may
# look in the build machine's place, which another distribution does not have.
CA_BUNDLES = ("/etc/ssl/certs/ca-certificates.crt",
              "/etc/pki/tls/certs/ca-bundle.crt",
              "/etc/ssl/ca-bundle.pem",
              "/etc/ssl/cert.pem")


class NoCertificates(Exception):
    """A frozen Linux build found no CA file to check a download with."""


def _ssl_context():
    """None (urlopen's own checking), unless a frozen Linux build cannot find
    its CA file: then a context checking against the first system bundle that
    exists. Raises NoCertificates when there is none."""
    if not (getattr(sys, "frozen", False) and sys.platform.startswith("linux")):
        return None
    import ssl
    if os.path.isfile(ssl.get_default_verify_paths().cafile or ""):
        return None
    for bundle in CA_BUNDLES:
        if os.path.isfile(bundle):
            return ssl.create_default_context(cafile=bundle)
    raise NoCertificates("No CA certificates found on this system to check "
                         "the download with.")


_PORTS = {"http": 80, "https": 443}


def _origin(url):
    """(scheme, host, port) of a URL, the port filled in."""
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    return scheme, (parts.hostname or "").lower(), parts.port or _PORTS.get(scheme)


def same_origin(a, b):
    """Whether two URLs are on the same site: scheme, host and port."""
    return _origin(a) == _origin(b)


class _Redirect(urllib.request.HTTPRedirectHandler):
    """urllib's redirects, with two rules for a site's session cookie: a
    redirect from https to anything else is refused (an HTTPError), and a
    `Cookie` header does not follow a redirect to another site (scheme, host
    or port). urllib itself copies every header to any redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = _origin(req.full_url), _origin(newurl)
        if old[0] == "https" and new[0] != "https":
            raise urllib.error.HTTPError(
                newurl, code, f"refused a redirect from https to "
                f"{new[0] or 'an unknown scheme'}: {newurl}", headers, fp)
        follow = super().redirect_request(req, fp, code, msg, headers, newurl)
        if follow is not None and old != new:
            follow.headers.pop("Cookie", None)
            follow.unredirected_hdrs.pop("Cookie", None)
        return follow


def _director(context):
    """urllib's opener with `_Redirect`, checking https with `context` (None:
    Python's own)."""
    handlers = [_Redirect()]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers)


def default_opener():
    """`open(url_or_request, timeout=60)`: urllib that sends `USER_AGENT`
    (over any User-Agent a passed Request carries), follows redirects by
    `_Redirect`'s rules, with the CA fallback of `_ssl_context`. Raises
    NoCertificates now, not at the first request."""
    director = _director(_ssl_context())

    def open_(url, timeout=60):
        request = (url if isinstance(url, urllib.request.Request)
                   else urllib.request.Request(url))
        request.add_header("User-Agent", USER_AGENT)
        return director.open(request, timeout=timeout)
    return open_
