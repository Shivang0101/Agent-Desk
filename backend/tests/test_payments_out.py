"""Paying a vendor: who can approve, the limits, and never paying twice."""

import asyncio

import pytest
from conftest import World, settings
from fakes import FakeRazorpay, says

from app.db import Db
from app.guard.service import CallIn, Refused
from app.settings import ConfigError

PAY = ("pay_vendor", {"payee": "Paper Co", "amount": 500, "purpose": "Invoice 42"})


async def ask_to_pay(w: World, owner, agent=None, args=None):
    """An agent asks to pay, and stops until a person answers. Returns (agent, thread, approval)."""
    agent = agent or await w.agent(owner)
    w.models.script = [says("", ("pay_vendor", {**PAY[1], **(args or {})})), says("Reported.")]
    thread = await w.chat(owner, agent, "please pay the paper invoice")
    waiting = await w.waiting(owner)
    return agent, thread, waiting[0] if waiting else None


async def test_a_person_approves_and_it_is_paid_once(world: World):
    owner = await world.workspace()
    await world.money(owner)
    _, thread, a = await ask_to_pay(world, owner)
    assert a["summary"] == "Pay ₹500.00 to Paper Co for Invoice 42"
    assert world.razorpay.payouts == {}  # nothing moves before the answer
    assert (await world.answer(owner, a)).status_code == 200
    [p] = await world.rows("SELECT * FROM payouts WHERE tenant_id = :t", t=owner.tenant_id)
    assert (p["status"], p["amount_minor"], p["approval_id"]) == (
        "processed",
        50000,
        __import__("uuid").UUID(a["id"]),
    )
    [sent] = world.razorpay.bodies.values()
    assert (
        sent["amount"] == 50000
        and sent["fund_account_id"] == "fa_00000000000001"
        and sent["narration"] == "Invoice 42"
    )
    assert await world.replies(owner, thread) == ["Reported."]
    assert (await world.answer(owner, a)).status_code == 409  # the same approval cannot be used again


async def test_refusing_pays_nothing(world: World):
    owner = await world.workspace()
    await world.money(owner)
    _, thread, a = await ask_to_pay(world, owner)
    assert (await world.answer(owner, a, "deny", note="wrong month")).status_code == 200
    assert world.razorpay.payouts == {}
    assert "wrong month" in world.models.asked()[-1].messages[-1].content


# ------------------------------------------------------------------ approvals cannot be faked


async def test_the_api_sign_in_is_not_accepted_by_the_guard(world: World):
    owner = await world.workspace()
    await world.money(owner)
    _, _, a = await ask_to_pay(world, owner)
    body = {"decision": "allow", "digest": a["digest"]}
    # What the api holds: people's everyday tokens. None of them may approve.
    assert (
        await world.guard.post(f"/guard/approvals/{a['id']}", json=body, headers=owner.everyday())
    ).status_code == 401
    assert (await world.guard.get("/guard/approvals", headers=owner.everyday())).status_code == 401
    # The approvals token is refused by the api in turn, so the api never gets to hold one.
    assert (await world.api.get("/v1/me", headers=owner.approvals())).status_code == 401
    assert world.razorpay.payouts == {}


async def test_the_internal_token_cannot_approve(world: World):
    """The old design's hole: one shared key was enough to approve a payment."""
    owner = await world.workspace()
    await world.money(owner)
    _, _, a = await ask_to_pay(world, owner)
    internal = {"x-internal-token": "internal-test-token"}
    for path in (
        f"/guard/approvals/{a['id']}",
        f"/internal/approvals/{a['id']}",
        f"/internal/approvals/{a['id']}/resolve",
        "/internal/admin/limits",
    ):
        r = await world.guard.post(
            path, json={"decision": "allow", "digest": a["digest"], "member_id": str(owner.id)}, headers=internal
        )
        assert r.status_code in (401, 404), path
    [row] = await world.rows("SELECT * FROM decisions WHERE session_id = CAST(:s AS uuid)", s=a["session_id"])
    call = CallIn(
        tenant_id=owner.tenant_id,
        session_id=a["session_id"],
        call_id=row["call_id"],
        tool="pay_vendor",
        args=PAY[1],
    )
    with pytest.raises(Refused, match="not been approved"):
        await world.svc.execute(call)
    assert world.razorpay.payouts == {}


