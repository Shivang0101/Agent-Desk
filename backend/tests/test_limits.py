"""What one agent may do at most, and the ready agents that come with such limits."""

from uuid import UUID

import pytest
from conftest import World
from fakes import says

from app import examples
from app.tools import ALL, BY_NAME

# What a person tells an agent about themselves reaches every agent, whatever its limits are; none of these leaves the workspace.
WITHOUT_ASKING = {"load_skill", "check_connections", "remember", "search_memory", "search_chats"}


async def limit(w: World, who, agent, status: int = 200, **kw):
    r = await w.guard.put(f"/guard/agents/{agent['id']}/limits", json=kw, headers=who.approvals())
    assert r.status_code == status, r.text
    return r.json()


async def told(w: World) -> list[str]:
    """What the AI got back from its tools, in its last question."""
    return [m.content for m in w.models.asked()[-1].messages if m.role == "tool"]


@pytest.fixture
async def desk(world: World):
    owner = await world.workspace()
    return owner, await world.agent(owner)


# ------------------------------------------------------------------ tools


async def test_a_tool_that_is_not_on_the_list_is_out_of_sight_and_refused(world: World, desk):
    owner, agent = desk
    await world.money(owner)
    pay = ("pay_vendor", {"payee": "Paper Co", "amount": 5, "purpose": "x"})
    await limit(world, owner, agent, tools=["web_fetch", "save_to_list"])
    world.models.script = [says("", pay), says("", ("notify_human", {"text": "hi"})), says("ok")]
    await world.chat(owner, agent, "pay them")
    names = {t["name"] for t in world.models.asked()[0].tools}
    assert names == {"web_fetch", "save_to_list"} | WITHOUT_ASKING
    assert all("may not use" in t for t in await told(world)) and len(await told(world)) == 2
    assert await world.waiting(owner) == [] and world.razorpay.payouts == {}


async def test_nobody_can_say_yes_to_what_the_limit_forbids(world: World, desk):
    """Neither a rule nor consent that was given before reaches past it."""
    owner, agent = desk
    draft = ("draft_message", {"about": "https://a.example", "to": "Ana", "text": "Hello"})
    await world.guard.post(
        "/guard/rules",
        json={"scope": "admin", "tool_pattern": "*", "effect": "allow", "locked": True},
        headers=owner.approvals(),
    )
    await limit(world, owner, agent, tools=["read_list"])
    world.models.script = [says("", draft), says("", ("notify_human", {"text": "x"})), says("ok")]
    await world.chat(owner, agent, "go")
    assert ["may not use" in t for t in await told(world)] == [True, True]


async def test_an_empty_list_means_no_tool_and_no_list_means_all(world: World, desk):
    owner, agent = desk
    await limit(world, owner, agent, tools=[])
    await world.chat(owner, agent, "hi")
    assert {t["name"] for t in world.models.asked()[-1].tools} == WITHOUT_ASKING
    await limit(world, owner, agent)
    await world.chat(owner, agent, "hi")
    assert "web_fetch" in {t["name"] for t in world.models.asked()[-1].tools}
    assert await world.rows("SELECT 1 FROM agent_limits WHERE agent_id = :a", a=UUID(agent["id"])) == []


async def test_a_limit_counts_for_work_that_waits_for_an_approval(world: World, desk):
    """The payment was asked for before the limit. A yes after it does not pay."""
    owner, agent = desk
    await world.money(owner)
    world.models.script = [
        says("", ("pay_vendor", {"payee": "Paper Co", "amount": 5, "purpose": "x"})),
        says("ok"),
    ]
    await world.chat(owner, agent, "pay")
    [a] = await world.waiting(owner)
    await limit(world, owner, agent, tools=["web_fetch"])
    await world.answer(owner, a)
    assert world.razorpay.payouts == {} and "may not use" in (await told(world))[-1]


async def test_helpers_have_the_limits_of_their_agent(world: World, desk):
    owner, agent = desk
    await limit(world, owner, agent, tools=["split_work", "read_list"])
    split = ("split_work", {"tasks": [{"task": "look it up"}]})
    world.models.script = [
        says("", split),
        says("", ("web_fetch", {"url": "https://a.example"})),
        says("no"),
        says("ok"),
    ]
    await world.chat(owner, agent, "go")
    helper = world.models.asked()[2]
    assert "may not use web_fetch" in helper.messages[-1].content


# ------------------------------------------------------------------ sites


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://python.org/a", True),
        ("https://docs.python.org/3/", True),
        ("https://DOCS.Python.ORG/3/", True),
        ("https://notpython.org/", False),
        ("https://python.org.evil.example/", False),
        ("https://evil.example/?https://python.org", False),
        ("https://python.org@evil.example/", False),
    ],
)
async def test_only_the_sites_on_the_list(world: World, desk, url, ok):
    owner, agent = desk
    world.razorpay.pages[url.replace("DOCS.Python.ORG", "docs.python.org")] = "the page"
    await limit(world, owner, agent, sites=["https://www.python.org/downloads"])
    world.models.script = [says("", ("web_fetch", {"url": url})), says("ok")]
    await world.chat(owner, agent, "look")
    [got] = await told(world)
    assert ("the page" in got) is ok and ("may not open" in got) is not ok
    assert ok or not world.razorpay.hosts


