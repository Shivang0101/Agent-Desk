"""Money, when things arrive late, twice, out of order or only in part."""

import asyncio
import json
from uuid import uuid4

import pytest
from conftest import World
from fakes import FakeRazorpay, says
from test_checkout import request, status

BILL = {"payee": "Paper Co", "amount": 500, "purpose": "Invoice 42"}


async def ask(w: World, owner, agent=None, **args):
    """An agent asks to pay. Returns (agent, the newest approval)."""
    agent = agent or await w.agent(owner)
    w.models.script = [says("", ("pay_vendor", BILL | args)), says("Reported.")]
    known = {a["id"] for a in await w.waiting(owner)}
    await w.chat(owner, agent, "pay it")
    return agent, next((a for a in await w.waiting(owner) if a["id"] not in known), None)


async def payouts(w: World, owner) -> list[str]:
    rows = await w.rows("SELECT status FROM payouts WHERE tenant_id = :t ORDER BY created_at", t=owner.tenant_id)
    return [r["status"] for r in rows]


async def hook(w: World, account: str, name: str, entity: dict, **kw) -> None:
    raw, headers = w.razorpay.event(name, entity, **kw)
    r = await w.guard.post(f"/guard/webhooks/razorpay/{account}", content=raw, headers=headers)
    assert r.status_code == 200, r.text


async def upkeep(w: World, table: str = "payment_requests") -> None:
    await w.run_sql(f"UPDATE {table} SET updated_at = now() - interval '5 minutes'")
    await w.svc.payments.settle()


# ------------------------------------------------------------------ paying vendors


async def test_a_paid_payout_can_still_come_back(world: World):
    """Razorpay: a processed payout can be reversed later, when the bank returns the money."""
    owner = await world.workspace()
    acc = (await world.money(owner))["razorpayx"]
    _, a = await ask(world, owner)
    await world.answer(owner, a)
    [p] = world.razorpay.payouts.values()
    assert await payouts(world, owner) == ["processed"]
    await hook(world, acc, "payout.reversed", p | {"status": "reversed"})
    await hook(world, acc, "payout.processed", p | {"status": "processed"})  # an old message, arriving late
    assert await payouts(world, owner) == ["reversed"]
    notes = await world.rows(
        "SELECT body FROM notifications WHERE kind = 'payment' AND tenant_id = :t", t=owner.tenant_id
    )
    assert any("came back" in n["body"] for n in notes)


async def test_a_refusal_when_asking_again_does_not_mean_it_was_never_paid(world: World):
    """The first try was paid but its answer got lost. If the key is then changed in Razorpay, the second
    try is refused. That says nothing about the first."""
    owner = await world.workspace()
    await world.money(owner)
    _, a = await ask(world, owner)
    world.razorpay.trouble = ["lost answer"]
    await world.answer(owner, a)
    assert await payouts(world, owner) == ["unknown"]
    world.razorpay.trouble = ["refuse"]
    await upkeep(world, "payouts")
    assert await payouts(world, owner) == ["unknown"]  # still counted, still being looked into
    await upkeep(world, "payouts")
    assert await payouts(world, owner) == ["processed"] and len(world.razorpay.payouts) == 1


async def test_marked_unpaid_by_hand_but_paid_after_all(world: World):
    owner = await world.workspace()
    acc = (await world.money(owner))["razorpayx"]
    _, a = await ask(world, owner)
    world.razorpay.trouble = ["lost answer"]
    await world.answer(owner, a)
    [row] = await world.rows("SELECT id FROM payouts WHERE tenant_id = :t", t=owner.tenant_id)
    r = await world.guard.post(
        f"/guard/payments/payouts/{row['id']}/outcome", json={"paid": False}, headers=owner.approvals()
    )
    assert r.json() == {"status": "failed"}
    [p] = world.razorpay.payouts.values()
    await hook(world, acc, "payout.processed", p)
    assert await payouts(world, owner) == ["processed"]  # Razorpay knows better