@pytest.mark.parametrize("who", ["api", "worker"])
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE approvals SET status = 'allowed'",
        "INSERT INTO approvers (tenant_id, member_id) SELECT tenant_id, id FROM members",
        "UPDATE members SET subject = 'attacker'",
        "INSERT INTO invites (tenant_id, member_id, code_hash, expires_at) SELECT tenant_id, id, 'x', now() FROM members",
        "UPDATE payment_limits SET daily_minor = 99999999999",
        "INSERT INTO payees (tenant_id, account_id, name, fund_account_id) SELECT tenant_id, id, 'Attacker', 'fa_x' FROM payment_accounts",
        "SELECT * FROM vault_secrets",
        "UPDATE decisions SET effect = 'allow'",
        "UPDATE agents SET status = 'active'",
    ],
)
async def test_the_database_refuses_the_other_services(world: World, who: str, sql: str):
    """Even with full control of the api's or the worker's database login, these are out of reach."""
    owner = await world.workspace()
    db: Db = world.api_db if who == "api" else world.worker_db
    with pytest.raises(Exception, match="permission denied"):
        async with db.member(owner.tenant_id, owner.id) as tx:
            await tx.run(sql)


async def test_an_approval_event_written_by_someone_else_changes_nothing(world: World):
    """The worker reads answers from the event log, which the api can write. The guard checks its own table."""
    owner = await world.workspace()
    await world.money(owner)
    _, _, a = await ask_to_pay(world, owner)
    from app.sessions import append, wake

    [d] = await world.rows("SELECT call_id FROM decisions WHERE session_id = CAST(:s AS uuid)", s=a["session_id"])
    async with world.api_db.member(owner.tenant_id, owner.id) as tx:
        await append(
            tx,
            owner.tenant_id,
            __import__("uuid").UUID(a["session_id"]),
            [("approval_resolved", {"call_id": d["call_id"], "decision": "allow"})],
        )
        await wake(tx, owner.tenant_id, __import__("uuid").UUID(a["session_id"]))
    await world.work()
    assert world.razorpay.payouts == {}


async def test_only_approvers_and_only_with_a_fresh_sign_in(world: World):
    owner = await world.workspace()
    await world.money(owner)
    admin = await world.add_member(owner, "admin")
    _, _, a = await ask_to_pay(world, owner)
    r = await world.answer(admin, a)
    assert r.status_code == 403 and "approver" in r.json()["detail"]
    r = await world.answer(owner, a, age_s=3600)  # signed in an hour ago: an open tab is not enough
    assert r.status_code == 403 and r.json()["step_up"] is True
    assert world.razorpay.payouts == {}
    assert (await world.answer(owner, a, age_s=60)).status_code == 200


async def test_the_answer_must_match_what_was_shown(world: World):
    owner = await world.workspace()
    await world.money(owner)
    _, _, a = await ask_to_pay(world, owner)
    assert (await world.answer(owner, {**a, "digest": "0" * 64})).status_code == 409


async def test_no_rule_or_earlier_yes_skips_the_question(world: World):
    owner = await world.workspace()
    await world.money(owner)
    for scope in ("admin", "member"):
        r = await world.guard.post(
            "/guard/rules",
            json={"scope": scope, "tool_pattern": "*", "effect": "allow"},
            headers=owner.approvals(),
        )
        assert r.status_code == 201
    agent, _, a = await ask_to_pay(world, owner)
    assert a["scopes_offered"] == ["once"]
    assert (await world.answer(owner, a, scope="always")).status_code == 422
    assert (await world.answer(owner, a)).status_code == 200
    _, _, again = await ask_to_pay(world, owner, agent)
    assert again and "exactly ₹500.00" in again["warning"]  # and it points out the possible double


async def test_changed_arguments_do_not_run(world: World):
    owner = await world.workspace()
    await world.money(owner)
    _, _, a = await ask_to_pay(world, owner)
    [d] = await world.rows("SELECT call_id FROM decisions WHERE session_id = CAST(:s AS uuid)", s=a["session_id"])
    await world.guard.post(
        f"/guard/approvals/{a['id']}", headers=owner.approvals(), json={"decision": "allow", "digest": a["digest"]}
    )
    with pytest.raises(Refused):
        await world.svc.execute(
            CallIn(
                tenant_id=owner.tenant_id,
                session_id=a["session_id"],
                call_id=d["call_id"],
                tool="pay_vendor",
                args={**PAY[1], "amount": 999},
            )
        )
    assert world.razorpay.payouts == {}


