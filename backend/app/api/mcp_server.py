"""The product as an MCP server, at /mcp: other AI tools can give work to your agents.

The caller signs in with an API key and acts as that key's owner, with the same limits and approvals.
There is deliberately no tool for approving.

The MCP library is loaded with the first call and not before. It takes 24 MB, and most installations never use this door.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from app import sessions
from app.api.deps import VISIBLE, authenticate
from app.db import Db, Row, Tx
from app.domain import Person

if TYPE_CHECKING:
    from mcp.server import MCPServer

_who: contextvars.ContextVar[Person] = contextvars.ContextVar("mcp_person")


async def _agent(tx: Tx, name: str) -> Row:
    from mcp.server.mcpserver.exceptions import ToolError

    who = _who.get()
    row = await tx.one(
        VISIBLE + "AND lower(a.name) = lower(:n) AND a.status = 'active'",
        m=who.member_id,
        admin=who.at_least("admin"),
        n=name.strip(),
    )
    if not row or not who.at_least("member"):
        raise ToolError(f"there is no agent called '{name}' that you can use; call list_agents")
    return row


def build(db: Db, name: str) -> MCPServer:
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    srv = MCPServer(
        name,
        instructions="Give work to the AI agents of this workspace. They may need a person's approval before acting; get_task shows that.",
    )

    def tx() -> Any:
        return db.member(_who.get().tenant_id, _who.get().member_id)

    @srv.tool(description="List the agents you can give work to.")
    async def list_agents() -> str:
        async with tx() as t:
            rows = await t.all(
                VISIBLE + "ORDER BY a.name", m=_who.get().member_id, admin=_who.get().at_least("admin")
            )
        return json.dumps(
            [{"name": r["name"], "about": r["instructions"][:200], "status": r["status"]} for r in rows]
        )

    @srv.tool(description="Give an agent a task to do in the background. Returns a task id for get_task.")
    async def start_task(agent: str, title: str, goal: str) -> str:
        if not title.strip() or not goal.strip():
            raise ToolError("a task needs a title and a goal")
        async with tx() as t:
            s = await sessions.start_task(
                t,
                _who.get().tenant_id,
                (await _agent(t, agent))["id"],
                _who.get().member_id,
                title[:200],
                goal[:50_000],
            )
        return json.dumps({"task_id": str(s["id"])})

    @srv.tool(
        description="Check a task: its status, its latest answer, and anything it is waiting for a person to approve."
    )
    async def get_task(task_id: str) -> str:
        async with tx() as t:
            s = await t.one(
                "SELECT id, status FROM sessions WHERE id::text = lower(:i) AND requested_by = :m",
                i=task_id.strip(),
                m=_who.get().member_id,
            )
            if not s:
                raise ToolError("there is no such task")
            st = sessions.fold(await sessions.load(t, s["id"]))
            waiting = await t.all(
                "SELECT summary FROM approvals WHERE session_id = :i AND status = 'waiting' AND NOT call_closed(session_id, call_id)",
                i=s["id"],
            )
        return json.dumps(
            {
                "status": s["status"],
                "answer": st.last_text,
                "waiting_for_approval": [w["summary"] for w in waiting],
            }
        )

    return srv


class McpApp:
    """Finds out who is calling before the MCP library sees the request."""

    def __init__(self, api: Any, db: Db, name: str) -> None:
        self.api, self.db, self.name = api, db, name
        self.inner: Any = None
        self.starting, self.stop = asyncio.Lock(), asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    async def _run(self, ready: asyncio.Event) -> None:
        """Holds the library's own background work open until the api ends."""
        from mcp.server.transport_security import TransportSecuritySettings

        srv = build(self.db, self.name)
        # No cookies are involved and every call carries a key, so the browser-only host check adds nothing.
        inner = srv.streamable_http_app(
            streamable_http_path="/",
            stateless_http=True,
            json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        async with srv.session_manager.run():
            self.inner = inner
            ready.set()
            await self.stop.wait()

    async def _start(self) -> None:
        async with self.starting:
            if self.inner is None:
                ready = asyncio.Event()
                self.task = asyncio.create_task(self._run(ready))
                waiting = asyncio.create_task(ready.wait())
                await asyncio.wait({self.task, waiting}, return_when=asyncio.FIRST_COMPLETED)
                if not ready.is_set():
                    waiting.cancel()
                    self.task.result()  # it did not start: say why

    async def close(self) -> None:
        self.stop.set()
        if self.task:
            await asyncio.wait({self.task}, timeout=5)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        headers = dict(scope["headers"])
        try:
            who = await authenticate(
                self.api,
                headers.get(b"authorization", b"").decode("latin-1"),
                headers.get(b"x-workspace", b"").decode("latin-1"),
            )
        except HTTPException as e:
            extra = [(k.lower().encode(), v.encode()) for k, v in (e.headers or {}).items()]
            await send(
                {
                    "type": "http.response.start",
                    "status": e.status_code,
                    "headers": [(b"content-type", b"application/json"), *extra],
                }
            )
            await send({"type": "http.response.body", "body": json.dumps({"error": e.detail}).encode()})
            return
        if self.inner is None:
            await self._start()
        token = _who.set(who)
        try:
            await self.inner({**scope, "path": "/", "raw_path": b"/", "root_path": ""}, receive, send)
        finally:
            _who.reset(token)
