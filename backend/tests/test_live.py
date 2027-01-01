"""Answers while they are written: from the AI companies' formats to the pages that listen."""

import asyncio
import json
import os
from uuid import uuid4

import httpx
import pytest
from conftest import World, settings
from fakes import says
from pydantic import SecretStr

from app.domain import Msg
from app.live import Listeners, Speaker, Writing, connect
from app.models.router import AllModelsFailed, ModelRouter
from app.models.types import ChatRequest

ASK = ChatRequest(system="s", messages=[Msg(role="user", content="hi")])


def sse(*pieces, done=True) -> httpx.Response:
    text = "".join(f"data: {json.dumps(p)}\n\n" for p in pieces) + ("data: [DONE]\n\n" if done else "")
    return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})


def piece(delta, finish=None, **kw):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **kw}


def model(handler, monkeypatch, **keys):
    async def no_wait(s):
        return None

    monkeypatch.setattr("app.models.router.asyncio.sleep", no_wait)
    st = settings("worker", **{f"{k}_api_key": SecretStr("k") for k in keys})
    return ModelRouter(st, httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def listen(r, req=ASK, **overrides):
    heard = []

    async def on_text(t):
        heard.append(t)

    return heard, await r.complete("main", req.model_copy(update={"on_text": on_text}), overrides or None)


async def test_an_openai_kind_of_answer_in_pieces(monkeypatch):
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        return sse(
            piece({"role": "assistant", "content": ""}),
            piece(
                {"content": "Eigh"}, usage={"prompt_tokens": 9, "completion_tokens": 1}
            ),  # Gemini says it every time
            piece({"content": "teen."}, usage={"prompt_tokens": 9, "completion_tokens": 3}),
            piece({"tool_calls": [{"index": 0, "id": "a", "function": {"name": "list_people", "arguments": ""}}]}),
            piece({"tool_calls": [{"index": 0, "function": {"arguments": "{}"}}]}),
            piece(
                {"tool_calls": [{"id": "b", "function": {"name": "check_leave", "arguments": '{"x":'}}]}
            ),  # no number
            piece({"tool_calls": [{"function": {"arguments": "1}"}}]}),
            piece({}, "tool_calls"),
            {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 7}},
        )

    heard, got = await listen(model(handler, monkeypatch, groq=1))
    assert heard == ["Eigh", "Eighteen."] and got.text == "Eighteen."
    assert [(c.id, c.name, c.args) for c in got.tool_calls] == [
        ("a", "list_people", {}),
        ("b", "check_leave", {"x": 1}),
    ]
    assert (got.usage.tokens_in, got.usage.tokens_out) == (9, 7) and bodies[0]["stream"] is True


async def test_claude_in_pieces_and_its_reasoning_unchanged(monkeypatch):
    def handler(req):
        return sse(
            {"type": "message_start", "message": {"usage": {"input_tokens": 12, "output_tokens": 1}}},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": "", "signature": ""},
            },
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "hm "}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "yes"}},
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "signature_delta", "signature": "sig=="},
            },
            {"type": "content_block_stop", "index": 0},
            {"type": "ping"},
            {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Let me "}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "look."}},
            {"type": "content_block_stop", "index": 1},
            {
                "type": "content_block_start",
                "index": 2,
                "content_block": {"type": "tool_use", "id": "t1", "name": "find", "input": {}},
            },
            {
                "type": "content_block_delta",
                "index": 2,
                "delta": {"type": "input_json_delta", "partial_json": '{"about": "A'},
            },
            {
                "type": "content_block_delta",
                "index": 2,
                "delta": {"type": "input_json_delta", "partial_json": 'sha"}'},
            },
            {"type": "content_block_stop", "index": 2},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 30}},
            {"type": "message_stop"},
            done=False,
        )

    heard, got = await listen(model(handler, monkeypatch, anthropic=1))
    assert heard == ["Let me ", "Let me look."] and got.text == "Let me look."
    assert [(c.name, c.args) for c in got.tool_calls] == [("find", {"about": "Asha"})]
    assert got.usage.tokens_out == 30
    assert {"type": "thinking", "thinking": "hm yes", "signature": "sig=="} in got.raw["content"]


@pytest.mark.parametrize(
    "broken",
    [
        sse(piece({"content": "half"}), done=False),
        sse(piece({"content": "half"}), {"error": {"message": "overloaded"}}, done=False),
        httpx.Response(200, text='data: {"choi', headers={"content-type": "text/event-stream"}),
    ],
)
async def test_an_answer_that_breaks_off_is_not_an_answer(monkeypatch, broken):
    def handler(req):
        return broken if "googleapis" in req.url.host else sse(piece({"content": "whole"}), piece({}, "stop"))

    heard, got = await listen(model(handler, monkeypatch, gemini=1, groq=1))
    assert got.text == "whole" and got.served_by.startswith("groq")
    if "half" in heard:
        assert heard.index("") > heard.index("half")  # the page starts again from the beginning
    with pytest.raises(AllModelsFailed):
        await listen(model(lambda r: broken, monkeypatch, groq=1))


