"""Model-server status for the UI and agents (GET /v1/health).

Probes the Glimmer server at GLIMMER_URL with short timeouts and caches the
result briefly, so a page polling health does not hammer the model server.
Reports only state and model id, never the server URL, because health is
served without a token.

States: ready (answering), loading (up, model still loading), offline (no
connection), error (answered with something unexpected).
"""

import json
import threading
import time
import urllib.error
import urllib.request

from . import config

TTL_S = 10.0
TIMEOUT_S = 2.0
_lock = threading.Lock()
_cache: dict = {"at": 0.0, "value": None}


def _get(url: str, timeout: float):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        return r.status, (json.loads(body) if body.strip() else {})


def probe_glimmer(base_url: str | None = None, timeout: float = TIMEOUT_S) -> dict:
    base = (base_url or config.GLIMMER_URL).rstrip("/")
    t0 = time.monotonic()
    out = {"state": "offline", "ok": False, "model": None, "latency_ms": None,
           "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        # llama-server: /health is 200 when ready, 503 while loading. vLLM: 200 with an empty body.
        _get(base + "/health", timeout)
    except urllib.error.HTTPError as e:
        out["state"] = "loading" if e.code == 503 else "error"
        out["latency_ms"] = round((time.monotonic() - t0) * 1000)
        return out
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError):
        return out
    out.update(state="ready", ok=True, latency_ms=round((time.monotonic() - t0) * 1000))
    try:
        _, models = _get(base + "/v1/models", timeout)
        ids = [m.get("id") for m in models.get("data", []) if isinstance(m, dict) and m.get("id")]
        if ids:
            out["model"] = ids[0].rsplit("/", 1)[-1]
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError):
        pass  # ready but no model list: still usable
    return out


def glimmer_status() -> dict:
    with _lock:
        now = time.monotonic()
        if _cache["value"] is None or now - _cache["at"] > TTL_S:
            _cache["value"] = probe_glimmer()
            _cache["at"] = now
        return dict(_cache["value"])
