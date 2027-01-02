"""Connected apps, reached through MCP servers. Only the guard talks to them, because only the guard
can read their tokens.

Whose account is used depends on where the work happens:
  personal   each person's own account, and only in their own private work;
  workspace  one shared account the admin connected. In a shared Slack channel only this kind works.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.db import Db, Row, Tx
from app.domain import Risk, ToolSpec
from app.guard import google
from app.guard.context import Ctx
from app.guard.oauth import Ended, OAuth
from app.safety.injection import wrap_untrusted
from app.safety.netguard import check_url, guarded_mcp_client
from app.settings import Settings
from app.tools import connector_risk, connector_tool_name

if TYPE_CHECKING:
    from mcp import Client

log = logging.getLogger(__name__)

# Addresses as published by each vendor; check them again before connecting.
CATALOG: list[dict[str, Any]] = [
    {
        "key": "github",
        "name": "GitHub",
        "mcp_url": "https://api.githubcopilot.com/mcp/",
        "auth": "token",
        "note": "A fine-grained personal access token, limited to the repositories the agent needs.",
    },
    {"key": "notion", "name": "Notion", "mcp_url": "https://mcp.notion.com/mcp", "auth": "oauth", "note": ""},
    {"key": "linear", "name": "Linear", "mcp_url": "https://mcp.linear.app/mcp", "auth": "oauth", "note": ""},
    *({"key": a.key, "name": a.name, "mcp_url": a.mcp_url, "auth": "oauth", "note": a.note} for a in google.APPS),
]

LOCAL_SERVERS: dict[str, Any] = {}  # tests register in-process MCP servers here, by address


@dataclass(frozen=True)
class ConnectorTool:
    spec: ToolSpec
    install: Row
    original: str


class Connectors:
    def __init__(self, st: Settings, db: Db, oauth: OAuth) -> None:
        self.st, self.db, self.oauth = st, db, oauth
        self._tools: dict[UUID, tuple[float, list[Any]]] = {}

    async def install_for(self, tx: Tx, ctx: Ctx, link: Row) -> tuple[Row | None, str]:
        """(the account to use, or why there is none)."""
        key = link["connector_key"]
        if link["mode"] == "workspace":
            row = await tx.one(
                "SELECT * FROM connector_installs WHERE id = :i AND kind = 'workspace'", i=link["install_id"]
            )
        elif ctx.session["surface"] == "shared":
            return None, "personal accounts are not used in shared conversations"
        else:
            row = await tx.one(
                "SELECT * FROM connector_installs WHERE connector_key = :k AND kind = 'personal' AND owner_member_id = :m "
                "ORDER BY created_at LIMIT 1",
                k=key,
                m=ctx.member_id,
            )
        if not row:
            return None, "not connected yet"
        return (row, "") if row["status"] == "active" else (None, "needs to be connected again")

    async def _token(self, install: Row) -> str | None:
        if install["auth_kind"] == "none":
            return None
        try:
            async with self.db.tenant(install["tenant_id"]) as tx:
                return await self.oauth.access_token(tx, install)
        except Ended:
            async with self.db.tenant(install["tenant_id"]) as tx:
                await tx.run("UPDATE connector_installs SET status = 'error' WHERE id = :i", i=install["id"])
            raise

    def _client(self, install: Row, token: str | None) -> Client:
        # Loaded when an app is connected and not before: the library takes 24 MB, a lot on a server with 1 GB.
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client

        url = install["mcp_url"]
        if url in LOCAL_SERVERS:
            return Client(LOCAL_SERVERS[url])
        check_url(url, allow_private=self.st.allow_private_destinations)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        http = guarded_mcp_client(allow_private=self.st.allow_private_destinations, headers=headers)
        return Client(streamable_http_client(url, http_client=http))

    async def _list(self, install: Row) -> list[Any]:
        hit = self._tools.get(install["id"])
        if hit and time.monotonic() - hit[0] < 300:
            return hit[1]
        tools: list[Any] = []
        async with self._client(install, await self._token(install)) as c:
            cursor = None
            for _ in range(20):  # a broken server could answer with "next page" for ever
                page = await c.list_tools(cursor=cursor)
                tools.extend(page.tools)
                if not (cursor := page.next_cursor):
                    break
        self._tools[install["id"]] = (time.monotonic(), tools)
        return tools

    async def tools(self, ctx: Ctx) -> dict[str, ConnectorTool]:
        async with self.db.tenant(ctx.tenant_id) as tx:
            links = await tx.all(
                "SELECT * FROM agent_connectors WHERE agent_id = :a ORDER BY connector_key", a=ctx.agent_id
            )
            usable = [(link, install) for link in links if (install := (await self.install_for(tx, ctx, link))[0])]
        out: dict[str, ConnectorTool] = {}
        for link, install in usable:
            app = google.of(install["mcp_url"])
            try:
                listed = await self._list(install)
            except Exception as e:  # noqa: BLE001 - one broken app must not stop the agent
                log.warning(
                    "connector unavailable",
                    extra={"connector": link["connector_key"], "error": f"{type(e).__name__}: {e}"[:200]},
                )
                continue
            for t in listed:
                if link["tool_allowlist"] and t.name not in link["tool_allowlist"]:
                    continue
                if app and t.name not in app.reads | app.drafts:
                    continue  # reading and drafting only, whatever the server lists: app/guard/google.py
                hints = getattr(t, "annotations", None)
                if app:  # what each of these does is written down here; the server's own word is not needed
                    risk = Risk.READ if t.name in app.reads else Risk.EXTERNAL
                else:
                    risk = connector_risk(
                        t.name, getattr(hints, "read_only_hint", None), getattr(hints, "destructive_hint", None)
                    )
                name = connector_tool_name(link["connector_key"], t.name)
                schema = t.input_schema
                if not isinstance(schema, dict) or not isinstance(schema.get("properties", {}), dict):
                    schema = {"type": "object", "properties": {}}
                spec = ToolSpec(
                    name=name,
                    description=f"[{install['label']}] {(t.description or t.name)[:900]}",
                    risk=risk,
                    runs_in="guard",
                    input_schema=schema,
                    repeatable=risk == Risk.READ,
                    source=f"mcp:{link['connector_key']}:{t.name}",
                )
                out[name] = ConnectorTool(spec, install, t.name)
        return out

    async def call(self, tool: ConnectorTool, args: dict[str, Any]) -> tuple[str, bool]:
        """(what came back, whether it is an error). The answer is outside content, so it is fenced."""
        async with self._client(tool.install, await self._token(tool.install)) as c:
            result = await c.call_tool(tool.original, args, read_timeout_seconds=120)
        parts = [
            b.text if getattr(b, "type", "") == "text" else f"[{getattr(b, 'type', 'content')} left out]"
            for b in result.content or []
        ]
        if not parts and getattr(result, "structured_content", None):
            parts = [json.dumps(result.structured_content, default=str)]
        return wrap_untrusted(f"connector:{tool.install['label']}", "\n".join(parts) or "(nothing)"), bool(
            result.is_error
        )

    async def health(self, ctx: Ctx) -> str:
        async with self.db.tenant(ctx.tenant_id) as tx:
            links = await tx.all(
                "SELECT * FROM agent_connectors WHERE agent_id = :a ORDER BY connector_key", a=ctx.agent_id
            )
            lines = [
                f"- {link['connector_key']}: {(await self.install_for(tx, ctx, link))[1] or 'working'}"
                for link in links
            ]
        return "\n".join(lines) or "You are not connected to any apps."