# ------------------------------------------------------------------ limits


@pytest.mark.parametrize(
    "amount,why", [(1500, "per payment"), (0, "positive"), (-5, "positive"), (10.001, "two decimals")]
)
async def test_amounts_that_are_refused(world: World, amount, why):
    owner = await world.workspace()
    await world.money(owner)
    _, _, a = await ask_to_pay(world, owner, args={"amount": amount})
    assert a is None
    assert why in world.models.asked()[-1].messages[-1].content


async def test_unknown_payee_and_no_limit_are_refused(world: World):
    owner = await world.workspace()
    await world.money(owner)
    assert (await ask_to_pay(world, owner, args={"payee": "Attacker Ltd"}))[2] is None
    other = await world.workspace()
    await world.money(other)
    await world.run_sql("DELETE FROM payment_limits WHERE tenant_id = :t", t=other.tenant_id)
    assert (await ask_to_pay(world, other))[2] is None


async def test_the_workspace_limit_counts_all_agents_together(world: World):
    owner = await world.workspace()
    await world.money(owner, per=1000, daily=1200, monthly=5000)
    one, two = await world.agent(owner, "One"), await world.agent(owner, "Two")
    _, _, a = await ask_to_pay(world, owner, one, {"amount": 800})
    await world.answer(owner, a)
    _, _, b = await ask_to_pay(world, owner, two, {"amount": 800})
    assert b is None and "daily limit" in world.models.asked()[-1].messages[-1].content


async def test_an_agent_can_have_a_tighter_limit(world: World):
    owner = await world.workspace()
    await world.money(owner)
    agent = await world.agent(owner)
    await world.guard.put(
        "/guard/payments/limits",
        headers=owner.approvals(),
        json={"agent_id": agent["id"], "per_payment": 100, "daily": 100, "monthly": 100},
    )
    assert (await ask_to_pay(world, owner, agent))[2] is None


async def test_limits_are_checked_again_when_paying(world: World):
    """Two payments that each fit, approved at the same moment, must not both go out if they do not fit together."""
    owner = await world.workspace()
    await world.money(owner, per=1000, daily=1000, monthly=5000)
    one, two = await world.agent(owner, "One"), await world.agent(owner, "Two")
    _, _, a = await ask_to_pay(world, owner, one, {"amount": 700})
    await ask_to_pay(world, owner, two, {"amount": 600, "purpose": "Invoice 43"})
    both = await world.waiting(owner)
    assert len(both) == 2
    for x in both:
        r = await world.guard.post(
            f"/guard/approvals/{x['id']}",
            headers=owner.approvals(),
            json={"decision": "allow", "digest": x["digest"]},
        )
        assert r.status_code == 200
    calls = []
    for x in both:
        [d] = await world.rows(
            "SELECT d.call_id, e.payload->'args' AS args FROM decisions d JOIN events e ON e.session_id = d.session_id AND e.type = 'tool_call' "
            "WHERE d.session_id = CAST(:s AS uuid)",
            s=x["session_id"],
        )
        calls.append(
            CallIn(
                tenant_id=owner.tenant_id,
                session_id=x["session_id"],
                call_id=d["call_id"],
                tool="pay_vendor",
                args=d["args"],
            )
        )
    check = world.svc.payments.over_limit

    async def slow_check(*args):  # leave time for the other payment to slip in between checking and saving
        answer = await check(*args)
        await asyncio.sleep(0.2)
        return answer

    world.svc.payments.over_limit = slow_check  # type: ignore[method-assign]
    results = await asyncio.gather(*(world.svc.execute(c) for c in calls))
    assert sorted(r["is_error"] for r in results) == [False, True]
    assert len(world.razorpay.payouts) == 1


# ------------------------------------------------------------------ never twice


