"""Things people do every day: putting a payment setup right, changing a schedule, reading what went wrong."""

from uuid import UUID

import httpx
import pytest
from conftest import World, signer
from fakes import says
from pydantic import SecretStr

BILL = {"payee": "Paper Co", "amount": 500, "purpose": "Invoice 42"}


async def ask(w: World, owner, agent, **args) -> str:
    """The agent asks to pay. Returns what it was told."""
    w.models.script = [says("", ("pay_vendor", BILL | args)), says("Reported.")]
    await w.chat(owner, agent, "pay it")
    said = [m.content for m in w.models.asked()[-1].messages if m.role == "tool"]
    return said[-1] if said else ""


@pytest.fixture
async def shop(world: World):
    owner = await world.workspace()
    await world.money(owner, per=1000, daily=5000, monthly=9000)
    return owner, await world.agent(owner)


async def payments(w: World, owner) -> dict:
    return (await w.guard.get("/guard/payments", headers=owner.approvals())).json()


# ------------------------------------------------------------------ one bill in pieces


async def test_a_bill_cannot_be_paid_in_pieces(world: World, shop):
    owner, agent = shop
    await ask(world, owner, agent, amount=900, purpose="Invoice INV-204, part 1 of 2")
    [first] = await world.waiting(owner)
    assert first["warning"] is None
    said = await ask(world, owner, agent, amount=900, purpose="rest of inv-204")  # while the first still waits
    assert "may not be split" in said and "₹1,800.00" in said and len(await world.waiting(owner)) == 1
    await world.answer(owner, first)
    said = await ask(world, owner, agent, amount=101, purpose="INV 204 balance")  # and after it was paid
    assert "may not be split" in said and len(world.razorpay.payouts) == 1


async def test_two_bills_on_one_day_are_fine_but_the_approver_is_told(world: World, shop):
    owner, agent = shop
    for number, amount in ((42, 600), (43, 700)):
        await ask(world, owner, agent, amount=amount, purpose=f"Invoice {number}")
        [a] = await world.waiting(owner)
        told = "₹1,300.00 within a day, in 2 payments" in (a["warning"] or "")
        assert told == (number == 43), a["warning"]
        assert (await world.answer(owner, a)).status_code == 200
    assert len(world.razorpay.payouts) == 2


async def test_a_refused_piece_does_not_count(world: World, shop):
    owner, agent = shop
    await ask(world, owner, agent, amount=900)
    await world.answer(owner, (await world.waiting(owner))[0], "deny")
    await ask(world, owner, agent, amount=950)
    assert len(await world.waiting(owner)) == 1


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ("Invoice 42", "invoice 42 again", True),
        ("Invoice 42", "Invoice 43", False),
        ("part 1", "part 2", True),
        ("Shelves, first half", "shelves second half", True),
        ("Shelves", "Paper", False),
        ("Invoice 42", "Paper", False),
        ("", "", True),
        ("बिल", "बिल", True),
    ],
)
def test_what_is_the_same_bill(one, other, same):
    from app.guard.payments import same_bill

    assert same_bill(one, other) == same == same_bill(other, one)


# ------------------------------------------------------------------ putting the payment setup right


async def test_a_removed_payee_cannot_be_paid_and_its_name_is_free(world: World, shop):
    owner, agent = shop
    await ask(world, owner, agent)
    [waiting] = await world.waiting(owner)
    [payee] = (await payments(world, owner))["payees"]
    url = f"/guard/payments/payees/{payee['id']}"
    assert (await world.guard.delete(url, headers=owner.approvals(1000))).json()["step_up"]
    assert (await world.guard.delete(url, headers=owner.approvals())).status_code == 200
    assert (await world.guard.delete(url, headers=owner.approvals())).status_code == 404
    await world.answer(owner, waiting)  # a yes to what was asked before
    assert world.razorpay.payouts == {} and (await payments(world, owner))["payees"] == []
    assert "not a saved payee" in await ask(world, owner, agent)
    again = {"account_id": payee["account_id"], "name": "paper co", "fund_account_id": "fa_other"}
    r = await world.guard.post("/guard/payments/payees", json=again, headers=owner.approvals())
    assert r.status_code == 201
    # The database keeps to it as well: a version from before this column would still see the old payee.
    [a] = await world.rows("SELECT * FROM approvals WHERE tenant_id = :t LIMIT 1", t=owner.tenant_id)
    with pytest.raises(Exception, match="this payee was removed"):
        await world.run_sql(
            "INSERT INTO payouts (tenant_id, session_id, call_id, approval_id, account_id, payee_id, amount_minor, currency, purpose, request) "
            "VALUES (:t, :s, 'x', :a, CAST(:ac AS uuid), CAST(:p AS uuid), 1, 'INR', 'x', '{}')",
            t=owner.tenant_id, s=a["session_id"], a=a["id"], ac=payee["account_id"], p=payee["id"],
        )  # fmt: skip


