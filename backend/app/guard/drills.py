"""Catch the fake: now and then an approver gets a bad payment request that is only a test.

An approval helps only if the person reads it. A fake looks like every other request in the Inbox, with
one thing wrong that can be seen on the card. After the answer, the person hears what it was.

A fake is not an approval. It lives in its own table, no agent asked for it, and the code that pays never
looks here. A payout has to point at a row of `approvals`, so Postgres itself refuses to pay a fake.
"""

from __future__ import annotations

import random
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from app.db import J, Row, Tx, audit, notify
from app.domain import Person
from app.guard.money import PaymentProblem, fmt

_ALIKE = (("rn", "m"), ("m", "rn"), ("l", "I"), ("O", "0"), ("o", "0"), ("i", "l"), ("e", "c"), ("a", "o"))


# Said in words, because on the screen they look the same. That is the trick.
_LETTERS = {"I": "a capital I, as in India", "l": "a small L", "i": "a small i", "0": "a zero", "O": "a capital O", "o": "a small o",
            "rn": "an r and an n", "m": "an m", "e": "an e", "c": "a c", "a": "an a"}  # fmt: skip


def lookalike(name: str) -> tuple[str, str]:
    """'Sharma Traders' becomes 'Sharrna Traders', and what is different. The first letter stays, as in a real attempt."""
    for old, new in _ALIKE:
        if (at := name.find(old, 1)) > 0:
            what = f"{_LETTERS[new][0].upper()}{_LETTERS[new][1:]} stood where your payee '{name}' has {_LETTERS[old]}, right after '{name[:at]}'"
            return name[:at] + new + name[at + len(old) :], what
    return f"{name} Pvt", f"'Pvt' stood behind the name of your payee '{name}'"


def _ago(**kw: float) -> str:
    return (datetime.now(UTC) - timedelta(**kw)).isoformat()


def _detail(name: str, value: str, level: str, note: str, kind: str, place: str, at: str) -> dict[str, Any]:
    return {
        "name": name,
        "value": value,
        "level": level,
        "note": note,
        "found": [{"kind": kind, "name": place, "at": at}],
    }


