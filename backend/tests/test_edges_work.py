"""Things that go wrong while an agent works: a worker dies, a provider misbehaves, a chat gets very long."""

import json

import httpx
import pytest
from conftest import World, settings
from fakes import says
from fastapi import FastAPI
from pydantic import SecretStr

from app.db import Db, make_engine
from app.domain import Msg
from app.models import router
from app.models.router import AllModelsFailed, ModelRouter
from app.models.types import ChatRequest
from app.queue import leases
from app.web.http import setup

ASK = ChatRequest(system="s", messages=[Msg(role="user", content="hi")])


def openai_says(text="fine", calls=None):
    return {"choices": [{"message": {"content": text, "tool_calls": calls or []}}], "usage": {"prompt_tokens": 5}}


def models(handler, monkeypatch, **keys):
    """The real router, talking to a pretend internet. Waiting is recorded, not done."""
    waits: list[float] = []

    async def no_wait(s: float) -> None:
        waits.append(s)

    monkeypatch.setattr(router, "pause", no_wait, raising=False)
    st = settings("worker", **{f"{k}_api_key": SecretStr("k") for k in keys})
    return ModelRouter(st, httpx.AsyncClient(transport=httpx.MockTransport(handler))), waits


# ------------------------------------------------------------------ AI providers


FREE = ["groq", "nvidia"]