async def test_an_account_can_be_turned_on_again_and_a_limit_removed(world: World, shop):
    owner, agent = shop
    d = await payments(world, owner)
    account = next(a["id"] for a in d["accounts"] if a["kind"] == "razorpayx")
    post = lambda what: world.guard.post(  # noqa: E731
        f"/guard/payments/accounts/{account}/{what}", headers=owner.approvals()
    )
    assert (await post("disable")).status_code == 200
    payee = {"account_id": account, "name": "New", "fund_account_id": "fa_new"}
    r = await world.guard.post("/guard/payments/payees", json=payee, headers=owner.approvals())
    assert r.status_code == 404  # not behind an account that is off
    assert "not available" in await ask(world, owner, agent)
    assert (await post("enable")).status_code == 200
    await ask(world, owner, agent)
    assert len(await world.waiting(owner)) == 1
    [limit] = d["limits"]
    r = await world.guard.delete(f"/guard/payments/limits/{limit['id']}", headers=owner.approvals())
    assert r.status_code == 200
    assert "no workspace payment limit" in await ask(world, owner, agent, amount=1, purpose="Invoice 43")


# ------------------------------------------------------------------ schedules


async def schedule(w: World, owner, agent, **kw) -> dict:
    body = {"agent_id": agent["id"], "name": "Morning", "cron": "0 9 * * *", "prompt": "Say hi"} | kw
    r = await w.api.post("/v1/schedules", json=body, headers=owner.everyday())
    assert r.status_code == 201, r.text
    return r.json()


async def test_a_schedule_can_be_changed_and_run_at_once(world: World):
    owner = await world.workspace()
    agent, other = await world.agent(owner), await world.agent(owner, "Other")
    s = await schedule(world, owner, agent, enabled=False)
    new = {
        "agent_id": other["id"],
        "name": "Evening",
        "cron": "30 18 * * 1-5",
        "timezone": "Asia/Kolkata",
        "prompt": "Bye",
        "enabled": False,
    }
    url = f"/v1/schedules/{s['id']}"
    assert (await world.api.put(url, json=new, headers=owner.everyday())).status_code == 200
    [now] = (await world.api.get("/v1/schedules", headers=owner.everyday())).json()
    assert {k: now[k] for k in new} == new and now["next_run_at"][11:16] == "13:00"
    assert (
        await world.api.put(url, json=new | {"cron": "* * * * *"}, headers=owner.everyday())
    ).status_code == 422
    world.models.then(says("Bye then."))
    key = owner.everyday() | {"idempotency-key": "press-1-of-this-test"}
    one, two = [await world.api.post(f"{url}/run", headers=key) for _ in range(2)]
    assert one.status_code == 201 and one.json() == two.json()  # a double press runs once
    await world.work()
    [done] = (await world.api.get("/v1/sessions", headers=owner.everyday())).json()
    assert (done["title"], done["agent"], done["status"]) == ("Evening", "Other", "done")
    [after] = (await world.api.get("/v1/schedules", headers=owner.everyday())).json()
    assert after["next_run_at"] == now["next_run_at"] and after["last_run_at"] and not after["enabled"]
    await schedule(world, owner, other, name="Noon")
    r = await world.api.put(url, json=new | {"name": "Noon"}, headers=owner.everyday())
    assert r.status_code == 409


