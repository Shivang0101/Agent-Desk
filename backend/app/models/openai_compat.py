"""Everyone who speaks the OpenAI chat format: OpenAI, Gemini, Grok, Groq, NVIDIA, OpenRouter, and local servers."""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.domain import Msg, ToolCall
from app.models.types import ChatRequest, ChatResponse, ProviderError, Usage, post_json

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
    data = await post_json(
        http,
        f"{conf['base_url']}/chat/completions",
        json=body,
        timeout=timeout,
        headers={"Authorization": f"Bearer {key}"} if key else {},
    )
    try:
        return _read(provider, model, data)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as e:
        raise ProviderError(f"an answer in an unknown shape ({type(e).__name__})") from e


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
