"""Loopback HTTP and WebSocket boundary."""

import asyncio
import json
import secrets
from typing import Any

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .core.event_bus import Subscription
from .schemas import Error, ErrorEnvelope, Login

COOKIE = "hub_session"
LOGIN = "/api/v1/auth/login"
router = APIRouter()


def failure(status: int, code: str, message: str, headers=None):
    body = ErrorEnvelope(schema_version=1, error=Error(code=code, message=message))
    return JSONResponse(body.model_dump(), status_code=status, headers=headers)


def single(conn: HTTPConnection, name: str) -> str | None:
    values = conn.headers.getlist(name)
    return values[0] if len(values) == 1 else None


def matches(value: object, expected: str) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        return secrets.compare_digest(value.encode(), expected.encode())
    except UnicodeEncodeError:
        return False


def same_site_read(conn: HTTPConnection) -> bool:
    return (
        conn.scope["type"] == "http"
        and conn.scope["method"] == "GET"
        and "origin" not in conn.headers
        and "x-hub-token" not in conn.headers
        and f"http://{single(conn, 'host')}" in conn.app.state.settings.allowed_origins
        and single(conn, "sec-fetch-site") == "same-origin"
        and single(conn, "x-hub-client") == "dashboard"
    )


def dashboard(conn: HTTPConnection) -> bool:
    return (
        same_site_read(conn) or single(conn, "origin") == f"http://{single(conn, 'host')}"
    ) and matches(conn.cookies.get(COOKIE), conn.app.state.dashboard_session)


def check(conn: HTTPConnection) -> tuple[int, str] | None:
    settings = conn.app.state.settings
    host = single(conn, "host")
    if host not in (f"127.0.0.1:{settings.port}", f"localhost:{settings.port}"):
        return 403, "INVALID_HOST"
    origin = single(conn, "origin")
    if (
        conn.scope["type"] == "http"
        and conn.scope["method"] in ("GET", "HEAD")
        and conn.scope["path"] in ("/", "/index.html", "/hub.css", "/hub.js")
        and ("origin" not in conn.headers or origin == f"http://{host}")
    ):
        return None
    if origin not in settings.allowed_origins and not same_site_read(conn):
        return 403, "INVALID_ORIGIN"
    if conn.scope["type"] == "websocket":
        return None
    if conn.scope["path"] == LOGIN:
        return None if origin == f"http://{host}" else (403, "INVALID_ORIGIN")
    if "x-hub-token" in conn.headers:
        if matches(single(conn, "x-hub-token"), conn.app.state.token.get_secret_value()):
            return None
        return 401, "UNAUTHORIZED"
    if not dashboard(conn):
        return 401, "UNAUTHORIZED"
    if conn.scope["method"] not in ("GET", "HEAD") and single(conn, "x-hub-client") != "dashboard":
        return 403, "DASHBOARD_HEADER_REQUIRED"
    return None


class Boundary:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            denied = check(HTTPConnection(scope))
            if denied:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await failure(*denied, "Request rejected")(scope, receive, send)
                return

        async def secure_send(message):
            if message["type"] == "http.response.start":
                message["headers"].extend(
                    [
                        (b"x-content-type-options", b"nosniff"),
                        (b"cache-control", b"no-store"),
                        (
                            b"content-security-policy",
                            b"default-src 'self'; frame-ancestors 'none'; "
                            b"base-uri 'none'; form-action 'self'; object-src 'none'",
                        ),
                    ]
                )
            await send(message)

        await self.app(scope, receive, secure_send)


@router.post(LOGIN)
async def login(request: Request, body: Login):
    if not matches(body.token, request.app.state.token.get_secret_value()):
        return failure(401, "UNAUTHORIZED", "Login failed")
    response = JSONResponse({"schema_version": 1}, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        COOKIE,
        request.app.state.dashboard_session,
        httponly=True,
        samesite="strict",
        path="/api/v1",
    )
    return response


def valid_auth(ws: WebSocket, body: Any) -> bool:
    if not isinstance(body, dict) or body.get("type") != "auth":
        return False
    if "token" in body:
        return matches(body["token"], ws.app.state.token.get_secret_value())
    return body.get("client") == "dashboard" and dashboard(ws)


async def forward(ws: WebSocket, queue: Subscription) -> None:
    while True:
        message = await queue.get()
        if message is None:
            await ws.close(code=1013)
            return
        await ws.send_json(message)


async def disconnected(ws: WebSocket) -> None:
    while True:
        if (await ws.receive())["type"] == "websocket.disconnect":
            return


@router.websocket("/api/v1/ws")
async def socket(ws: WebSocket):
    await ws.accept()
    try:
        async with asyncio.timeout(5):
            frame = await ws.receive()
        if frame["type"] == "websocket.disconnect":
            return
        raw = frame.get("text")
        if not raw or len(raw) > 4096 or not valid_auth(ws, json.loads(raw)):
            await ws.close(code=1008)
            return
    except (TimeoutError, ValueError, RecursionError):
        await ws.close(code=1008)
        return
    with ws.app.state.bus.subscribe() as queue:
        tasks = [asyncio.create_task(forward(ws, queue)), asyncio.create_task(disconnected(ws))]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