async def test_events_out_of_order_do_not_go_backwards(world: World):
    owner = await world.workspace()
    acc = (await world.money(owner))["razorpayx"]
    world.razorpay.payout_status = "queued"
    _, a = await ask(world, owner)
    await world.answer(owner, a)
    [p] = world.razorpay.payouts.values()
    for s in ("processed", "processing", "queued", "pending"):
        await hook(world, acc, f"payout.{s}", p | {"status": s})
    assert await payouts(world, owner) == ["processed"]


async def test_two_approvers_press_at_the_same_moment(world: World):
    owner = await world.workspace()
    await world.money(owner)
    other = await world.add_member(owner, "admin", approver=True)
    _, a = await ask(world, owner)
    body = {"decision": "allow", "digest": a["digest"]}
    got = await asyncio.gather(
        *(
            world.guard.post(f"/guard/approvals/{a['id']}", json=body, headers=who.approvals())
            for who in (owner, other, owner, other)
        )
    )
    await world.work()
    assert sorted(r.status_code for r in got) == [200, 409, 409, 409]
    assert await payouts(world, owner) == ["processed"] and len(world.razorpay.payouts) == 1


async def test_the_same_bill_asked_for_twice_is_pointed_out(world: World):
    """Two agents ask for the same bill, and two approvers each say yes to one of them."""
    owner = await world.workspace()
    await world.money(owner)
    _, first = await ask(world, owner)
    _, second = await ask(world, owner, await world.agent(owner, "Second"))
    assert "waiting" in second["warning"]
    assert (await world.answer(owner, second)).status_code == 200
    r = await world.answer(owner, first)  # shown before the other one was paid
    assert r.status_code == 409 and "already paid" in r.json()["detail"]
    [again] = await world.waiting(owner)
    assert "already paid" in again["warning"] and again["digest"] != first["digest"]
    assert (await world.answer(owner, again)).status_code == 200  # two real bills are still possible
    assert await payouts(world, owner) == ["processed", "processed"]


async def test_an_expired_question_cannot_be_answered(world: World):
    owner = await world.workspace()
    await world.money(owner)
    _, a = await ask(world, owner)
    await world.run_sql(
        "UPDATE approvals SET expires_at = now() - interval '1 second' WHERE tenant_id = :t", t=owner.tenant_id
    )
    r = await world.answer(owner, a)
    assert r.status_code == 409 and "expired" in r.json()["detail"]
    assert await world.svc.expire() >= 1
    await world.work()
    assert "not answered in time" in world.models.asked()[-1].messages[-1].content
    assert world.razorpay.payouts == {}


async def test_a_sign_in_that_got_old_while_the_page_was_open(world: World):
    owner = await world.workspace()
    await world.money(owner)
    _, a = await ask(world, owner)
    assert (await world.answer(owner, a, age_s=901)).json()["step_up"] is True
    assert (await world.answer(owner, a, age_s=5)).status_code == 200


@pytest.mark.parametrize("currency", ["JPY", "KWD", "XXX"])
async def test_currencies_without_two_decimals_are_refused(world: World, currency):
    """500 yen is 500, not 50000: treating every currency like the rupee would charge a hundred times too much."""
    owner = await world.workspace()
    await world.money(owner)
    r = await world.guard.post(
        "/guard/payments/requests",
        headers=owner.approvals(),
        json={"customer": "Aki", "amount": 500, "currency": currency, "description": "Tea"},
    )
    assert r.status_code == 422 and "currency" in r.json()["detail"]


async def test_razorpayx_pays_in_rupees_only(world: World):
    owner = await world.workspace()
    await world.money(owner)
    r = await world.guard.put(
        "/guard/payments/limits",
        headers=owner.approvals(),
        json={"currency": "USD", "per_payment": 100, "daily": 100, "monthly": 100},
    )
    assert r.status_code == 200
    _, a = await ask(world, owner, currency="USD", amount=50)
    assert a is None and "rupees" in world.models.asked()[-1].messages[-1].content


