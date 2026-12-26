"""How the worker talks to the guard. The worker can ask; it has no way to approve."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import httpx

from app.domain import ToolResult, ToolSpec
from app.settings import Settings


class GuardClient:
    def __init__(self, st: Settings, http: httpx.AsyncClient | None = None) -> None:
        self.http = http or httpx.AsyncClient(
            base_url=st.guard_internal_url, timeout=httpx.Timeout(st.model_timeout_s, connect=5)
        )
        self._headers = {"x-internal-token": st.internal_token.get_secret_value() if st.internal_token else ""}

    async def _post(self, path: str, body: dict[str, Any]) -> Any:
        r = await self.http.post(f"/internal/{path}", json=body, headers=self._headers)
        r.raise_for_status()
        return r.json()

    async def tools(self, tenant_id: UUID, session_id: UUID) -> list[ToolSpec]:
        return [
            ToolSpec(**t)
            for t in await self._post("tools", {"tenant_id": str(tenant_id), "session_id": str(session_id)})
        ]

    async def decide(
        self, tenant_id: UUID, session_id: UUID, call_id: str, tool: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        return await self._post(
            "decide",
            {
                "tenant_id": str(tenant_id),
                "session_id": str(session_id),
                "call_id": call_id,
                "tool": tool,
                "args": args,
            },
        )

    async def execute(
        self, tenant_id: UUID, session_id: UUID, call_id: str, tool: str, args: dict[str, Any]
    ) -> ToolResult:
        return ToolResult(
            **await self._post(
                "execute",
                {
                    "tenant_id": str(tenant_id),
                    "session_id": str(session_id),
                    "call_id": call_id,
                    "tool": tool,
                    "args": args,
                },
            )
        )

    async def slack(self, tenant_id: UUID, to: str, text: str) -> None:
        await self._post("slack", {"tenant_id": str(tenant_id), "to": to, "text": text})

    async def upkeep(self) -> dict[str, int]:
        return await self._post("upkeep", {})
