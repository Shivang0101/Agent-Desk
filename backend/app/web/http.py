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
from sqlalchemy.exc import InterfaceError, NotSupportedError, OperationalError
from sqlalchemy.exc import TimeoutError as NoFreeConnection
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


# What people read about a wrong field. Programs get the field's own name in `errors`.
_FIELDS = {
    "model_overrides": "AI models", "max_concurrency": "Work at the same time", "daily_cost_limit_usd": "AI money a day", "ai_usd_a_day": "AI money a day",
    "per_payment": "One payment", "daily": "A day", "monthly": "A month", "display_name": "Name", "customer_name": "Customer", "body": "Text",
    "cron": "When", "timezone": "Time zone", "prompt": "What to do", "fund_account_id": "Fund account", "agent_id": "Agent", "goal": "What should come out of it",
    "hosts": "Web sites", "sites": "Sites", "tools": "Tools", "team_id": "Slack team id", "steps": "Steps in one run", "key_id": "Test key id",
}  # fmt: skip
_SHAPES = {
    "name": "may hold letters, digits, spaces, - and _, starts with a letter or a digit, and has 40 characters at most",
    "fund_account_id": "holds letters, digits and _ only, 3 to 60 of them. RazorpayX shows it, starting with fa_",
    "team_id": "starts with T, as in T0123ABCD. Slack shows it in the address of your workspace",
    "currency": "is three capital letters, such as INR",
}


def in_words(e: dict[str, Any]) -> str:
    """One problem that the check of the input found, as a sentence for the person who filled in the form."""
    places = [str(x) for x in e["loc"][1:]]
    field = next((p for p in reversed(places) if not p.isdigit()), "")
    name = _FIELDS.get(field) or field.replace("_", " ").capitalize() or "The request"
    ctx, kind = e.get("ctx") or {}, e["type"]
    match kind:
        case "missing" | "none_required":
            what = "is missing"
        case "string_too_short" | "too_short":
            least = ctx.get("min_length", 1)
            what = "is empty" if least == 1 else f"needs at least {least} characters"
        case "string_too_long":
            what = f"is too long: {ctx['max_length']:,} characters at most"
        case "too_long":
            what = f"holds too many: {ctx['max_length']} at most"
        case "greater_than":
            what = f"must be more than {ctx['gt']:g}"
        case "greater_than_equal":
            what = f"must be at least {ctx['ge']:g}"
        case "less_than_equal":
            what = f"must be at most {ctx['le']:g}"
        case "less_than":
            what = f"must be less than {ctx['lt']:g}"
        case "string_pattern_mismatch":
            what = _SHAPES.get(field, "holds a character that does not belong there")
        case "value_error":
            what = f"does not work: {str(ctx.get('error', '')).rstrip('.')}"
        case _ if kind.startswith(("int", "float", "decimal")):
            what = "must be a whole number" if kind.startswith("int") else "must be a number"
        case _:
            what = "does not fit here"
    return f"{name} {what}."


BUSY = "The server is busy for a moment. Please try again."


class _TooLarge(Exception):
    pass


# Pages look again by themselves, so when hundreds look at the same moment some are told to come back, in a few bytes. What a
# person sends is always taken. Without this, a slow minute of the database fills the memory with people who wait for it.
LOOKING_AT_ONCE = 100


class RequestMiddleware:
    def __init__(self, app: Any, max_body_bytes: int = 1_000_000, larger: dict[str, int] | None = None) -> None:
        """`larger`: addresses that take files, with their own size."""
        self.app, self.max, self.larger, self.looking = app, max_body_bytes, larger or {}, 0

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
        most = self.larger.get(scope["path"], self.max) if scope["method"] == "POST" else self.max

        async def limited_receive() -> Any:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > most:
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
                    *(
                        []
                        if any(k == b"cache-control" for k, _ in message.get("headers", []))
                        else [(b"cache-control", b"no-store")]
                    ),
                    *extra,
                ]
            await send(message)

        async def refuse(code: int, title: str, detail: str | None = None) -> None:
            body = json.dumps({"title": title, "status": code, "detail": detail, "request_id": rid}).encode()
            kind = [(b"content-type", b"application/problem+json")]
            if code == 503:
                kind.append((b"retry-after", b"2"))
            await send_with_headers({"type": "http.response.start", "status": code, "headers": kind})
            await send({"type": "http.response.body", "body": body})

        async def too_large() -> None:
            await refuse(413, "Content Too Large")

        # A page that listens for news stays for minutes and costs next to nothing; app/live.py counts those.
        looks = (
            scope["method"] == "GET"
            and scope["path"] not in ("/healthz", "/readyz")
            and not scope["path"].endswith("/live")
        )
        self.looking += looks
        try:
            if looks and self.looking > LOOKING_AT_ONCE:
                await refuse(503, "Service Unavailable", BUSY)
            elif headers.get("content-length", "0").isdigit() and int(headers.get("content-length", "0")) > most:
                await too_large()
            else:
                await self.app(scope, limited_receive, send_with_headers)
        except _TooLarge:
            if not sent:
                await too_large()
        finally:
            self.looking -= looks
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


def setup(app: FastAPI, larger: dict[str, int] | None = None) -> None:
    app.add_middleware(RequestMiddleware, larger=larger)

    @app.exception_handler(HTTPException)
    async def _http(request: Request, exc: HTTPException) -> JSONResponse:
        return problem(exc.status_code, exc.detail, dict(exc.headers or {}))

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{"where": ".".join(str(x) for x in e["loc"][1:]), "problem": e["msg"]} for e in exc.errors()]
        return problem(422, " ".join(dict.fromkeys(in_words(e) for e in exc.errors())), errors=errors)

    @app.exception_handler(NoFreeConnection)
    @app.exception_handler(OperationalError)
    @app.exception_handler(InterfaceError)
    async def _no_database(request: Request, exc: Exception) -> JSONResponse:
        log.error("database not reachable", extra={"error": type(exc).__name__})
        return problem(503, BUSY, {"Retry-After": "2"})

    @app.exception_handler(NotSupportedError)
    async def _changed(request: Request, exc: NotSupportedError) -> JSONResponse:
        """The tables were changed under us by an update. The next try gets a new connection."""
        if not exc.connection_invalidated:
            return await _crash(request, exc)
        log.warning("the tables have changed")
        return problem(503, BUSY, {"Retry-After": "1"})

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