async def test_the_payment_day_starts_at_midnight_where_the_company_is(world: World):
    owner = await world.workspace()
    await world.money(owner, per=1000, daily=1000, monthly=9000)
    await world.run_sql("UPDATE tenants SET timezone = 'Asia/Kolkata' WHERE id = :t", t=owner.tenant_id)
    agent, a = await ask(world, owner, amount=800)
    await world.answer(owner, a)
    # one minute before midnight in India belongs to yesterday, whatever the date is in London
    for when, allowed in (("- interval '1 minute'", True), ("+ interval '1 minute'", False)):
        await world.run_sql(
            f"UPDATE payouts SET created_at = date_trunc('day', now(), 'Asia/Kolkata') {when} WHERE tenant_id = :t",
            t=owner.tenant_id,
        )
        _, a = await ask(world, owner, agent, amount=801, purpose="Invoice 802")
        assert (a is not None) == allowed
        if a:
            await world.answer(owner, a, "deny")


# ------------------------------------------------------------------ getting paid


async def test_a_second_try_after_a_failed_one(world: World):
    """The customer's first card left an authorisation behind, the second one paid."""
    _, page, _, rid = await request(world)
    order = (await world.guard.post(page + "/start")).json()["order_id"]
    world.razorpay.customer_pays(order, "failed")
    world.razorpay.customer_pays(order, "authorized")
    world.razorpay.customer_pays(order, "captured")
    world.razorpay.refuse_capture = True  # an order can be captured once
    await upkeep(world)
    assert await status(world, rid) == "paid"


async def test_a_wrong_amount_raises_one_alert_not_one_every_two_minutes(world: World):
    owner, page, _, rid = await request(world)
    order = (await world.guard.post(page + "/start")).json()["order_id"]
    world.razorpay.customer_pays(order, amount=100)
    for _ in range(4):
        await upkeep(world)
    alerts = await world.rows(
        "SELECT 1 FROM alerts WHERE kind = 'payment_mismatch' AND tenant_id = :t", t=owner.tenant_id
    )
    assert len(alerts) == 1 and await status(world, rid) == "open"


async def test_paid_just_after_it_was_cancelled(world: World):
    """The customer had the payment window open. The money is there, so it has to show, webhook or not."""
    owner, page, _, rid = await request(world)
    order = (await world.guard.post(page + "/start")).json()["order_id"]
    await world.guard.post(f"/guard/payments/requests/{rid}/cancel", json={}, headers=owner.approvals())
    world.razorpay.customer_pays(order)
    await upkeep(world)
    assert await status(world, rid) == "paid"
    [n] = await world.rows(
        "SELECT body FROM notifications WHERE kind = 'payment' AND tenant_id = :t", t=owner.tenant_id
    )
    assert "cancelled" in n["body"]


async def test_a_confirmed_payment_that_falls_through_opens_the_page_again(world: World):
    _, page, _, rid = await request(world)
    order = (await world.guard.post(page + "/start")).json()["order_id"]
    pid, sig = world.razorpay.customer_pays(order, "authorized")
    world.razorpay.refuse_capture = True
    body = {"razorpay_payment_id": pid, "razorpay_signature": sig}
    assert (await world.guard.post(page + "/confirm", json=body)).json() == {"status": "verifying"}
    world.razorpay.payments[pid]["status"] = "failed"
    await upkeep(world)
    assert await status(world, rid) == "open"  # they can try again
    assert (await world.guard.post(page + "/start")).status_code == 200


@pytest.mark.parametrize("sig", ["é" * 64, "", "0" * 63 + "é"])
async def test_odd_signatures_are_refused_calmly(world: World, sig):
    _, page, hook_path, _ = await request(world)
    await world.guard.post(page + "/start")
    r = await world.guard.post(page + "/confirm", json={"razorpay_payment_id": "pay_x", "razorpay_signature": sig})
    assert r.status_code == 400
    r = await world.guard.post(
        hook_path, content=b"{}", headers={"x-razorpay-signature": sig.encode(), "x-razorpay-event-id": "e"}
    )
    assert r.status_code == 400


