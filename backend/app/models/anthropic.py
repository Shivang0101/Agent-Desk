"""Claude, through the Messages API.

Two rules of current Claude models shape this file:
  - reasoning ("thinking") blocks must come back unchanged, and only while everything before them is
    unchanged too. So each answer is kept as Claude sent it, tagged with a fingerprint of the system
    prompt, tools and summary it was written under. If any of those changed since, the reasoning is
    left out and only the text and tool calls are replayed.
  - temperature and similar knobs are refused, so none are sent.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import httpx

from app.domain import Msg, ToolCall
from app.models.types import ChatRequest, ChatResponse, ProviderError, Usage, post_json

API_VERSION = "2023-06-01"


def fingerprint(model: str, req: ChatRequest) -> str:
    return hashlib.sha256(
        json.dumps([model, req.system, req.tools, req.epoch], sort_keys=True).encode()
    ).hexdigest()[:24]


def to_messages(msgs: list[Msg], prefix: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def push(role: str, blocks: list[dict[str, Any]]) -> None:
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for m in msgs:
        if m.role == "user":
            push("user", [{"type": "text", "text": m.content or "(empty)"}])
        elif m.role == "tool":
            push(
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": m.tool_call_id,
                        "content": m.content or "(empty)",
                        "is_error": m.is_error,
                    }
                ],
            )
        elif m.raw and m.raw.get("provider") == "anthropic" and m.raw.get("prefix") == prefix:
            push("assistant", m.raw["content"])
        else:
            blocks: list[dict[str, Any]] = [{"type": "text", "text": m.content}] if m.content else []
            blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.args} for c in m.tool_calls]
            push("assistant", blocks or [{"type": "text", "text": "(no output)"}])
    for msg in out:  # tool results must come first in their turn
        if msg["role"] == "user":
            msg["content"].sort(key=lambda b: b["type"] != "tool_result")
    return out


async def complete(
    http: httpx.AsyncClient,
    conf: dict[str, Any],
    key: str,
    model: str,
    req: ChatRequest,
    timeout: float,
    extra: dict[str, Any],
) -> ChatResponse:
    prefix = fingerprint(model, req)
    system = req.system + ("\n\nReply with a single JSON object and nothing else." if req.json_mode else "")
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": req.max_tokens,
        "system": system,
        "messages": to_messages(req.messages, prefix),
        "cache_control": {
            "type": "ephemeral"
        },  # reuse the unchanged start of the conversation at a tenth of the price
        **extra,
    }
    if req.tools:
        body["tools"] = req.tools
    data = await post_json(
        http,
        f"{conf['base_url']}/v1/messages",
        json=body,
        timeout=timeout,
        headers={"x-api-key": key, "anthropic-version": API_VERSION},
    )
    try:
        return _read(data, prefix)
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        raise ProviderError(f"an answer in an unknown shape ({type(e).__name__})") from e


def _read(data: dict[str, Any], prefix: str) -> ChatResponse:
    if (stop := data.get("stop_reason")) not in ("end_turn", "tool_use", "stop_sequence"):
        raise ProviderError(f"stopped early: {stop}")  # refused, or cut off half way through a tool call
    content = data.get("content") or []
    u = data.get("usage") or {}
    cached, written = int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0)
    return ChatResponse(
        text="\n".join(b["text"] for b in content if b.get("type") == "text").strip(),
        tool_calls=[
            ToolCall(id=b["id"], name=b["name"], args=b.get("input") or {})
            for b in content
            if b.get("type") == "tool_use"
        ],
        usage=Usage(
            tokens_in=int(u.get("input_tokens") or 0) + cached + written,
            tokens_out=int(u.get("output_tokens") or 0),
            tokens_cached=cached,
            tokens_cache_write=written,
        ),
        raw={"provider": "anthropic", "prefix": prefix, "content": content},
    )
