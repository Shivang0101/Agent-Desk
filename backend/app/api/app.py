"""The api: what the console, scripts and MCP clients talk to.

It can read and write a member's own workspace and queue work. It cannot approve anything, read a
secret, or reach the guard: it has no credentials for any of that.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from starlette.routing import Route

from app import documents, records, slack_in
from app.api import agents, checks, company, jobs, mcp_server, practice, rooms, work, workspace
from app.db import Db, J, make_engine
from app.live import Listeners, Speaker, connect
from app.settings import Settings, get_settings
from app.web import auth
from app.web.http import setup
from app.web.logging import configure_logging
from app.web.ratelimit import Limiter, connect_cache
from app.web.telemetry import configure_tracing


def create_app(
    st: Settings, *, db: Db | None = None, verifier: auth.TokenVerifier | None = None, redis: Any = None
) -> FastAPI:
    st.check("api")
    db = db or Db(make_engine(st))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await mcp.close()
        await app.state.listeners.close()
        await app.state.live.close()
        await db.close()

    app = FastAPI(
        title=st.app_name,
        lifespan=lifespan,
        docs_url=None if st.is_public else "/v1/docs",
        redoc_url=None,
        openapi_url=None if st.is_public else "/v1/openapi.json",
    )
    app.state.st, app.state.db = st, db
    app.state.verifier = verifier or auth.TokenVerifier(st.oidc_issuer, st.oidc_client_id, st.oidc_jwks_url)
    app.state.limiter = Limiter(redis if redis is not None else connect_cache(st.cache_url))
    app.state.live = Speaker(connect_cache(st.cache_url))
    app.state.listeners = Listeners(connect(st.cache_url), st.live_pages if st.live_answers else 0)
    setup(app, larger={"/v1/documents": documents.LARGEST})
    app.add_exception_handler(records.RecordProblem, company.refused)
    for r in (
        agents.router,
        work.router,
        workspace.router,
        practice.router,
        company.router,
        rooms.router,
        jobs.router,
        checks.router,
    ):
        app.include_router(r)

    @app.post("/v1/webhooks/slack")
    async def slack(request: Request) -> dict[str, Any]:
        raw = await request.body()
        secret = st.slack_signing_secret.get_secret_value() if st.slack_signing_secret else ""
        if not secret or not slack_in.signature_ok(
            secret,
            raw,
            request.headers.get("x-slack-request-timestamp", ""),
            request.headers.get("x-slack-signature", ""),
        ):
            raise HTTPException(401, "the signature does not match")
        body = json.loads(raw)
        if body.get("type") == "url_verification":
            return {"challenge": body.get("challenge")}
        if body.get("type") == "event_callback" and (event := slack_in.useful(body.get("event") or {})):
            async with db.anonymous() as tx:
                await tx.run(
                    "SELECT receive_slack_event(:e, :t, :p)", e=body["event_id"], t=body["team_id"], p=J(event)
                )
        return {"ok": True}

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        async with db.anonymous() as tx:
            await tx.value("SELECT 1")
        return {"status": "ok"}

    # Two exact addresses and not a mount: a mount answers /mcp with a redirect, which would point at this
    # container's own name instead of the public address.
    mcp = mcp_server.McpApp(app, db, st.app_name)
    app.router.routes += [Route(p, mcp) for p in ("/mcp", "/mcp/")]
    return app


def main() -> FastAPI:
    st = get_settings()
    configure_logging("api", st.log_level)
    configure_tracing(st, "api")
    return create_app(st)