async def test_a_real_account_is_used_before_the_practice_one(world: World):
    owner = await world.workspace()
    r = await world.guard.post(
        "/guard/payments/accounts", json={"kind": "simulated", "label": "Practice"}, headers=owner.approvals()
    )
    assert r.status_code == 201
    ids = await world.money(owner)
    r = await world.guard.post(
        "/guard/payments/requests",
        headers=owner.approvals(),
        json={"customer": "Asha", "amount": 10, "description": "Logo"},
    )
    [row] = await world.rows(
        "SELECT account_id FROM payment_requests WHERE id = CAST(:r AS uuid)", r=r.json()["id"]
    )
    assert str(row["account_id"]) == ids["razorpay"]


async def test_an_order_razorpay_refuses_is_not_called_an_outage(world: World):
    _, page, _, _ = await request(world)
    world.razorpay.trouble = ["refuse"]
    r = await world.guard.post(page + "/start")
    assert r.status_code == 409 and "try again in a minute" not in r.json()["detail"]
    _ = json, uuid4, FakeRazorpay


# ------------------------------------------------------------------ giving money back


async def paid(w: World, amount: float = 1000):
    """A request the customer has paid. Returns (owner, account id, request id, payment id)."""
    owner, page, hook_path, rid = await request(w, amount)
    order = (await w.guard.post(page + "/start")).json()["order_id"]
    pid, sig = w.razorpay.customer_pays(order)
    r = await w.guard.post(page + "/confirm", json={"razorpay_payment_id": pid, "razorpay_signature": sig})
    assert r.json() == {"status": "paid"}
    return owner, hook_path.rsplit("/", 1)[1], rid, pid


async def give_back(w: World, who, rid: str, amount=None, key=None, **kw):
    return await w.guard.post(
        f"/guard/payments/requests/{rid}/refund",
        headers=who.approvals(**kw),
        json={"refund_id": key or str(uuid4()), "amount": amount, "reason": "Did not like it"},
    )


async def refunds(w: World, rid: str) -> list[tuple[str, int]]:
    rows = await w.rows(
        "SELECT status, amount_minor FROM refunds WHERE request_id = CAST(:r AS uuid) ORDER BY created_at", r=rid
    )
    return [(r["status"], r["amount_minor"]) for r in rows]


async def test_refund_in_parts_and_never_more_than_was_paid(world: World):
    owner, _, rid, pid = await paid(world)
    assert (await give_back(world, owner, rid, 300)).status_code == 201
    r = await give_back(world, owner, rid, 701)
    assert r.status_code == 409 and "₹700.00 of it is left" in r.json()["detail"]
    assert (await give_back(world, owner, rid)).json()["amount_minor"] == 70000  # empty means: the rest
    assert (await give_back(world, owner, rid, 1)).status_code == 409
    assert await refunds(world, rid) == [("processed", 30000), ("processed", 70000)]
    assert sum(f["amount"] for f in world.razorpay.refunds.values()) == 100000 and pid


async def test_pressing_refund_many_times_refunds_once(world: World):
    owner, _, rid, _ = await paid(world)
    key = str(uuid4())
    got = await asyncio.gather(*(give_back(world, owner, rid, 400, key) for _ in range(6)))
    assert {r.status_code for r in got} == {201}
    assert len(world.razorpay.refunds) == 1 and len(await refunds(world, rid)) == 1
    # and different refunds at the same moment do not fit twice into what is left
    got = await asyncio.gather(*(give_back(world, owner, rid, 400) for _ in range(4)))
    assert sorted(r.status_code for r in got) == [201, 409, 409, 409]


async def test_only_an_approver_with_a_fresh_sign_in_refunds(world: World):
    owner, _, rid, _ = await paid(world)
    admin = await world.add_member(owner, "admin")
    assert (await give_back(world, admin, rid)).status_code == 403
    assert (await give_back(world, owner, rid, age_s=901)).json()["step_up"] is True
    stranger = await world.workspace()
    assert (await give_back(world, stranger, rid)).status_code == 404
    assert world.razorpay.refunds == {}


