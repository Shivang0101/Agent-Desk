"""What every HTTP service shares: request ids, a body size limit, safe error answers, an access log."""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.text import clean
from app.web import context

log = logging.getLogger(__name__)
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,128}$")


def problem(status: int, detail: Any = None, headers: dict[str, str] | None = None, **extra: Any) -> JSONResponse:
    """Errors in the standard problem+json shape. Never repeats the caller's input or a stack trace."""
    body = {
        "title": HTTPStatus(status).phrase,
        "status": status,
        "detail": detail,
        **extra,
        "request_id": context.request_id.get(),
    }
    return JSONResponse(clean(body), status, headers, media_type="application/problem+json")


class _TooLarge(Exception):
    pass


class RequestMiddleware:
    def __init__(self, app: Any, max_body_bytes: int = 1_000_000) -> None:
        self.app, self.max = app, max_body_bytes

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        rid = headers.get("x-request-id", "")
        rid = rid if _REQUEST_ID.match(rid) else uuid.uuid4().hex
        extra: list[tuple[bytes, bytes]] = []
        tokens = [
            (v, v.set(x))
            for v, x in (
                (context.request_id, rid),
                (context.tenant_id, None),
                (context.member_id, None),
                (context.extra_headers, extra),
            )
        ]
        started, status, sent, received = time.perf_counter(), 500, False, 0

        async def limited_receive() -> Any:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > self.max:
                raise _TooLarge
            return message

        async def send_with_headers(message: dict[str, Any]) -> None:
            nonlocal status, sent
            if message["type"] == "http.response.start":
                status, sent = message["status"], True
                message["headers"] = [
                    *message.get("headers", []),
                    (b"x-request-id", rid.encode()),
                    (b"x-content-type-options", b"nosniff"),
                    (b"cache-control", b"no-store"),
                    *extra,
                ]
            await send(message)

        async def too_large() -> None:
            body = json.dumps({"title": "Content Too Large", "status": 413, "request_id": rid}).encode()
            await send_with_headers(
                {
                    "type": "http.response.start",
                    "status": 413,
                    "headers": [(b"content-type", b"application/problem+json")],
                }
            )
            await send({"type": "http.response.body", "body": body})

        try:
            if headers.get("content-length", "0").isdigit() and int(headers.get("content-length", "0")) > self.max:
                await too_large()
            else:
                await self.app(scope, limited_receive, send_with_headers)
        except _TooLarge:
            if not sent:
                await too_large()
        finally:
            route = scope.get("route")
            log.info(
                "request",
                extra={
                    "method": scope["method"],
                    "path": getattr(route, "path", None) or "(no route)",
                    "status": status,
                    "ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )
            for var, token in reversed(tokens):
                var.reset(token)


def setup(app: FastAPI) -> None:
    app.add_middleware(RequestMiddleware)

    @app.exception_handler(HTTPException)
    async def _http(request: Request, exc: HTTPException) -> JSONResponse:
        return problem(exc.status_code, exc.detail, dict(exc.headers or {}))

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{"where": ".".join(str(x) for x in e["loc"][1:]), "problem": e["msg"]} for e in exc.errors()]
        return problem(422, "; ".join(f"{e['where']}: {e['problem']}" for e in errors), errors=errors)

    @app.exception_handler(Exception)
    async def _crash(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error")
        return problem(500, "something went wrong on our side")


def caller_address(request: Request, trusted_hops: int) -> str:
    """The visitor's address. X-Forwarded-For can be written by anyone, so only the last entries,
    added by our own proxies, are believed."""
    if trusted_hops:
        parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        if len(parts) >= trusted_hops:
            return parts[-trusted_hops]
    return request.client.host if request.client else "unknown"
