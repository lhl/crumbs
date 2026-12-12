"""Resolve the decision, vision, and general model endpoints."""

import ipaddress
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import config

SHISA_URL = "https://api.shisa.ai/openai/v1"
SHISA_DECISION = "shisa-ai/shisa-de-2.1"
SHISA_GENERAL = "office-pool/Qwen4-35B-A3B-Unbound"
# Local llama.cpp sampling settings for a second attempt at a looping read.
GLIMMER_DRY = {"dry_multiplier": 0.8, "dry_allowed_length": 6, "dry_penalty_last_n": 128}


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

    @property
    def local_glimmer_gguf(self):
        return self.local and self.provider == "glimmer" and not self.model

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
    if provider not in (("openai", "shisa-de") if role == "decision" else ("openai",)):
        raise ValueError(f"Unsupported {prefix}PROVIDER")
    return _validated(base, model, provider, key_env, prefix + "BASE_URL")


def _validated(base, model, provider, key_env, setting):
    try:
        url = urlsplit(base)
        valid = (url.scheme in ("http", "https") and url.hostname and url.username is None
                 and not url.query and not url.fragment and (url.port is None or url.port > 0)
                 and not any(c.isspace() or c in "?#\\" or not c.isprintable() for c in base))
    except ValueError:
        raise ValueError(f"Invalid URL in {setting}") from None
    if not valid or (not model and provider != "glimmer"):
        raise ValueError(f"Check {setting} (HTTP(S), without credentials) and the configured model")
    if key_env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_env):
        raise ValueError("Expected the name of an environment variable for model credentials")
    is_local = _loopback(url.hostname)
    if key_env and url.scheme != "https" and not is_local:
        raise ValueError(f"{setting} must use HTTPS when sending a credential off-machine")
    if not is_local and os.environ.get("CRUMBS_ALLOW_REMOTE_MODELS") != "1":
        raise ValueError("Set CRUMBS_ALLOW_REMOTE_MODELS=1 to send model inputs off-machine")
    if not base.endswith("/v1"):
        base += "/v1"
    return Endpoint(base, model, provider, key_env, is_local)


def batch_targets(role: str) -> tuple[Endpoint, ...]:
    """Add explicitly configured copies of one role. Never inherit credentials."""
    if role not in ("decision", "vision"):
        raise ValueError("Only photo decision and vision roles have batch servers")
    primary = endpoint(role)
    setting = f"CRUMBS_{role.upper()}_REPLICAS"
    try:
        replicas = json.loads(os.environ.get(setting, "[]"))
        if not isinstance(replicas, list):
            raise ValueError
    except (ValueError, RecursionError):
        raise ValueError(f"Expected a JSON list in {setting}") from None
    targets = [primary]
    used = {primary.base_url}
    for number, item in enumerate(replicas, 1):
        name = f"{setting} entry {number}"
        if (not isinstance(item, dict) or set(item) - {"base_url", "api_key_env"}
                or not isinstance(item.get("base_url"), str) or not isinstance(item.get("api_key_env", ""), str)):
            raise ValueError(f"Expected base_url and optional api_key_env in {name}")
        target = _validated(item["base_url"].rstrip("/"), primary.model, primary.provider,
                            item.get("api_key_env", ""), name)
        if target.base_url in used:
            raise ValueError(f"Duplicate endpoint in {name}")
        used.add(target.base_url)
        targets.append(target)
    return tuple(targets)


def batch_summary():
    return {role: {"servers": len(pool), "remote": sum(not t.local for t in pool)}
            for role in ("decision", "vision") if (pool := batch_targets(role))}


def production_models():
    """Default to the active role's writes, unless explicitly selecting stored rows."""
    if "CRUMBS_PRODUCTION_MODEL" in os.environ:
        return config.PRODUCTION_MODEL, config.PRODUCTION_MODEL
    return endpoint("decision").storage_model, endpoint("vision").storage_model


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def retry_delay(status, headers):
    """Retry a transient rejection once. Never shorten a provider's requested wait."""
    if status not in (429, 502, 503, 504):
        return None
    delay = headers.get("Retry-After") if headers else None
    if delay is None:
        return None if status == 429 else 1
    if delay.isascii() and delay.isdigit() and len(delay) <= 2 and int(delay) <= 10:
        return int(delay)
    return None


class ModelRequestError(urllib.error.URLError):
    """A failed provider request with no raw body, URL, path or credentials."""

    def __init__(self, error):
        status = getattr(error, "status", None)
        self.diagnostic = f"HTTP {status}" if type(status) is int and 100 <= status <= 599 else type(error).__name__
        super().__init__(self.diagnostic)


def failure(error) -> tuple[str, bool]:
    """Only emit trusted summaries to the batch log."""
    unavailable = isinstance(error, (urllib.error.URLError, TimeoutError, ConnectionError))
    if isinstance(error, ModelRequestError):
        return error.diagnostic, unavailable
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}", unavailable
    return type(error).__name__, unavailable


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
    try:
        response = send(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        delay = retry_delay(e.code, e.headers) if body is not None else None
        if delay is None:
            raise
        e.close()
        time.sleep(delay)
        response = send(req, timeout=timeout)
    with response:
        return json.load(response)


def models(target, timeout):
    return _json_request(target, "/models", timeout)


def chat(target, body, timeout):
    if target.model:
        body = {**body, "model": target.model}
    data = _json_request(target, "/chat/completions", timeout, body)
    choices = data.get("choices") if isinstance(data, dict) else None
    if (not isinstance(choices, list) or not choices or not isinstance(choices[0], dict)
            or not isinstance(choices[0].get("message"), dict)):
        raise ModelRequestError(ValueError("invalid chat response"))
    return data


def retryable_length(choice):
    """Only retry a structured read with more room if the model did not refuse it."""
    return choice.get("finish_reason") == "length" and not choice["message"].get("refusal")


def completed_message(choice, *, allow_tools=False):
    """Reject interrupted replies even when the prefix looks usable."""
    message = choice["message"]
    reason = choice.get("finish_reason")
    calls = message.get("tool_calls")
    # Some local servers omit the reason or return "stop" with valid calls.
    if reason not in (None, "stop") and not (reason == "tool_calls" and calls):
        raise ValueError("Model response incomplete")
    if message.get("refusal") or message.get("function_call") or (calls and not allow_tools):
        raise ValueError("Unexpected model response")
    if message.get("content") is not None and not isinstance(message["content"], str):
        raise ValueError("Invalid model content")
    return message


def read_image_json(target, image_url, prompt, max_tokens, schema):
    """Return a complete JSON candidate for the caller's field validator."""
    body = structured_body(target, [
        {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": image_url}},
            {"type": "text", "text": prompt},
        ]}], max_tokens, schema)
    choice = chat(target, body, timeout=900)["choices"][0]
    content = completed_message(choice).get("content")
    if not isinstance(content, str):
        raise ValueError("Image reading incomplete")
    content = content.strip()
    block = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", content, re.S)
    return block[1] if block else content


def structured_body(target, messages, max_tokens, schema):
    if target.provider == "glimmer":
        return config.glimmer_body(messages, max_tokens, schema)
    # Specify the schema in the prompt, not a server-specific guided-decoding
    # option. Both stages validate the returned object in Crumbs.
    user = messages[-1]
    content = [*user["content"], {"type": "text", "text": "JSON schema: " + json.dumps(schema)}]
    return {"messages": [*messages[:-1], {**user, "content": content}],
            "max_tokens": max_tokens, "temperature": 0.2}
