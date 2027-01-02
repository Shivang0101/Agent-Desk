"""A demo must not stop because one provider is busy: what is asked next, for how long, and with what history."""

import asyncio
import json
import time

import httpx
import pytest
from conftest import World, settings
from pydantic import SecretStr
from test_edges_work import ASK, models, openai_says
from typer.testing import CliRunner

from app.domain import Msg
from app.models import router
from app.models.router import AllModelsFailed, ModelRouter
from app.models.types import ChatRequest

HOSTS = {
    "generativelanguage.googleapis.com": "gemini",
    "api.groq.com": "groq",
    "integrate.api.nvidia.com": "nvidia",
}
BUSY = httpx.Response(
    503, json=[{"error": {"code": 503, "message": "This model is currently experiencing high demand."}}]
)
KEYS = {"gemini": 1, "groq": 1, "nvidia": 1}


def web(answers, seen):
    """`answers`: provider or provider:model -> a response; anything else works."""

    def handler(req):
        body = json.loads(req.content)
        provider = HOSTS[req.url.host]
        name = f"{provider}:{body['model']}"
        seen.append((name, body))
        return answers.get(name) or answers.get(provider) or httpx.Response(200, json=openai_says("from " + name))

    return handler


def names(seen):
    return [n for n, _ in seen]


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(router.time, "monotonic", lambda: now[0])
    return now


async def test_a_busy_model_rests_and_comes_back(monkeypatch, clock):
    seen, answers = [], {"gemini:gemini-3.8-flash": BUSY}
    r, waits = models(web(answers, seen), monkeypatch, **KEYS)
    assert (await r.complete("main", ASK)).served_by == "gemini:gemini-3.5-flash-lite"
    assert (await r.complete("main", ASK)).served_by == "gemini:gemini-3.5-flash-lite"
    assert names(seen).count("gemini:gemini-3.8-flash") == 1 and waits == []  # not asked again, and nobody waited
    clock[0] += 31
    await r.complete("main", ASK)
    clock[0] += 31
    await r.complete("main", ASK)  # still busy the second time, so it rests twice as long
    assert names(seen).count("gemini:gemini-3.8-flash") == 2
    answers.clear()
    clock[0] += 31
    assert (await r.complete("main", ASK)).served_by == "gemini:gemini-3.8-flash"


async def test_a_whole_provider_over_its_limit(monkeypatch, clock):
    seen = []
    limit = httpx.Response(429, json=[{"error": {"message": "quota", "details": [{"retryDelay": "41.5s"}]}}])
    answers = {"gemini": limit, "groq": httpx.Response(429, headers={"retry-after": "600"}, json={})}
    r, waits = models(web(answers, seen), monkeypatch, **KEYS)
    assert (await r.complete("main", ASK)).served_by.startswith("nvidia:nvidia/nemotron")
    seen.clear()
    clock[0] += 42  # Gemini said when to come back, and so did Groq
    await r.complete("main", ASK)
    assert names(seen) == [
        "gemini:gemini-3.8-flash",
        "gemini:gemini-3.5-flash-lite",
        "nvidia:nvidia/nemotron-3-ultra-550b-a55b",
    ]
    assert waits == []


async def test_a_resting_model_is_better_than_none(monkeypatch, clock):
    seen, answers = [], {"gemini": BUSY}
    r, waits = models(web(answers, seen), monkeypatch, gemini=1)
    with pytest.raises(AllModelsFailed) as e:
        await r.complete("main", ASK)
    assert "busy" in e.value.advice and "key" not in e.value.advice and len(waits) == 2
    answers.clear()
    assert (await r.complete("main", ASK)).text  # both rest, but one of them is asked all the same


async def test_the_shortest_wait_counts(monkeypatch, clock):
    seen = []
    slow, quick = (httpx.Response(429, headers={"retry-after": s}, json={}) for s in ("5000", "3"))
    r, waits = models(web({"gemini": slow, "groq": quick, "nvidia": slow}, seen), monkeypatch, **KEYS)
    with pytest.raises(AllModelsFailed):
        await r.complete("main", ASK)
    assert waits == [3, 3]


