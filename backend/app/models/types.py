"""What every model provider is translated to and from."""

from __future__ import annotations

import json
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, Field

from app.domain import Msg, ToolCall

TaskClass = Literal["main", "fast", "review"]


class ChatRequest(BaseModel):
    system: str
    messages: list[Msg]
    tools: list[dict[str, Any]] = Field(default_factory=list)
    max_tokens: int = 16_000
    json_mode: bool = False
    epoch: int = 0  # changes when earlier messages were replaced by a summary


class Usage(BaseModel):
    tokens_in: int = 0  # everything sent, cached or not
    tokens_out: int = 0
    tokens_cached: int = 0
    tokens_cache_write: int = 0
    cost_usd: float = 0.0
    price_known: bool = True


class ChatResponse(BaseModel):
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    served_by: str = ""
    failovers: list[str] = Field(default_factory=list)
    raw: dict[str, Any] | None = None


class ProviderError(Exception):
    """This provider did not give a usable answer; the router tries the next one. `temporary` means that
    asking the same one again in a moment may work; `wait_s` is how long it asked us to wait."""

    def __init__(self, message: str, temporary: bool = False, wait_s: float | None = None) -> None:
        super().__init__(message)
        self.temporary, self.wait_s = temporary, wait_s


async def post_json(http: httpx.AsyncClient, url: str, **kw: Any) -> dict[str, Any]:
    """Send a request to a provider. Everything that can go wrong comes out as a ProviderError."""
    try:
        r = await http.post(url, **kw)
    except httpx.HTTPError as e:
        raise ProviderError(f"{type(e).__name__}: {e}", temporary=True) from e
    if r.status_code != 200:
        after = r.headers.get("retry-after", "")
        raise ProviderError(
            f"HTTP {r.status_code}: {r.text[:400]}",
            temporary=r.status_code in (408, 409, 425, 429) or r.status_code >= 500,
            wait_s=float(after) if after.isdecimal() else None,
        )
    try:
        data = r.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ProviderError("the answer is not JSON", temporary=True)
    return data


class Models(Protocol):
    async def complete(
        self, task: TaskClass, req: ChatRequest, overrides: dict[str, str] | None = None
    ) -> ChatResponse: ...

    async def embed(self, text: str) -> list[float] | None: ...


def parse_json(text: str) -> dict[str, Any]:
    """The first JSON object in a reply; models like to wrap it in prose or a code fence."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the reply")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data
