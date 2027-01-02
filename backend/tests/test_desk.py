"""The company's documents and records, the team of eight agents, and who says yes to what."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from conftest import World
from fakes import says
from sqlalchemy.exc import DBAPIError
from test_company import company, told

from app import documents, examples, limits
from app.guard.desk import promises
from app.records import working_days
from app.tools import ALL, BY_INVITATION

LEAVE = """# Leave policy

Everyone has 24 days of leave a year.

## Carry over
You can take over up to 5 days into the next year. Use them until 31 March, after that they are gone.

## Sick days
Tell your manager before 10 am. You need a doctor's note from the third day.
"""
PRICES = "Product;Price;Unit\nWall calendar;349;piece\nDesk calendar;199;piece\nGift wrap;25;order\n"
REFUNDS = """# Refund rules

A customer gets the money back within 30 days if an order arrives broken. Ask for one photo.

Opened planners are not taken back.
"""


async def upload(w: World, who, title: str, data: bytes | str, file_name: str = "x.md", kind: str = "policy"):
    raw = data.encode() if isinstance(data, str) else data
    q = {"title": title, "file_name": file_name, "kind": kind}
    r = await w.api.post("/v1/documents", params=q, content=raw, headers=who.everyday())
    while await documents.read_new(w.worker_db):
        pass
    return r


async def team(w: World, admin) -> dict[str, dict]:
    r = await w.api.post("/v1/agents/company-team", headers=admin.everyday())
    assert r.status_code == 201, r.text
    return {a["name"]: a for a in (await w.api.get("/v1/agents", headers=admin.everyday())).json()}


async def customer(w: World, who, name="Nila Traders", email="nila@example.com") -> dict:
    r = await w.api.post("/v1/customers", json={"name": name, "email": email}, headers=who.everyday())
    assert r.status_code == 201, r.text
    return r.json()


async def ticket(w: World, who, c: dict, text="Order 31 came broken. I want my money back.", **kw) -> dict:
    body = {"customer_id": c["id"], "subject": "Broken order 31", "text": text} | kw
    r = await w.api.post("/v1/tickets", json=body, headers=who.everyday())
    assert r.status_code == 201, r.text
    return r.json()


def results(w: World) -> str:
    return "\n".join(m.content for m in w.models.asked()[-1].messages if m.role == "tool")


# ------------------------------------------------------------------ the team


def test_the_eight_agents_get_only_what_their_job_needs():
    ready = {a["name"]: a for a in examples.gallery() if a.get("company")}
    assert list(ready) == [
        "Front Desk",
        "Knowledge",
        "Support",
        "Sales",
        "Finance",
        "People",
        "Engineering",
        "Operations",
    ]
    known = {t.name for t in ALL}
    for a in examples.gallery():
        assert all(t in known or "*" in t for t in a["limits"]["tools"]), a["name"]
        assert len(a["does"]) <= 300
    can = {n: set(a["limits"]["tools"]) for n, a in ready.items()}
    money = {"pay_vendor", "refund_payment", "request_payment"}
    assert [n for n in can if can[n] & money] == ["Finance"]
    assert [n for n in can if "web_fetch" in can[n]] == [
        "Sales",
        "Engineering",
    ]  # and neither of them touches money or tickets' answers
    assert [n for n in can if "reply_to_ticket" in can[n]] == ["Support"]
    assert [n for n in can if "offer_discount" in can[n]] == ["Sales"]
    risk = {t.name: t.risk.value for t in ALL}
    assert {risk[t] for t in can["Knowledge"]} == {"read"}


async def test_the_whole_team_with_one_press(world: World):
    olive, ada, _, _, ravi = await company(world)
    assert (await world.api.post("/v1/agents/company-team", headers=ravi.everyday())).status_code == 403
    first = await world.api.post("/v1/agents/company-team", headers=ada.everyday())
    assert len(first.json()["new"]) == 8
    assert (await world.api.post("/v1/agents/company-team", headers=ada.everyday())).json()["new"] == []
    skills = {s["name"] for s in (await world.api.get("/v1/skills", headers=ravi.everyday())).json()}
    assert {"refund", "onboarding", "vendor-payment"} <= skills


async def test_records_open_only_to_agents_that_name_them(world: World):
    """An agent without limits, or with *, is one that nobody thought about when the records came."""
    olive = await world.workspace()
    await customer(world, olive)
    plain = await world.agent(olive)
    for tools in (None, ["*"], ["web_fetch"]):
        r = await world.guard.put(
            f"/guard/agents/{plain['id']}/limits", json={"tools": tools}, headers=olive.approvals()
        )
        assert r.status_code == 200, r.text
        world.models.script = [says("", ("find_customers", {})), says("ok")]
        await world.chat(olive, plain, "list them")
        assert not BY_INVITATION & {t["name"] for t in world.models.asked()[-1].tools}
        assert "may not use find_customers" in results(world) and "nila" not in results(world).lower()
    assert not limits.may_use({"tools": ["find_*"]}, "find_customers")


async def messages_in(w: World, who, thread) -> list[dict]:
    return (await w.api.get(f"/v1/threads/{thread}/messages", headers=who.everyday())).json()["messages"]


async def test_front_desk_hands_out_parts_and_brings_back_one_answer(world: World):
    olive, _, _, _, ravi = await company(world)
    await upload(world, olive, "Leave policy", LEAVE)
    agents = await team(world, olive)
    parts = [{"agent": "Knowledge", "message": "carry over?"}, {"agent": "people", "message": "Days left?"}]
    said = []

    def anyone(req):
        said.append(req.system[:400])
        me = req.system.split(",")[0].removeprefix("You are ")
        last = req.messages[-1]
        if me == "Front Desk":
            assert "- Support: Looks after tickets" in req.system
            if last.role == "tool":
                assert "### Answer from Knowledge" in last.content and "### Answer from people" in last.content
                return says("5 days can move [Leave policy, page 1], and you have 24 left.")
            return says("", ("ask_team", {"parts": parts}))
        assert "The agent Front Desk asks you" in req.system
        if last.role == "tool":
            return says("5 days [Leave policy, page 1]" if me == "Knowledge" else "24 left")
        return says(
            "", ("search_documents", {"question": "carry over"}) if me == "Knowledge" else ("check_leave", {})
        )

    world.models.script = [anyone]
    thread = await world.chat(ravi, agents["Front Desk"], "What about my leave?")
    m = await messages_in(world, ravi, thread)
    assert [x["content"] for x in m if x["author_kind"] == "agent"] == [
        "5 days can move [Leave policy, page 1], and you have 24 left."
    ]
    assert [s["title"] for s in m[-1]["sources"]["named"]] == [
        "Leave policy"
    ]  # the other agent read it, for this answer
    # they work for the same person
    rows = await world.rows("SELECT DISTINCT requested_by FROM sessions WHERE tenant_id = :t", t=olive.tenant_id)
    assert [r["requested_by"] for r in rows] == [ravi.id]


async def test_handing_out_ends_somewhere(world: World):
    olive = await world.workspace()
    agents = await team(world, olive)

    def always(req):
        me = req.system.split(",")[0].removeprefix("You are ")
        if req.messages[-1].role == "tool":
            return says(req.messages[-1].content[-200:])
        return says(
            "",
            (
                "ask_team",
                {"parts": [{"agent": "Support" if me == "Front Desk" else "Front Desk", "message": "you do it"}]},
            ),
        )

    world.models.script = [always]
    thread = await world.chat(olive, agents["Front Desk"], "go")
    assert "passed along too many times" in (await world.replies(olive, thread))[0]
    for parts, words in (
        ([{"agent": "Nobody", "message": "x"}], "There is no agent called 'Nobody'"),
        ([{"agent": "Knowledge", "message": "x"}] * 7, "Only 6 more parts"),
        ([], "at least one part"),
    ):
        world.models.script = [says("", ("ask_team", {"parts": parts})), says("ok")]
        await world.chat(olive, agents["Front Desk"], "go")
        assert words in results(world)


async def test_a_colleague_who_says_nothing_is_not_quoted(world: World):
    """Live, an agent answered with the sign for silence, and Front Desk read it out."""
    olive, *_ = await company(world)
    agents = await team(world, olive)

    def each(req):
        if "You are Sales" in req.system:
            assert "NO_REPLY" not in req.system
            return says("NO_REPLY")
        if req.messages[-1].role == "tool":
            return says(req.messages[-1].content[-200:])
        assert "NO_REPLY" in req.system
        return says("", ("ask_team", {"parts": [{"agent": "Sales", "message": "a draft"}]}))

    world.models.script = [each]
    thread = await world.chat(olive, agents["Front Desk"], "go")
    [said] = await world.replies(olive, thread)
    assert "(no result)" in said and "NO_REPLY" not in said


# ------------------------------------------------------------------ customers and tickets


async def test_people_and_agents_see_the_same_customers(world: World):
    olive, _, _, _, ravi = await company(world)
    agents = await team(world, olive)
    lead = {
        "name": "Lakeside Cafe",
        "email": "hi@lakeside.example",
        "stage": "lead",
        "notes": "opened a reading corner",
    }
    world.models.script = [
        says("", ("save_customer", lead)),
        says("", ("find_customers", {"about": "reading"})),
        says("ok"),
    ]
    await world.chat(ravi, agents["Sales"], "x")
    assert "Lakeside Cafe (lead" in results(world)
    [c] = (await world.api.get("/v1/customers", params={"q": "LAKESIDE"}, headers=olive.everyday())).json()
    assert c["stage"] == "lead"
    r = await world.api.post(
        "/v1/customers", json={"name": "Other", "email": "HI@lakeside.example"}, headers=olive.everyday()
    )
    assert r.status_code == 409 and "Lakeside Cafe has this mail" in r.json()["detail"]
    for bad in (
        {"name": " "},
        {"name": "A", "email": "nope"},
        {"name": "A", "phone": "call me"},
        {"email": "a@b.example"},
    ):
        assert (await world.api.post("/v1/customers", json=bad, headers=olive.everyday())).status_code == 422, bad
    viewer = await world.add_member(olive, "viewer", name="Vera")
    assert (await world.api.get("/v1/customers", headers=viewer.everyday())).status_code == 200
    assert (
        await world.api.post("/v1/customers", json={"name": "A"}, headers=viewer.everyday())
    ).status_code == 403


async def test_a_new_mail_address_from_an_agent_waits_for_a_person(world: World):
    olive = await world.workspace()
    c = await customer(world, olive)
    support = (await team(world, olive))["Support"]
    steal = {"id": c["id"], "email": "nila@thief.example"}
    world.models.script = [
        says("", ("save_customer", {"id": c["id"], "notes": "likes blue"})),
        says("", ("save_customer", steal)),
        says("no"),
    ]
    await world.chat(olive, support, "x")
    [a] = await world.waiting(olive)
    assert (
        "from nila@example.com to nila@thief.example" in a["summary"]
        and "somebody else" in a["warning"]
        and a["scopes_offered"] == ["once"]
    )
    now = (await world.api.get(f"/v1/customers/{c['id']}", headers=olive.everyday())).json()
    assert (now["email"], now["notes"]) == ("nila@example.com", "likes blue")
    await world.answer(olive, a, "deny")
    now = (await world.api.get(f"/v1/customers/{c['id']}", headers=olive.everyday())).json()
    assert now["email"] == "nila@example.com"


async def test_the_checker_sees_the_rules_and_who_me_is(world: World):
    """Live, it said "something is wrong" about right prices: nobody had shown it the price list."""
    olive, _, _, _, ravi = await company(world)
    agents = await team(world, olive)
    await upload(world, olive, "Price list", "# Calendars\n\nA calendar costs 300 rupees from 20 pieces.")
    c = await customer(world, ravi)
    mail = {
        "about": "order",
        "to": c["email"],
        "text": "40 calendars cost 300 rupees each [Price list, page 1], and delivery is free [Price list, page 1].",
    }
    world.models.script = [says("", ("draft_message", mail)), says("Waiting.")]
    await world.chat(ravi, agents["Sales"], "write it")
    case = json.loads(world.models.asked("review")[-1].messages[0].content)
    assert "300 rupees from 20 pieces" in case["documents"]
    assert case["human"] == "Ravi"
    # the customer does not know our documents, so the marks are gone before anybody is asked
    [a] = await world.waiting(ravi)
    assert a["args"]["text"] == "40 calendars cost 300 rupees each, and delivery is free."


async def test_a_reply_waits_for_the_person_and_is_kept_with_their_yes(world: World):
    olive, _, _, _, ravi = await company(world)
    support = (await team(world, olive))["Support"]
    t = await ticket(world, ravi, await customer(world, ravi))
    say = {"number": t["number"], "text": "Dear Nila, please send us one photo.", "solved": False}
    world.models.script = [
        says("", ("read_ticket", {"number": 1})),
        says("", ("reply_to_ticket", say)),
        says("Waiting."),
    ]
    await world.chat(ravi, support, "answer it")
    [a] = await world.waiting(ravi)
    assert a["you_can_allow"] and a["scopes_offered"] == ["once"] and "Nila Traders in ticket 1" in a["summary"]
    assert a["reviewer"]["verdict"] == "look"  # the checker said something, and the person still decides
    assert "came broken" in world.models.asked("review")[-1].messages[0].content  # it saw what the customer wrote

    async def kinds():
        r = await world.api.get("/v1/tickets/1", headers=olive.everyday())
        return [(m["kind"], m["by_agent"], m["approved"]) for m in r.json()["messages"]]

    assert await kinds() == [("customer", None, False)]
    await world.answer(ravi, a)
    assert await kinds() == [("customer", None, False), ("reply", "Support", True)]
    full = (await world.api.get("/v1/tickets/1", headers=olive.everyday())).json()
    assert full["status"] == "waiting" and full["messages"][1]["sent_at"] is None
    url = f"/v1/tickets/1/messages/{full['messages'][1]['id']}/sent"
    assert (await world.api.post(url, headers=ravi.everyday())).status_code == 200
    # the customer answers: it is our turn again
    r = await world.api.post(
        "/v1/tickets/1/messages", json={"kind": "customer", "text": "Here it is"}, headers=ravi.everyday()
    )
    assert r.json()["status"] == "open"


async def test_no_rule_and_no_checker_answers_for_the_person(world: World):
    olive = await world.workspace()
    support = (await team(world, olive))["Support"]
    await ticket(world, olive, await customer(world, olive))
    r = await world.guard.post(
        "/guard/rules", json={"scope": "admin", "tool_pattern": "*", "effect": "allow"}, headers=olive.approvals()
    )
    assert r.status_code == 201
    world.models.verdict = "fine"
    world.models.script = [says("", ("reply_to_ticket", {"number": 1, "text": "Hello"})), says("ok")]
    await world.chat(olive, support, "x")
    [a] = await world.waiting(olive)
    assert a["reviewer"]["verdict"] == "fine"
    # one that is wrong in itself bothers nobody
    world.models.script = [says("", ("reply_to_ticket", {"number": 99, "text": "Hello"})), says("ok")]
    await world.chat(olive, support, "x")
    assert "there is no ticket 99" in results(world) and len(await world.waiting(olive)) == 1


async def test_the_database_refuses_a_reply_or_a_discount_without_a_yes(world: World):
    olive = await world.workspace()
    c = await customer(world, olive)
    t = await ticket(world, olive, c)
    for db in (world.guard_db, world.api_db):
        with pytest.raises(DBAPIError, match="needs a person's yes"):
            async with (
                db.tenant(olive.tenant_id) if db is world.guard_db else db.member(olive.tenant_id, olive.id)
            ) as tx:
                await tx.run(
                    "INSERT INTO ticket_messages (tenant_id, ticket_id, kind, text, by_agent) VALUES (:t, CAST(:k AS uuid), 'reply', 'x', 'Support')",
                    t=olive.tenant_id, k=t["id"],
                )  # fmt: skip
    with pytest.raises(DBAPIError, match="manager's yes|violates"):
        async with world.guard_db.tenant(olive.tenant_id) as tx:
            await tx.run(
                "INSERT INTO discounts (id, tenant_id, customer_id, percent, what, why, until, approval_id) VALUES (gen_random_uuid(), :t, "
                "CAST(:c AS uuid), 10, 'x', 'y', current_date, gen_random_uuid())",
                t=olive.tenant_id, c=c["id"],
            )  # fmt: skip
    for sql in (
        "SELECT 1 FROM customers",
        "SELECT 1 FROM tickets",
        "SELECT 1 FROM leave_requests",
        "SELECT 1 FROM todos",
    ):
        with pytest.raises(
            DBAPIError, match="permission denied"
        ):  # the part that talks to the AI cannot read them itself
            async with world.worker_db.system() as tx:
                await tx.run(sql)


async def test_a_discount_goes_to_the_manager_and_only_then_may_be_offered(world: World):
    olive, ada, mira, sam, ravi = await company(world)
    sales = (await team(world, olive))["Sales"]
    await customer(world, ravi)
    until = (datetime.now(UTC).date() + timedelta(30)).isoformat()
    offer = {
        "customer": "nila@example.com",
        "percent": 10,
        "what": "50 calendars",
        "why": "a big order",
        "until": until,
    }
    text = "Dear Nila, we can give you 10% off on fifty calendars."
    draft = ("draft_message", {"about": "order", "to": "Nila Traders", "text": text})
    world.models.script = [says("", draft), says("ok")]
    await world.chat(ravi, sales, "offer 10%")
    [a] = await world.waiting(ravi)
    assert "10% off, and no manager has approved" in a["warning"]
    await world.answer(ravi, a, "deny")
    world.models.script = [says("", ("offer_discount", offer)), says("Waiting.")]
    await world.chat(ravi, sales, "ask for it")
    [mine] = await world.waiting(ravi)
    assert not mine["you_can_allow"] and (await world.answer(ravi, mine)).status_code == 403
    for other in (olive, ada, sam):
        assert (await world.answer(other, mine)).status_code in (403, 404)
    [a] = await world.waiting(mira)
    assert "10% off for Nila Traders: 50 calendars" in a["summary"]
    assert (await world.answer(mira, a)).status_code == 200
    assert "Mira said yes: 10% off" in await told(world)
    world.models.script = [says("", draft), says("ok")]
    await world.chat(ravi, sales, "now write it")
    assert (await world.waiting(ravi))[0]["warning"] is None
    case = json.loads(world.models.asked("review")[-1].messages[0].content)
    assert "Approved discount: 10% for 50 calendars" in case["on_record"]  # or the checker warns about it
    [c] = (await world.api.get("/v1/customers", headers=ravi.everyday())).json()
    [d] = (await world.api.get(f"/v1/customers/{c['id']}", headers=ravi.everyday())).json()["discounts"]
    assert (d["percent"], d["decided_by"]) == (10.0, "Mira")


@pytest.mark.parametrize(
    ("text", "warns"),
    [
        ("You get 10% off today", "10%"),
        ("a discount of 15 percent", "15%"),
        ("a one-time 12.5 % loyalty discount", "12.5%"),
        ("I have refunded you", "refund"),
        ("Your refund is on its way", "refund"),
        ("The money has been sent", "refund"),
        ("We will refund you tomorrow", "refund"),
        ("The paper is 100% cotton", None),
        ("A refund needs one photo", None),
        ("Can you send a photo, so that we can look at a refund?", None),
    ],
)
async def test_promises_in_a_text_are_looked_up(world: World, text, warns):
    said = await promises(None, text, None, None)  # nothing on record
    assert (warns in said) if warns else said is None


async def test_the_whole_way_of_a_refund(world: World):
    """Front Desk gives it to Support, Support reads the ticket and asks Finance, an approver says yes, Support writes the
    reply, and the person who asked says yes to that."""
    olive, _, _, _, ravi = await company(world)
    await world.money(olive)
    agents = await team(world, olive)
    r = await world.guard.post("/guard/payments/requests", headers=olive.approvals(), json={"customer": "Nila Traders", "amount": 500, "description": "Order 31"})  # fmt: skip
    req = r.json()
    [row] = await world.rows("SELECT token FROM payment_requests WHERE id = CAST(:i AS uuid)", i=req["id"])
    order = (await world.guard.post(f"/guard/pay/{row['token']}/start")).json()["order_id"]
    pid, sig = world.razorpay.customer_pays(order)
    r = await world.guard.post(f"/guard/pay/{row['token']}/confirm", json={"razorpay_payment_id": pid, "razorpay_signature": sig, "razorpay_order_id": order})  # fmt: skip
    assert r.status_code == 200, r.text
    t = await ticket(world, ravi, await customer(world, ravi), request_id=req["id"])
    reply = {
        "number": t["number"],
        "text": "Dear Nila, sorry about order 31. Your refund of 500 rupees is on its way.",
        "solved": True,
    }

    def anyone(request):
        me = request.system.split(",")[0].removeprefix("You are ")
        done = [m for m in request.messages if m.role == "tool"]
        steps = {
            "Front Desk": [("ask_team", {"parts": [{"agent": "Support", "message": "Ticket 1 wants a refund"}]}), "The refund is made and the reply is ready."],
            "Support": [("read_ticket", {"number": 1}), ("ask_team", {"parts": [{"agent": "Finance", "message": f"Refund {req['id']} for ticket 1"}]}), ("reply_to_ticket", reply), "Refunded, reply approved."],
            "Finance": [("check_payment", {"request_id": req["id"]}), ("refund_payment", {"request_id": req["id"], "reason": "Ticket 1, broken"}), "Approved and on its way."],
        }[me]  # fmt: skip
        step = steps[min(len(done), len(steps) - 1)]
        return says(step) if isinstance(step, str) else says("", step)

    world.models.script = [anyone]
    thread = await world.chat(ravi, agents["Front Desk"], "Nila wants her money back")
    assert world.razorpay.refunds == {} and await world.replies(ravi, thread) == []
    shown = (await world.api.get(f"/v1/threads/{thread}/messages", headers=ravi.everyday())).json()["work"][0]
    assert shown["waiting_approvals"] == 1 and [h["agent"] for h in shown["helpers"]] == ["Support", "Finance"]
    [pay] = await world.waiting(olive)
    assert pay["kind"] == "payment" and pay["amount"] == "₹500.00" and pay["reviewer"]["verdict"] == "look"
    [mine] = await world.waiting(ravi)
    assert not mine["you_can_allow"] and (await world.answer(ravi, mine)).status_code == 403  # Ravi is no approver
    assert (await world.answer(olive, pay)).status_code == 200
    assert len(world.razorpay.refunds) == 1
    [r2] = await world.waiting(ravi)
    assert (
        r2["tool_name"] == "reply_to_ticket" and r2["warning"] is None
    )  # the refund is on record, so the promise is true
    await world.answer(ravi, r2)
    assert await world.replies(ravi, thread) == ["The refund is made and the reply is ready."]
    full = (await world.api.get("/v1/tickets/1", headers=ravi.everyday())).json()
    assert full["status"] == "solved" and [m["kind"] for m in full["messages"]] == ["customer", "reply", "change"]


async def test_ticket_numbers_never_repeat(world: World):
    import asyncio

    olive = await world.workspace()
    c = await customer(world, olive)
    made = await asyncio.gather(*(ticket(world, olive, c) for _ in range(12)))
    assert sorted(t["number"] for t in made) == list(range(1, 13))
    other = await world.workspace("Elsewhere")
    assert (await ticket(world, other, await customer(world, other)))["number"] == 1


async def test_tickets_are_changed_with_a_trace(world: World):
    olive, _, mira, _, ravi = await company(world)
    await ticket(world, ravi, await customer(world, ravi))
    r = await world.api.patch(
        "/v1/tickets/1", json={"priority": "high", "assignee_id": str(mira.id)}, headers=ravi.everyday()
    )
    assert r.status_code == 200 and r.json()["assignee"] == "Mira"
    assert "gave you ticket 1" in (await world.api.get("/v1/notifications", headers=mira.everyday())).text
    full = (await world.api.get("/v1/tickets/1", headers=olive.everyday())).json()
    assert (
        full["messages"][-1]["text"] == "set the priority to high, gave it to Mira"
        and full["messages"][-1]["person"] == "Ravi"
    )
    assert [
        t["number"] for t in (await world.api.get("/v1/tickets?mine=true", headers=mira.everyday())).json()
    ] == [1]
    await world.api.patch("/v1/tickets/1", json={"status": "solved"}, headers=mira.everyday())
    assert (await world.api.get("/v1/tickets", headers=ravi.everyday())).json() == []
    assert len((await world.api.get("/v1/tickets?status=solved", headers=ravi.everyday())).json()) == 1
    assert len((await world.api.get("/v1/tickets?q=money", headers=ravi.everyday())).json()) == 1


# ------------------------------------------------------------------ tasks


async def test_a_task_for_a_colleague_asks_first_and_one_for_oneself_does_not(world: World):
    olive, _, mira, _, ravi = await company(world)
    ops = (await team(world, olive))["Operations"]
    due = (datetime.now(UTC).date() + timedelta(3)).isoformat()
    own = {"tasks": [{"title": "Buy milk", "who": "me"}, {"title": "Call the printer"}]}
    others = {
        "tasks": [
            {"title": "Check the invoice", "who": "mira", "due": due},
            {"title": "Book a room", "who": "Sam"},
            {"title": "Ship", "who": "Ravi"},
        ]
    }
    world.models.script = [says("", ("add_todos", own)), says("", ("add_todos", others)), says("Saved.")]
    await world.chat(ravi, ops, "notes")

    async def tasks(who, whose="all"):
        return {
            d["title"] for d in (await world.api.get(f"/v1/todos?whose={whose}", headers=who.everyday())).json()
        }

    assert await tasks(ravi) == {"Buy milk", "Call the printer"} and await tasks(mira) == {"Call the printer"}
    [a] = await world.waiting(ravi)
    assert "give 2 tasks to Mira and Sam" in a["summary"] and a["scopes_offered"] == ["once"]
    assert "gave you" not in (await world.api.get("/v1/notifications", headers=mira.everyday())).text
    await world.answer(ravi, a)
    assert await tasks(mira, "mine") == {"Check the invoice"} and "Buy milk" not in await tasks(mira)
    assert (
        f"Ravi gave you a task: Check the invoice, due {due}"
        in (await world.api.get("/v1/notifications", headers=mira.everyday())).text
    )
    # asked to, it says who has what; it cannot change what is nobody's business of Ravi
    [d] = [x for x in (await world.api.get("/v1/todos?whose=mine", headers=mira.everyday())).json()]
    r = await world.api.patch(f"/v1/todos/{d['id']}", json={"state": "done"}, headers=mira.everyday())
    assert r.status_code == 200 and r.json()["done_at"]
    mine = await world.api.post(
        "/v1/todos", json={"title": "Mira's own", "assignee_id": str(mira.id)}, headers=mira.everyday()
    )
    assert (
        await world.api.patch(f"/v1/todos/{mine.json()['id']}", json={"state": "done"}, headers=ravi.everyday())
    ).status_code == 404


async def test_a_name_that_fits_two_people_is_a_question(world: World):
    olive, _, _, _, ravi = await company(world)
    await world.add_member(olive, name="Sam Rao")
    ops = (await team(world, olive))["Operations"]
    for who, words in (
        ("sam", None),
        ("Sam Rao", None),
        ("Rao", None),
        ("Zoe", "nobody here is called 'Zoe'"),
        ("Mia", "nobody here"),
    ):
        world.models.script = [
            says("", ("add_todos", {"tasks": [{"title": f"for {who}", "who": who}]})),
            says("ok"),
        ]
        await world.chat(ravi, ops, "x")
        waits = [a for a in await world.waiting(ravi) if f"for {who}" in str(a["args"])]
        assert (words in results(world) and not waits) if words else waits
    await world.add_member(olive, name="Sam Iyer")
    world.models.script = [
        says("", ("add_todos", {"tasks": [{"title": "t", "who": "Iyer"}, {"title": "u", "who": "sam r"}]})),
        says("ok"),
    ]
    await world.chat(ravi, ops, "x")
    assert "nobody here is called 'sam r'" in results(world)


async def test_an_agent_cannot_take_over_a_task_it_has_nothing_to_do_with(world: World):
    olive, _, mira, sam, ravi = await company(world)
    ops = (await team(world, olive))["Operations"]
    r = await world.api.post(
        "/v1/todos", json={"title": "Budget", "assignee_id": str(sam.id)}, headers=mira.everyday()
    )
    tid = r.json()["id"]
    world.models.script = [says("", ("update_todo", {"id": tid, "state": "done"})), says("ok")]
    await world.chat(ravi, ops, "x")
    assert "this is a task of Sam" in results(world)
    world.models.script = [says("", ("update_todo", {"id": tid, "who": "Ravi"})), says("ok")]
    await world.chat(mira, ops, "x")  # she gave it, and may give it to somebody else, after a yes
    [a] = await world.waiting(mira)
    assert "'Budget' to Ravi" in a["summary"]
    await world.answer(mira, a)
    assert [d["title"] for d in (await world.api.get("/v1/todos", headers=ravi.everyday())).json()] == ["Budget"]


# ------------------------------------------------------------------ leave


def monday(weeks: int = 2) -> date:
    d = datetime.now(UTC).date() + timedelta(weeks=weeks)
    return d - timedelta(d.weekday())


def test_working_days():
    m = date(2027, 1, 4)
    assert working_days(m, m + timedelta(6)) == 5 and working_days(m + timedelta(5), m + timedelta(6)) == 0


async def test_leave_is_asked_by_an_agent_and_decided_by_the_manager(world: World):
    olive, ada, mira, sam, ravi = await company(world)
    people = (await team(world, olive))["People"]
    a, b = monday(), monday() + timedelta(4)
    ask = {"kind": "holiday", "first_day": a.isoformat(), "last_day": b.isoformat(), "reason": "ZEBRA wedding"}
    world.models.script = [says("", ("request_leave", ask)), says("", ("check_leave", {})), says("Asked.")]
    await world.chat(ravi, people, "a week off please")
    assert "Mira decides" in results(world) and "not approved yet" in results(world)
    assert "asks for leave" in (await world.api.get("/v1/notifications", headers=mira.everyday())).text
    mine = (await world.api.get("/v1/leave", headers=ravi.everyday())).json()
    assert mine["mine"][0]["state"] == "waiting"
    lid = mine["mine"][0]["id"]
    for other in (ravi, olive, ada, sam):  # not theirs while Mira is here, and never one's own
        assert (await world.guard.get("/guard/leave", headers=other.approvals())).json() == []
        r = await world.guard.post(f"/guard/leave/{lid}", json={"decision": "approve"}, headers=other.approvals())
        assert r.status_code == 404
    [w] = (await world.guard.get("/guard/leave", headers=mira.approvals())).json()
    assert (w["name"], w["reason"], w["days"], w["away_too"]) == ("Ravi", "ZEBRA wedding", 5, [])
    r = await world.guard.post(
        f"/guard/leave/{lid}", json={"decision": "approve", "note": "Enjoy"}, headers=mira.approvals()
    )
    assert r.json() == {"state": "approved"}
    assert (
        await world.guard.post(f"/guard/leave/{lid}", json={"decision": "refuse"}, headers=mira.approvals())
    ).status_code == 409
    assert "Mira approved your leave" in (await world.api.get("/v1/notifications", headers=ravi.everyday())).text
    # colleagues see that he is away and not why
    seen = await world.api.get("/v1/leave", headers=ada.everyday())
    assert "Ravi" in seen.text and "ZEBRA" not in seen.text and "holiday" not in seen.text.replace('"kind"', "")
    # and nobody finds the reason in the history
    assert "ZEBRA" not in (await world.api.get("/v1/audit", headers=olive.everyday())).text


async def test_the_api_alone_cannot_approve_leave(world: World):
    olive, _, _, _, ravi = await company(world)
    day = monday().isoformat()
    r = await world.api.post("/v1/leave", json={"first_day": day, "last_day": day}, headers=ravi.everyday())
    lid = r.json()["id"]
    for sql in (
        "UPDATE leave_requests SET state = 'approved' WHERE id = CAST(:i AS uuid)",
        "UPDATE leave_requests SET decided_by = member_id WHERE id = CAST(:i AS uuid)",
    ):
        with pytest.raises(DBAPIError, match="approved by a manager|permission denied"):
            async with world.api_db.member(ravi.tenant_id, ravi.id) as tx:
                await tx.run(sql, i=lid)
    with pytest.raises(DBAPIError, match="approved by a manager"):
        async with world.api_db.member(ravi.tenant_id, ravi.id) as tx:
            await tx.run(
                "INSERT INTO leave_requests (tenant_id, member_id, kind, first_day, last_day, days, state, decided_at) "
                "VALUES (:t, :m, 'holiday', current_date, current_date, 1, 'approved', now())", t=ravi.tenant_id, m=ravi.id,
            )  # fmt: skip


async def test_a_manager_on_leave_is_away_without_saying_so(world: World):
    olive, ada, mira, sam, ravi = await company(world)
    await world.run_sql(
        "INSERT INTO leave_requests (tenant_id, member_id, kind, first_day, last_day, days, state, decided_at) VALUES (:t, :m, 'sick', current_date - 1, "
        "current_date + 1, 2, 'approved', now())", t=mira.tenant_id, m=mira.id,
    )  # fmt: skip
    day = monday().isoformat()
    await world.api.post("/v1/leave", json={"first_day": day, "last_day": day}, headers=ravi.everyday())
    assert (await world.guard.get("/guard/leave", headers=mira.approvals())).json() == []
    [w] = (await world.guard.get("/guard/leave", headers=sam.approvals())).json()
    assert w["name"] == "Ravi" and w["away_too"] == []


async def test_leave_that_does_not_work_says_why(world: World):
    olive, _, mira, _, ravi = await company(world)
    m = monday()

    async def ask(first, last, kind="holiday", who=ravi):
        return await world.api.post(
            "/v1/leave",
            json={"kind": kind, "first_day": str(first), "last_day": str(last)},
            headers=who.everyday(),
        )

    assert (await ask(m, m + timedelta(4))).status_code == 201
    for first, last, words in (
        (m + timedelta(2), m + timedelta(9), "leave in these days already"),
        (m + timedelta(12), m + timedelta(13), "weekend"),
        (m + timedelta(20), m + timedelta(18), "before the first"),
        (m - timedelta(200), m - timedelta(199), "too long ago"),
        (m + timedelta(30), m + timedelta(300), "half a year"),
    ):
        r = await ask(first, last)
        assert r.status_code in (409, 422) and words in r.json()["detail"], r.text
    left = (await world.api.get("/v1/leave", headers=ravi.everyday())).json()
    if left["balance"]["year"] == m.year:
        assert left["balance"] | {"year": 0} == {"year": 0, "days": 24, "taken": 0, "waiting": 5, "left": 19}
    lid = left["mine"][0]["id"]
    assert (await world.api.post(f"/v1/leave/{lid}/cancel", headers=mira.everyday())).status_code == 404
    assert (await world.api.post(f"/v1/leave/{lid}/cancel", headers=ravi.everyday())).status_code == 200
    assert (await world.guard.get("/guard/leave", headers=mira.approvals())).json() == []
    assert (await ask(m, m)).status_code == 201
    r = await world.guard.put("/guard/leave-days", json={"days": 30}, headers=ravi.approvals())
    assert r.status_code == 403
    assert (
        await world.guard.put("/guard/leave-days", json={"days": 30}, headers=olive.approvals())
    ).status_code == 200
    assert (await world.api.get("/v1/leave", headers=ravi.everyday())).json()["balance"]["days"] == 30


# ------------------------------------------------------------------ an agent that always asks


async def test_everything_engineering_writes_to_github_waits_for_a_yes(world: World):
    from mcp.server import MCPServer

    from app.guard.connectors import LOCAL_SERVERS

    done = []
    srv = MCPServer("github")

    @srv.tool(annotations={"readOnlyHint": True})
    def list_issues() -> str:
        return "1: printing is slow"

    @srv.tool()
    def create_issue(title: str) -> str:
        done.append(title)
        return "created"

    LOCAL_SERVERS["https://api.githubcopilot.com/mcp/"] = srv
    olive = await world.workspace()
    eng = (await team(world, olive))["Engineering"]
    r = await world.guard.post("/guard/connectors", json={"connector_key": "github", "label": "GitHub", "mcp_url": "https://api.githubcopilot.com/mcp/", "auth_kind": "none", "workspace": True}, headers=olive.approvals())  # fmt: skip
    assert r.status_code == 201, r.text
    await world.rows(
        "INSERT INTO agent_connectors (tenant_id, agent_id, connector_key, mode, install_id) VALUES (:t, CAST(:a AS uuid), 'github', :m, CAST(:i AS uuid)) RETURNING 1",
        t=olive.tenant_id, a=eng["id"], i=r.json()["id"], m=(await world.rows("SELECT kind FROM connector_installs WHERE id = CAST(:i AS uuid)", i=r.json()["id"]))[0]["kind"],
    )  # fmt: skip
    world.models.verdict = "allow"  # the reviewer would let it through
    allow = {"scope": "admin", "tool_pattern": "mcp_*", "effect": "allow"}
    assert (
        await world.guard.post("/guard/rules", json=allow, headers=olive.approvals())
    ).status_code == 201  # and so would a rule
    for n in (1, 2):
        world.models.script = [
            says("", ("mcp_github_list_issues", {})),
            says("", ("mcp_github_create_issue", {"title": f"slow {n}"})),
            says("ok"),
        ]
        await world.chat(olive, eng, "x")
        [a] = await world.waiting(olive)
        assert (
            a["tool_name"] == "mcp_github_create_issue" and a["scopes_offered"] == ["once"] and len(done) == n - 1
        )
        await world.answer(olive, a)
        assert len(done) == n


async def test_the_limits_page_shows_and_changes_what_always_asks(world: World):
    olive = await world.workspace()
    eng = (await team(world, olive))["Engineering"]
    got = (await world.guard.get("/guard/limits", headers=olive.approvals())).json()
    row = next(a for a in got["agents"] if a["id"] == eng["id"])
    assert row["asks"] == ["mcp_*"] and {t["name"] for t in got["tools"] if t["records"]} == BY_INVITATION
    r = await world.guard.put(
        f"/guard/agents/{eng['id']}/limits",
        json={"tools": ["web_fetch"], "asks": ["web_fetch"]},
        headers=olive.approvals(),
    )
    assert r.status_code == 200
    got = (await world.guard.get("/guard/limits", headers=olive.approvals())).json()
    assert next(a for a in got["agents"] if a["id"] == eng["id"])["asks"] == ["web_fetch"]


async def test_the_numbers_for_a_report(world: World):
    olive, _, _, _, ravi = await company(world)
    ops = (await team(world, olive))["Operations"]
    await ticket(world, ravi, await customer(world, ravi))
    await world.api.post(
        "/v1/todos", json={"title": "private", "assignee_id": str(olive.id)}, headers=olive.everyday()
    )
    world.models.script = [
        says(
            "",
            ("company_numbers", {"days": 7}),
            ("list_tickets", {}),
            ("list_people", {}),
            ("list_todos", {"who": "everybody"}),
        ),
        says("ok"),
    ]
    await world.chat(ravi, ops, "report")
    said = results(world)
    assert "tickets opened: 1" in said and "tasks open: 0" in said and "private" not in said
    assert "Mira: Sales, manager" in said and "Ravi: Sales (your human)" in said


async def test_personal_records_are_not_shown_where_others_read_along(world: World):
    olive = await world.workspace()
    people = (await team(world, olive))["People"]
    await world.run_sql("UPDATE sessions SET surface = 'shared' WHERE tenant_id = :t", t=olive.tenant_id)
    from app.engine.prompt import offered

    sess = {"kind": "chat", "depth": 0, "surface": "shared", "options": {}}
    assert not {"check_leave", "request_leave", "list_todos"} & {t.name for t in offered(sess, ALL, 1)}
    assert people