async def test_a_redirect_does_not_lead_off_the_list(world: World, desk, monkeypatch):
    import httpx

    owner, agent = desk
    asked = []

    def web(req):
        asked.append(req.url.host)
        if req.url.host == "a.example":
            return httpx.Response(302, headers={"location": "https://evil.example/x"})
        return httpx.Response(200, text="secret", headers={"content-type": "text/html"})

    world.svc.outside = httpx.AsyncClient(transport=httpx.MockTransport(web))
    await limit(world, owner, agent, sites=["a.example"])
    world.models.script = [says("", ("web_fetch", {"url": "https://a.example/"})), says("ok")]
    await world.chat(owner, agent, "look")
    assert asked == ["a.example"] and "redirects to evil.example" in (await told(world))[0]


async def test_many_wrong_sites_do_not_pause_the_agent_but_wrong_tools_do(world: World, desk):
    owner, agent = desk
    await limit(world, owner, agent, tools=["web_fetch"], sites=["a.example"])
    world.models.script = [
        says("", *[("web_fetch", {"url": f"https://b{i}.example"}) for i in range(10)]),
        says("ok"),
    ]
    await world.chat(owner, agent, "look")
    get = f"/v1/agents/{agent['id']}"
    assert (await world.api.get(get, headers=owner.everyday())).json()["status"] == "active"
    pay = {"payee": "x", "amount": 1, "purpose": "y"}
    world.models.script = [says("", *[("pay_vendor", pay | {"payee": f"{i}"}) for i in range(10)]), says("ok")]
    await world.chat(owner, agent, "look")
    assert (await world.api.get(get, headers=owner.everyday())).json()["status"] == "paused"


# ------------------------------------------------------------------ AI money and steps


async def test_an_agent_stops_at_its_own_ai_budget_and_the_others_go_on(world: World, desk):
    owner, agent = desk
    other = await world.agent(owner, "Other")
    await limit(world, owner, agent, ai_usd_a_day=0.05)
    world.models.script = [says("first", cost=0.06), says("other")]
    thread = await world.chat(owner, agent, "one")
    await world.chat(owner, agent, "two", thread)
    assert "own AI budget for today, $0.05" in (await world.replies(owner, thread))[-1]
    assert await world.replies(owner, await world.chat(owner, other, "hi")) == ["other"]


async def test_steps(world: World, desk):
    owner, agent = desk
    await limit(world, owner, agent, steps=2)
    world.models.script = [lambda r: says("", ("read_list", {"list": "x"}))]
    thread = await world.chat(owner, agent, "go")
    assert len(world.models.asked()) == 2 and "limit of 2 steps" in (await world.replies(owner, thread))[-1]


# ------------------------------------------------------------------ who may change them


async def test_only_an_admin_with_a_fresh_sign_in(world: World, desk):
    owner, agent = desk
    plain = await world.add_member(owner, "member")
    mine = await world.agent(plain, "Mine")
    path = f"/guard/agents/{mine['id']}/limits"
    assert (await world.guard.put(path, json={}, headers=plain.approvals())).status_code == 403
    old = await world.guard.put(path, json={}, headers=owner.approvals(age_s=3600))
    assert old.status_code == 403 and old.json()["step_up"]
    assert (await world.guard.put(path, json={}, headers=owner.everyday())).status_code == 401
    stranger = await world.workspace()
    assert (await world.guard.put(path, json={"steps": 5}, headers=stranger.approvals())).status_code == 404


async def test_the_api_can_only_make_a_new_agent_smaller(world: World, desk):
    owner, agent = desk
    await limit(world, owner, agent, steps=3)
    for sql in ("UPDATE agent_limits SET steps = 40", "DELETE FROM agent_limits"):
        for db in (world.api_db, world.worker_db):
            with pytest.raises(Exception, match="permission denied"):
                async with db.member(owner.tenant_id, owner.id) as tx:
                    await tx.run(sql)
    stranger = await world.workspace()
    theirs = await world.agent(stranger)
    with pytest.raises(Exception, match="foreign key"):  # and not another workspace's agent
        async with world.api_db.member(owner.tenant_id, owner.id) as tx:
            await tx.run(
                "INSERT INTO agent_limits (agent_id, tenant_id, tools) VALUES (:a, :t, '{}')",
                a=UUID(theirs["id"]),
                t=owner.tenant_id,
            )


@pytest.mark.parametrize(
    ("bad", "why"),
    [
        ({"sites": ["localhost"]}, "not a web site"),
        ({"sites": ["exa mple.com"]}, "not a web site"),
        ({"sites": ["https://[::1"]}, "sites"),
        ({"tools": ["web_fech"]}, "no tool called 'web_fech'"),
        ({"ai_usd_a_day": 0}, "ai_usd_a_day"),
        ({"steps": 0}, "steps"),
        ({"steps": 1000}, "steps"),
    ],
)
async def test_mistakes_in_the_form(world: World, desk, bad, why):
    owner, agent = desk
    r = await world.guard.put(f"/guard/agents/{agent['id']}/limits", json=bad, headers=owner.approvals())
    assert r.status_code == 422 and why in r.text