async def test_a_provider_that_knows_no_pieces_is_asked_the_old_way(monkeypatch):
    asked = []

    def handler(req):
        asked.append(body := json.loads(req.content))
        if body.get("stream"):
            return httpx.Response(400, json={"error": {"message": "stream is not supported"}})
        done = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {}}
        return httpx.Response(200, json=done)

    r = model(handler, monkeypatch, groq=1)
    assert (await listen(r))[1].text == "ok"
    assert (await listen(r))[1].text == "ok"
    assert ["stream" in b for b in asked] == [True, False, False]  # it is asked only once whether it can


async def test_a_missing_count_is_estimated_and_never_free(monkeypatch):
    r = model(lambda req: sse(piece({"content": "x" * 300}), piece({}, "stop")), monkeypatch, groq=1)
    _, got = await listen(r)
    assert got.usage.tokens_out >= 100 and got.usage.tokens_in >= 1


# ------------------------------------------------------------------ to the pages


async def yes() -> bool:
    return True


async def take(gen, last: str) -> list[str]:
    """The texts it is sent, up to this one."""
    out = []
    async for raw in gen:
        if raw.startswith(b"data: ") and (e := json.loads(raw[6:]))["t"] != "look":
            out.append(e.get("x", e["t"]))
            if out[-1] == last:
                break
    return out


@pytest.fixture(params=["one process", "valkey"])
async def wire(request):
    url = os.environ.get("TEST_CACHE_URL", "") if request.param == "valkey" else ""
    if request.param == "valkey" and not url:
        pytest.skip("needs TEST_CACHE_URL")
    speaker, listeners = Speaker(connect(url)), Listeners(connect(url), most=5, each=2)
    yield speaker, listeners
    await listeners.close()
    await speaker.close()


async def test_everybody_who_listens_hears_it_and_nobody_else(wire):
    speaker, listeners = wire
    here, there, a, b = uuid4(), uuid4(), uuid4(), uuid4()
    gens = [listeners.stream(here, a, yes), listeners.stream(here, b, yes), listeners.stream(there, b, yes)]
    tasks = [asyncio.create_task(take(g, n)) for g, n in zip(gens, ("Hello", "Hello", "other"), strict=True)]
    await asyncio.sleep(0.4)
    assert not listeners.room_for(b) and listeners.room_for(uuid4())  # two pages each
    await speaker.say(here, {"t": "text", "x": "Hel"})
    await speaker.say(here, {"t": "text", "x": "Hello"})
    await speaker.say(there, {"t": "text", "x": "other"})
    await speaker.look(there)
    assert await asyncio.wait_for(asyncio.gather(*tasks), 5) == [["Hel", "Hello"], ["Hel", "Hello"], ["other"]]
    for g in gens:
        await g.aclose()
    assert listeners.open == {} and not any(listeners.places.values())


async def test_who_may_not_listen_any_more_is_sent_away(wire):
    speaker, listeners = wire
    allowed = [True]

    async def may():
        return allowed[0]

    place = uuid4()
    task = asyncio.create_task(take(listeners.stream(place, uuid4(), may), "gone"))
    await asyncio.sleep(0.4)
    await speaker.say(place, {"t": "text", "x": "before"})
    await asyncio.sleep(0.1)
    allowed[0] = False
    await speaker.say(place, {"t": "again"})
    await speaker.say(place, {"t": "text", "x": "after"})
    got = await asyncio.wait_for(task, 5)
    assert got[0] == "before" and got[-1] == "gone" and "after" not in got


async def test_trouble_with_the_cache_stops_nothing(monkeypatch):
    s = Speaker(connect("redis://127.0.0.1:1/0"))
    for _ in range(3):
        await s.look(uuid4())
    assert s.quiet_until > 0


async def test_a_page_gets_some_of_the_text_and_never_a_no_reply():
    sent = []

    class S:
        async def say(self, place, event):
            sent.append(event["x"])

    w = Writing(S(), uuid4(), {}, "NO_REPLY")
    for t in ("N", "NO_", "NO_REPLY"):
        await w(t)
    assert sent == []
    await w("Not today")
    await w("Not today, but")  # too soon after the last one
    await w("")
    await w("")
    assert sent == ["Not today", ""]


async def test_an_answer_in_a_chat_and_in_a_room_is_shown_while_it_is_written(world: World):
    owner = await world.workspace()
    a = await world.agent(owner, "Knowledge")
    thread = (await world.api.post("/v1/threads", json={"agent_id": a["id"]}, headers=owner.everyday())).json()[
        "id"
    ]
    room = (
        await world.api.post("/v1/rooms", json={"name": "R", "agents": [a["id"]]}, headers=owner.everyday())
    ).json()["id"]
    hub = Listeners()
    for place, address, text in ((thread, f"threads/{thread}", "hi"), (room, f"rooms/{room}", "@Knowledge hi")):
        heard = []

        async def page(place=place, heard=heard):
            async for raw in hub.stream(place, owner.id, yes):
                heard.append(json.loads(raw[6:]))

        t = asyncio.create_task(page())
        await asyncio.sleep(0)
        world.models.script = [says("Eighteen days in a year.")]
        await world.api.post(f"/v1/{address}/messages", json={"text": text}, headers=owner.everyday())
        await world.work()
        await asyncio.sleep(0.05)
        t.cancel()
        texts = [e for e in heard if e["t"] == "text"]
        assert texts and texts[0]["agent"] == "Knowledge" and "Eighteen days in a year.".startswith(texts[0]["x"])
        assert heard[-1]["t"] == "look" and any(e.get("said") == texts[0]["s"] for e in heard)