async def test_a_wrong_key_does_not_slow_the_others_down(monkeypatch, clock):
    seen, answers = [], {"gemini": httpx.Response(401, json={}), "groq": httpx.Response(404, json={})}
    r, _ = models(web(answers, seen), monkeypatch, **KEYS)
    for _ in range(3):
        assert (await r.complete("main", ASK)).served_by.startswith("nvidia:")
    assert names(seen).count("gemini:gemini-3.8-flash") == names(seen).count("groq:openai/gpt-oss-120b") == 1


async def test_a_question_too_long_for_one_model_does_not_put_it_to_rest(monkeypatch, clock):
    seen, answers = (
        [],
        {"gemini": BUSY, "groq": httpx.Response(413, json={"error": {"message": "Request too large"}})},
    )
    r, _ = models(web(answers, seen), monkeypatch, **KEYS)
    assert (await r.complete("main", ASK)).served_by.startswith("nvidia:")
    del answers["groq"]
    out = await r.complete("main", ASK)
    assert out.served_by == "groq:openai/gpt-oss-120b" and out.usage.price_known
    assert seen[-1][1]["max_completion_tokens"] == 3000  # Groq counts it against the free limit


@pytest.mark.parametrize(
    ("answers", "said"),
    [
        ({"gemini": httpx.Response(401, json={}), "groq": BUSY}, ["busy", "refused the key (gemini)"]),
        ({"gemini": httpx.Response(429, json={"error": {"code": "insufficient_quota"}}), "groq": httpx.Response(403)},
         ["out of credit (gemini)", "refused the key (groq)"]),
        ({"gemini": httpx.Response(400, text="Please pass a valid API key"), "groq": BUSY}, ["refused the key (gemini)"]),
        ({"gemini": httpx.Response(400), "groq": httpx.Response(413)}, ["usable answer"]),
    ],
)  # fmt: skip
async def test_what_the_person_is_told(answers, said, monkeypatch, clock):
    r, _ = models(web(answers, []), monkeypatch, gemini=1, groq=1)
    with pytest.raises(AllModelsFailed) as e:
        await r.complete("main", ASK)
    assert all(x in e.value.advice for x in said), e.value.advice


CALL = {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}


async def test_a_job_can_change_provider_after_a_tool_call(monkeypatch, clock):
    """Gemini signs its calls and refuses a history with unsigned ones; the others know nothing of signatures."""
    signed = CALL | {"extra_content": {"google": {"thought_signature": "from-flash"}}}
    seen, answers = [], {"gemini": httpx.Response(200, json=openai_says("", [signed]))}
    r, _ = models(web(answers, seen), monkeypatch, **KEYS)

    async def step(*history):
        return await r.complete(
            "main", ChatRequest(system="s", messages=[Msg(role="user", content="hi"), *history])
        )

    def after(out):
        return Msg(role="assistant", tool_calls=out.tool_calls, raw=out.raw), Msg(
            role="tool", content="ok", tool_call_id="c1"
        )

    def signature():
        return (
            seen[-1][1]["messages"][2]["tool_calls"][0]
            .get("extra_content", {})
            .get("google", {})
            .get("thought_signature")
        )

    first = await step()
    await step(*after(first))
    assert signature() == "from-flash"  # the same model gets its own back
    answers["gemini:gemini-3.8-flash"] = BUSY
    await step(*after(first))
    assert seen[-1][0] == "gemini:gemini-3.5-flash-lite" and signature() == "skip_thought_signature_validator"
    answers["gemini"], answers["groq"] = BUSY, httpx.Response(200, json=openai_says("", [CALL]))
    elsewhere = await step(*after(first))
    assert elsewhere.served_by.startswith("groq:") and signature() is None
    answers.clear()
    clock[0] += 1000
    back = await step(*after(elsewhere))
    assert back.served_by == "gemini:gemini-3.8-flash" and signature() == "skip_thought_signature_validator"