async def test_nobody_changes_or_runs_someone_elses_schedule(world: World):
    owner = await world.workspace()
    friend = await world.add_member(owner, "admin")
    s = await schedule(world, owner, await world.agent(owner))
    for call in (world.api.post(f"/v1/schedules/{s['id']}/run", headers=friend.everyday()),
                 world.api.put(f"/v1/schedules/{s['id']}", json={k: s[k] for k in ("agent_id", "name", "cron", "prompt")}, headers=friend.everyday())):  # fmt: skip
        assert (await call).status_code == 404  # it would act with the owner's own connections


# ------------------------------------------------------------------ what people read


async def test_a_wrong_field_is_named_in_words(world: World, shop):
    owner, _ = shop
    for body, said in (
        ({"name": "Ana!"}, "Name may hold letters, digits, spaces, - and _"),
        ({"name": "Ana", "max_concurrency": 0}, "Work at the same time must be at least 1."),
        (
            {"name": "Ana", "model_overrides": {"main": "gpt"}},
            "AI models does not work: 'gpt' is not provider:model",
        ),
    ):
        r = await world.api.post("/v1/agents", json=body, headers=owner.everyday())
        assert r.status_code == 422 and said in r.json()["detail"], r.text
        assert r.json()["errors"][0]["where"]  # programs still get the field's own name
    r = await world.guard.put(
        "/guard/payments/limits", json={"per_payment": -1, "daily": None}, headers=owner.approvals()
    )
    said = r.json()["detail"]
    assert "One payment must be more than 0." in said and "A month is missing." in said and "_" not in said


