"""Everyone who speaks the OpenAI chat format: OpenAI, Gemini, Grok, Groq, NVIDIA, OpenRouter, and local servers."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx

from app.domain import Msg, ToolCall
from app.models.types import ChatRequest, ChatResponse, ProviderError, Usage, post_json, stream_json

# Gemini signs its tool calls and refuses a history with unsigned ones. This is the text its documentation gives
# for calls that another model made, so that a job can move to Gemini half way.
UNSIGNED = {"google": {"thought_signature": "skip_thought_signature_validator"}}


def to_messages(system: str, msgs: list[Msg], provider: str, model: str = "") -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for m in msgs:
        if m.role == "user":
            out.append({"role": "user", "content": m.content})
        elif m.role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": m.tool_call_id,
                    "content": f"ERROR: {m.content}" if m.is_error else m.content,
                }
            )
        else:
            msg: dict[str, Any] = {"role": "assistant", "content": m.content or None}
            raw = m.raw or {}
            if raw.get("provider") == provider and raw.get("model", model) == model and raw.get("tool_calls"):
                msg["tool_calls"] = raw["tool_calls"]  # with Gemini's signature, as it was sent
            elif m.tool_calls:
                msg["tool_calls"] = [
                    {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.args)}}
                    for c in m.tool_calls
                ]
                if provider == "gemini":
                    msg["tool_calls"][0]["extra_content"] = UNSIGNED
            out.append(msg)
    return out


async def complete(
    http: httpx.AsyncClient,
    provider: str,
    conf: dict[str, Any],
    key: str,
    model: str,
    req: ChatRequest,
    timeout: float,
    extra: dict[str, Any],
) -> ChatResponse:
    body: dict[str, Any] = {
        "model": model,
        "messages": to_messages(req.system, req.messages, provider, model),
        conf.get("max_tokens_param", "max_tokens"): min(req.max_tokens, conf.get("max_tokens", req.max_tokens)),
        **extra,
    }
    if req.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]},
            }
            for t in req.tools
        ]
    if req.json_mode:
        body["response_format"] = {"type": "json_object"}
    where = {
        "url": f"{conf['base_url']}/chat/completions",
        "timeout": timeout,
        "headers": {"Authorization": f"Bearer {key}"} if key else {},
    }
    try:
        if req.on_text:
            body |= {"stream": True, "stream_options": {"include_usage": True}}
            data = await _collect(stream_json(http, json=body, **where), req.on_text)
        else:
            data = await post_json(http, json=body, **where)
        return _read(provider, model, data)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as e:
        raise ProviderError(f"an answer in an unknown shape ({type(e).__name__})") from e


async def _collect(
    pieces: AsyncIterator[dict[str, Any] | None], on_text: Callable[[str], Awaitable[None]]
) -> dict[str, Any]:
    """Put the pieces together into what the provider would have sent in one. The usage is the last one that was named:
    Gemini repeats it in every piece."""
    text, calls, finish, usage, over = "", dict[int, dict[str, Any]](), None, None, False
    async for p in pieces:
        if p is None:
            over = True
            break
        if "whole" in p:
            return p["whole"]
        usage = p.get("usage") or (p.get("x_groq") or {}).get("usage") or usage
        for choice in (p.get("choices") or [])[:1]:
            delta = choice.get("delta") or {}
            finish = choice.get("finish_reason") or finish
            for c in delta.get("tool_calls") or []:
                fn = c.get("function") or {}
                at = c.get("index")
                if at is None:  # some send no number: a piece with a name starts a new call
                    at = len(calls) if fn.get("name") or not calls else len(calls) - 1
                have = calls.setdefault(at, {"type": "function", "function": {"name": "", "arguments": ""}})
                have |= {k: v for k, v in c.items() if k not in ("function", "index") and v}
                have["function"]["name"] += fn.get("name") or ""
                have["function"]["arguments"] += fn.get("arguments") or ""
            if delta.get("content"):
                text += delta["content"]
                await on_text(text)
    if not finish and not over:
        raise ProviderError("the answer broke off", temporary=True)
    message = {"content": text, "tool_calls": [calls[i] for i in sorted(calls)] or None}
    return {"choices": [{"message": message, "finish_reason": finish}], "usage": usage}


def _read(provider: str, model: str, data: dict[str, Any]) -> ChatResponse:
    choice = data["choices"][0]
    if choice.get("finish_reason") in ("length", "content_filter"):
        raise ProviderError(f"stopped early: {choice['finish_reason']}")
    msg = choice["message"]
    raw_calls = msg.get("tool_calls") or []
    calls = []
    for c in raw_calls:
        fn = c["function"]
        args = json.loads(fn.get("arguments") or "{}")
        calls.append(ToolCall(id=c.get("id") or "", name=fn["name"], args=args if isinstance(args, dict) else {}))
    u = data.get("usage") or {}
    return ChatResponse(
        text=(msg.get("content") or "").strip(),
        tool_calls=calls,
        usage=Usage(
            tokens_in=int(u.get("prompt_tokens") or 0),
            tokens_out=int(u.get("completion_tokens") or 0),
            tokens_cached=int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
        ),
        raw={"provider": provider, "model": model, "tool_calls": raw_calls} if raw_calls else None,
    )


async def embed(
    http: httpx.AsyncClient, conf: dict[str, Any], key: str, model: str, texts: list[str]
) -> list[list[float]]:
    r = await http.post(
        f"{conf['base_url']}/embeddings",
        json={"model": model, "input": texts, "dimensions": 1536},  # what the database column holds
        timeout=5 if len(texts) == 1 else 30,  # a nicety: words are compared when it takes longer
        headers={"Authorization": f"Bearer {key}"} if key else {},
    )
    if r.status_code != 200:
        raise ProviderError(f"embeddings: HTTP {r.status_code}")
    data = r.json()["data"]
    return [d["embedding"] for d in sorted(data, key=lambda d: d.get("index") or 0)]