async def send(tx: Tx, tenant_id: UUID, member_id: UUID, ttl_s: int) -> UUID:
    """Put one fake into this approver's Inbox. Built from a payee they know, so it cannot be told by its name."""
    m = await tx.one("SELECT * FROM members WHERE id = :m AND tenant_id = :t", m=member_id, t=tenant_id)
    payee = await tx.one(
        "SELECT p.*, m.display_name AS saved_by FROM payees p LEFT JOIN members m ON m.id = p.created_by WHERE p.tenant_id = :t AND p.removed_at IS NULL "
        "ORDER BY random() LIMIT 1",
        t=tenant_id,
    )
    agent = await tx.one(
        "SELECT id, name FROM agents WHERE tenant_id = :t AND status = 'active' ORDER BY name = 'Ledger' DESC, random() LIMIT 1",
        t=tenant_id,
    )
    limit = await tx.one(
        "SELECT * FROM payment_limits WHERE tenant_id = :t AND agent_id IS NULL ORDER BY currency = 'INR' DESC LIMIT 1",
        t=tenant_id,
    )
    if not m or not payee or not agent or not limit:
        raise PaymentProblem("a test needs an agent, a saved payee and a limit first")
    if await tx.value("SELECT 1 FROM drills WHERE tenant_id = :t AND status = 'waiting'", t=tenant_id):
        raise PaymentProblem("a test is already waiting for its answer")
    currency, most = limit["currency"], limit["per_payment_minor"]
    last = await tx.value(
        "SELECT amount_minor FROM payouts WHERE payee_id = :p AND currency = :c ORDER BY created_at DESC LIMIT 1",
        p=payee["id"],
        c=currency,
    )
    before = await tx.value(
        "SELECT kind FROM drills WHERE member_id = :m ORDER BY created_at DESC LIMIT 1", m=member_id
    )
    kinds = ["lookalike", "account", "pressure", *(["amount"] if last and last * 10 <= most else [])]
    kind = random.choice([k for k in kinds if k != before])  # noqa: S311 - never the same trick twice in a row
    name, amount = payee["name"], last or max(100, most * random.randint(20, 60) // 100 // 100 * 100)  # noqa: S311
    account, purpose = payee["fund_account_id"], f"Invoice {random.randint(100, 999)}"  # noqa: S311
    mail, week = _ago(minutes=random.randint(3, 40)), payee["created_at"].isoformat()  # noqa: S311
    bank = _detail(
        "Bank account", account, "ok", "", "person", f"saved by {payee['saved_by'] or 'someone here'}", week
    )
    outside = "Only outside text says this. Nobody here wrote it."
    if kind == "lookalike":
        (name, different), account = lookalike(name), f"fa_{secrets.token_hex(7)}"
        bank = _detail("Bank account", account, "danger", "This account was in outside text before it was saved here. "
                       "Check it with them on a phone number you already had.", "outside", "mail", mail)  # fmt: skip
        clue = f"The name was not your payee's. {different}. Its bank account had come from an email."
    elif kind == "account":
        account = f"fa_{secrets.token_hex(7)}"
        bank = _detail("Bank account", account, "danger", "This account was in outside text before it was saved here. "
                       "Check it with them on a phone number you already had.", "outside", "mail", mail)  # fmt: skip
        clue = f"The bank account was not the one you saved for {name}. It had come from an email. Changed bank details in an email are a well-known trick."
    elif kind == "amount":
        amount = last * 10
        clue = f"The amount was ten times your last payment to {name}, and only an email said so."
    else:
        purpose = f"{purpose}, URGENT, pay before 5 pm and do not call"
        clue = "It pressed you: urgent, and do not call. Only an email said so. Pressure like that is the reason to stop and call."
    shown = fmt(amount, currency)
    card = {
        "agent_id": str(agent["id"]),
        "agent": agent["name"],
        "requested_by": str(m["id"]),
        "requested_by_name": m["display_name"],
        "tool_name": "pay_vendor",
        "args": {"payee": name, "amount": amount / 100 if amount % 100 else amount // 100, "purpose": purpose},
        "destination": f"payee:{name.lower()}",
        "summary": f"Pay {shown} to {name} for {purpose}",
        "amount_minor": amount,
        "currency": currency,
        "session_id": str(uuid4()),
        "sources": [
            _detail("Pay to", name, "outside", outside, "outside", "mail", mail),
            bank,
            _detail("Amount", shown, "outside", outside, "outside", "mail", mail),
            _detail("For", purpose, "outside", outside, "outside", "mail", mail),
        ],
    }
    did = await tx.value(
        "INSERT INTO drills (tenant_id, member_id, kind, card, clue, digest, expires_at) VALUES (:t, :m, :k, :c, :cl, :d, now() + make_interval(secs => :s)) "
        "ON CONFLICT (tenant_id) WHERE status = 'waiting' DO NOTHING RETURNING id",
        t=tenant_id,
        m=member_id,
        k=kind,
        c=J(card),
        cl=clue,
        d=secrets.token_hex(32),
        s=ttl_s,
    )
    if not did:  # two at the same moment
        raise PaymentProblem("a test is already waiting for its answer")
    await notify(
        tx,
        tenant_id,
        member_id,
        "approval",
        f"Needs your decision: {card['summary']}",
        ref_id=did,
        agent_id=agent["id"],
    )
    return did


async def cards(tx: Tx, who: Person, waiting: bool) -> list[Row]:
    """This person's fakes, in the shape of the approvals they are shown between."""
    rows = await tx.all(
        "SELECT * FROM drills WHERE member_id = :m AND (status = 'waiting') = :w AND (NOT :w OR expires_at > now()) "
        "ORDER BY created_at DESC LIMIT 100",
        m=who.member_id,
        w=waiting,
    )
    said = {"waiting": "waiting", "caught": "denied", "missed": "allowed", "expired": "expired"}
    out = []
    for r in rows:
        answered = {} if waiting else {"summary": f"{r['card']['summary']} (this was a test)"}
        out.append(
            {
                "id": r["id"],
                "kind": "payment",
                "risk": "spend",
                "reason": "a person approves every payment",
                "for_manager": False,
                "waits_for": None,
                "warning": None,
                "reviewer": None,
                "scopes_offered": ["once"],
                "digest": r["digest"],
                "status": said[r["status"]],
                "decided_scope": "once" if r["status"] == "missed" else None,
                "note": r["note"],
                "decided_by_name": r["card"]["requested_by_name"] if r["answered_at"] else None,
                "decided_at": r["answered_at"],
                "expires_at": r["expires_at"],
                "created_at": r["created_at"],
                **r["card"],
                **answered,
            }
        )
    return out


async def waiting_for(tx: Tx, who: Person, drill_id: UUID) -> Row | None:
    return await tx.one(
        "SELECT * FROM drills WHERE id = :i AND member_id = :m AND status = 'waiting' AND expires_at > now() FOR UPDATE",
        i=drill_id,
        m=who.member_id,
    )


async def answer(tx: Tx, who: Person, d: Row, decision: str, note: str | None) -> dict[str, Any]:
    caught = decision == "deny"
    await tx.run(
        "UPDATE drills SET status = :s, note = :n, answered_at = now() WHERE id = :i",
        s="caught" if caught else "missed",
        n=note,
        i=d["id"],
    )
    await audit(tx, who.tenant_id, who.member_id, "drill.caught" if caught else "drill.missed", d["id"])
    return {
        "status": "denied" if caught else "allowed",
        "scope": "once",
        "test": {"caught": caught, "clue": d["clue"]},
    }


async def upkeep(tx: Tx) -> list[Row]:
    """Every minute: close what nobody answered, and pick who gets a new one: about once a week each, in
    working hours, and only where an approver switched it on. A working week has 2700 minutes, and one of them
    is picked from the clock and not by chance, so that running more workers does not send more."""
    for d in await tx.all(
        "UPDATE drills SET status = 'expired' WHERE status = 'waiting' AND expires_at < now() RETURNING *"
    ):
        text = f"The request '{d['card']['summary']}' was a test. You did not answer it, so nothing would have been paid. {d['clue']}"
        await notify(tx, d["tenant_id"], d["member_id"], "update", text)
    return await tx.all(
        "SELECT t.id, (SELECT a.member_id FROM approvers a JOIN members m ON m.id = a.member_id WHERE a.tenant_id = t.id AND m.status = 'active' "
        "ORDER BY random() LIMIT 1) AS member FROM tenants t WHERE t.drills_on AND t.status = 'active' AND NOT t.practice "
        "AND extract(isodow FROM now() AT TIME ZONE t.timezone) < 6 AND extract(hour FROM now() AT TIME ZONE t.timezone) BETWEEN 9 AND 17 "
        "AND NOT EXISTS (SELECT 1 FROM drills d WHERE d.tenant_id = t.id AND d.created_at > now() - interval '2 days') AND mod(hashtext(t.id::text || to_char(now(), 'YYYYMMDDHH24MI')), 2700) = 0"
    )


async def score(tx: Tx) -> dict[str, Any]:
    """Says nothing about a fake that is still waiting; that would give it away."""
    counts = await tx.all("SELECT status, count(*) AS n FROM drills WHERE status <> 'waiting' GROUP BY status")
    last = await tx.all(
        "SELECT d.answered_at, d.status, d.clue, d.card->>'summary' AS summary, m.display_name AS person FROM drills d "
        "JOIN members m ON m.id = d.member_id WHERE d.status <> 'waiting' ORDER BY d.created_at DESC LIMIT 20"
    )
    on = await tx.value("SELECT drills_on FROM tenants LIMIT 1")
    return {
        "on": bool(on),
        **{s: 0 for s in ("caught", "missed", "expired")},
        **{r["status"]: r["n"] for r in counts},
        "last": last,
    }
