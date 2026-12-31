"""What an AI is given for one step, and what is left out.

A model reads everything again at every step, so a long conversation gets slower, dearer and in the end refused. Free
keys are the strictest: Groq's takes about 8,000 tokens a minute. This file makes one step fit:

  1. The instructions, the tools and the chosen memories always go in, and so do the last question and the newest step.
  2. Old tool results are shortened first. They are the longest, and what mattered in them is in the agent's own words.
  3. Then the oldest steps are left out. Their summary stays, and the agent can look them up with search_chats.
  4. If it is still too much, the newest results are shortened as well.

A tool call and its result always stay together, because every provider refuses half of a pair. What was given is saved
with the answer, in tokens, and the page of the work shows it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.domain import Msg
from app.models.types import ChatRequest

SHORT, SHORTER = 600, 1200  # characters left of an old result, and of a new one when nothing else helps
CUT = "\n...[shortened to save room; the page of this work has all of it]"


def tokens(text: str) -> int:
    """An estimate on the safe side: about four letters a token in English, about one in Hindi or Tamil."""
    plain = sum(c < "\u0250" for c in text)
    return int(plain / 3.6 + (len(text) - plain) / 1.3) + 1


def cost(m: Msg) -> int:
    calls = sum(tokens(c.name + json.dumps(c.args, ensure_ascii=False)) + 8 for c in m.tool_calls)
    return tokens(m.content) + calls + 4


@dataclass
class Unit:
    """Messages that only make sense together: one line of a person, or a step of the agent with its results."""

    msgs: list[Msg]
    keep: bool = False

    @property
    def cost(self) -> int:
        return sum(cost(m) for m in self.msgs)

    def shorten(self, most: int) -> int:
        n = 0
        for i, m in enumerate(self.msgs):
            if m.role == "tool" and len(m.content) > most + len(CUT):
                self.msgs[i] = m.model_copy(update={"content": m.content[:most] + CUT})
                n += 1
        return n


def units(msgs: list[Msg]) -> list[Unit]:
    out: list[Unit] = []
    for m in msgs:
        if m.role == "tool" and out:
            out[-1].msgs.append(m)
        else:
            out.append(Unit([m]))
    return out


def fit(req: ChatRequest, room: int, memory: int = 0) -> tuple[ChatRequest, dict[str, Any]]:
    """The request, made small enough for `room` tokens if that is possible, and an account of it."""
    system, tools = tokens(req.system), sum(tokens(json.dumps(t, ensure_ascii=False)) for t in req.tools)
    left, parts = room - system - tools, units(req.messages)
    shortened = left_out = 0
    asked = max((i for i, u in enumerate(parts) if u.msgs[0].role == "user"), default=0)
    summary = bool(req.epoch) and bool(parts)  # after a summary, it is the first message
    for i, u in enumerate(parts):
        u.keep = i in (asked, len(parts) - 1) or (summary and i == 0)

    def now() -> int:
        return sum(u.cost for u in parts)

    if now() > left:
        for u in parts[:-2]:
            shortened += u.shorten(SHORT)
            if now() <= left:
                break
    if now() > left:
        for u in list(parts):
            if u.keep:
                continue
            parts.remove(u)
            left_out += len(u.msgs)
            if now() <= left - 40:
                break
        if left_out:
            note = Msg(
                role="user",
                content=f"({left_out} earlier messages are left out here to save room. search_chats finds what was said.)",
            )
            parts.insert(1 if summary else 0, Unit([note], True))
    if now() > left:
        for u in parts:
            shortened += u.shorten(SHORTER)
    given = {
        "room": room,
        "instructions": max(system - memory, 0),
        "memory": memory,
        "tools": tools,
        "summary": parts[0].cost if summary else 0,
        "messages": now() - (parts[0].cost if summary else 0),
        "left_out": left_out,
        "shortened": shortened,
    }
    if not (left_out or shortened):
        return req, given
    return req.model_copy(update={"messages": [m for u in parts for m in u.msgs]}), given
