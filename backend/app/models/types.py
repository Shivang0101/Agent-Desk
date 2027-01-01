"""What every model provider is translated to and from."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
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
    within_s: float | None = None  # give up after this long, for someone who will not wait
    # Told before each model that is asked: which one, and which one just failed. For the person who waits.
    on_try: Callable[[str, str | None], Awaitable[None]] | None = Field(None, exclude=True)
    # Told the answer so far while it is being written, and "" when it starts again from the beginning. Never needed: the whole
    # answer comes back at the end as well.
    on_text: Callable[[str], Awaitable[None]] | None = Field(None, exclude=True)
    # Makes the request fit a model that takes less, and says what was left out. Asked once for each model that is tried.
    fit: Callable[[ChatRequest, int | None], tuple[ChatRequest, dict[str, Any]]] | None = Field(None, exclude=True)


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
    given: dict[str, Any] | None = None  # what the model was given, in tokens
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


# Providers put the name of the account that owns the key into their messages.
ACCOUNT = re.compile(r"\b(org|proj|user|key|sk|gsk|acct)[_-][A-Za-z0-9_-]{8,}")


def _what_it_said(r: httpx.Response) -> str:
    """The provider's own sentence, without the JSON around it and without our account's name."""
    try:
        said = r.json()
        said = said[0] if isinstance(said, list) else said  # Gemini
        said = said.get("error", said)
        said = (said.get("message") or said.get("detail") or said) if isinstance(said, dict) else said
    except (ValueError, AttributeError, IndexError):
        said = r.text
    return ACCOUNT.sub(r"\1_...", str(said))[:400]


def _refusal(r: httpx.Response) -> ProviderError:
    status, after = r.status_code, r.headers.get("retry-after", "")
    if NO_CREDIT.search(r.text):
        status = 402  # OpenAI and Gemini say 429 for this too, but waiting does not help
    elif status == 400 and re.search(r"api[ _]key", r.text, re.I):
        status = 401  # what Gemini means when it does not know the key
    elif not after and (m := re.search(r'"retryDelay":\s*"([\d.]+)s"', r.text)):
        after = m[1]  # Gemini puts it here
    return ProviderError(
        f"HTTP {r.status_code}: {_what_it_said(r)}",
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


async def stream_json(http: httpx.AsyncClient, url: str, **kw: Any) -> AsyncIterator[dict[str, Any] | None]:
    """The same, for an answer that comes piece by piece. The last thing is None when the provider said that this was all."""
    try:
        async with http.stream("POST", url, **kw) as r:
            if r.status_code != 200:
                await r.aread()
                raise _refusal(r)
            if "json" in r.headers.get("content-type", ""):  # it does not know pieces, and sent everything at once
                yield {"whole": json.loads(await r.aread())}
                return
            async for text in r.aiter_lines():
                if not text.startswith("data:"):
                    continue
                if (text := text[5:].strip()) == "[DONE]":
                    yield None
                    return
                try:
                    data = json.loads(text)
                except ValueError as e:
                    raise ProviderError("a piece of the answer is not JSON", temporary=True) from e
                if not isinstance(data, dict):
                    raise ProviderError("a piece of the answer is in an unknown shape", temporary=True)
                if data.get("error"):
                    raise ProviderError(f"it broke off: {str(data['error'])[:200]}", temporary=True)
                yield data
    except httpx.HTTPError as e:
        raise ProviderError(f"{type(e).__name__}: {e}", temporary=True) from e
    except ValueError as e:
        raise ProviderError("the answer is not JSON", temporary=True) from e


class Models(Protocol):
    async def complete(
        self, task: TaskClass, req: ChatRequest, overrides: dict[str, str] | None = None
    ) -> ChatResponse: ...

    async def embed(self, text: str) -> tuple[list[float], str] | None: ...

    async def embed_many(self, texts: list[str]) -> tuple[list[list[float]], str] | None: ...


def parse_json(text: str) -> dict[str, Any]:
    """The first JSON object in a reply; models like to wrap it in prose or a code fence."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the reply")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data