async def test_running_the_same_call_many_times_pays_once(world: World):
    owner = await world.workspace()
    await world.money(owner)
    _, _, a = await ask_to_pay(world, owner)
    [d] = await world.rows("SELECT call_id FROM decisions WHERE session_id = CAST(:s AS uuid)", s=a["session_id"])
    await world.guard.post(
        f"/guard/approvals/{a['id']}", headers=owner.approvals(), json={"decision": "allow", "digest": a["digest"]}
    )
    call = CallIn(
        tenant_id=owner.tenant_id, session_id=a["session_id"], call_id=d["call_id"], tool="pay_vendor", args=PAY[1]
    )
    results = await asyncio.gather(*(world.svc.execute(call) for _ in range(5)), return_exceptions=True)
    assert not [r for r in results if isinstance(r, Exception)]
    assert len(world.razorpay.payouts) == 1
    assert (await world.rows("SELECT count(*) AS n FROM payouts WHERE tenant_id = :t", t=owner.tenant_id))[0][
        "n"
    ] == 1


async def test_a_lost_answer_is_unknown_not_failed_and_is_settled_without_paying_again(world: World):
    owner = await world.workspace()
    await world.money(owner, daily=1000)
    world.razorpay.trouble = ["lost answer"]
    agent, _, a = await ask_to_pay(world, owner)
    await world.answer(owner, a)
    [p] = await world.rows("SELECT * FROM payouts WHERE tenant_id = :t", t=owner.tenant_id)
    assert p["status"] == "unknown" and len(world.razorpay.payouts) == 1
    assert "may have gone through" in world.models.asked()[-1].messages[-1].content
    # It still uses up the limit: 500 of 1000 are spoken for.
    assert (await ask_to_pay(world, owner, agent, {"amount": 600}))[2] is None
    await world.run_sql("UPDATE payouts SET updated_at = now() - interval '2 minutes' WHERE id = :id", id=p["id"])
    await world.svc.payments.settle()
    [p] = await world.rows("SELECT * FROM payouts WHERE id = :id", id=p["id"])
    assert p["status"] == "processed" and len(world.razorpay.payouts) == 1  # asked again with the same key
    [n] = await world.rows(
        "SELECT body FROM notifications WHERE kind = 'payment' AND tenant_id = :t", t=owner.tenant_id
    )
    assert "went through" in n["body"]


async def test_a_payment_nobody_confirms_goes_to_a_person(world: World):
    owner = await world.workspace()
    await world.money(owner)
    world.razorpay.trouble = ["down"]
    _, _, a = await ask_to_pay(world, owner)
    await world.answer(owner, a)
    await world.run_sql(
        "UPDATE payouts SET created_at = now() - interval '2 hours', updated_at = now() - interval '2 hours' WHERE tenant_id = :t",
        t=owner.tenant_id,
    )
    before = len(world.razorpay.calls)
    await world.svc.payments.settle()
    await world.svc.payments.settle()
    assert len(world.razorpay.calls) == before  # too old to send again safely
    notes = await world.rows(
        "SELECT body FROM notifications WHERE kind = 'payment' AND tenant_id = :t", t=owner.tenant_id
    )
    assert len(notes) == 1 and "never confirmed" in notes[0]["body"]
    [p] = await world.rows("SELECT * FROM payouts WHERE tenant_id = :t", t=owner.tenant_id)
    r = await world.guard.post(
        f"/guard/payments/payouts/{p['id']}/outcome", json={"paid": False}, headers=owner.approvals()
    )
    assert r.json() == {"status": "failed"}


async def test_a_clear_refusal_is_failed_and_frees_the_limit(world: World):
    owner = await world.workspace()
    await world.money(owner, daily=1000)
    world.razorpay.trouble = ["refuse"]
    agent, _, a = await ask_to_pay(world, owner)
    await world.answer(owner, a)
    [p] = await world.rows("SELECT * FROM payouts WHERE tenant_id = :t", t=owner.tenant_id)
    assert (p["status"], p["error"]) == ("failed", "The fund account is not valid")
    assert (await ask_to_pay(world, owner, agent, {"amount": 900}))[2] is not None


