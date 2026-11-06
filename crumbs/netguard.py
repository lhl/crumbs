"""Request guards shared by the local servers (API and labeler).

Both servers run without a token on loopback for local development. Without
a token, two browser attacks must still be closed:

- Cross-site reads and writes: any web page the owner visits can send
  requests to http://127.0.0.1:<port>. Browsers attach an `Origin` header
  to those fetches, so tokenless servers refuse any request whose Origin is
  not a loopback page (or one listed in CRUMBS_CORS_ORIGINS). CORS headers
  are only sent for allowed origins.
- DNS rebinding: a hostile domain re-pointed at 127.0.0.1 passes the
  same-origin check in the browser but still carries its own name in the
  `Host` header, so tokenless servers require a loopback Host.

A token-protected server (any non-loopback bind) accepts any Origin and
Host, because the bearer token, which a foreign page cannot obtain, is the
access check there.
"""

import os
from urllib.parse import urlparse

LOOPBACK_NAMES = {"127.0.0.1", "localhost", "::1"}


def _hostname(netloc: str) -> str:
    return (urlparse("//" + netloc).hostname or "").lower()


def extra_origins() -> set[str]:
    return {o.strip().rstrip("/") for o in os.environ.get("CRUMBS_CORS_ORIGINS", "").split(",") if o.strip()}


def origin_allowed(origin: str | None, token_mode: bool) -> bool:
    """True when a browser page at `origin` may talk to this server."""
    if not origin:
        return True  # not a cross-origin browser fetch (curl, same-origin GET, <img>)
    if token_mode:
        return True
    if origin.rstrip("/") in extra_origins():
        return True
    return (urlparse(origin).hostname or "").lower() in LOOPBACK_NAMES


def host_allowed(host_header: str | None, token_mode: bool) -> bool:
    if token_mode:
        return True
    return _hostname(host_header or "") in LOOPBACK_NAMES


def request_allowed(headers, token_mode: bool) -> bool:
    return host_allowed(headers.get("Host"), token_mode) and origin_allowed(headers.get("Origin"), token_mode)


def cors_origin(headers, token_mode: bool) -> str | None:
    """The value for Access-Control-Allow-Origin, or None to send no CORS header."""
    origin = headers.get("Origin")
    if origin and origin_allowed(origin, token_mode):
        return origin
    return None


def is_json(headers) -> bool:
    """Writes must be JSON: a form or text/plain post from a foreign page is
    a "simple" request that skips the CORS preflight."""
    return (headers.get("Content-Type") or "").split(";")[0].strip().lower() == "application/json"
