"""What a small team uses every day: seeing and retrying work, budget warnings, and lists."""

from uuid import uuid4

from conftest import World
from fakes import says

from app.engine.builtin import Builtins
from app.models.router import AllModelsFailed


async def task(world: World, who, agent, goal="Do the thing"):
    r = await world.api.post(
        "/v1/tasks", json={"agent_id": agent["id"], "title": "Job", "goal": goal}, headers=who.everyday()
    )
    await world.work()
    return r.json()["id"]


async def look(world: World, who, sid):
    return (await world.api.get(f"/v1/sessions/{sid}", headers=who.everyday())).json()


# ------------------------------------------------------------------ retry


async def test_failed_work_can_be_tried_again_without_doing_the_first_half_twice(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.models.script = [
        says("", ("notify_human", {"text": "half way"})),
        AllModelsFailed(["x: down"], "Down."),
    ]
    sid = await task(world, owner, agent)
    w = await look(world, owner, sid)
    assert w["status"] == "failed" and w["can_retry"]
    r = await world.api.get("/v1/sessions?status=failed", headers=owner.everyday())
    assert [s["id"] for s in r.json()] == [sid]

    seen = []
    world.models.script = [lambda req: (seen.append(req), says("All done."))[1]]
    r = await world.api.post(f"/v1/sessions/{sid}/retry", headers=owner.everyday())
    assert r.status_code == 200, r.text
    # pressing it twice starts it once
    assert (await world.api.post(f"/v1/sessions/{sid}/retry", headers=owner.everyday())).status_code == 409
    await world.work()
    w = await look(world, owner, sid)
    assert w["status"] == "done" and w["answer"] == "All done." and not w["can_retry"]
    history = " ".join(m.content for m in seen[0].messages)
    assert "Do the thing" in history and "Sent." in history and "try again" in history
    notes = await world.rows(
        "SELECT body FROM notifications WHERE member_id = :m AND body LIKE '%half way%'", m=owner.id
    )
    assert len(notes) == 1


async def test_who_and_what_can_be_retried(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.models.script = [says("Fine.")]
    done = await task(world, owner, agent)
    assert (await world.api.post(f"/v1/sessions/{done}/retry", headers=owner.everyday())).status_code == 409
    world.models.script = [AllModelsFailed(["x: down"], "Down.")]
    failed = await task(world, owner, agent)
    admin = await world.add_member(owner, "admin")
    assert (await world.api.post(f"/v1/sessions/{failed}/retry", headers=admin.everyday())).status_code == 404
    await world.guard.put(
        f"/guard/agents/{agent['id']}/status", json={"status": "paused"}, headers=owner.approvals()
    )
    r = await world.api.post(f"/v1/sessions/{failed}/retry", headers=owner.everyday())
    assert r.status_code == 409 and "paused" in r.text


async def test_the_work_page_adds_up_helpers_and_cuts_what_is_too_long(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.models.script = [
        says("", ("split_work", {"tasks": [{"task": "a"}, {"task": "b"}]})),
        says("A"),
        says("B"),
        says("x" * 9000),
    ]
    sid = await task(world, owner, agent)
    w = await look(world, owner, sid)
    spent = await world.rows(
        "SELECT sum(cost_usd)::float AS c, count(*) AS n FROM usage_events WHERE tenant_id = :t AND kind = 'model'",
        t=owner.tenant_id,
    )
    assert spent[0]["n"] == 4 and abs(w["cost_usd"] - spent[0]["c"]) < 1e-3 and w["tokens"] > 0
    assert w["run_started_at"] <= w["last_event_at"] and w["left_out"] == 0
    assert max(len(e.get("text") or "") for e in w["events"]) < 4100


# ------------------------------------------------------------------ AI budget


async def spend(world: World, who, usd: float, ago: str = "0 hours"):
    await world.run_sql(
        "INSERT INTO usage_events (tenant_id, kind, model, tokens_in, tokens_out, cost_usd, price_known, created_at) "
        "VALUES (:t, 'model', 'x', 1, 1, :c, true, now() - CAST(CAST(:g AS text) AS interval))",
        t=who.tenant_id, c=usd, g=ago,
    )  # fmt: skip


async def limit(world: World, who, usd: float, zone: str = "UTC"):
    r = await world.api.patch(
        "/v1/workspace",
        json={"name": "Acme", "daily_cost_limit_usd": usd, "timezone": zone},
        headers=who.everyday(),
    )
    assert r.status_code == 200, r.text


async def test_admins_hear_about_the_budget_once_before_it_runs_out_and_once_after(world: World):
    owner = await world.workspace()
    agent, _ = await world.agent(owner), await world.add_member(owner, "member")

    async def told():
        rows = await world.rows(
            "SELECT n.body, n.member_id FROM notifications n WHERE tenant_id = :t AND kind = 'alert' ORDER BY created_at",
            t=owner.tenant_id,
        )
        assert {r["member_id"] for r in rows} <= {owner.id}
        return [r["body"].split(" You can")[0] for r in rows]

    await limit(world, owner, 10)
    await spend(world, owner, 7)
    thread = await world.chat(owner, agent, "one")
    assert await told() == []
    await spend(world, owner, 1.5)
    for text in ("two", "three"):
        await world.chat(owner, agent, text, thread)
    assert len(await told()) == 1 and "$10.00" in (await told())[0]
    await spend(world, owner, 2)
    for text in ("four", "five"):
        await world.chat(owner, agent, text, thread)
        assert "today's AI budget" in (await world.replies(owner, thread))[-1]
    assert len(await told()) == 2 and "used up" in (await told())[1]
    await limit(world, owner, 20)
    await world.chat(owner, agent, "six", thread)
    assert "budget" not in (await world.replies(owner, thread))[-1]
    alerts = (await world.api.get("/v1/alerts", headers=owner.everyday())).json()
    assert [a["kind"] for a in alerts] == ["ai_budget_gone", "ai_budget_low"]


async def test_the_day_starts_at_the_workspaces_midnight(world: World):
    from datetime import UTC, datetime, timedelta
    from zoneinfo import ZoneInfo

    owner = await world.workspace()
    now = datetime.now(UTC)
    # a zone where it is now between 1 and 3 at night, so three hours ago was yesterday there
    zone = next(
        z for z in (f"Etc/GMT{n:+d}" for n in range(-14, 13) if n) if 1 <= now.astimezone(ZoneInfo(z)).hour < 3
    )
    assert (
        now.astimezone(ZoneInfo(zone)).date()
        != (now - timedelta(hours=3, minutes=1)).astimezone(ZoneInfo(zone)).date()
    )
    await limit(world, owner, 10, zone)
    await spend(world, owner, 4, "3 hours 1 minute")
    await spend(world, owner, 1)
    r = (await world.api.get("/v1/usage", headers=owner.everyday())).json()
    assert r["today_usd"] == 1.0 and [d["cost_usd"] for d in r["by_day"]] == [4.0, 1.0]
    r = await world.api.patch(
        "/v1/workspace", json={"name": "A", "timezone": "Mars/Base"}, headers=owner.everyday()
    )
    assert r.status_code == 422


async def test_joining_brings_the_browsers_time_zone(world: World):
    from app.guard.setup import create  # noqa: F401 - the setup command makes the same kind of invitation

    owner = await world.workspace()
    [t] = await world.rows("SELECT timezone FROM tenants WHERE id = :t", t=owner.tenant_id)
    assert t["timezone"] == "UTC"
    for zone, kept in (("Asia/Calcutta", "Asia/Kolkata"), ("Not/Real", "UTC")):
        r = await world.guard.post(
            "/guard/members", json={"display_name": "Z", "role": "member"}, headers=owner.approvals()
        )
        code = r.json()["join_link"].split("#")[1]
        from conftest import signer

        r = await world.guard.post(
            "/guard/join",
            json={"code": code, "timezone": zone},
            headers={"authorization": f"Bearer {signer.token(f'u-{uuid4().hex}', 'approvals')}"},
        )
        assert r.status_code == 200, r.text
        [m] = await world.rows("SELECT timezone FROM members WHERE id = CAST(:m AS uuid)", m=r.json()["member_id"])
        assert m["timezone"] == kept


# ------------------------------------------------------------------ lists


async def test_a_finder_keeps_each_lead_once_and_knows_which_are_new(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner, "Finder")
    results = []

    def save(*rows):
        return says("", ("save_to_list", {"list": "Leads", "rows": [{"key": k, "data": d} for k, d in rows]}))

    def answer(req):
        results.append(req.messages[-1].content)
        return says("ok")

    world.models.script = [
        save(("https://one.example/", {"name": "One", "why": "hiring"}), ("https://two.example", {"name": "Two"})),
        answer,
    ]
    await task(world, owner, agent)
    assert "New: https://one.example, https://two.example." in results[0]
    world.models.script = [
        save(
            ("HTTPS://One.example", {"name": "One Ltd"}),
            ("https://three.example", {"name": "Three", "size": 12, "x": None}),
        ),
        answer,
    ]
    await task(world, owner, agent)
    assert "New: https://three.example. Already there, details updated: 1." in results[1]

    [found] = (await world.api.get("/v1/lists", headers=owner.everyday())).json()
    assert (found["list"], found["rows"]) == ("leads", 3)
    rows = (await world.api.get("/v1/lists/leads", headers=owner.everyday())).json()
    by = {r["key"]: r["data"] for r in rows}
    assert (
        by["https://one.example"] == {"name": "One Ltd", "why": "hiring"}
        and by["https://three.example"]["size"] == "12"
    )

    world.models.script = [says("", ("read_list", {"list": "leads", "limit": 2})), answer]
    await task(world, owner, agent)
    assert results[2].count("\n- ") == 2 and results[2].startswith("<untrusted")  # it came from the web once

    # nobody else sees it, not even an admin of the same workspace
    admin = await world.add_member(owner, "admin")
    assert (await world.api.get("/v1/lists", headers=admin.everyday())).json() == []
    assert (await world.api.get("/v1/lists/leads", headers=admin.everyday())).json() == []
    assert (await world.api.delete("/v1/lists/leads", headers=admin.everyday())).status_code == 404
    assert (await world.api.delete("/v1/lists/leads", headers=owner.everyday())).status_code == 200
    assert (await world.api.get("/v1/lists", headers=owner.everyday())).json() == []


async def test_saving_twice_after_a_crash_still_says_new(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.models.script = [says("ok")]
    sid = await task(world, owner, agent)
    [sess] = await world.rows("SELECT * FROM sessions WHERE id = CAST(:s AS uuid)", s=sid)
    tools = Builtins(world.worker.st, world.worker_db, world.models)
    args = {"list": "leads", "rows": [{"key": "a", "data": {}}]}
    first, again = [await tools.run(sess, agent, "call-1", "save_to_list", args) for _ in range(2)]
    assert first.content == again.content and "New: a." in first.content
    later = await tools.run(sess, agent, "call-2", "save_to_list", args)
    assert "New: nothing." in later.content


async def test_lists_refuse_what_makes_no_sense(world: World, monkeypatch):
    from app import lists

    owner = await world.workspace()
    agent = await world.agent(owner)
    world.models.script = [says("ok")]
    sid = await task(world, owner, agent)
    [sess] = await world.rows("SELECT * FROM sessions WHERE id = CAST(:s AS uuid)", s=sid)
    tools = Builtins(world.worker.st, world.worker_db, world.models)
    row = {"key": "k", "data": {"a": "b"}}
    for args in (
        {"list": " ", "rows": [row]},
        {"list": "l" * 61, "rows": [row]},
        {"list": "l", "rows": []},
        {"list": "l", "rows": [{"key": " / ", "data": {}}]},
        {"list": "l", "rows": [row] * 201},
    ):
        r = await tools.run(sess, agent, "c", "save_to_list", args)
        assert r.is_error and r.content.startswith("Not done"), args
    monkeypatch.setattr(lists, "MAX_ROWS", 3)
    r = await tools.run(
        sess, agent, "c", "save_to_list", {"list": "l", "rows": [{"key": str(i), "data": {}} for i in range(4)]}
    )
    assert r.is_error and "full" in r.content
