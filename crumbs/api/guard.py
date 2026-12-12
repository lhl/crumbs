"""Authenticate before body parsing and keep failures free of request data."""

import hmac
import os
import sys

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import netguard

PUBLIC = {"/v1/health", "/v1/openapi.json", "/v1/skill"}
AGGREGATE = {"/v1/search", "/v1/nearby", "/v1/visits", "/v1/places", "/v1/anchor"}
MAX_BODY = 65536
FILE_ROUTE = "/v1/imports/file"
MAX_FILE = 16 * 1024 * 1024


def error(code: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=code)


async def owner(request: Request):
    if request.state.role != "owner":
        raise HTTPException(403, "owner only")


def _token(key: str):
    value = os.environ.get(key, "").strip()
    return f"Bearer {value}".encode() if value else None


class Guard:
    def __init__(self, app: ASGIApp, *, token: bytes | None, agent: bytes | None):
        self.app = app
        self.token, self.agent = token, agent
        self.protected = bool(token or agent)

    def role(self, request: Request):
        if not self.protected:
            return "owner"
        supplied = request.headers.get("authorization", "").encode()
        if self.agent and hmac.compare_digest(supplied, self.agent):
            return "agent"
        if self.token and hmac.compare_digest(supplied, self.token):
            return "owner"
        return None

    def check(self, request: Request, path: str) -> Response | None:
        headers = request.headers
        if any(len(headers.getlist(key)) > 1 for key in ("authorization", "host", "origin",
                                                        "content-type", "x-crumbs-confirm")):
            return error(400, "ambiguous headers")
        if not netguard.request_allowed(headers, self.protected):
            return error(403, "request from a non-local page refused (set CRUMBS_API_TOKEN for remote use)")
        if request.method == "OPTIONS":
            return Response(
                status_code=204,
                headers={
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type" + (
                        ", X-Crumbs-Confirm" if path == FILE_ROUTE else ""),
                },
            )
        role = request.state.role = self.role(request)
        if request.method == "GET" and path in PUBLIC:
            return None
        if role is None:
            return error(401, "unauthorized")
        if request.method != "GET":
            if role != "owner":
                return error(403, "the agent token is read-only")
            if request.method != "POST":
                return error(405, "method not allowed")
            size = int(headers.get("content-length", "0"))
            if path == FILE_ROUTE:
                if headers.get("content-type", "").lower() != "application/octet-stream" or "content-encoding" in headers:
                    return error(415, "send one uncompressed file as application/octet-stream")
                if not 0 <= size <= MAX_FILE:
                    return error(413, "file exceeds the import limit")
            else:
                if not netguard.is_json(headers):
                    return error(415, "writes must be sent as application/json")
                if size < 0 or size > MAX_BODY:
                    return error(413, "invalid JSON body size")
        tiers = request.query_params.getlist("tier") or ["1"]
        if len(tiers) != 1 or tiers[0] not in ("0", "1", "2"):
            return error(400, "invalid request parameters")
        if tiers[0] == "0" and path not in AGGREGATE:
            return error(403, "aggregate results unavailable for this route")
        request.state.tier = min(int(tiers[0]), 1 if role == "agent" else 2)
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"] = scope["path"].rstrip("/") or "/"
        request = Request(scope, receive)
        origin, started = None, False

        async def respond(message: Message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Vary"] = "Origin"
                if origin:
                    headers["Access-Control-Allow-Origin"] = origin
            await send(message)

        try:
            try:
                response = self.check(request, path)
                if len(request.headers.getlist("origin")) <= 1:
                    origin = netguard.cors_origin(request.headers, self.protected)
            except (ValueError, OverflowError):
                response = error(400, "invalid request parameters")
            if response is not None:
                return await response(scope, receive, respond)

            # Enforce the actual byte limit even for chunked requests. Pass the
            # bounded bytes to FastAPI so its typed body validation still runs.
            # The file route bounds its own stream after acquiring the one upload slot.
            if request.method == "POST" and path != FILE_ROUTE:
                data = bytearray()
                async for chunk in request.stream():
                    if len(data) + len(chunk) > MAX_BODY:
                        return await error(413, "invalid JSON body size")(scope, receive, respond)
                    data.extend(chunk)

                delivered = False

                async def replay():
                    nonlocal delivered
                    if delivered:
                        return await receive()
                    delivered = True
                    return {"type": "http.request", "body": bytes(data), "more_body": False}

                return await self.app(scope, replay, respond)
            await self.app(scope, receive, respond)
        except ClientDisconnect:
            return
        except Exception as exc:
            print(f"API request failed ({type(exc).__name__})", file=sys.stderr)
            if not started:
                await error(500, "request failed")(scope, receive, respond)


def install(app):
    # Freeze credentials at construction, independent of first request timing.
    app.add_middleware(Guard, token=_token("CRUMBS_API_TOKEN"), agent=_token("CRUMBS_AGENT_TOKEN"))