async def test_a_whole_job_goes_on_while_providers_drop_out(world: World, monkeypatch, clock):
    owner = await world.workspace()
    agent = await world.agent(owner)
    look = {"id": "x", "type": "function", "function": {"name": "list_agents", "arguments": "{}"}}
    seen, answers = [], {"gemini": httpx.Response(200, json=openai_says("", [look]))}
    handler = web(answers, seen)

    def once(req):
        reply = handler(req)
        answers["gemini"] = BUSY  # after its first answer, Gemini is overloaded
        return reply

    world.worker.models, _ = models(once, monkeypatch, **KEYS)
    thread = await world.chat(owner, agent, "hello")
    await world.work()
    assert await world.replies(owner, thread) == ["from groq:openai/gpt-oss-120b"]


@pytest.mark.parametrize(
    ("answer", "code", "said"),
    [
        (httpx.Response(200, json=openai_says("", [CALL])), 0, "Ready."),
        (BUSY, 0, "busy is not a mistake of yours"),
        (httpx.Response(401, json={"error": {"message": "bad key"}}), 1, "HTTP 401: bad key"),
    ],
)
def test_the_check_command(answer, code, said, monkeypatch):
    from app import cli

    st = settings("worker", gemini_api_key=SecretStr("k"))
    monkeypatch.setattr("app.cli.Settings", lambda: st)
    real = httpx.AsyncClient
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda: real(transport=httpx.MockTransport(lambda r: answer)))
    out = CliRunner().invoke(cli.cli, ["check-ai"])
    assert out.exit_code == code and said in out.output, out.output


async def test_a_silent_model_is_left_for_the_next_one(monkeypatch):
    """Live, one model once said nothing for four and a half minutes, and the person looked at an empty page."""
    told, conf = [], router.load("models.yaml")["providers"]
    monkeypatch.setitem(conf["gemini"], "timeout_s", 0.05)

    async def hangs(req):
        if "googleapis" in req.url.host:
            await asyncio.sleep(30)
        return httpx.Response(200, json=openai_says("hello"))

    async def on_try(name, failed):
        told.append((name, failed))

    r, waits = models(hangs, monkeypatch, gemini=1, groq=1)
    began = time.monotonic()
    got = await r.complete("main", ASK.model_copy(update={"on_try": on_try}))
    assert got.served_by == "groq:openai/gpt-oss-120b" and time.monotonic() - began < 5
    assert "no answer within" in got.failovers[0] and waits == []
    assert told == [
        ("gemini:gemini-3.8-flash", None),
        ("gemini:gemini-3.5-flash-lite", "gemini:gemini-3.8-flash"),
        ("groq:openai/gpt-oss-120b", "gemini:gemini-3.5-flash-lite"),
    ]


async def test_a_silent_model_leaves_time_for_the_next_and_rests_longer(monkeypatch):
    """Live, the checker had 40 seconds and the first model used them all, so nobody had looked."""

    async def hangs(req):
        if "googleapis" in req.url.host:
            await asyncio.sleep(30)
        return httpx.Response(200, json=openai_says("hello"))

    r, _ = models(hangs, monkeypatch, gemini=1, groq=1)
    got = await r.complete("review", ASK.model_copy(update={"within_s": 0.4}))
    assert got.served_by.startswith("groq:")
    left = r.rests["gemini:gemini-3.8-flash"][0] - time.monotonic()
    assert left > router.REST_S + 60  # a busy one would be asked again sooner


async def test_an_answer_that_is_being_written_may_go_on(monkeypatch):
    monkeypatch.setitem(router.load("models.yaml")["providers"]["groq"], "timeout_s", 0.2)

    async def writes():
        for i in range(8):
            yield f"data: {json.dumps({'choices': [{'delta': {'content': f'{i} '}}]})}\n\n".encode()
            await asyncio.sleep(0.08)
        yield b"data: [DONE]\n\n"

    r, _ = models(
        lambda req: httpx.Response(200, content=writes(), headers={"content-type": "text/event-stream"}),
        monkeypatch,
        groq=1,
    )

    async def on_text(t):
        pass

    got = await r.complete(
        "main", ASK.model_copy(update={"on_text": on_text}), {"main": "groq:openai/gpt-oss-120b"}
    )
    assert got.text == "0 1 2 3 4 5 6 7" and not got.failovers


