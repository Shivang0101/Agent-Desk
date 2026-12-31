"""What the company keeps: customers, tickets, tasks for people, leave and discounts.

One place for the rules, because two doors lead here: people use the pages (app/api/company.py) and agents use their
tools (app/guard/desk.py). Who did something is an `Actor`: a person, or an agent working for one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from app.db import Row, Tx, audit

STAGES, STATUSES = ("lead", "customer", "past"), ("open", "waiting", "solved")
PRIORITIES, TODO_STATES = ("low", "normal", "high"), ("open", "doing", "done")
LEAVE_KINDS = ("holiday", "sick", "other")
_MAIL = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")


class RecordProblem(Exception):
    """Said to whoever tried it, so that they can fix it."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Actor:
    tenant_id: UUID
    member_id: UUID
    agent_id: UUID | None = None
    agent: str | None = None  # its name
    approval_id: UUID | None = None


def line(value: Any, most: int, what: str) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > most:
        raise RecordProblem(f"{what} has {len(text)} characters, and {most} is the most")
    return text


def one_of(value: Any, allowed: tuple[str, ...], what: str) -> str:
    if value not in allowed:
        raise RecordProblem(f"{what} must be one of: {', '.join(allowed)}")
    return value


def day(value: Any, what: str = "the date") -> date:
    if isinstance(value, date):
        return value
    try:
        d = date.fromisoformat(str(value).strip())
    except ValueError:
        raise RecordProblem(f"{what} must look like 2027-01-31") from None
    if not 2000 <= d.year <= 2100:
        raise RecordProblem(f"{what} is not in this century")
    return d


async def _audit(tx: Tx, by: Actor, action: str, target: Any, **detail: Any) -> None:
    if by.agent:
        detail["agent"] = by.agent
    await audit(tx, by.tenant_id, by.member_id, action, target, **detail)


# ------------------------------------------------------------------ people


async def person(tx: Tx, name: str, me: UUID) -> Row:
    """The one colleague that a name means. Never a guess: two people called Ravi are a question."""
    asked = " ".join(str(name).split()).lstrip("@")
    rows = await tx.all(
        "SELECT m.id, m.display_name, t.name AS team FROM members m LEFT JOIN teams t ON t.id = m.team_id WHERE m.status = 'active' "
        "ORDER BY m.display_name"
    )
    if asked.lower() in ("me", "myself", "i"):
        return next(r for r in rows if r["id"] == me)
    low = asked.lower()
    hits = [r for r in rows if r["display_name"].lower() == low] or [
        r for r in rows if low in r["display_name"].lower().split()
    ]
    if len(hits) == 1:
        return hits[0]
    if hits:
        who = "; ".join(f"{r['display_name']} ({r['team'] or 'no team'})" for r in hits[:6])
        raise RecordProblem(f"'{asked[:60]}' can be {len(hits)} people: {who}. Say which one")
    near = [r["display_name"] for r in rows if low[:3] and low[:3] in r["display_name"].lower()][:5]
    raise RecordProblem(
        f"nobody here is called '{asked[:60]}'" + (f". Did you mean {' or '.join(near)}?" if near else ""), 404
    )


async def member(tx: Tx, member_id: UUID | None) -> UUID | None:
    if member_id and not await tx.value("SELECT 1 FROM members WHERE id = :m AND status = 'active'", m=member_id):
        raise RecordProblem("there is no such member", 404)
    return member_id


# ------------------------------------------------------------------ customers

CUSTOMER = (
    "SELECT c.*, m.display_name AS owner, (SELECT count(*) FROM tickets t WHERE t.customer_id = c.id AND t.status <> 'solved') AS open_tickets "
    "FROM customers c LEFT JOIN members m ON m.id = c.owner_id "
)