@pytest.mark.parametrize("only", ["anthropic", "openai", "gemini", "xai", *FREE])
async def test_any_one_key_is_enough(only, monkeypatch):
    called = []

    def web(req):
        called.append(req.url.host)
        if "anthropic" in req.url.host:
            return httpx.Response(
                200, json={"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}
            )
        return httpx.Response(200, json=openai_says("ok"))

    r, _ = models(web, monkeypatch, **{only: 1})
    for task in ("main", "fast", "review"):
        assert (await r.complete(task, ASK)).text == "ok"
    assert len(called) == 3 and len(set(called)) == 1


async def test_no_key_says_what_to_do(monkeypatch):
    r, _ = models(lambda q: httpx.Response(500), monkeypatch)
    with pytest.raises(AllModelsFailed, match="no key"):
        await r.complete("main", ASK)


async def test_busy_provider_is_asked_again(monkeypatch):
    answers = [httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(503), None]

    def web(req):
        return answers.pop(0) or httpx.Response(200, json=openai_says())

    r, waits = models(web, monkeypatch, openai=1)
    assert (await r.complete("main", ASK)).text == "fine"
    assert waits[0] == 7 and len(waits) == 2  # it waits as long as it was told to


async def test_a_timeout_is_tried_again_and_a_wrong_key_is_not(monkeypatch):
    calls = []

    def slow(req):
        calls.append(1)
        raise httpx.ReadTimeout("slow", request=req)

    r, waits = models(slow, monkeypatch, openai=1)
    with pytest.raises(AllModelsFailed, match="ReadTimeout"):
        await r.complete("main", ASK)
    assert len(calls) == 3
    calls.clear()
    waits.clear()

    def refused(req):
        calls.append(1)
        return httpx.Response(401, json={"error": "bad key"})

    r, waits = models(refused, monkeypatch, openai=1)
    with pytest.raises(AllModelsFailed, match="401"):
        await r.complete("main", ASK)
    assert len(calls) == 1 and waits == []


NONSENSE = {
    "a web page": "<html>gateway</html>",
    "a list": [],
    "null": None,
    "no choices": {"choices": None},
    "a choice that is text": {"choices": ["hi"]},
    "a call without a function": {"choices": [{"message": {"tool_calls": [{"id": "1"}]}}]},
    "broken arguments": openai_says("", [{"id": "1", "function": {"name": "x", "arguments": "{oops"}}]),
    "usage as text": {**openai_says(), "usage": {"prompt_tokens": "many"}},
    "content as a number": openai_says(5),
}


@pytest.mark.parametrize("what", NONSENSE)
async def test_nonsense_from_one_provider_moves_on_to_the_next(what, monkeypatch):
    def web(req):
        if "openai" in req.url.host:
            body = NONSENSE[what]
            return httpx.Response(200, text=body) if isinstance(body, str) else httpx.Response(200, json=body)
        return httpx.Response(200, json=openai_says("from the second"))

    r, _ = models(web, monkeypatch, openai=1, gemini=1)
    out = await r.complete("main", ASK, {"main": "openai:gpt-6.2-sol, gemini:gemini-3.8-flash"})
    assert out.text == "from the second"


@pytest.mark.parametrize("body", [[], {"stop_reason": "tool_use", "content": [{"type": "tool_use"}]}, "<html>"])
async def test_nonsense_from_claude_moves_on(body, monkeypatch):
    def web(req):
        if "anthropic" in req.url.host:
            return httpx.Response(200, text=body) if isinstance(body, str) else httpx.Response(200, json=body)
        return httpx.Response(200, json=openai_says("from the second"))

    r, _ = models(web, monkeypatch, anthropic=1, openai=1)
    assert (await r.complete("main", ASK)).text == "from the second"


async def test_the_person_hears_that_no_key_is_set(world: World, monkeypatch):
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.worker.models, _ = models(lambda q: httpx.Response(500), monkeypatch)
    thread = await world.chat(owner, agent, "hello")
    [text] = await world.replies(owner, thread)
    assert "key" in text and ".env" in text


# ------------------------------------------------------------------ answers from the model that make no sense


async def test_an_empty_answer_is_not_silence(world: World):
    owner = await world.workspace()
    world.models.then(says(""))
    thread = await world.chat(owner, await world.agent(owner), "did you finish?")
    assert len(await world.replies(owner, thread)) == 1
    world.models.then(says("NO_REPLY"))  # a deliberate silence stays silent
    await world.chat(owner, {}, "thanks", thread)
    assert len(await world.replies(owner, thread)) == 1


@pytest.mark.parametrize(
    "name, args",
    [
        ("split_work", {"tasks": ["just text", 5]}),
        ("split_work", {"tasks": [{"task": {"deep": 1}}]}),
        ("remember", {"content": None}),
        ("x" * 300, {}),
        ("", {}),
        ("web_fetch", {"url": "http://\u0000"}),
        ("ask_agent", {"agent": "a\u0000b", "message": "\ud800"}),
    ],
)
async def test_odd_tool_calls_get_an_answer(world: World, name, args):
    owner = await world.workspace()
    world.models.then(says("", (name, args)), says("moved on"))
    thread = await world.chat(owner, await world.agent(owner), "go")
    assert await world.replies(owner, thread) == ["moved on"]


async def test_very_long_or_odd_call_ids(world: World):
    owner = await world.workspace()
    one, two = says("", ("search_memory", {"query": "x"})), says("", ("search_memory", {"query": "y"}))
    one.tool_calls[0].id, two.tool_calls[0].id = "functions.search:0 " + "z" * 400, ""
    world.models.then(one, two, says("ok"))
    thread = await world.chat(owner, await world.agent(owner), "go")
    assert await world.replies(owner, thread) == ["ok"]
    ids = [c.id for m in world.models.asked()[-1].messages for c in m.tool_calls]
    assert all(0 < len(i) <= 64 and i.replace("_", "").replace("-", "").isalnum() for i in ids)


async def test_text_the_database_cannot_store(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.razorpay.pages["https://odd.example/"] = "before\u0000after"
    world.models.then(says("", ("web_fetch", {"url": "https://odd.example/"})), says("done \u0000 \ud800!"))
    thread = await world.chat(owner, agent, "read this \u0000 page")
    [text] = await world.replies(owner, thread)
    assert text.startswith("done") and "\u0000" not in text
    assert "after" in world.models.asked()[-1].messages[-1].content


# ------------------------------------------------------------------ a worker dies at any moment


class Died(BaseException):
    """The process is gone: nothing after this line runs, not even clean-up."""


class Killer:
    """Lets `after` steps through, then kills the worker, just before or just after the step's effect."""

    def __init__(self, after: int, late: bool) -> None:
        self.left, self.late, self.dead = after, late, False

    def wrap(self, fn):
        async def step(*a, **kw):
            if self.dead:
                raise Died
            self.left -= 1
            hit = self.left == 0
            if hit and not self.late:
                self.dead = True
                raise Died
            out = await fn(*a, **kw)
            if hit:
                self.dead = True
                raise Died
            return out

        return step


async def back_to_life(w: World) -> None:
    await w.run_sql("UPDATE sessions SET lease_until = now() - interval '1 second' WHERE lease_token IS NOT NULL")
    await leases.recover(w.worker_db)
    await w.work()


async def with_deaths(w: World, monkeypatch, after: int, late: bool, go) -> bool:
    """Run `go` with a worker that dies at one step. Returns whether it got that far."""
    killer = Killer(after, late)
    from app.engine import engine

    monkeypatch.setattr(engine, "append", killer.wrap(engine.append))
    monkeypatch.setattr(w.worker.guard, "_post", killer.wrap(w.worker.guard._post))
    monkeypatch.setattr(w.models, "complete", killer.wrap(w.models.complete))
    real_release = leases.release

    async def release(*a):
        if not killer.dead:
            await real_release(*a)

    monkeypatch.setattr(leases, "release", release)
    try:
        await go()
    except Died:
        pass
    monkeypatch.undo()
    await back_to_life(w)
    return killer.dead


@pytest.mark.parametrize("late", [False, True])
async def test_a_payment_survives_a_death_at_every_step(world: World, monkeypatch, late):
    """Whatever the moment, the vendor is paid once and the person gets one report."""
    owner = await world.workspace()
    await world.money(owner, per=1000, daily=900_000, monthly=900_000)
    agent = await world.agent(owner)

    def model(req):
        last = req.messages[-1]
        if last.role == "tool":
            return says("Reported.")
        return says(
            "",
            (
                "pay_vendor",
                {"payee": "Paper Co", "amount": 500, "purpose": f"Bill {len(world.models.asked()):03}"},
            ),
        )

    world.models.script = [model]
    step, died = 1, True
    while died:
        before = len(world.razorpay.payouts)
        threads = []

        async def ask(threads=threads):
            threads.append(await world.chat(owner, agent, "pay the bill"))

        died = await with_deaths(world, monkeypatch, step, late, ask)
        [waiting] = await world.waiting(owner)
        assert len(world.razorpay.payouts) == before
        died = await with_deaths(world, monkeypatch, step, late, lambda a=waiting: world.answer(owner, a)) or died
        assert len(world.razorpay.payouts) == before + 1, f"step {step}"
        rows = await world.rows(
            "SELECT content FROM messages WHERE author_kind = 'agent' AND tenant_id = :t", t=owner.tenant_id
        )
        assert len(rows) == step, f"step {step}: {rows}"
        step += 1
    assert step > 5
    states = await world.rows("SELECT DISTINCT status FROM sessions WHERE tenant_id = :t", t=owner.tenant_id)
    assert [s["status"] for s in states] == ["idle"]


async def test_a_wake_lost_by_the_queue_is_made_up_for(world: World):
    """The queue drops a message after six failures, for example during a long database outage."""
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.models.then(says("late, but here"))
    t = (await world.api.post("/v1/threads", json={"agent_id": agent["id"]}, headers=owner.everyday())).json()[
        "id"
    ]
    await world.api.post(f"/v1/threads/{t}/messages", json={"text": "hi"}, headers=owner.everyday())
    await world.run_sql("DELETE FROM outbox")
    await leases.recover(world.worker_db)
    await world.work()
    assert await world.replies(owner, t) == []  # too early to call it lost
    await world.run_sql(
        "UPDATE sessions SET updated_at = now() - interval '20 minutes', woken_at = now() - interval '20 minutes' WHERE tenant_id = :t",
        t=owner.tenant_id,
    )
    await leases.recover(world.worker_db)
    await leases.recover(world.worker_db)
    await world.work()
    assert await world.replies(owner, t) == ["late, but here"]


async def test_a_helper_that_keeps_crashing_does_not_leave_the_others_waiting(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)

    def model(req):
        if "helper working for" in req.system:
            raise RuntimeError("boom") if "bad" in req.messages[0].content else StopIteration
        return (
            says("Both back.")
            if req.messages[-1].role == "tool"
            else says("", ("split_work", {"tasks": [{"task": "bad part"}, {"task": "bad too"}]}))
        )

    world.models.script = [model]
    thread = await world.chat(owner, agent, "do both")
    assert await world.replies(owner, thread) == ["Both back."]


async def test_a_conversation_that_crashed_goes_on_with_its_history(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.models.then(says("Your dog is called Biscuit."))
    thread = await world.chat(owner, agent, "my dog is Biscuit")
    world.models.script = [RuntimeError("a bug")] * 5
    await world.chat(owner, agent, "and now?", thread)
    assert "problem" in (await world.replies(owner, thread))[-1]  # said in the conversation, not only in the inbox
    world.models.script = [says("Still Biscuit.")]
    await world.chat(owner, agent, "name of my dog?", thread)
    assert (await world.replies(owner, thread))[-1] == "Still Biscuit."
    assert any("my dog is Biscuit" in m.content for m in world.models.asked()[-1].messages)


# ------------------------------------------------------------------ stopping


async def test_stopping_a_conversation_keeps_its_history_and_drops_its_questions(world: World):
    owner = await world.workspace()
    await world.money(owner)
    agent = await world.agent(owner)
    world.models.then(says("", ("pay_vendor", {"payee": "Paper Co", "amount": 500, "purpose": "Bill"})))
    thread = await world.chat(owner, agent, "pay invoice 42")
    [a] = await world.waiting(owner)
    r = await world.api.post(f"/v1/sessions/{a['session_id']}/cancel", headers=owner.everyday())
    assert r.status_code == 200
    await world.work()
    assert (await world.answer(owner, a)).status_code == 409  # a yes that comes too late pays nothing
    assert await world.waiting(owner) == [] and world.razorpay.payouts == {}
    world.models.script = [says("It was invoice 42.")]
    await world.chat(owner, agent, "which invoice was that?", thread)
    assert (await world.replies(owner, thread))[-1] == "It was invoice 42."
    asked = world.models.asked()[-1].messages
    assert any("invoice 42" in m.content for m in asked)
    calls = {c.id for m in asked for c in m.tool_calls}
    assert calls == {m.tool_call_id for m in asked if m.role == "tool"}  # providers refuse a call without a result


async def test_stopped_while_a_payment_is_being_made(world: World):
    """Stop is pressed after the yes and before the worker gets to it: nothing may be paid."""
    owner = await world.workspace()
    await world.money(owner)
    agent = await world.agent(owner)
    world.models.then(says("", ("pay_vendor", {"payee": "Paper Co", "amount": 500, "purpose": "Bill"})))
    await world.chat(owner, agent, "pay")
    [a] = await world.waiting(owner)
    r = await world.guard.post(
        f"/guard/approvals/{a['id']}",
        headers=owner.approvals(),
        json={"decision": "allow", "digest": a["digest"]},
    )
    assert r.status_code == 200
    await world.api.post(f"/v1/sessions/{a['session_id']}/cancel", headers=owner.everyday())
    await world.work()
    assert world.razorpay.payouts == {}


async def test_work_stops_when_its_person_is_removed(world: World):
    owner = await world.workspace()
    await world.money(owner)
    max_ = await world.add_member(owner)
    agent = await world.agent(owner)
    world.models.then(says("", ("pay_vendor", {"payee": "Paper Co", "amount": 500, "purpose": "Bill"})))
    await world.chat(max_, agent, "pay")
    [a] = await world.waiting(owner)
    assert (await world.guard.delete(f"/guard/members/{max_.id}", headers=owner.approvals())).status_code == 200
    asked = len(world.models.asked())
    await world.answer(owner, a)
    assert world.razorpay.payouts == {} and len(world.models.asked()) == asked
    assert await world.waiting(owner) == []


# ------------------------------------------------------------------ very long conversations


async def test_helpers_and_other_agents_do_not_run_out_in_a_long_conversation(world: World):
    """The limits are there to stop a runaway job, not to end a conversation that has lasted months."""
    owner = await world.workspace()
    agent = await world.agent(owner)
    await world.agent(owner, "Scout")

    def model(req):
        if "helper working for" in req.system or "You are Scout" in req.system:
            return says("part done")
        last = req.messages[-1]
        if last.role == "user" and last.content.endswith("split"):
            return says("", ("split_work", {"tasks": [{"task": "a"}, {"task": "b"}, {"task": "c"}]}))
        if last.role == "user" and last.content.endswith("ask"):
            return says("", *[("ask_agent", {"agent": "Scout", "message": f"q{i}"}) for i in range(4)])
        return says(last.content[:60])

    world.models.script = [model]
    thread = None
    for _ in range(4):
        thread = await world.chat(owner, agent, "split", thread)
        await world.run_sql("UPDATE sessions SET created_at = created_at - interval '1 day'")
        await world.chat(owner, agent, "ask", thread)
        await world.run_sql("UPDATE sessions SET created_at = created_at - interval '1 day'")
    results = [
        r["c"]
        for r in await world.rows(
            "SELECT payload->>'content' AS c FROM events WHERE type = 'tool_result' AND tenant_id = :t",
            t=owner.tenant_id,
        )
    ]
    assert not [c for c in results if "allowed" in c or "used up" in c]


async def test_background_tasks_cannot_breed_without_end(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.models.script = [
        lambda req: (
            says("ok")
            if req.messages[-1].role == "tool"
            else says("", ("start_task", {"title": "again", "goal": "start another one"}))
        )
    ]
    await world.chat(owner, agent, "go")
    n = (await world.rows("SELECT count(*) AS n FROM sessions WHERE tenant_id = :t", t=owner.tenant_id))[0]["n"]
    assert n <= 12


async def test_older_messages_can_still_be_read(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    thread = await world.chat(owner, agent, "first")
    await world.run_sql(
        "INSERT INTO messages (tenant_id, thread_id, author_kind, content, created_at) "
        "SELECT :t, CAST(:th AS uuid), 'agent', 'm' || g, now() + make_interval(secs => g) FROM generate_series(1, 450) g",
        t=owner.tenant_id,
        th=thread,
    )
    seen, before = [], None
    while True:
        r = await world.api.get(
            f"/v1/threads/{thread}/messages", params={"before": before} if before else {}, headers=owner.everyday()
        )
        page = r.json()["messages"]
        if not page:
            break
        seen, before = page + seen, page[0]["created_at"]
    assert seen[0]["content"] == "first" and len({m["id"] for m in seen}) == len(seen) == 452


async def test_summarising_works_with_only_one_model_configured(monkeypatch):
    """A person who sets only MODEL_MAIN, for a model on their own machine, still gets long conversations."""
    monkeypatch.setenv("MODEL_MAIN", "local:qwen3")
    monkeypatch.setenv("MODEL_FAST", "")
    from app.settings import Settings

    st = Settings(_env_file=None)
    seen = []

    def web(req):
        seen.append(json.loads(req.content)["model"])
        return httpx.Response(200, json=openai_says("short"))

    r = ModelRouter(st, httpx.AsyncClient(transport=httpx.MockTransport(web)))
    assert (await r.complete("fast", ASK)).text == "short" and seen == ["qwen3"]
    assert (await r.complete("review", ASK)).text == "short"


# ------------------------------------------------------------------ the first run


async def test_check_ai_says_which_models_work_and_what_is_wrong(monkeypatch):
    import httpx
    from conftest import settings

    from app.models.router import ModelRouter

    def answer(req: httpx.Request) -> httpx.Response:
        if "anthropic" in req.url.host:
            return httpx.Response(401, json={"error": {"message": "invalid x-api-key"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        st = settings("worker", anthropic_api_key="wrong", gemini_api_key="right")
        found = {name: (state, said) for name, state, said in await ModelRouter(st, http).check()}
        assert found["gemini:gemini-3.8-flash"][0] == "works"
        assert "did not use the tool" in found["gemini:gemini-3.8-flash"][1]
        assert (
            found["anthropic:claude-sonnet-5-6"][0] == "FAILS" and "401" in found["anthropic:claude-sonnet-5-6"][1]
        )
        assert not any(m.startswith("openai") for m in found)
        [(name, _, problem)] = await ModelRouter(settings("worker"), http).check()
        assert name == "no model" and ".env" in problem


def test_an_untouched_env_file_starts_with_any_one_key(monkeypatch):
    """What compose hands over when .env was only given one key: the rest is there, but empty."""
    from pathlib import Path

    from app.models.router import ModelRouter, parse_chain
    from app.settings import Settings

    example = Path(__file__).parents[2] / ".env.example"
    if not example.exists():
        pytest.skip("only the backend is here")
    lines = [x.split("=", 1) for x in example.read_text().splitlines() if x and x[0].isalpha()]
    for name, value in lines:
        monkeypatch.setenv(name, value.split("#")[0].strip())
    for provider in ("anthropic", "openai", "gemini", "xai", *FREE):
        monkeypatch.setenv(f"{provider.upper()}_API_KEY", "k")
        router = ModelRouter(Settings())
        for job in ("main", "fast", "review"):
            assert any(p == provider for p, _ in router._chain(job, None)), (provider, job)
        monkeypatch.setenv(f"{provider.upper()}_API_KEY", "")
    assert parse_chain(Settings().model_main)


# ------------------------------------------------------------------ an update under way


async def test_a_new_column_does_not_break_the_version_that_still_runs(world: World):
    """During an update the old version answers for some seconds on the new tables. Its connections have kept plans for the old ones."""
    db = Db(make_engine(settings("worker", db_pool_size=2)))
    app = FastAPI()
    setup(app)

    @app.get("/look")
    async def look() -> list[dict]:
        async with db.system() as tx:
            return await tx.all("SELECT * FROM changes_soon")

    await world.run_sql("CREATE TABLE changes_soon (a int)")
    await world.run_sql("GRANT SELECT ON changes_soon TO app_worker")
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://desk.test") as c:
            for _ in range(8):  # after five times a connection keeps the plan
                assert (await c.get("/look")).status_code == 200
            await world.run_sql("ALTER TABLE changes_soon ADD COLUMN b int")
            first = await c.get("/look")
            assert (first.status_code, first.headers["retry-after"]) == (503, "1")
            for _ in range(8):
                assert (await c.get("/look")).status_code == 200
    finally:
        await world.run_sql("DROP TABLE changes_soon")
        await db.close()
