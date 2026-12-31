"""What an AI is given for one step, and that it always fits."""

import json
import time

import httpx
import pytest
from conftest import World
from fakes import says

from app.domain import Msg, ToolCall
from app.engine.context import CUT, cost, fit, tokens
from app.models.router import AllModelsFailed
from app.models.types import ChatRequest


def step(n: int, result: str = "r" * 3000) -> list[Msg]:
    return [
        Msg(
            role="assistant",
            content=f"step {n}",
            tool_calls=[ToolCall(id=f"c{n}", name="web_fetch", args={"n": n})],
        ),
        Msg(role="tool", content=result, tool_call_id=f"c{n}"),
    ]


def ask(messages: list[Msg], epoch: int = 0) -> ChatRequest:
    return ChatRequest(system="You help.", messages=messages, tools=[], epoch=epoch)


def total(req: ChatRequest) -> int:
    return tokens(req.system) + sum(cost(m) for m in req.messages)


def whole(req: ChatRequest) -> bool:
    """Every result directly follows the step that asked for it. Providers refuse anything else."""
    open_calls: set[str] = set()
    for m in req.messages:
        if m.role == "tool":
            if m.tool_call_id not in open_calls:
                return False
            open_calls.remove(m.tool_call_id)
        else:
            if open_calls:
                return False
            open_calls = {c.id for c in m.tool_calls}
    return not open_calls


def test_what_fits_is_not_touched():
    req = ask([Msg(role="user", content="hi"), *step(1, "short")])
    got, given = fit(req, 10_000)
    assert got is req and (given["left_out"], given["shortened"]) == (0, 0)
    assert given["instructions"] + given["messages"] + given["tools"] == pytest.approx(total(req), abs=3)


@pytest.mark.parametrize("room", [20_000, 8000, 4000, 2000, 1200])
@pytest.mark.parametrize("epoch", [0, 1])
def test_a_long_conversation_is_made_to_fit(room, epoch):
    talk = [Msg(role="user", content="the summary" if epoch else "first question")]
    for n in range(30):
        talk += [Msg(role="user", content=f"question {n}"), *step(n), *step(100 + n)]
    talk += [Msg(role="user", content="the last question"), *step(999)]
    got, given = fit(ask(talk, epoch), room)
    said = [m.content for m in got.messages]
    assert total(got) <= room + 60 and whole(got), (total(got), room)
    assert "the last question" in said and got.messages[-1].tool_call_id == "c999"
    assert (said[0] == "the summary") is bool(epoch) or room == 20_000
    assert given["left_out"] + given["shortened"] > 0
    assert len(got.messages) - bool(given["left_out"]) == len(talk) - given["left_out"]


def test_old_results_are_shortened_before_anything_is_left_out():
    talk = [Msg(role="user", content="q"), *step(1), *step(2), *step(3), *step(4)]
    got, given = fit(ask(talk), 2800)
    assert given["left_out"] == 0 and given["shortened"] >= 1
    assert got.messages[2].content.endswith(CUT) and got.messages[-1].content == "r" * 3000
    assert talk[2].content == "r" * 3000  # what is kept in the log stays whole


def test_other_scripts_count_as_more():
    assert tokens("नमस्ते दुनिया " * 100) > 2 * tokens("hello my world " * 100)


async def test_the_page_of_the_work_says_what_the_ai_was_given(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    r = await world.api.post("/v1/memories", json={"content": "Prices without tax"}, headers=owner.everyday())
    await world.chat(owner, agent, "hello")
    [s] = (await world.api.get("/v1/sessions", headers=owner.everyday())).json()
    record = (await world.api.get(f"/v1/sessions/{s['id']}", headers=owner.everyday())).json()
    [e] = [e for e in record["events"] if e["type"] == "model_response"]
    assert e["given"]["memories"] == [r.json()["id"]]
    assert record["memories"] == {r.json()["id"]: "Prices without tax"}
    assert "Prices" not in json.dumps(e)  # the log has no copy, so forgetting is real
    await world.api.delete(f"/v1/memories/{r.json()['id']}", headers=owner.everyday())
    record = await world.api.get(f"/v1/sessions/{s['id']}", headers=owner.everyday())
    assert "Prices without tax" not in record.text


async def test_the_work_goes_on_when_no_ai_can_make_a_summary(world: World, monkeypatch):
    owner = await world.workspace()
    agent = await world.agent(owner)
    monkeypatch.setattr(world.worker.st, "compact_after_chars", 2000)
    real = world.models.complete

    async def busy(task, req, overrides=None):
        if task == "fast":
            raise AllModelsFailed(["fast: busy"], "wait")
        return await real(task, req, overrides)

    monkeypatch.setattr(world.models, "complete", busy)
    thread = None
    for n in range(6):
        world.models.script = [says(f"answer {n} " + "x" * 900)]
        thread = await world.chat(owner, agent, f"question {n} " + "y" * 900, thread)
    assert [a[:8] for a in await world.replies(owner, thread)] == [f"answer {n}" for n in range(6)]


async def test_a_long_conversation_goes_to_a_model_that_can_take_all_of_it(monkeypatch):
    """Groq is first in the list, and takes 4,600 tokens. It is asked when it fits, or when nobody else is there."""
    from test_edges_work import models, openai_says

    from app.models.router import ModelRouter

    seen = []

    def web(request):
        seen.append((request.url.host, json.loads(request.content)))
        return httpx.Response(200, json=openai_says("ok"))

    def room(req, most):
        return fit(req, min(most or 30_000, 30_000))

    talk = [Msg(role="user", content="q"), *(m for n in range(30) for m in step(n)), Msg(role="user", content="and now?")]  # fmt: skip
    long, short = ask(talk), ask(talk[:3])
    long.fit = short.fit = room
    r, _ = models(web, monkeypatch, gemini=1, groq=1)
    monkeypatch.setattr(r.st, "model_main", "groq:openai/gpt-oss-120b, gemini:gemini-3.5-flash-lite")
    assert isinstance(r, ModelRouter)
    assert (await r.complete("main", short)).served_by.startswith("groq")
    got = await r.complete("main", long)
    assert got.served_by.startswith("gemini") and got.given["left_out"] == 0
    assert len(seen[-1][1]["messages"]) == len(talk) + 1  # and the instructions
    r.rests["gemini:gemini-3.5-flash-lite"] = (time.monotonic() + 60, 1)
    got = await r.complete("main", long)
    assert got.served_by.startswith("groq") and got.given["left_out"] > 0
