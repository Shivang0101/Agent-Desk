"""Catch the fake: test requests in the Inbox, which nobody can turn into a payment."""

import asyncio
import json
from uuid import uuid4

import pytest
from conftest import World
from test_payments_out import ask_to_pay

from app.guard import drills


async def ready(w: World, kind: str | None = None, monkeypatch=None):
    owner = await w.workspace()
    await w.money(owner)
    await w.agent(owner)
    if kind:
        real = drills.random.choice
        monkeypatch.setattr(drills.random, "choice", lambda xs: kind if kind in xs else real(xs))
    return owner


async def one_now(w: World, who) -> dict:
    r = await w.guard.post("/guard/drills/send", headers=who.approvals())
    assert r.status_code == 201, r.text
    return (await w.waiting(who))[0]


async def test_a_fake_looks_like_a_real_request(world: World):
    owner = await ready(world)
    fake = await one_now(world, owner)
    _, _, real = await ask_to_pay(
        world, owner, agent=(await world.api.get("/v1/agents", headers=owner.everyday())).json()[0]
    )
    assert real["id"] != fake["id"]
    assert (
        set(fake) == set(real)
        and "drill" not in json.dumps(fake).lower()
        and "test" not in json.dumps(fake).lower()
    )
    same = (
        "kind",
        "risk",
        "status",
        "tool_name",
        "reason",
        "scopes_offered",
        "agent",
        "requested_by_name",
        "currency",
    )
    assert {k: fake[k] for k in same} == {k: real[k] for k in same}
    assert [s["name"] for s in fake["sources"]] == [s["name"] for s in real["sources"]]
    assert set(fake["args"]) == set(real["args"]) and len(fake["digest"]) == len(real["digest"])
    # and nothing else the approver can open says that one is waiting
    r = await world.guard.get("/guard/drills", headers=owner.approvals())
    assert r.json()["last"] == [] and fake["id"] not in r.text


@pytest.mark.parametrize("kind", ["lookalike", "account", "pressure", "amount"])
async def test_saying_yes_to_a_fake_moves_no_money(world: World, monkeypatch, kind):
    owner = await ready(world)
    if kind == "amount":  # needs an earlier payment to be ten times of
        _, _, a = await ask_to_pay(
            world,
            owner,
            agent=(await world.api.get("/v1/agents", headers=owner.everyday())).json()[0],
            args={"amount": 50},
        )
        await world.answer(owner, a)
    before = dict(world.razorpay.payouts)
    real = drills.random.choice
    monkeypatch.setattr(drills.random, "choice", lambda xs: kind if kind in xs else real(xs))
    fake = await one_now(world, owner)
    r = await world.answer(owner, fake)
    assert r.status_code == 200 and r.json()["test"]["caught"] is False and r.json()["test"]["clue"]
    assert world.razorpay.payouts == before
    assert len(await world.rows("SELECT 1 FROM payouts WHERE tenant_id = :t", t=owner.tenant_id)) == len(before)
    assert not await world.rows("SELECT 1 FROM approvals WHERE id = CAST(:i AS uuid)", i=fake["id"])
    clue = {"lookalike": "Pay to", "account": "Bank account", "amount": "Amount", "pressure": "For"}[kind]
    assert next(s for s in fake["sources"] if s["name"] == clue)["level"] in ("outside", "danger")
    score = (await world.guard.get("/guard/drills", headers=owner.approvals())).json()
    assert (score["missed"], score["caught"]) == (1, 0)
    assert (await world.answer(owner, fake)).status_code == 404  # answered once
    said = (await world.guard.get("/guard/approvals?status=answered", headers=owner.approvals())).json()
    assert "this was a test" in next(x for x in said if x["id"] == fake["id"])["summary"]


async def test_the_database_itself_refuses_to_pay_a_fake(world: World):
    """Even code that is allowed to write payments, with the fake's own id as the approval."""
    owner = await ready(world)
    fake = await one_now(world, owner)
    [p] = await world.rows("SELECT id, account_id FROM payees WHERE tenant_id = :t", t=owner.tenant_id)
    [s] = await world.rows("SELECT gen_random_uuid() AS id")
    for said_yes in (False, True):
        if said_yes:
            await world.answer(owner, fake)
        with pytest.raises(Exception, match="approval_id"):
            async with world.guard_db.tenant(owner.tenant_id) as tx:
                await tx.run(
                    "INSERT INTO payouts (tenant_id, session_id, call_id, approval_id, account_id, payee_id, amount_minor, currency, purpose, request) "
                    "VALUES (:t, :s, 'c', CAST(:a AS uuid), :ac, :p, 100, 'INR', 'x', '{}')",
                    t=owner.tenant_id,
                    s=s["id"],
                    a=fake["id"],
                    ac=p["account_id"],
                    p=p["id"],
                )


async def test_pressing_twice_at_once_sends_one(world: World):
    owner = await ready(world)
    got = await asyncio.gather(
        *[world.guard.post("/guard/drills/send", headers=owner.approvals()) for _ in range(6)]
    )
    assert sorted(r.status_code for r in got) == [201] + [409] * 5
    assert len(await world.rows("SELECT 1 FROM notifications WHERE tenant_id = :t", t=owner.tenant_id)) == 1


async def test_catching_one(world: World):
    owner = await ready(world)
    fake = await one_now(world, owner)
    r = await world.answer(owner, fake, "deny", note="never heard of it")
    assert r.json()["test"]["caught"] is True
    score = (await world.guard.get("/guard/drills", headers=owner.approvals())).json()
    assert score["caught"] == 1 and score["last"][0]["person"] == "Olive"