async def test_a_lost_answer_to_a_refund(world: World):
    owner, _, rid, _ = await paid(world)
    world.razorpay.trouble = ["lost answer"]
    assert (await give_back(world, owner, rid, 250)).json()["status"] == "unknown"
    assert (await give_back(world, owner, rid, 800)).status_code == 409  # it may have happened, so it counts
    await upkeep(world, "refunds")
    assert await refunds(world, rid) == [("processed", 25000)] and len(world.razorpay.refunds) == 1


async def test_a_refund_that_never_arrived_is_sent_again_and_then_given_up(world: World):
    owner, _, rid, _ = await paid(world)
    world.razorpay.trouble = ["down"]
    assert (await give_back(world, owner, rid, 250)).json()["status"] == "unknown"
    world.razorpay.trouble = ["", "down"]
    await upkeep(world, "refunds")
    await world.run_sql("UPDATE refunds SET created_at = now() - interval '2 hours'")
    await upkeep(world, "refunds")
    assert await refunds(world, rid) == [("failed", 25000)]
    assert (await give_back(world, owner, rid)).json()["amount_minor"] == 100000


async def test_refunds_made_in_razorpays_dashboard_are_counted(world: World):
    owner, acc, rid, pid = await paid(world)
    theirs = {"id": "rfnd_1", "entity": "refund", "amount": 60000, "payment_id": pid, "status": "processed"}
    await hook(world, acc, "refund.processed", theirs)
    await hook(world, acc, "refund.created", theirs | {"status": "pending"})  # out of order
    assert await refunds(world, rid) == [("processed", 60000)]
    assert (await give_back(world, owner, rid, 500)).status_code == 409


async def test_a_pending_refund_that_fails_later(world: World):
    owner, acc, rid, _ = await paid(world)
    world.razorpay.refund_status = "pending"
    assert (await give_back(world, owner, rid)).json()["status"] == "pending"
    [f] = world.razorpay.refunds.values()
    await hook(world, acc, "refund.failed", f | {"status": "failed"})
    assert await refunds(world, rid) == [("failed", 100000)]
    bodies = await world.rows("SELECT body FROM notifications WHERE tenant_id = :t", t=owner.tenant_id)
    assert any("refund" in b["body"] and "did not go through" in b["body"] for b in bodies)


async def test_an_agent_can_ask_for_a_refund(world: World):
    owner, _, rid, _ = await paid(world)
    agent = await world.agent(owner)
    call = ("refund_payment", {"request_id": rid, "amount": 400, "reason": "Late delivery"})
    world.models.script = [says("", call), says("", ("check_payment", {"request_id": rid})), says("Done.")]
    await world.chat(owner, agent, "give Asha 400 back")
    [a] = await world.waiting(owner)
    assert a["summary"] == "Refund ₹400.00 of ₹1,000.00 to Asha: Late delivery" and world.razorpay.refunds == {}
    assert a["scopes_offered"] == ["once"]
    assert (await world.answer(owner, a)).status_code == 200
    assert await refunds(world, rid) == [("processed", 40000)]
    assert "₹400.00 of it was refunded" in world.models.asked()[-1].messages[-1].content


async def test_refunding_a_practice_payment(world: World):
    owner = await world.workspace()
    await world.guard.post(
        "/guard/payments/accounts", json={"kind": "simulated", "label": "Practice"}, headers=owner.approvals()
    )
    r = await world.guard.post(
        "/guard/payments/requests",
        headers=owner.approvals(),
        json={"customer": "Asha", "amount": 10, "description": "Logo"},
    )
    page = "/guard/pay/" + r.json()["pay_link"].rsplit("/", 1)[1]
    await world.guard.post(page + "/start")
    await world.guard.post(page + "/simulate")
    assert (await give_back(world, owner, r.json()["id"])).json()["status"] == "processed"
