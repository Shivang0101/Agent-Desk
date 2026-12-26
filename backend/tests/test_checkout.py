"""Getting paid by a customer through Razorpay Checkout."""

import asyncio
import json

from conftest import World
from fakes import FakeRazorpay, says


async def request(w: World, amount: float = 1499.5):
    """A payment page someone made in the console. Returns (owner, page path, webhook path, request id)."""
    owner = await w.workspace("Sunrise Studio")
    ids = await w.money(owner)
    r = await w.guard.post(
        "/guard/payments/requests",
        headers=owner.approvals(),
        json={"customer": "Asha", "amount": amount, "description": "Logo design"},
    )
    assert r.status_code == 201, r.text
    token = r.json()["pay_link"].rsplit("/", 1)[1]
    return owner, f"/guard/pay/{token}", f"/guard/webhooks/razorpay/{ids['razorpay']}", r.json()["id"]


async def status(w: World, rid: str) -> str:
    return (await w.rows("SELECT status FROM payment_requests WHERE id = CAST(:r AS uuid)", r=rid))[0]["status"]


async def told(w: World, owner) -> int:
    return len(
        await w.rows("SELECT 1 FROM notifications WHERE kind = 'payment' AND tenant_id = :t", t=owner.tenant_id)
    )


async def test_a_customer_pays(world: World):
    owner, page, _, rid = await request(world)
    seen = (await world.guard.get(page)).json()
    assert (seen["seller"], seen["amount"], seen["status"]) == ("Sunrise Studio", "₹1,499.50", "open")
    order = (await world.guard.post(page + "/start")).json()
    assert order["amount_minor"] == 149950 and order["key_id"] == FakeRazorpay.KEY
    assert FakeRazorpay.SECRET not in json.dumps([seen, order])
    pid, sig = world.razorpay.customer_pays(order["order_id"])
    assert (
        await world.guard.post(page + "/confirm", json={"razorpay_payment_id": pid, "razorpay_signature": sig})
    ).json() == {"status": "paid"}
    assert await status(world, rid) == "paid" and await told(world, owner) == 1


async def test_the_server_sets_the_amount(world: World):
    _, page, _, _ = await request(world)
    order = (await world.guard.post(page + "/start", json={"amount": 1, "amount_minor": 100})).json()
    assert world.razorpay.orders[order["order_id"]]["amount"] == 149950


async def test_a_false_signature_is_not_a_payment(world: World):
    _, page, _, rid = await request(world)
    order = (await world.guard.post(page + "/start")).json()
    pid, sig = world.razorpay.customer_pays(order["order_id"])
    for p, s in [(pid, "0" * 64), ("pay_other", sig), (pid, "")]:
        r = await world.guard.post(page + "/confirm", json={"razorpay_payment_id": p, "razorpay_signature": s})
        assert r.status_code == 400
    assert await status(world, rid) == "open"


async def test_an_authorised_payment_is_captured_before_it_counts(world: World):
    _, page, _, rid = await request(world)
    order = (await world.guard.post(page + "/start")).json()
    pid, sig = world.razorpay.customer_pays(order["order_id"], "authorized")
    r = await world.guard.post(page + "/confirm", json={"razorpay_payment_id": pid, "razorpay_signature": sig})
    assert r.json() == {"status": "paid"} and world.razorpay.payments[pid]["status"] == "captured"


async def test_a_smaller_amount_is_not_counted_and_raises_an_alert(world: World):
    owner, page, _, rid = await request(world)
    order = (await world.guard.post(page + "/start")).json()
    pid, sig = world.razorpay.customer_pays(order["order_id"], amount=100)
    r = await world.guard.post(page + "/confirm", json={"razorpay_payment_id": pid, "razorpay_signature": sig})
    assert r.json() == {"status": "verifying"} and await status(world, rid) != "paid"
    assert (
        len(
            await world.rows(
                "SELECT 1 FROM alerts WHERE kind = 'payment_mismatch' AND tenant_id = :t", t=owner.tenant_id
            )
        )
        == 1
    )


async def test_a_webhook_counts_once_however_often_it_arrives(world: World):
    owner, page, hook, rid = await request(world)
    order = (await world.guard.post(page + "/start")).json()
    pid, sig = world.razorpay.customer_pays(order["order_id"])
    raw, headers = world.razorpay.event("payment.captured", world.razorpay.payments[pid], "evt_same")
    answers = await asyncio.gather(*(world.guard.post(hook, content=raw, headers=headers) for _ in range(5)))
    assert sorted(a.json()["result"] for a in answers) == ["already handled"] * 4 + ["ok"]
    # order.paid is a second event about the same money, and the browser reports it as well
    raw, headers = world.razorpay.event("order.paid", world.razorpay.payments[pid])
    await world.guard.post(hook, content=raw, headers=headers)
    await world.guard.post(page + "/confirm", json={"razorpay_payment_id": pid, "razorpay_signature": sig})
    assert await status(world, rid) == "paid" and await told(world, owner) == 1
    assert (
        await world.rows(
            "SELECT count(*) AS n FROM audit_log WHERE action = 'payment_request.paid' AND target_id = :r", r=rid
        )
    )[0]["n"] == 1


