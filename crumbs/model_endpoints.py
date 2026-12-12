"""Resolve the decision, vision, and general model endpoints."""

import ipaddress
import json
import os
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import config

SHISA_URL = "https://api.shisa.ai/openai/v1"
SHISA_DECISION = "shisa-ai/shisa-de-2.1"
SHISA_GENERAL = "office-pool/Qwen4-35B-A3B-Unbound"


@dataclass(frozen=True)
class Endpoint:
    base_url: str
    model: str
    provider: str
    key_env: str = ""
    local: bool = True

    @property
    def storage_model(self):
        return config.LOCAL_MODEL if self.provider == "glimmer" else self.model

    @property
    def checkpoint(self):
        return self.model or config.GLIMMER_CHECKPOINT

    def key(self):
        key = os.environ.get(self.key_env) if self.key_env else None
        if self.key_env and not key:
            raise ValueError(f"Set {self.key_env} to use the configured model endpoint")
        return key


def _loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def endpoint(role):
    """Role overrides beat profile defaults; untouched roles use legacy Glimmer."""
    profile = os.environ.get("CRUMBS_MODEL_PROFILE", "local")
    if profile not in ("local", "shisa"):
        raise ValueError("CRUMBS_MODEL_PROFILE must be local or shisa")
    prefix = f"CRUMBS_{role.upper()}_"
    fields = {field: os.environ[prefix + field] for field in ("BASE_URL", "MODEL", "API_KEY_ENV", "PROVIDER")
              if prefix + field in os.environ}
    if profile == "local" and not fields:
        # Preserve GLIMMER_URL for existing self-hosted LAN/tailnet deployments.
        return Endpoint(config.GLIMMER_URL.rstrip("/") + "/v1", config.GLIMMER_MODEL, "glimmer",
                        local=_loopback(urlsplit(config.GLIMMER_URL).hostname or ""))
    shisa = profile == "shisa"
    base = fields.get("BASE_URL", SHISA_URL if shisa else "").rstrip("/")
    model = fields.get("MODEL", (SHISA_DECISION if role == "decision" else SHISA_GENERAL) if shisa else "")
    provider = fields.get("PROVIDER", "shisa-de" if shisa and role == "decision" else "openai")
    # A URL override never implicitly forwards the profile's credential to another host.
    key_env = fields.get("API_KEY_ENV", "SHISA_API_KEY" if shisa and base.removesuffix("/v1") ==
                         SHISA_URL.removesuffix("/v1") else "")
    url = urlsplit(base)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None or
            url.query or url.fragment or not model):
        raise ValueError(f"Set {prefix}BASE_URL (HTTP(S), without credentials) and {prefix}MODEL")
    is_local = _loopback(url.hostname)
    if key_env and url.scheme != "https" and not is_local:
        raise ValueError(f"{prefix}BASE_URL must use HTTPS when sending a credential off-machine")
    if not is_local and os.environ.get("CRUMBS_ALLOW_REMOTE_MODELS") != "1":
        raise ValueError("Set CRUMBS_ALLOW_REMOTE_MODELS=1 to send model inputs off-machine")
    if provider not in (("openai", "shisa-de") if role == "decision" else ("openai",)):
        raise ValueError(f"Unsupported {prefix}PROVIDER")
    if not base.endswith("/v1"):
        base += "/v1"
    return Endpoint(base, model, provider, key_env, is_local)


def production_models():
    """Default to the active role's writes, unless explicitly selecting stored rows."""
    if "CRUMBS_PRODUCTION_MODEL" in os.environ:
        return config.PRODUCTION_MODEL, config.PRODUCTION_MODEL
    return endpoint("decision").storage_model, endpoint("vision").storage_model


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _json_request(target, suffix, timeout, body=None):
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    key = target.key()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(target.base_url + suffix,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers=headers)
    handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
    if target.local:
        handlers.append(urllib.request.ProxyHandler({}))
    send = urllib.request.build_opener(*handlers).open
    with send(req, timeout=timeout) as response:
        return json.load(response)


def models(target, timeout):
    return _json_request(target, "/models", timeout)


def chat(target, body, timeout):
    if target.model:
        body = {**body, "model": target.model}
    return _json_request(target, "/chat/completions", timeout, body)


def structured_body(target, messages, max_tokens, schema):
    if target.provider == "glimmer":
        return config.glimmer_body(messages, max_tokens, schema)
    # Specify the schema in the prompt, not a server-specific guided-decoding
    # option. Both stages validate the returned object in Crumbs.
    user = messages[-1]
    content = [*user["content"], {"type": "text", "text": "JSON schema: " + json.dumps(schema)}]
    return {"messages": [*messages[:-1], {**user, "content": content}],
            "max_tokens": max_tokens, "temperature": 0.2}
