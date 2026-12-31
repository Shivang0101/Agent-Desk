"""An AI for the crowd test: always there, always after the same pause, and free.

It answers in OpenAI's format, so the program cannot tell the difference. Every made-up person has a secret word. The
pretend AI answers with the word that it finds, and writes down when it finds the words of two people in one question:
that would mean that one person's chat reached another person's agent.
"""

import asyncio
import json
import os
import random
import re
import time
from collections import Counter

from fastapi import FastAPI, Request

PAUSE = float(os.environ.get("PAUSE_S", "2"))  # what a fast real one takes for a short answer
WORD = re.compile(r"\bw\d{4}x[0-9a-f]{8}\b")
app = FastAPI()
first: dict[str, float] = {}  # "word round": when the first question about it arrived
seen: Counter[str] = Counter()
mixed: list[list[str]] = []


@app.post("/v1/chat/completions")
async def answer(request: Request) -> dict:
    body = await request.json()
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
        await asyncio.sleep(PAUSE * random.uniform(0.7, 1.5))  # noqa: S311
    finally:
        seen["now"] -= 1
    if body.get("response_format"):
        return says('{"verdict": "allow", "reason": "an ordinary bill"}')
    if messages[-1]["role"] == "user" and body.get("tools"):  # first a tool, then the answer, like most real work
        if m := re.search(r"pay (\d+) rupees", asked):
            return says("", "pay_vendor", {"payee": "Paper Co", "amount": int(m[1]), "purpose": f"Bill of {word}"})
        if "my manager" in asked:
            return says("", "ask_manager", {"request": f"A day off for {word}", "why": "There is a wedding"})
        if "remember" in asked:
            return says("", "remember", {"content": f"The word is {word}"})
        return says("", "read_list", {"list": "leads"})
    return says(f"Done for {word}. " + "Here is what I found, in a few plain sentences. " * 6)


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


@app.get("/seen")
async def told() -> dict:
    return {**seen, "first": first, "mixed": mixed[:20], "mixed_count": len(mixed)}