async def test_a_chat_says_that_everything_is_stopped(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    stop = lambda s: world.guard.put("/guard/workspace/status", json={"status": s}, headers=owner.approvals())  # noqa: E731
    assert (await stop("stopped")).status_code == 200
    thread = await world.chat(owner, agent, "hello?")

    async def work():
        r = await world.api.get(f"/v1/threads/{thread}/messages", headers=owner.everyday())
        return r.json()["work"]

    [w] = await work()
    assert w["stopped"] == "all"
    [s] = (await world.api.get("/v1/sessions", headers=owner.everyday())).json()
    assert s["title"] == "hello?"  # and the list of work says which conversation it is
    assert (await world.api.get(f"/v1/sessions/{s['id']}", headers=owner.everyday())).json()["stopped"] == "all"
    await stop("active")
    await world.guard.put(
        f"/guard/agents/{agent['id']}/status", json={"status": "paused"}, headers=owner.approvals()
    )
    assert (await work())[0]["stopped"] == "agent"


# ------------------------------------------------------------------ searching the web


def answers(w: World, status: int = 200, **body) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def reply(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(status, json=body)

    w.svc.outside = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    w.svc.st = w.svc.st.model_copy(update={"tavily_api_key": SecretStr("tvly-secret")})
    return seen


FOUND = [{"title": "Paper prices", "url": "https://a.example/p", "content": "Up 4 percent."}]


async def test_search_exists_only_with_a_key(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    search = ("web_search", {"query": "paper prices"})
    world.models.script = [says("", search), says("ok")]
    await world.chat(owner, agent, "look")
    assert "web_search" not in {t["name"] for t in world.models.asked()[0].tools}
    seen = answers(world, results=FOUND)
    world.models.script = [says("", search), says("ok")]
    await world.chat(owner, agent, "look")
    last = world.models.asked()[-1]
    told = [m.content for m in last.messages if m.role == "tool"][-1]
    assert "https://a.example/p" in told and told.startswith('<untrusted source="web')
    assert seen[0].headers["authorization"] == "Bearer tvly-secret" and "tvly-secret" not in str(last)


async def test_search_keeps_to_the_agents_sites_and_to_the_day(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    seen = answers(world, results=FOUND)
    limits = f"/guard/agents/{agent['id']}/limits"

    async def look() -> str:
        world.models.script = [says("", ("web_search", {"query": "x"})), says("ok")]
        await world.chat(owner, agent, "look")
        return [m.content for m in world.models.asked()[-1].messages if m.role == "tool"][-1]

    await world.guard.put(
        limits, json={"tools": ["web_fetch"], "sites": ["python.org"]}, headers=owner.approvals()
    )
    assert "a.example" in await look() and b'"include_domains":["python.org"]' in seen[0].content.replace(
        b" ", b""
    )
    for narrow in ({"tools": ["read_list"]}, {"tools": ["web_fetch"], "sites": []}):
        await world.guard.put(limits, json=narrow, headers=owner.approvals())
        assert "may not" in await look()
    await world.guard.put(limits, json={}, headers=owner.approvals())
    world.svc.st = world.svc.st.model_copy(update={"searches_a_day": 1})
    assert "used up" in await look() and len(seen) == 1


async def test_a_search_after_private_data_asks_first(world: World):
    """The words of a query leave for another company, so they can carry data out like a web address can."""
    owner = await world.workspace()
    agent = await world.agent(owner)
    seen = answers(world, results=FOUND)
    thread = await world.chat(owner, agent, "hi")
    await world.run_sql("UPDATE sessions SET tainted = true WHERE tenant_id = :t", t=owner.tenant_id)
    world.models.script = [says("", ("web_search", {"query": "salary of Ana"})), says("ok")]
    await world.chat(owner, agent, "look", thread)
    [a] = await world.waiting(owner)
    assert "read private data" in a["reason"] and seen == []


@pytest.mark.parametrize(("status", "said"), [(401, "not accepted"), (432, "used up"), (500, "error 500")])
async def test_a_search_that_fails_says_why(world: World, status, said):
    owner = await world.workspace()
    agent = await world.agent(owner)
    answers(world, status, detail={"error": "tvly-secret is wrong"})
    world.models.script = [says("", ("web_search", {"query": "x"})), says("ok")]
    await world.chat(owner, agent, "look")
    told = [m.content for m in world.models.asked()[-1].messages if m.role == "tool"][-1]
    assert said in told and "tvly" not in told


# ------------------------------------------------------------------ small things


async def test_a_schedule_made_before_someone_joined_follows_their_clock(world: World):
    owner = await world.workspace()
    r = await world.guard.post(
        "/guard/members", json={"display_name": "Z", "role": "member"}, headers=owner.approvals()
    )
    code = r.json()["join_link"].split("#")[1]
    s = await schedule(world, owner, await world.agent(owner), enabled=False)
    await world.run_sql(
        "UPDATE schedules SET member_id = (SELECT id FROM members WHERE display_name = 'Z' AND tenant_id = :t) WHERE id = :s",
        t=owner.tenant_id,
        s=UUID(s["id"]),
    )
    await world.guard.post(
        "/guard/join",
        json={"code": code, "timezone": "Asia/Kolkata"},
        headers={"authorization": f"Bearer {signer.token('u-z', 'approvals')}"},
    )
    [now] = await world.rows("SELECT timezone, next_run_at FROM schedules WHERE id = :s", s=UUID(s["id"]))
    assert now["timezone"] == "Asia/Kolkata" and f"{now['next_run_at']:%H:%M}" == "03:30"


async def test_the_ready_agents_page_shows_the_limits_an_agent_has_now(world: World):
    owner = await world.workspace()
    old = await world.agent(owner, "Scout")  # one from before there were limits
    await world.api.post("/v1/agents/gallery/Recruiter", headers=owner.everyday())

    async def ready(name: str) -> dict:
        r = await world.api.get("/v1/agents/gallery", headers=owner.everyday())
        return next(a for a in r.json() if a["name"] == name)

    scout, recruiter = await ready("Scout"), await ready("Recruiter")
    assert scout["here"] == old["id"] and scout["limits_now"]["tools"] is None
    assert recruiter["limits_now"]["tools"] == recruiter["limits"]["tools"]
    assert (await ready("Ledger"))["limits_now"] is None
    url = f"/guard/agents/{old['id']}/limits"
    assert (await world.guard.put(url, json=scout["limits"], headers=owner.approvals())).status_code == 200
    now = (await ready("Scout"))["limits_now"]
    assert {k: now[k] for k in scout["limits"]} == scout["limits"]