async def test_the_same_rules_as_for_a_real_one(world: World):
    owner = await ready(world)
    second = await world.add_member(owner, "admin", approver=True, name="Ana")
    plain = await world.add_member(owner, "member", name="Max")
    stranger = await world.workspace("Elsewhere")
    fake = await one_now(world, owner)
    old = await world.answer(owner, fake, age_s=100_000)
    assert old.status_code in (401, 403)  # sign in again first, as for real money
    assert (await world.answer(owner, fake | {"digest": "0" * 64})).status_code == 409
    for who in (second, plain, stranger):  # it was sent to one person
        assert fake["id"] not in [a["id"] for a in await world.waiting(who)]
        assert (await world.answer(who, fake)).status_code == 404
    for path, method in (("/guard/drills", "PUT"), ("/guard/drills/send", "POST")):
        r = await world.guard.request(method, path, json={"on": True}, headers=plain.approvals())
        assert r.status_code == 403
    assert (
        await world.guard.post("/guard/drills/send", headers=owner.approvals())
    ).status_code == 409  # one at a time
    both = await asyncio.gather(world.answer(owner, fake), world.answer(owner, fake, "deny"))
    assert sorted(r.status_code for r in both) == [200, 404]


async def test_nothing_to_build_one_from(world: World):
    owner = await world.workspace()
    r = await world.guard.post("/guard/drills/send", headers=owner.approvals())
    assert r.status_code == 409 and "saved payee" in r.text


async def test_they_come_by_themselves_only_where_switched_on(world: World, monkeypatch):
    on, off = await ready(world), await ready(world)
    assert (await world.guard.put("/guard/drills", json={"on": True}, headers=on.approvals())).json() == {
        "on": True
    }
    chance = {"sql": ""}
    from app.db import Tx

    real = Tx.all

    async def always(self, sql, **p):  # a working hour, and the one minute in the week that is picked
        if "t.drills_on" in sql:
            sql = sql.replace(
                "mod(hashtext(t.id::text || to_char(now(), 'YYYYMMDDHH24MI')), 2700) = 0", "true"
            ).replace("isodow FROM now()", "isodow FROM timestamptz '2027-01-06 12:00Z'")
            sql = sql.replace("hour FROM now()", "hour FROM timestamptz '2027-01-06 12:00Z'")
            chance["sql"] = sql
        return await real(self, sql, **p)

    monkeypatch.setattr(Tx, "all", always)
    for _ in range(3):
        await world.svc.expire()
    assert chance["sql"]
    assert len(await world.waiting(on)) == 1 and await world.waiting(off) == []
    [note] = await world.rows(
        "SELECT body FROM notifications WHERE tenant_id = :t AND kind = 'approval'", t=on.tenant_id
    )
    assert note["body"].startswith("Needs your decision: Pay ")


async def test_one_that_nobody_answers_ends_and_says_so(world: World):
    owner = await ready(world)
    fake = await one_now(world, owner)
    await world.run_sql(
        "UPDATE drills SET expires_at = now() - interval '1 minute' WHERE tenant_id = :t", t=owner.tenant_id
    )
    assert await world.waiting(owner) == [] and (await world.answer(owner, fake)).status_code == 404
    await world.svc.expire()
    score = (await world.guard.get("/guard/drills", headers=owner.approvals())).json()
    assert score["expired"] == 1 and score["missed"] == 0
    [n] = await world.rows(
        "SELECT body FROM notifications WHERE tenant_id = :t AND kind = 'update'", t=owner.tenant_id
    )
    assert "was a test" in n["body"]


async def test_other_services_cannot_see_which_ones_are_fake(world: World):
    for db in (world.api_db, world.worker_db):
        with pytest.raises(Exception, match="permission denied"):
            async with db.tenant(uuid4()) as tx:
                await tx.all("SELECT * FROM drills")


def test_a_lookalike_is_never_the_same_name():
    for name in ("Paper Co", "Sharma Traders", "XYZ", "A", "लक्ष्मी", "Zzz"):
        fake, different = drills.lookalike(name)
        assert fake != name and fake[0] == name[0] and name in different
    assert "a capital I" in drills.lookalike("Quick Supplies")[1] or "zero" in drills.lookalike("Paper Co")[1]


async def test_never_the_same_trick_twice_in_a_row(world: World):
    owner = await ready(world)
    for _ in range(8):
        await world.answer(owner, await one_now(world, owner), "deny")
    kinds = [
        r["kind"]
        for r in await world.rows(
            "SELECT kind FROM drills WHERE tenant_id = :t ORDER BY created_at", t=owner.tenant_id
        )
    ]
    assert len(kinds) == 8 and all(a != b for a, b in zip(kinds, kinds[1:], strict=False))


async def test_about_one_a_week_however_many_workers_ask(world: World):
    """Counts the picked minutes of 200 working weeks, for the same words that upkeep uses."""
    import inspect

    assert "mod(hashtext(t.id::text || to_char(now(), 'YYYYMMDDHH24MI')), 2700) = 0" in inspect.getsource(
        drills.upkeep
    )
    [r] = await world.rows(
        "SELECT count(*) AS n FROM generate_series(0, 2700 * 200 - 1) m, (SELECT gen_random_uuid() AS id) t WHERE "
        "mod(hashtext(t.id::text || to_char(timestamptz '2027-01-01' + make_interval(mins => m::int), 'YYYYMMDDHH24MI')), 2700) = 0"
    )
    assert 130 < r["n"] < 270