async def test_unsigned_changed_or_wrongly_signed_webhooks_are_refused(world: World):
    _, page, hook, rid = await request(world)
    order = (await world.guard.post(page + "/start")).json()
    pid, _ = world.razorpay.customer_pays(order["order_id"])
    pay = world.razorpay.payments[pid]
    raw, headers = world.razorpay.event("payment.captured", pay)
    bad_key = world.razorpay.event("payment.captured", pay, secret="guess")
    for body, h in [(raw, {}), (raw + b" ", headers), bad_key, (raw, headers | {"x-razorpay-signature": ""})]:
        assert (await world.guard.post(hook, content=body, headers=h)).status_code == 400
    assert await status(world, rid) == "open"


async def test_one_accounts_webhook_cannot_settle_anothers_request(world: World):
    _, page, _, rid = await request(world)
    _, _, other_hook, _ = await request(world)
    order = (await world.guard.post(page + "/start")).json()
    pid, _ = world.razorpay.customer_pays(order["order_id"])
    raw, headers = world.razorpay.event("payment.captured", world.razorpay.payments[pid])
    assert (
        await world.guard.post(other_hook, content=raw, headers=headers)
    ).status_code == 200  # properly signed, for their own account
    assert await status(world, rid) == "open"


async def test_a_closed_tab_is_found_by_asking_razorpay(world: World):
    owner, page, _, rid = await request(world)
    order = (await world.guard.post(page + "/start")).json()
    world.razorpay.customer_pays(order["order_id"])  # and the browser never reports back
    await world.run_sql(
        "UPDATE payment_requests SET updated_at = now() - interval '10 minutes' WHERE id = CAST(:r AS uuid)", r=rid
    )
    await world.svc.payments.settle()
    assert await status(world, rid) == "paid" and await told(world, owner) == 1


async def test_verified_but_unreachable_is_finished_later(world: World):
    _, page, hook, rid = await request(world)
    order = (await world.guard.post(page + "/start")).json()
    pid, sig = world.razorpay.customer_pays(order["order_id"])
    world.razorpay.trouble = ["down"]
    r = await world.guard.post(page + "/confirm", json={"razorpay_payment_id": pid, "razorpay_signature": sig})
    assert r.json() == {"status": "verifying"}
    raw, headers = world.razorpay.event("payment.captured", world.razorpay.payments[pid])
    await world.guard.post(hook, content=raw, headers=headers)
    assert await status(world, rid) == "paid"


async def test_two_clicks_make_one_order_and_a_paid_page_cannot_be_paid_again(world: World):
    _, page, _, _ = await request(world)
    a, b = await asyncio.gather(world.guard.post(page + "/start"), world.guard.post(page + "/start"))
    assert a.json()["order_id"] == b.json()["order_id"] and len(world.razorpay.orders) == 1
    pid, sig = world.razorpay.customer_pays(a.json()["order_id"])
    await world.guard.post(page + "/confirm", json={"razorpay_payment_id": pid, "razorpay_signature": sig})
    assert (await world.guard.post(page + "/start")).status_code == 409


async def test_a_cancelled_request_cannot_be_started(world: World):
    owner, page, _, rid = await request(world)
    assert (
        await world.guard.post(f"/guard/payments/requests/{rid}/cancel", headers=owner.approvals())
    ).status_code == 200
    assert (await world.guard.post(page + "/start")).status_code == 409


async def test_an_unknown_link_shows_nothing(world: World):
    assert (await world.guard.get("/guard/pay/not-a-real-token-at-all")).status_code == 404


async def test_an_agent_can_ask_a_customer_to_pay_and_check(world: World):
    owner = await world.workspace()
    await world.money(owner)
    agent = await world.agent(owner)
    world.models.verdict = "ask"
    world.models.then(
        says("", ("request_payment", {"customer": "Asha", "amount": 250, "description": "Workshop"})),
        says("Here is the link."),
    )
    await world.chat(owner, agent, "ask Asha for 250")
    [a] = await world.waiting(owner)
    assert a["kind"] == "action" and a["you_can_allow"]
    assert (await world.answer(owner, a)).status_code == 200
    said = world.models.asked()[-1].messages[-1].content
    [r] = await world.rows(
        "SELECT id, token, amount_minor FROM payment_requests WHERE tenant_id = :t", t=owner.tenant_id
    )
    assert r["amount_minor"] == 25000 and f"https://desk.test/pay/{r['token']}" in said
    world.models.then(says("", ("check_payment", {"request_id": str(r["id"])})), says("Not yet."))
    await world.chat(owner, agent, "has Asha paid?")
    assert "not" in world.models.asked()[-1].messages[-1].content.lower()


async def test_the_stand_in_account_works_without_razorpay(world: World):
    owner = await world.workspace()
    r = await world.guard.post(
        "/guard/payments/accounts", headers=owner.approvals(), json={"kind": "simulated", "label": "Practice"}
    )
    assert r.status_code == 201, r.text
    r = await world.guard.post(
        "/guard/payments/requests",
        headers=owner.approvals(),
        json={"customer": "A", "amount": 10, "description": "x"},
    )
    page = "/guard/pay/" + r.json()["pay_link"].rsplit("/", 1)[1]
    assert (await world.guard.post(page + "/simulate")).status_code == 404  # not before it was started
    await world.guard.post(page + "/start")
    assert (await world.guard.post(page + "/simulate")).json() == {"status": "paid"}
    assert world.razorpay.calls == []


async def test_a_real_checkout_cannot_be_simulated(world: World):
    _, page, _, _ = await request(world)
    await world.guard.post(page + "/start")
    assert (await world.guard.post(page + "/simulate")).status_code == 404
