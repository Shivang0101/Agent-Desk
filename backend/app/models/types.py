"""What every model provider is translated to and from."""

from __future__ import annotations

import json
import re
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
    asking the same one again in a moment may work; `wait_s` is how long it asked us to wait; `status` is
    the HTTP status, or 0."""

    def __init__(
        self, message: str, temporary: bool = False, wait_s: float | None = None, status: int = 0
    ) -> None:
        super().__init__(message)
        self.temporary, self.wait_s, self.status = temporary, wait_s, status


NO_CREDIT = re.compile(
    r"insufficient_quota|credit balance|credits? (is|are|has|have been) (depleted|exhausted|used)", re.I
)


def _refusal(r: httpx.Response) -> ProviderError:
    status, after = r.status_code, r.headers.get("retry-after", "")
    if NO_CREDIT.search(r.text):
        status = 402  # OpenAI and Gemini say 429 for this too, but waiting does not help
    elif status == 400 and re.search(r"api[ _]key", r.text, re.I):
        status = 401  # what Gemini means when it does not know the key
    elif not after and (m := re.search(r'"retryDelay":\s*"([\d.]+)s"', r.text)):
        after = m[1]  # Gemini puts it here
    return ProviderError(
        f"HTTP {r.status_code}: {r.text[:400]}",
        temporary=status in (202, 408, 409, 425, 429) or status >= 500,  # 202: NVIDIA is still at it
        wait_s=float(after) if re.fullmatch(r"\d+(\.\d+)?", after) else None,
        status=status,
    )


async def post_json(http: httpx.AsyncClient, url: str, **kw: Any) -> dict[str, Any]:
    """Send a request to a provider. Everything that can go wrong comes out as a ProviderError."""
    try:
        r = await http.post(url, **kw)
    except httpx.HTTPError as e:
        raise ProviderError(f"{type(e).__name__}: {e}", temporary=True) from e
    if r.status_code != 200:
        raise _refusal(r)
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
