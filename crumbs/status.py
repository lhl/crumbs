"""Status of the general model used by Ask (GET /v1/health).

Probes the configured server with a short timeout and caches the result.
Only the owner receives provider status or counts. Public liveness checks
do not contact any provider.

States: ready (answering), loading (up, model still loading), offline (no
connection), error (answered with something unexpected).
"""

import json
import re
import threading
import time
import urllib.error
import urllib.request

from . import config, model_endpoints

TTL_S = 10.0
TIMEOUT_S = 2.0
_lock = threading.Lock()
_cache: dict = {"at": 0.0, "value": None}


def _get(url: str, timeout: float):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        return r.status, (json.loads(body) if body.strip() else {})


def _display_name(value):
    """Do not expose arbitrary model paths or URL-shaped identifiers."""
    if not value:
        return None
    return value if re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]*(/[a-zA-Z0-9_-][a-zA-Z0-9._-]*)?", value) else "custom"


def remote_roles():
    return [role for role in ("decision", "vision", "general") if not model_endpoints.endpoint(role).local]


def owner_status(conn):
    """One snapshot of the local store. No model or source calls."""
    from . import pipeline, sources

    conn.execute("SAVEPOINT status_read")
    try:
        report = pipeline.status(conn)
        report["sources"] = sources.inventory(conn)
    finally:
        conn.execute("RELEASE status_read")
    report["models"] = {key: _display_name(name) for key, name in report["models"].items()}
    report["selected_evidence"] = [_display_name(name) for name in report["selected_evidence"]]
    report["remote_roles"] = remote_roles()
    return report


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
        if not isinstance(models, dict) or not isinstance(models.get("data"), list):
            return out
        ids = [m.get("id") for m in models.get("data", []) if isinstance(m, dict) and m.get("id")]
        if ids and isinstance(ids[0], str):
            out["model"] = _display_name(ids[0])
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError):
        pass  # ready but no model list: still usable
    return out


def probe_general() -> dict:
    t0 = time.monotonic()
    out = {"state": "offline", "ok": False, "model": None, "latency_ms": None,
           "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        target = model_endpoints.endpoint("general")
        if target.provider == "glimmer":
            return probe_glimmer()
        data = model_endpoints.models(target, TIMEOUT_S)["data"]
        if any(m.get("id") == target.model for m in data):
            out.update(state="ready", ok=True, model=_display_name(target.model))
        else:
            out["state"] = "error"
    except urllib.error.HTTPError as e:
        out["state"] = "loading" if e.code == 503 else "error"
    except (ValueError, KeyError, TypeError, AttributeError):
        out["state"] = "error"
    except OSError:
        pass
    out["latency_ms"] = round((time.monotonic() - t0) * 1000)
    return out


def glimmer_status() -> dict:  # legacy /v1/health field name
    with _lock:
        now = time.monotonic()
        if _cache["value"] is None or now - _cache["at"] > TTL_S:
            _cache["value"] = probe_general()
            _cache["at"] = now
        return dict(_cache["value"])