async def test_a_slow_model_gets_more_time_when_there_is_no_other(monkeypatch):
    monkeypatch.setitem(router.load("models.yaml")["providers"]["groq"], "timeout_s", 0.2)

    async def slow(req):
        await asyncio.sleep(0.3)
        return httpx.Response(200, json=openai_says("a long answer"))

    r, _ = models(slow, monkeypatch, groq=1)
    got = await r.complete("main", ASK, {"main": "groq:openai/gpt-oss-120b"})
    assert got.text == "a long answer" and len(got.failovers) == 1


async def test_an_answer_that_trickles_in_counts_as_silence(monkeypatch):
    """httpx starts its clock again with every byte, so one byte a second would never end."""
    monkeypatch.setitem(router.load("models.yaml")["providers"]["groq"], "timeout_s", 0.1)

    async def drops():
        for _ in range(200):
            yield b" "
            await asyncio.sleep(0.02)

    r, _ = models(lambda req: httpx.Response(200, content=drops()), monkeypatch, groq=1)
    began = time.monotonic()
    with pytest.raises(AllModelsFailed):
        await r.complete("main", ASK, {"main": "groq:openai/gpt-oss-120b"})
    assert time.monotonic() - began < 2


async def test_a_visitor_does_not_wait_for_ever(monkeypatch, clock):
    asked = []

    def busy(req):
        asked.append(1)
        clock[0] += 20
        return httpx.Response(429, headers={"retry-after": "5"}, json={})

    r, _ = models(busy, monkeypatch, groq=1)
    with pytest.raises(AllModelsFailed):
        await r.complete("main", ASK.model_copy(update={"within_s": 45}))
    assert len(asked) == 3  # two models at 0 and 20 seconds, one of them again at 40; not a fourth at 60


async def test_our_account_is_not_in_what_the_provider_said(monkeypatch):
    said = (
        "Rate limit reached for model `openai/gpt-oss-120b` in organization `org_01k9abcdefgh` on tokens per day"
    )
    r, _ = models(lambda req: httpx.Response(429, json={"error": {"message": said}}), monkeypatch, groq=1)
    with pytest.raises(AllModelsFailed) as e:
        await r.complete("review", ASK)
    assert "Rate limit reached for model `openai/gpt-oss-120b`" in str(e.value) and "01k9" not in str(e.value)


async def test_the_person_sees_which_ai_is_being_asked(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    seen = {}

    async def look():
        [t] = (await world.api.get("/v1/threads", headers=owner.everyday())).json()
        work = (await world.api.get(f"/v1/threads/{t['id']}/messages", headers=owner.everyday())).json()["work"][0]
        page = (await world.api.get(f"/v1/sessions/{work['id']}", headers=owner.everyday())).json()
        return work["doing"], page["doing"]

    real = world.models.complete

    async def complete(task, req, overrides=None):
        await req.on_try("gemini:gemini-3.8-flash", None)
        seen["first"] = await look()
        await req.on_try("groq:openai/gpt-oss-120b", "gemini:gemini-3.8-flash")
        seen["then"] = await look()
        return await real(task, req, overrides)

    world.models.complete = complete
    thread = await world.chat(owner, agent, "hello")
    assert seen["first"] == ("Asking gemini-3.8-flash",) * 2
    assert seen["then"] == ("gemini-3.8-flash did not answer. Asking gpt-oss-120b",) * 2
    assert await world.replies(owner, thread) == ["done"]


async def test_free_keys_do_not_use_up_the_budget(monkeypatch, clock):
    r, _ = models(web({}, []), monkeypatch, nvidia=1)
    out = await r.complete("main", ASK)
    assert (out.usage.cost_usd, out.usage.price_known) == (0.0, True)
    assert isinstance(r, ModelRouter)
