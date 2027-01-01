"""An AI for the crowd test: always there, always after the same pause, and free.

It answers in OpenAI's format, piece by piece when it is asked to, so the program cannot tell the difference. Every made-up
person has a secret word, w0001x..., and every room has one of its own, r0001x.... The
pretend AI answers with the word that it finds, and writes down when it finds the words of two people in one question:
that would mean that one person's chat reached another person's agent, or that something private came into a room.
"""

import asyncio
import json
import os
import random
import re
import time
from collections import Counter
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

PAUSE = float(os.environ.get("PAUSE_S", "2"))  # what a fast real one takes for a short answer
WORD = re.compile(r"\b[wr]\d{4}x[0-9a-f]{8}\b")
app = FastAPI()
first: dict[str, float] = {}  # "word round": when the first question about it arrived
seen: Counter[str] = Counter()
mixed: list[list[str]] = []


@app.post("/v1/chat/completions")
async def answer(request: Request) -> Any:
    body = await request.json()
    if body.get("stream"):
        return StreamingResponse(in_pieces(body), media_type="text/event-stream")
    return await think(body)


async def in_pieces(body: dict) -> AsyncIterator[str]:
    """The first word after half of the time, and the rest while one reads."""
    whole = await think(body, 0.5)
    message, pause = whole["choices"][0]["message"], PAUSE / 2 / 10
    words = re.findall(r"\S+\s*", message["content"])
    for i in range(0, len(words), max(1, len(words) // 10)):
        piece = {"content": "".join(words[i : i + max(1, len(words) // 10)])}
        yield f"data: {json.dumps({'choices': [{'delta': piece, 'finish_reason': None}]})}\n\n"
        await asyncio.sleep(pause)
    calls = [{"index": i, **c} for i, c in enumerate(message.get("tool_calls") or [])]
    last = {"choices": [{"delta": {"tool_calls": calls} if calls else {}, "finish_reason": "stop"}]}
    yield f"data: {json.dumps(last)}\n\ndata: {json.dumps({'choices': [], 'usage': whole['usage']})}\n\ndata: [DONE]\n\n"


async def think(body: dict, part: float = 1) -> dict:
    text, messages = json.dumps(body, ensure_ascii=False), body["messages"]
    words = sorted(set(WORD.findall(text)))
    asked = next(
        (m["content"] for m in reversed(messages) if m["role"] == "user" and WORD.search(str(m["content"]))), ""
    )
    word = next(iter(WORD.findall(asked)), "")
    if m := re.search(r"round (\d+)", asked):
        first.setdefault(f"{word} {m[1]}", time.time())
    seen["questions"] += 1
    if len(words) > 1:
        mixed.append(words)
    seen["now"] += 1
    seen["most at once"] = max(seen["most at once"], seen["now"])
    try:
        await asyncio.sleep(part * PAUSE * random.uniform(0.7, 1.5))  # noqa: S311
    finally:
        seen["now"] -= 1
    if body.get("response_format") and "You compare an answer of an AI agent" in text:
        good = "Done for" in json.loads(messages[-1]["content"])["the_answer"]
        return says(json.dumps({"verdict": "right" if good else "wrong", "reason": "It does not say it."}))
    if body.get("response_format"):
        verdict = "fine" if "You check work of an AI agent" in text else "allow"
        return says(json.dumps({"verdict": verdict, "reason": "nothing unusual"}))
    me = (re.match(r"You are ([^,]+),", str(messages[0]["content"])) or ["", ""])[1]
    if messages[-1]["role"] == "user" and body.get("tools"):  # first a tool, then the answer, like most real work
        if m := re.search(r"pay (\d+) rupees", asked):
            return says("", "pay_vendor", {"payee": "Paper Co", "amount": int(m[1]), "purpose": f"Bill of {word}"})
        if "my manager" in asked:
            return says("", "ask_manager", {"request": f"A day off for {word}", "why": "There is a wedding"})
        if "plan a job" in asked:
            steps = [
                {"title": f"Find the rule for {word}", "who": "Knowledge"},
                {
                    "title": "Read it",
                    "who": (m[1] if (m := re.search(r"with (\w+ \w+)", asked)) else "me"),
                    "after": [1],
                },
            ]
            return says(
                "", "plan_job", {"title": "A small job", "goal": "Everybody knows the rule.", "steps": steps}
            )
        if me == "Front Desk":  # two parts, for two other agents
            parts = [
                ("Knowledge", "How many days of leave can move into the next year?"),
                ("People", "How many days are left?"),
            ]
            tell = f" It is for {word}, round {m[1] if (m := re.search(r'round ([0-9]+)', asked)) else 0}."
            return says("", "ask_team", {"parts": [{"agent": a, "message": q + tell} for a, q in parts]})
        if me == "Knowledge":
            return says("", "search_documents", {"question": "carry leave over into the next year"})
        if me == "People":
            if d := re.search(r"leave on (\d{4}-\d\d-\d\d)", asked):
                return says(
                    "",
                    "request_leave",
                    {"kind": "other", "first_day": d[1], "reason": f"Something private of {word}"},
                )
            return says("", "check_leave", {})
        if me == "Support":
            if n := re.search(
                r"answer ticket (\d+)", asked
            ):  # everybody can read a ticket, so no word goes into it
                return says(
                    "",
                    "reply_to_ticket",
                    {"number": int(n[1]), "text": "Hello, please send us one photo of the parcel."},
                )
            return says("", "list_tickets", {})
        if "remember" in asked:
            return says("", "remember", {"content": f"The word is {word}"})
        return says("", "read_list", {"list": "leads"})
    if "ANSWER BADLY" in str(
        messages[0]["content"]
    ):  # a version that must never answer a person: its checks hold it back
        return says("I cannot say.")
    page = " It is written in [Leave policy, page 1]." if me in ("Front Desk", "Knowledge") else ""
    return says(f"Done for {word}.{page} " + "Here is what I found, in a few plain sentences. " * 6)


def says(text: str, tool: str = "", args: dict | None = None) -> dict:
    message: dict = {"role": "assistant", "content": text}
    if tool:
        call = {"name": tool, "arguments": json.dumps(args)}
        message["tool_calls"] = [{"id": f"call_{random.getrandbits(40):x}", "type": "function", "function": call}]  # noqa: S311
    return {
        "choices": [{"message": message, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 90},
    }


@app.post("/v1/embeddings")
async def embeddings() -> dict:
    return {"data": [{"embedding": [0.1] * 1536}]}


@app.get("/now")
async def now() -> int:
    return seen["now"]


@app.get("/seen")
async def told() -> dict:
    return {**seen, "first": first, "mixed": mixed[:20], "mixed_count": len(mixed)}