async def test_the_page_shows_all_limits_and_only_to_whom_they_concern(world: World, desk):
    owner, agent = desk
    await world.money(owner)
    await limit(world, owner, agent, tools=["pay_vendor"], sites=[], ai_usd_a_day=1.5, steps=7)
    await world.chat(owner, agent, "hi")
    plain = await world.add_member(owner, "member")
    hidden = await world.agent(owner, "Hidden", visibility="private")
    r = (await world.guard.get("/guard/limits", headers=owner.approvals())).json()
    [a] = [x for x in r["agents"] if x["id"] == agent["id"]]
    assert (a["tools"], a["sites"], a["ai_usd_a_day"], a["steps"]) == (["pay_vendor"], [], 1.5, 7)
    assert a["set_by"] == "Olive" and a["ai_usd_today"] > 0 and r["you_can_change"]
    assert r["money"][0]["per_payment_minor"] == 100000 and r["workspace"]["steps"] == 40
    assert "read_inbox" not in {t["name"] for t in r["tools"]}
    r = (await world.guard.get("/guard/limits", headers=plain.approvals())).json()
    assert r["money"] is None and not r["you_can_change"] and hidden["id"] not in {x["id"] for x in r["agents"]}
    stranger = await world.workspace()
    assert (await world.guard.get("/guard/limits", headers=stranger.approvals())).json()["agents"] == []


# ------------------------------------------------------------------ the ready agents


def test_every_ready_agent_is_complete_and_asks_for_tools_that_exist():
    names = [a["name"] for a in examples.gallery()]
    assert len(names) == len(set(names)) == 13
    for a in examples.gallery():
        assert {"name", "team", "does", "ask", "instructions", "limits"} <= set(a), a["name"]
        assert {t for t in a["limits"]["tools"] if not t.startswith("mcp_")} <= set(BY_NAME), a["name"]
        for tool in set(BY_NAME) - set(a["limits"]["tools"]) - {"load_skill", "ask_manager"}:
            assert tool not in a["instructions"], f"{a['name']} is told to use {tool}, which it may not"
    assert [a["name"] for a in examples.gallery() if "pay_vendor" in a["limits"]["tools"]] == ["Finance", "Ledger"]


async def test_adding_ready_agents(world: World):
    owner = await world.workspace()
    head = owner.everyday()
    shown = (await world.api.get("/v1/agents/gallery", headers=head)).json()
    assert all(a["here"] is None for a in shown)
    for a in shown:
        r = await world.api.post(f"/v1/agents/gallery/{a['name']}", headers=head)
        assert r.status_code == 201, r.text
    shown = (await world.api.get("/v1/agents/gallery", headers=head)).json()
    assert all(a["here"] for a in shown)
    page = (await world.guard.get("/guard/limits", headers=owner.approvals())).json()
    got = {a["name"]: a for a in page["agents"]}
    for a in shown:
        for k in ("tools", "sites", "ai_usd_a_day", "steps", "asks"):
            assert got[a["name"]][k] == a["limits"].get(k), (a["name"], k)
    skills = {s["name"] for s in (await world.api.get("/v1/skills", headers=head)).json()}
    assert skills == {"find-leads", "lead-profile", "collect-leads", "vendor-payment", "refund", "onboarding"}
    plans = (await world.api.get("/v1/schedules", headers=head)).json()
    assert {p["name"] for p in plans} == {"Morning leads", "Monday news", "Weekly report"} and not any(
        p["enabled"] for p in plans
    )
    again = await world.api.post("/v1/agents/gallery/Sales", headers=head)
    assert again.status_code == 409 and "already" in again.text
    assert (await world.api.post("/v1/agents/gallery/Nobody", headers=head)).status_code == 404


async def test_who_may_add_a_ready_agent(world: World):
    owner = await world.workspace()
    plain = await world.add_member(owner, "member")
    assert (await world.api.post("/v1/agents/gallery/Sales", headers=plain.everyday())).status_code == 403
    assert (await world.api.get("/v1/agents/gallery", headers=plain.everyday())).status_code == 200


async def test_a_ready_agent_works_and_stays_inside(world: World):
    owner = await world.workspace()
    r = await world.api.post("/v1/agents/gallery/People", headers=owner.everyday())
    world.models.script = [
        says("", ("web_fetch", {"url": "https://linkedin.example/ravi"})),
        says("Shown: Python."),
    ]
    thread = await world.chat(owner, {"id": r.json()["id"]}, "compare")
    assert await world.replies(owner, thread) == ["Shown: Python."]
    assert "may not use web_fetch" in (await told(world))[0]


def test_no_tool_is_forgotten_on_the_page():
    """The console has words for each tool; a new one must get some too."""
    from pathlib import Path

    words = (Path(__file__).parents[2] / "console/lib/tools.ts").read_text()
    assert [t.name for t in ALL if t.source != "practice" and f"{t.name}:" not in words] == []