async def test_payout_webhooks_update_once_and_final_states_stay(world: World):
    owner = await world.workspace()
    ids = await world.money(owner)
    world.razorpay.payout_status = "processing"
    _, _, a = await ask_to_pay(world, owner)
    await world.answer(owner, a)
    [remote] = world.razorpay.payouts.values()
    url = f"/guard/webhooks/razorpay/{ids['razorpayx']}"

    async def status() -> str:
        return (await world.rows("SELECT status FROM payouts WHERE tenant_id = :t", t=owner.tenant_id))[0][
            "status"
        ]

    assert await status() == "processing"
    raw, headers = world.razorpay.event("payout.processed", {**remote, "status": "processed"}, "evt_1")
    assert (await world.guard.post(url, content=raw, headers=headers)).json() == {"result": "ok"}
    assert (await world.guard.post(url, content=raw, headers=headers)).json() == {"result": "already handled"}
    raw, headers = world.razorpay.event("payout.initiated", {**remote, "status": "processing"}, "evt_0")  # late
    await world.guard.post(url, content=raw, headers=headers)
    assert await status() == "processed"
    assert (
        len(
            await world.rows(
                "SELECT 1 FROM notifications WHERE kind = 'payment' AND tenant_id = :t", t=owner.tenant_id
            )
        )
        == 1
    )


async def test_one_approval_can_never_carry_two_payouts(world: World):
    owner = await world.workspace()
    await world.money(owner)
    _, _, a = await ask_to_pay(world, owner)
    await world.answer(owner, a)
    with pytest.raises(Exception, match="unique|duplicate"):
        await world.run_sql(
            "INSERT INTO payouts (tenant_id, session_id, call_id, approval_id, account_id, payee_id, amount_minor, currency, purpose, request) "
            "SELECT tenant_id, session_id, 'other', approval_id, account_id, payee_id, 1, 'INR', 'x', '{}' FROM payouts WHERE tenant_id = :t",
            t=owner.tenant_id,
        )


# ------------------------------------------------------------------ keys


async def test_live_keys_are_refused(world: World):
    owner = await world.workspace()
    r = await world.guard.post(
        "/guard/payments/accounts",
        headers=owner.approvals(),
        json={"kind": "razorpay", "label": "live", "key_id": "rzp_live_abcdefgh123456", "key_secret": "x"},
    )
    assert r.status_code == 422 and "test keys" in r.json()["detail"]


async def test_secrets_are_not_readable_in_the_database(world: World):
    owner = await world.workspace()
    await world.money(owner)
    rows = await world.rows(
        "SELECT ciphertext, wrapped_key FROM vault_secrets WHERE tenant_id = :t", t=owner.tenant_id
    )
    assert len(rows) == 4 and not any(FakeRazorpay.SECRET.encode() in bytes(r["ciphertext"]) for r in rows)


async def test_a_secret_moved_to_another_workspace_cannot_be_opened(world: World):
    a, b = await world.workspace(), await world.workspace()
    ids_a, ids_b = await world.money(a), await world.money(b)
    await world.run_sql(
        "UPDATE vault_secrets v SET ciphertext = o.ciphertext, wrapped_key = o.wrapped_key FROM vault_secrets o "
        "WHERE v.owner_id = CAST(:b AS uuid) AND o.owner_id = CAST(:a AS uuid) AND v.name = o.name",
        a=ids_a["razorpay"],
        b=ids_b["razorpay"],
    )
    from uuid import UUID

    from fastapi import HTTPException

    with pytest.raises(HTTPException, match="MASTER_KEY"):
        async with world.guard_db.tenant(b.tenant_id) as tx:
            await world.svc.vault.get(tx, b.tenant_id, "payment_account", UUID(ids_b["razorpay"]), "key_secret")


# ------------------------------------------------------------------ starting with the wrong settings


@pytest.mark.parametrize(
    "service,extra",
    [
        ("api", {"internal_token": "x"}),
        ("api", {"master_key": "x"}),
        ("api", {"anthropic_api_key": "x"}),
        ("worker", {"master_key": "x"}),
        ("worker", {"kms_key_id": "x"}),
        ("api", {"db_user": "app_guard"}),
        ("guard", {"oidc_approvals_client_id": "console"}),
    ],
)
def test_services_refuse_each_others_secrets(service, extra):
    with pytest.raises(ConfigError):
        settings(service, **extra).check(service)