def _like(text: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", text.strip()) + "%"


async def find_customers(tx: Tx, about: str = "", stage: str | None = None, most: int = 100) -> list[Row]:
    if stage:
        one_of(stage, STAGES, "stage")
    return await tx.all(
        CUSTOMER
        + "WHERE (CAST(:s AS text) IS NULL OR c.stage = :s) AND (:q = '%%' OR c.name ILIKE :q OR c.company ILIKE :q OR c.email ILIKE :q "
        "OR c.phone ILIKE :q OR c.notes ILIKE :q) ORDER BY c.updated_at DESC, c.id LIMIT :n",
        s=stage,
        q=_like(about),
        n=most,
    )


async def customer(tx: Tx, which: Any) -> Row:
    """By id, by mail address, or by a name that only one has."""
    text = str(which).strip()
    row = await tx.one(
        CUSTOMER + "WHERE c.id::text = :i OR (c.email <> '' AND lower(c.email) = lower(:i))", i=text
    )
    if row:
        return row
    rows = await tx.all(
        CUSTOMER + "WHERE lower(c.name) = lower(:n) OR lower(c.company) = lower(:n) LIMIT 5", n=text
    )
    if len(rows) == 1:
        return rows[0]
    if rows:
        raise RecordProblem(
            "several customers have that name: "
            + "; ".join(f"{r['name']} ({r['email'] or r['id']})" for r in rows)
        )
    raise RecordProblem("there is no such customer; look with other words, or save them first", 404)


def _customer_values(d: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, most in (("name", 120), ("company", 120), ("email", 200), ("phone", 40)):
        if d.get(k) is not None:
            out[k] = line(d[k], most, k)
    if d.get("notes") is not None:
        out["notes"] = str(d["notes"]).strip()[:4000]
    if d.get("stage") is not None:
        out["stage"] = one_of(d["stage"], STAGES, "stage")
    if out.get("name") == "":
        raise RecordProblem("a customer needs a name")
    if out.get("email") and not _MAIL.fullmatch(out["email"]):
        raise RecordProblem(f"'{out['email'][:60]}' is not a mail address")
    if out.get("phone") and not re.fullmatch(r"[0-9+()./ -]{4,40}", out["phone"]):
        raise RecordProblem("the phone number holds something that is not part of a number")
    return out


async def save_customer(
    tx: Tx, by: Actor, data: dict[str, Any], row_id: UUID | None = None, new_id: UUID | None = None
) -> tuple[Row, bool]:
    """(the customer, whether it is new). Only what is given is changed."""
    v = _customer_values(data)
    if "owner_id" in data:
        v["owner_id"] = await member(tx, data["owner_id"])
    if v.get("email"):
        twin = await tx.one(
            "SELECT id, name FROM customers WHERE lower(email) = lower(:e) AND id IS DISTINCT FROM CAST(:i AS uuid) AND id IS DISTINCT FROM CAST(:n AS uuid)",
            e=v["email"],
            i=row_id,
            n=new_id,
        )
        if twin:
            raise RecordProblem(f"{twin['name']} has this mail address already (id {twin['id']})", 409)
    if row_id is None:
        if "name" not in v:
            raise RecordProblem("a customer needs a name")
        got = await tx.value(
            "INSERT INTO customers (id, tenant_id, name, company, email, phone, stage, notes, owner_id, created_by, agent_id) VALUES (:i, :t, :name, "
            ":company, :email, :phone, :stage, :notes, :owner_id, :m, :a) ON CONFLICT DO NOTHING RETURNING id",
            **({"company": "", "email": "", "phone": "", "stage": "customer", "notes": "", "owner_id": None} | v),
            i=(rid := new_id or uuid4()),
            t=by.tenant_id,
            m=by.member_id,
            a=by.agent_id,
        )
        if got:
            await _audit(tx, by, "customer.added", rid)
        elif not await tx.value("SELECT 1 FROM customers WHERE id = :i", i=rid):
            raise RecordProblem("somebody saved a customer with this mail address at the same moment", 409)
        return await customer(tx, rid), bool(got)
    if v:
        n = await tx.run(
            f"UPDATE customers SET {', '.join(f'{k} = :{k}' for k in v)}, updated_at = now() WHERE id = :i",  # the names are ours
            i=row_id,
            **v,
        )
        if not n:
            raise RecordProblem("there is no such customer", 404)
        await _audit(tx, by, "customer.changed", row_id, fields=sorted(v))
    return await customer(tx, row_id), False


# ------------------------------------------------------------------ tickets

TICKET = (
    "SELECT t.id, t.number, t.subject, t.status, t.priority, t.customer_id, c.name AS customer, c.email AS customer_email, t.assignee_id, "
    "m.display_name AS assignee, t.request_id, t.created_at, t.updated_at, t.solved_at, "
    "(SELECT x.kind FROM ticket_messages x WHERE x.ticket_id = t.id AND x.kind IN ('customer', 'reply') ORDER BY x.created_at DESC LIMIT 1) AS last_kind "
    "FROM tickets t JOIN customers c ON c.id = t.customer_id LEFT JOIN members m ON m.id = t.assignee_id "
)


async def list_tickets(
    tx: Tx, status: str | None = None, about: str = "", assignee: UUID | None = None, most: int = 100
) -> list[Row]:
    """Open work first: what waits for us longest is on top."""
    if status and status != "not solved":
        one_of(status, STATUSES, "status")
    return await tx.all(
        TICKET
        + "WHERE (CAST(:s AS text) IS NULL OR t.status = :s OR (:s = 'not solved' AND t.status <> 'solved')) "
        "AND (CAST(:a AS uuid) IS NULL OR t.assignee_id = :a) AND (:q = '%%' OR t.subject ILIKE :q OR c.name ILIKE :q OR t.number::text = :w "
        "OR EXISTS (SELECT 1 FROM ticket_messages x WHERE x.ticket_id = t.id AND x.text ILIKE :q)) "
        "ORDER BY t.status = 'solved', t.status = 'waiting', t.priority = 'low', t.priority = 'normal', "
        "CASE WHEN t.status = 'solved' THEN extract(epoch FROM now() - t.updated_at) ELSE extract(epoch FROM t.updated_at) END, t.number LIMIT :n",
        s=status,
        a=assignee,
        q=_like(about),
        w=about.strip().lstrip("#"),
        n=most,
    )


async def ticket(tx: Tx, number: int, lock: bool = False) -> Row:
    if lock:
        await tx.run("SELECT 1 FROM tickets WHERE number = :n FOR UPDATE", n=number)
    row = await tx.one(TICKET + "WHERE t.number = :n", n=number)
    if not row:
        raise RecordProblem(f"there is no ticket {number}", 404)
    return row


async def ticket_messages(tx: Tx, ticket_id: UUID) -> list[Row]:
    return await tx.all(
        "SELECT x.id, x.kind, x.text, x.by_agent, m.display_name AS person, x.approval_id IS NOT NULL AS approved, x.sent_at, x.created_at "
        "FROM ticket_messages x LEFT JOIN members m ON m.id = x.member_id WHERE x.ticket_id = :t ORDER BY x.created_at LIMIT 300",
        t=ticket_id,
    )


async def _write(tx: Tx, by: Actor, ticket_id: UUID, kind: str, text: str, new_id: UUID | None = None) -> bool:
    return bool(
        await tx.run(
            "INSERT INTO ticket_messages (id, tenant_id, ticket_id, kind, text, member_id, agent_id, by_agent, approval_id) "
            "VALUES (:i, :t, :k, :kind, :x, :m, :a, :n, :ap) ON CONFLICT (id) DO NOTHING",
            i=new_id or uuid4(),
            t=by.tenant_id,
            k=ticket_id,
            kind=kind,
            x=text,
            m=by.member_id,
            a=by.agent_id,
            n=by.agent,
            ap=by.approval_id,
        )
    )


async def open_ticket(
    tx: Tx,
    by: Actor,
    who: Any,
    subject: str,
    text: str,
    priority: str = "normal",
    request_id: UUID | None = None,
    new_id: UUID | None = None,
) -> Row:
    c, subject = await customer(tx, who), line(subject, 200, "the subject")
    if not subject or not str(text).strip():
        raise RecordProblem("a ticket needs a subject and what the customer wrote")
    one_of(priority, PRIORITIES, "priority")
    if request_id and not await tx.value("SELECT 1 FROM payment_requests WHERE id = :r", r=request_id):
        raise RecordProblem("there is no such payment request", 404)
    new_id = new_id or uuid4()
    if number := await tx.value("SELECT number FROM tickets WHERE id = :i", i=new_id):
        return await ticket(tx, number)
    await tx.run("SELECT pg_advisory_xact_lock(hashtext('ticket'), hashtext(:t))", t=str(by.tenant_id))
    number = await tx.value(
        "INSERT INTO tickets (id, tenant_id, number, customer_id, subject, priority, request_id, created_by, agent_id) "
        "SELECT :i, :t, coalesce(max(number), 0) + 1, :c, :s, :p, CAST(:r AS uuid), :m, CAST(:a AS uuid) FROM tickets WHERE tenant_id = :t RETURNING number",
        i=new_id,
        t=by.tenant_id,
        c=c["id"],
        s=subject,
        p=priority,
        r=request_id,
        m=by.member_id,
        a=by.agent_id,
    )
    await _write(tx, by, new_id, "customer", str(text).strip()[:10_000])
    await tx.run("UPDATE customers SET updated_at = now() WHERE id = :c", c=c["id"])
    await _audit(tx, by, "ticket.opened", new_id, number=number)
    return await ticket(tx, number)


async def change_ticket(tx: Tx, by: Actor, number: int, change: dict[str, Any]) -> tuple[Row, list[str]]:
    """Status, priority, who has it, and which payment it is about. Each change is a line in the ticket."""
    t, said, v = await ticket(tx, number, lock=True), [], {}
    if (s := change.get("status")) and one_of(s, STATUSES, "status") != t["status"]:
        v["status"] = s
        said.append(
            {"open": "opened it again", "waiting": "is waiting for the customer", "solved": "marked it as solved"}[
                s
            ]
        )
    if (p := change.get("priority")) and one_of(p, PRIORITIES, "priority") != t["priority"]:
        v["priority"] = p
        said.append(f"set the priority to {p}")
    if "assignee_id" in change and change["assignee_id"] != t["assignee_id"]:
        v["assignee_id"] = await member(tx, change["assignee_id"])
        name = (
            await tx.value("SELECT display_name FROM members WHERE id = :m", m=v["assignee_id"])
            if v["assignee_id"]
            else "nobody"
        )
        said.append(f"gave it to {name}")
    if "request_id" in change and change["request_id"] != t["request_id"]:
        if change["request_id"] and not await tx.value(
            "SELECT 1 FROM payment_requests WHERE id = :r", r=change["request_id"]
        ):
            raise RecordProblem("there is no such payment request", 404)
        v["request_id"] = change["request_id"]
        said.append("tied a payment to it" if v["request_id"] else "took the payment off it")
    if not v:
        return t, []
    await tx.run(
        f"UPDATE tickets SET {', '.join(f'{k} = :{k}' for k in v)}, updated_at = now(), solved_at = CASE WHEN :st = 'solved' "
        "THEN coalesce(solved_at, now()) END WHERE id = :i",
        i=t["id"],
        st=v.get("status", t["status"]),
        **v,
    )
    await _write(tx, by, t["id"], "change", ", ".join(said))
    return await ticket(tx, number), said


async def write_in_ticket(tx: Tx, by: Actor, number: int, kind: str, text: str, new_id: UUID | None = None) -> Row:
    """`customer`: what they wrote; `reply`: what we answer; `note`: only for colleagues."""
    text = str(text).strip()
    if not text or len(text) > 10_000:
        raise RecordProblem("write between 1 and 10,000 characters")
    t = await ticket(tx, number, lock=True)
    if await _write(tx, by, t["id"], one_of(kind, ("customer", "reply", "note"), "kind"), text, new_id):
        status = {"customer": "open", "reply": "waiting"}.get(kind, t["status"])
        await tx.run(
            "UPDATE tickets SET updated_at = now(), status = :s, solved_at = CASE WHEN :s = 'solved' THEN solved_at END WHERE id = :i",
            s=status,
            i=t["id"],
        )
    return await ticket(tx, number)


# ------------------------------------------------------------------ tasks for people

TODO = (
    "SELECT d.*, m.display_name AS assignee, g.display_name AS given_by_name, a.name AS agent, d.due < CAST(:today AS date) AND d.state <> 'done' AS late "
    "FROM todos d LEFT JOIN members m ON m.id = d.assignee_id LEFT JOIN members g ON g.id = d.given_by LEFT JOIN agents a ON a.id = d.agent_id "
)
SEEN = "(NOT d.just_me OR d.given_by = :me OR d.assignee_id = :me)"  # the guard's own filter; the api has it in the database too


async def today(tx: Tx, tenant_id: UUID) -> date:
    return await tx.value("SELECT (now() AT TIME ZONE timezone)::date FROM tenants WHERE id = :t", t=tenant_id)


async def list_todos(
    tx: Tx, by: Actor, whose: UUID | None = None, state: str | None = None, most: int = 200
) -> list[Row]:
    if state and state != "not done":
        one_of(state, TODO_STATES, "state")
    return await tx.all(
        TODO
        + f"WHERE {SEEN} AND (CAST(:w AS uuid) IS NULL OR d.assignee_id = :w) AND (CAST(:s AS text) IS NULL OR d.state = :s "
        "OR (:s = 'not done' AND d.state <> 'done')) ORDER BY d.state = 'done', d.due NULLS LAST, d.created_at DESC LIMIT :n",
        me=by.member_id,
        w=whose,
        s=state,
        n=most,
        today=await today(tx, by.tenant_id),
    )


async def todo(tx: Tx, by: Actor, todo_id: Any) -> Row:
    row = await tx.one(
        TODO + f"WHERE d.id::text = :i AND {SEEN}",
        i=str(todo_id),
        me=by.member_id,
        today=await today(tx, by.tenant_id),
    )
    if not row:
        raise RecordProblem("there is no such task", 404)
    return row


async def add_todo(
    tx: Tx, by: Actor, title: str, notes: str, assignee: UUID | None, due: date | None, new_id: UUID | None = None
) -> tuple[Row, bool]:
    """(the task, whether it is new). A task for oneself is private; one for a colleague is seen by the company."""
    title = line(title, 200, "the task")
    if not title:
        raise RecordProblem("a task needs a few words")
    await member(tx, assignee)
    rid = new_id or uuid4()
    n = await tx.run(
        "INSERT INTO todos (id, tenant_id, title, notes, assignee_id, given_by, due, just_me, agent_id, approval_id) "
        "VALUES (:i, :t, :ti, :no, :as, :m, :d, :j, :a, :ap) ON CONFLICT (id) DO NOTHING",
        i=rid,
        t=by.tenant_id,
        ti=title,
        no=str(notes or "").strip()[:4000],
        m=by.member_id,
        d=due,
        j=assignee == by.member_id,
        a=by.agent_id,
        ap=by.approval_id,
        **{"as": assignee},
    )
    return await todo(tx, by, rid), bool(n)


async def change_todo(tx: Tx, by: Actor, todo_id: Any, change: dict[str, Any], admin: bool = False) -> Row:
    """Whoever has a task or gave it can change it, and so can an admin."""
    d = await todo(tx, by, todo_id)
    if by.member_id not in (d["assignee_id"], d["given_by"]) and d["assignee_id"] is not None and not admin:
        raise RecordProblem(
            f"this is a task of {d['assignee'] or 'someone else'}; only they, or who gave it, can change it", 403
        )
    v: dict[str, Any] = {}
    if "title" in change:
        v["title"] = line(change["title"], 200, "the task")
        if not v["title"]:
            raise RecordProblem("a task needs a few words")
    if "notes" in change:
        v["notes"] = str(change["notes"] or "").strip()[:4000]
    if "due" in change:
        v["due"] = change["due"]
    if "state" in change:
        v["state"] = one_of(change["state"], TODO_STATES, "state")
    if "assignee_id" in change and change["assignee_id"] != d["assignee_id"]:
        v["assignee_id"] = await member(tx, change["assignee_id"])
        v["just_me"] = d["just_me"] and v["assignee_id"] in (None, d["given_by"])
    if v:
        await tx.run(
            f"UPDATE todos SET {', '.join(f'{k} = :{k}' for k in v)}, updated_at = now(), done_at = CASE WHEN :st = 'done' THEN coalesce(done_at, now()) END "
            "WHERE id = :i",
            i=d["id"],
            st=v.get("state", d["state"]),
            **v,
        )
    return await todo(tx, by, d["id"])


# ------------------------------------------------------------------ leave


def working_days(first: date, last: date) -> int:
    """Monday to Friday. Public holidays differ from place to place, so they are not taken off."""
    return sum((first + timedelta(n)).weekday() < 5 for n in range((last - first).days + 1))


async def leave_left(tx: Tx, member_id: UUID, tenant_id: UUID, year: int) -> dict[str, int]:
    most = await tx.value("SELECT leave_days FROM tenants WHERE id = :t", t=tenant_id)
    rows = await tx.all(
        "SELECT state, first_day, last_day FROM leave_requests WHERE member_id = :m AND kind = 'holiday' AND state IN ('waiting', 'approved') "
        "AND last_day >= :a AND first_day <= :b",
        m=member_id,
        a=date(year, 1, 1),
        b=date(year, 12, 31),
    )
    n = {"approved": 0, "waiting": 0}
    for r in rows:  # a holiday over New Year counts in both years, each with its own days
        n[r["state"]] += working_days(
            max(r["first_day"], date(year, 1, 1)), min(r["last_day"], date(year, 12, 31))
        )
    return {
        "year": year,
        "days": most,
        "taken": n["approved"],
        "waiting": n["waiting"],
        "left": most - n["approved"] - n["waiting"],
    }


async def ask_leave(
    tx: Tx, by: Actor, kind: str, first: date, last: date, reason: str, new_id: UUID | None = None
) -> tuple[Row, bool]:
    one_of(kind, LEAVE_KINDS, "kind")
    if last < first:
        raise RecordProblem("the last day is before the first")
    if (last - first).days > 180:
        raise RecordProblem("that is more than half a year; talk to an admin about it")
    now = await today(tx, by.tenant_id)
    if first < now - timedelta(days=60 if kind == "sick" else 7):
        raise RecordProblem("the first day is too long ago")
    days = working_days(first, last)
    if not days:
        raise RecordProblem("these days are a weekend already")
    rid = new_id or uuid4()
    await tx.run(
        "SELECT pg_advisory_xact_lock(hashtext('leave'), hashtext(:m))", m=str(by.member_id)
    )  # two presses at once
    if row := await tx.one("SELECT * FROM leave_requests WHERE id = :i", i=rid):
        return row, False
    other = await tx.one(
        "SELECT first_day, last_day, state FROM leave_requests WHERE member_id = :m AND state IN ('waiting', 'approved') AND last_day >= :a AND first_day <= :b LIMIT 1",
        m=by.member_id,
        a=first,
        b=last,
    )
    if other:
        raise RecordProblem(
            f"there is leave in these days already: {other['first_day']} to {other['last_day']} ({other['state']})",
            409,
        )
    row = await tx.one(
        "INSERT INTO leave_requests (id, tenant_id, member_id, kind, first_day, last_day, days, reason, agent_id) VALUES (:i, :t, :m, :k, :a, :b, :d, :r, :ag) "
        "RETURNING *",
        i=rid,
        t=by.tenant_id,
        m=by.member_id,
        k=kind,
        a=first,
        b=last,
        d=days,
        r=str(reason or "").strip()[:500],
        ag=by.agent_id,
    )
    assert row
    return row, True


async def numbers(tx: Tx, days: int) -> dict[str, Any]:
    """For a report about a week. Counts and names of open things, and nothing that is private to one person."""
    since = datetime.now(UTC) - timedelta(days=max(1, min(days, 92)))
    row = await tx.one(
        "SELECT (SELECT count(*) FROM tickets WHERE created_at >= :s) AS tickets_opened, "
        "(SELECT count(*) FROM tickets WHERE solved_at >= :s) AS tickets_solved, "
        "(SELECT count(*) FROM tickets WHERE status = 'open') AS tickets_waiting_for_us, "
        "(SELECT count(*) FROM tickets WHERE status = 'waiting') AS tickets_waiting_for_customers, "
        "(SELECT count(*) FROM customers WHERE created_at >= :s AND stage = 'lead') AS new_leads, "
        "(SELECT count(*) FROM customers WHERE created_at >= :s AND stage = 'customer') AS new_customers, "
        "(SELECT count(*) FROM todos WHERE NOT just_me AND done_at >= :s) AS tasks_done, "
        "(SELECT count(*) FROM todos WHERE NOT just_me AND state <> 'done') AS tasks_open, "
        "(SELECT count(*) FROM todos WHERE NOT just_me AND state <> 'done' AND due < current_date) AS tasks_late",
        s=since,
    )
    assert row
    return row
