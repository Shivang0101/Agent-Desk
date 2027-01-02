"""What agents do with the company's documents and records.

It runs in the guard because three questions have to be answered here and not in an instruction to an AI: does this need a
person's yes, whose, and did they give it. What always waits for one:

  a reply to a customer       the person the agent works for reads every word
  a discount                  their manager
  a task for a colleague      the person, before the colleague hears of it
  a new mail address or phone the person: "write to my new address" is how a customer's account is stolen
  leave                       their manager, on the page Approvals. An agent only writes the request down
  the plan of a job           the person it is for sees every step, and who does it, before the first one begins

Reading any of it marks the work as having read private data, so opening a new web site asks first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid5

from app import documents, jobs, records
from app.db import Row, Tx, notify
from app.guard.context import Ctx
from app.guard.money import fmt
from app.records import Actor, RecordProblem, day
from app.safety.injection import wrap_untrusted

NOT_SHARED = ("check_leave", "request_leave", "list_todos", "update_todo")  # they belong to one person
TAINTS = (
    "search_documents",
    "read_document",
    "find_customers",
    "list_tickets",
    "read_ticket",
    "list_todos",
    "check_leave",
    "company_numbers",
    "check_jobs",
)


@dataclass
class Question:
    """Something that needs a yes: what the card says, and whether the manager answers it."""

    summary: str
    reason: str
    by_manager: bool = False
    warning: str | None = None
    evidence: str = ""  # for the checker, from our own records
    facts: dict[str, Any] = field(default_factory=dict)


def _actor(ctx: Ctx, approval_id: UUID | None = None) -> Actor:
    return Actor(ctx.tenant_id, ctx.member_id, ctx.agent_id, ctx.agent["name"], approval_id)


async def _names(tx: Tx, ctx: Ctx, asked: Any) -> Row | None:
    """The colleague that a tool call names, or None for nobody."""
    if asked is None or str(asked).strip().lower() in ("", "nobody", "nobody yet", "none", "unknown"):
        return None
    return await records.person(tx, str(asked), ctx.member_id)


# ------------------------------------------------------------------ promises in a text

_PERCENT = re.compile(r"(\d{1,3}(?:[.,]\d{1,2})?) ?(?:%|percent|per cent)\s*(?:\w+ ){0,3}?(?:off|discount|less|reduction|rebate)|(?:discount|reduction|rebate) of (?:\w+ )?(\d{1,3}(?:[.,]\d{1,2})?) ?(?:%|percent)", re.I)  # fmt: skip
_REFUNDED = re.compile(r"\b(?:have|has|was|were|been|is|are) (?:now |already |just |being )?refunded|(?:refund|money) (?:is|was|has been|will be|is now) (?:on its way|sent|issued|made|processed|approved|in your)|(?:we|i) (?:will |have |'ve |'ll )?(?:refund(?:ed)?|sen[dt] back) (?:you|your|the)", re.I)  # fmt: skip


async def promises(tx: Tx, text: str, customer: Row | None, request_id: UUID | None) -> str | None:
    """What a message promises that nobody has said yes to. Looked up, not judged by an AI."""
    said = []
    for a, b in _PERCENT.findall(text):
        percent = float((a or b).replace(",", "."))
        ok = customer and await tx.value(
            "SELECT 1 FROM discounts WHERE customer_id = :c AND percent >= CAST(:p AS numeric) AND until >= current_date",
            c=customer["id"],
            p=percent,
        )
        if not ok:
            said.append(
                f"It offers {percent:g}% off, and no manager has approved such a discount"
                + (f" for {customer['name']}." if customer else ".")
            )
    if _REFUNDED.search(text):
        ok = request_id and await tx.value(
            "SELECT 1 FROM refunds WHERE request_id = :r AND status IN ('pending', 'processed')", r=request_id
        )
        if not ok:
            said.append("It speaks of a refund, and no refund is on record for this.")
    return " ".join(dict.fromkeys(said)) or None


async def offers(tx: Tx, customer_id: UUID) -> str:
    """The discounts that a manager has approved for this customer, one in a line."""
    rows = await tx.all(
        "SELECT percent::float AS percent, what, until FROM discounts WHERE customer_id = :c AND until >= current_date",
        c=customer_id,
    )
    return "\n".join(f"Approved discount: {o['percent']:g}% for {o['what']}, until {o['until']}." for o in rows)


async def about_message(tx: Tx, args: dict[str, Any]) -> tuple[str | None, str]:
    """(a warning, what is on record) for a message to somebody outside."""
    try:
        c: Row | None = await records.customer(tx, args.get("to") or "")
    except RecordProblem:
        c = None
    record = (
        f"{c['name']} is a {c['stage']} since {c['created_at']:%d %b %Y}. Notes: {c['notes'][:500]}\n{await offers(tx, c['id'])}"
        if c
        else ""
    )
    return await promises(tx, str(args.get("text") or ""), c, None), record


# ------------------------------------------------------------------ does it need a yes


async def question(tx: Tx, ctx: Ctx, tool: str, args: dict[str, Any]) -> Question | None:
    """Whether a person has to say yes to exactly this. A mistake in the arguments is None as well: then the tool runs,
    finds the same mistake and tells the agent, and nobody is asked about something that cannot be done."""
    try:
        return await _question(tx, ctx, tool, args)
    except RecordProblem:
        return None


async def _question(tx: Tx, ctx: Ctx, tool: str, args: dict[str, Any]) -> Question | None:
    me = ctx.agent["name"]
    match tool:
        case "reply_to_ticket":
            t = await records.ticket(tx, int(args["number"]))
            history = await records.ticket_messages(tx, t["id"])
            text = str(args["text"])
            who = {"id": t["customer_id"], "name": t["customer"]}
            last = next((m["text"] for m in reversed(history) if m["kind"] == "customer"), "")
            return Question(
                f"{me} wrote a reply to {t['customer']} in ticket {t['number']}: {t['subject']}",
                "you read every reply before a customer gets it",
                warning=await promises(tx, text, who, t["request_id"]),
                evidence=f"Ticket {t['number']}, {t['subject']}. The customer wrote last: {last[:1500]}\n"
                + await payment(tx, t["request_id"])
                + "\n"
                + await offers(tx, t["customer_id"]),
            )
        case "offer_discount":
            c = await records.customer(tx, args["customer"])
            _percent(args["percent"])
            until = day(args["until"], "until")
            return Question(
                f"{args['percent']:g}% off for {c['name']}: {str(args['what'])[:200]}",
                "a discount is for a manager to decide",
                by_manager=True,
                evidence=f"{c['name']}, {c['stage']} since {c['created_at']:%d %b %Y}. Until {until}.",
            )
        case "plan_job":
            if ctx.session["options"].get("job"):
                raise RecordProblem("a step of a job cannot start another job")
            steps = await jobs.plan(tx, ctx.member_id, args["steps"])
            title = records.line(args["title"], 200, "the title")
            if not title:
                raise RecordProblem("the job needs a title")
            who = list(dict.fromkeys(s["who"] for s in steps))
            return Question(
                f"{me} plans a job: {title}. {len(steps)} step{'s' if len(steps) != 1 else ''}, done by {_and(who)}",
                "you say yes to the whole plan, and then it runs by itself",
                evidence="The names in the plan: "
                + "; ".join(
                    f"step {s['number']} {'agent' if s['agent_id'] else 'person'} {s['who']}" for s in steps
                ),
            )
        case "add_todos":
            others = []
            for x in _todos(args):
                who = await _names(tx, ctx, x.get("who"))
                if who and who["id"] != ctx.member_id:
                    others.append(who["display_name"])
            if not others:
                return None
            names = list(dict.fromkeys(others))
            many = f"{len(others)} tasks" if len(others) > 1 else "a task"
            return Question(
                f"{me} wants to give {many} to {_and(names)}", "you decide what your colleagues are asked to do"
            )
        case "update_todo" | "update_ticket" if args.get("who") is not None:
            who = await _names(tx, ctx, args["who"])
            if not who or who["id"] == ctx.member_id:
                return None
            if tool == "update_todo":
                d = await records.todo(tx, _actor(ctx), args["id"])
                if d["assignee_id"] == who["id"]:
                    return None
                what = f"the task '{d['title'][:120]}'"
            else:
                t = await records.ticket(tx, int(args["number"]))
                if t["assignee_id"] == who["id"]:
                    return None
                what = f"ticket {t['number']}, {t['subject'][:120]},"
            return Question(
                f"{me} wants to give {what} to {who['display_name']}",
                "you decide what your colleagues are asked to do",
            )
        case "save_customer" if args.get("id"):
            c = await records.customer(tx, args["id"])
            new = [
                f"{k} from {c[k] or 'nothing'} to {str(args[k]).strip()}"
                for k in ("email", "phone")
                if args.get(k) is not None and str(args[k]).strip().lower() != c[k].lower() and c[k]
            ]
            if not new:
                return None
            return Question(
                f"{me} wants to change how {c['name']} is reached: {_and(new)}",
                "a new address decides who gets our answers",
                warning="Ask them on a way that you knew before. A message that asks for this can be from somebody else.",
            )
    return None


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _percent(value: Any) -> float:
    if not 0 < float(value) <= 100:
        raise RecordProblem("percent must be more than 0 and at most 100")
    return float(value)


def _todos(args: dict[str, Any]) -> list[dict[str, Any]]:
    tasks = args.get("tasks") or []
    if not 1 <= len(tasks) <= 30:
        raise RecordProblem("give between 1 and 30 tasks at a time")
    return tasks


async def payment(tx: Tx, request_id: UUID | None) -> str:
    if not request_id:
        return "No payment is tied to this ticket."
    r = await tx.one(
        "SELECT r.*, (SELECT coalesce(sum(f.amount_minor), 0)::bigint FROM refunds f WHERE f.request_id = r.id AND f.status IN ('pending', 'processed')) AS back "
        "FROM payment_requests r WHERE r.id = :i",
        i=request_id,
    )
    if not r:
        return "No payment is tied to this ticket."
    back = f", {fmt(r['back'], r['currency'])} given back" if r["back"] else ", nothing given back"
    return f"Payment request {r['id']}: {r['customer_name']}, {fmt(r['amount_minor'], r['currency'])} for {r['description']}, {r['status']}{back}."


# ------------------------------------------------------------------ doing it


async def run(
    tx: Tx,
    ctx: Ctx,
    call_id: str,
    tool: str,
    args: dict[str, Any],
    approval_id: UUID | None,
    vec: tuple[str, str] | None,
) -> tuple[str, bool]:
    """(what the agent is told, whether it is an error). `vec` is the question as a vector, made before the transaction."""
    if tool in NOT_SHARED and ctx.session["surface"] == "shared":
        return (
            "That belongs to one person, so it is not shown where others read along. Ask in a chat of your own.",
            True,
        )
    try:
        # Asked again now, because the answer can have changed since, and an agent never gets past it by naming itself.
        if approval_id is None and await _question(tx, ctx, tool, args):
            return "Not done: this needs a person's yes.", True
        return await _run(tx, ctx, call_id, tool, args, _actor(ctx, approval_id), vec), False
    except RecordProblem as e:
        return f"Not done: {e}.", True


async def _run(
    tx: Tx, ctx: Ctx, call_id: str, tool: str, args: dict[str, Any], by: Actor, vec: tuple[str, str] | None
) -> str:
    new_id = uuid5(ctx.session_id, call_id)  # repeated after a crash, it is the same row
    match tool:
        case "search_documents":
            return await documents.for_agent(tx, str(args["question"]), vec)
        case "read_document":
            text, wrong = await documents.page_for_agent(tx, str(args["title"]), int(args["page"]))
            if wrong:
                raise RecordProblem(text.rstrip("."))
            return text
        case "list_people":
            return await _people(tx, ctx)
        case "find_customers":
            rows = await records.find_customers(tx, str(args.get("about") or ""), args.get("stage"), 20)
            if not rows:
                return "No customer fits these words."
            return wrap_untrusted("customers", "\n".join(_customer_line(c) for c in rows))
        case "save_customer":
            data = {
                k: args[k]
                for k in ("name", "company", "email", "phone", "stage", "notes")
                if args.get(k) is not None
            }
            row_id = (await records.customer(tx, args["id"]))["id"] if args.get("id") else None
            c, new = await records.save_customer(tx, by, data, row_id, new_id)
            return f"{'Saved' if new or not row_id else 'Changed'}: {c['name']} (id {c['id']})."
        case "list_tickets":
            mine = ctx.member_id if args.get("mine") else None
            rows = await records.list_tickets(
                tx, args.get("status") or "not solved", str(args.get("about") or ""), mine, 30
            )
            if not rows:
                return "There is no such ticket."
            return wrap_untrusted("tickets", "\n".join(_ticket_line(t) for t in rows))
        case "read_ticket":
            return await _ticket(tx, int(args["number"]))
        case "open_ticket":
            pay = _uuid(args.get("payment_request_id"))
            t = await records.open_ticket(
                tx,
                by,
                args["customer"],
                args["subject"],
                args["text"],
                args.get("priority") or "normal",
                pay,
                new_id,
            )
            return f"Opened ticket {t['number']} for {t['customer']}."
        case "update_ticket":
            change: dict[str, Any] = {k: args[k] for k in ("status", "priority") if args.get(k)}
            who = await _names(tx, ctx, args["who"]) if args.get("who") is not None else None
            if args.get("who") is not None:
                change["assignee_id"] = who["id"] if who else None
            if args.get("payment_request_id"):
                change["request_id"] = _uuid(args["payment_request_id"])
            t, said = await records.change_ticket(tx, by, int(args["number"]), change)
            if args.get("note"):
                await records.write_in_ticket(tx, by, t["number"], "note", args["note"], new_id)
                said.append("wrote a note for colleagues")
            if who and who["id"] != ctx.member_id and "assignee_id" in change and said:
                await _tell(tx, ctx, who["id"], f"gave you ticket {t['number']}: {t['subject']}")
            return f"Ticket {t['number']}: {', '.join(said) or 'nothing to change'}."
        case "reply_to_ticket":
            t = await records.write_in_ticket(tx, by, int(args["number"]), "reply", args["text"], new_id)
            if args.get("solved"):
                t, _ = await records.change_ticket(tx, by, t["number"], {"status": "solved"})
            return f"Approved and kept in ticket {t['number']}. Your human sends it from the ticket; you have not sent anything."
        case "offer_discount":
            return await _discount(tx, ctx, args, by, new_id)
        case "list_todos":
            who = (
                await _names(tx, ctx, args.get("who") or "me")
                if str(args.get("who") or "me").lower() != "everybody"
                else None
            )
            rows = await records.list_todos(
                tx, by, who["id"] if who else None, args.get("state") or "not done", 60
            )
            if not rows:
                return "There is no such task."
            return wrap_untrusted("tasks", "\n".join(_todo_line(d) for d in rows))
        case "add_todos":
            return await _add_todos(tx, ctx, args, by, call_id)
        case "update_todo":
            change = {k: args[k] for k in ("state", "notes", "title") if args.get(k) is not None}
            if args.get("due") is not None:
                change["due"] = day(args["due"], "due") if args["due"] else None
            who = await _names(tx, ctx, args["who"]) if args.get("who") is not None else None
            if args.get("who") is not None:
                change["assignee_id"] = who["id"] if who else None
            before = await records.todo(tx, by, args["id"])
            d = await records.change_todo(tx, by, args["id"], change)
            if who and who["id"] not in (ctx.member_id, before["assignee_id"]):
                await _tell(tx, ctx, who["id"], f"gave you a task: {d['title']}{_due(d)}")
            return f"Changed: {_todo_line(d)[2:]}"
        case "request_leave":
            first, last = (
                day(args["first_day"], "first_day"),
                day(args.get("last_day") or args["first_day"], "last_day"),
            )
            row, new = await records.ask_leave(
                tx, by, args["kind"], first, last, str(args.get("reason") or ""), new_id
            )
            return await _asked_leave(tx, ctx, row, new)
        case "check_leave":
            return await _leave(tx, ctx)
        case "plan_job":
            return await _plan_job(tx, ctx, args, by, new_id)
        case "check_jobs":
            return await _check_jobs(tx, ctx, str(args.get("about") or ""))
        case "company_numbers":
            n = await records.numbers(tx, int(args.get("days") or 7))
            return "\n".join(f"- {k.replace('_', ' ')}: {v}" for k, v in n.items())
    raise RecordProblem(f"the guard does not run '{tool}'")


def _uuid(value: Any) -> UUID | None:
    if not value:
        return None
    try:
        return UUID(str(value))
    except ValueError:
        raise RecordProblem("that is not a payment request id") from None


async def _tell(tx: Tx, ctx: Ctx, member_id: UUID, words: str) -> None:
    me = await tx.value("SELECT display_name FROM members WHERE id = :m", m=ctx.member_id)
    await notify(tx, ctx.tenant_id, member_id, "update", f"{me} {words}")


# ------------------------------------------------------------------ in words


def _customer_line(c: Row) -> str:
    more = [
        c["company"],
        c["email"],
        c["phone"],
        f"{c['open_tickets']} open tickets" if c["open_tickets"] else "",
        c["notes"][:300],
    ]
    return f"- {c['name']} ({c['stage']}, id {c['id']}): " + "; ".join(" ".join(str(x).split()) for x in more if x)


def _ticket_line(t: Row) -> str:
    waits = {"customer": "the customer wrote last", "reply": "we wrote last"}.get(t["last_kind"], "")
    return f"- {t['number']}: {t['subject']} ({t['customer']}, {t['status']}, {t['priority']}, {t['assignee'] or 'nobody has it'}, {waits}, since {t['updated_at']:%d %b})"


def _due(d: Row) -> str:
    return f", due {d['due']}" if d["due"] else ""


def _todo_line(d: Row) -> str:
    late = " LATE" if d["late"] else ""
    return f"- {d['title']} ({d['assignee'] or 'nobody yet'}{_due(d)}{late}, {d['state']}, id {d['id']})" + (
        f": {d['notes'][:200]}" if d["notes"] else ""
    )


async def _people(tx: Tx, ctx: Ctx) -> str:
    rows = await tx.all(
        "SELECT m.id, m.display_name, t.name AS team, t.manager_id = m.id AS manages, m.away_until > now() OR on_leave(m.id) AS away "
        "FROM members m LEFT JOIN teams t ON t.id = m.team_id WHERE m.status = 'active' ORDER BY t.name NULLS LAST, m.display_name LIMIT 300"
    )
    me = next(r for r in rows if r["id"] == ctx.member_id) if any(r["id"] == ctx.member_id for r in rows) else None
    out = [
        f"- {r['display_name']}: {r['team'] or 'no team'}"
        + (", manager" if r["manages"] else "")
        + (", away now" if r["away"] else "")
        + (" (your human)" if me and r["id"] == me["id"] else "")
        for r in rows
    ]
    return "\n".join(out)


async def _ticket(tx: Tx, number: int) -> str:
    t = await records.ticket(tx, number)
    history = await records.ticket_messages(tx, t["id"])
    who = {"customer": t["customer"], "reply": "We", "note": "Note for colleagues", "change": "Change"}
    lines = [f"[{m['created_at']:%d %b %Y %H:%M}] {who[m['kind']]}: {m['text'][:3000]}" for m in history[-25:]]
    facts = [
        f"Ticket {t['number']}: {t['status']}, {t['priority']} priority, {t['assignee'] or 'nobody has it'}. Customer id {t['customer_id']}.",
        await payment(tx, t["request_id"]),
        await offers(tx, t["customer_id"]),
    ]
    return wrap_untrusted(
        f"ticket {number}", "\n".join([*(f for f in facts if f), f"Subject: {t['subject']}", *lines])
    )


async def _discount(tx: Tx, ctx: Ctx, args: dict[str, Any], by: Actor, new_id: UUID) -> str:
    c, until, percent = (
        await records.customer(tx, args["customer"]),
        day(args["until"], "until"),
        _percent(args["percent"]),
    )
    a = await tx.one(
        "SELECT a.decided_by, m.display_name FROM approvals a LEFT JOIN members m ON m.id = a.decided_by WHERE a.id = :a AND a.status = 'allowed'",
        a=by.approval_id,
    )
    if not a:
        raise RecordProblem("there is no approval")
    await tx.run(
        "INSERT INTO discounts (id, tenant_id, customer_id, percent, what, why, until, asked_by, agent_id, approval_id, decided_by) "
        "VALUES (:i, :t, :c, CAST(:p AS numeric), :w, :y, :u, :m, :a, :ap, :d) ON CONFLICT DO NOTHING",
        i=new_id,
        t=ctx.tenant_id,
        c=c["id"],
        p=percent,
        w=str(args["what"])[:300],
        y=str(args["why"])[:1500],
        u=until,
        m=ctx.member_id,
        a=ctx.agent_id,
        ap=by.approval_id,
        d=a["decided_by"],
    )
    return f"{a['display_name']} said yes: {percent:g}% off for {c['name']}, for {args['what']}, until {until}. You may offer exactly this."


async def _plan_job(tx: Tx, ctx: Ctx, args: dict[str, Any], by: Actor, new_id: UUID) -> str:
    if ctx.session["options"].get("job"):
        raise RecordProblem("a step of a job cannot start another job")
    if by.approval_id is None:
        raise RecordProblem("there is no approval")
    room = ctx.session["thread_id"] if ctx.session["options"].get("room") else None
    _, steps, _ = await jobs.start(tx, by, args["title"], args["goal"], args["steps"], room=room, new_id=new_id)
    first = [f"{s['number']} ({s['who']})" for s in steps if not s["after"] and not s["not_before"]]
    begins = f" Begins now: step {_and(first)}." if first else ""
    return f"The job is planned and runs by itself now, {len(steps)} steps.{begins} Your human follows it on the page Jobs and hears when it is done."


async def _check_jobs(tx: Tx, ctx: Ctx, about: str) -> str:
    """Jobs that this person may see. In a room only the room's own, because everybody there reads the answer."""
    here = ctx.session["options"]
    if here.get("job"):
        where, only = "j.id = :o", UUID(here["job"])
    elif ctx.session["surface"] == "shared":
        where, only = "j.room_id = :o", ctx.session["thread_id"]
    else:
        where, only = (
            "(j.owner_id = :o OR EXISTS (SELECT 1 FROM job_steps s WHERE s.job_id = j.id AND s.member_id = :o))",
            ctx.member_id,
        )
    rows = await tx.all(
        jobs.JOB
        + f"WHERE {where} AND (CASE WHEN CAST(:q AS text) = '' THEN j.state IN ('running', 'paused') ELSE j.title ILIKE :l END) "
        "ORDER BY j.updated_at DESC LIMIT 8",
        o=only,
        q=about.strip(),
        l=records.like(about),
    )
    if not rows:
        return "There is no such job here."
    return wrap_untrusted("jobs", "\n\n".join([jobs.in_words(j, await jobs.steps_of(tx, j["id"])) for j in rows]))


async def _add_todos(tx: Tx, ctx: Ctx, args: dict[str, Any], by: Actor, call_id: str) -> str:
    out, plan = [], []
    for x in _todos(args):  # all of them are checked before the first one is saved
        plan.append((x, await _names(tx, ctx, x.get("who")), day(x["due"], "due") if x.get("due") else None))
    for i, (x, who, due) in enumerate(plan):
        d, new = await records.add_todo(
            tx,
            by,
            x["title"],
            x.get("notes") or "",
            who["id"] if who else None,
            due,
            uuid5(ctx.session_id, f"{call_id}:{i}"),
        )
        out.append(_todo_line(d))
        if new and who and who["id"] != ctx.member_id:
            await _tell(tx, ctx, who["id"], f"gave you a task: {d['title']}{_due(d)}")
    return "Saved:\n" + "\n".join(out)


async def _asked_leave(tx: Tx, ctx: Ctx, row: Row, new: bool) -> str:
    left = await records.leave_left(tx, ctx.member_id, ctx.tenant_id, row["first_day"].year)
    names = await _ask_deciders(tx, ctx, row) if new else []
    said = f"Asked for {row['days']} working days, {row['first_day']} to {row['last_day']}."
    if row["kind"] == "holiday":
        said += f" With them, {left['left']} of {left['days']} days are left in {left['year']}."
    return f"{said} {_and(names) if names else 'A manager'} decides on the page Approvals, and your human hears of it in the inbox. It is not approved yet."


async def _ask_deciders(tx: Tx, ctx: Ctx, row: Row) -> list[str]:
    rows = await tx.all(
        "SELECT m.id, m.display_name FROM deciders(:p) d JOIN members m ON m.id = d.member_id", p=ctx.member_id
    )
    for r in rows:
        await _tell(
            tx,
            ctx,
            r["id"],
            f"asks for leave, {row['first_day']} to {row['last_day']}. You decide on the page Approvals.",
        )
    return [r["display_name"] for r in rows][:3]


async def _leave(tx: Tx, ctx: Ctx) -> str:
    now = await records.today(tx, ctx.tenant_id)
    left = await records.leave_left(tx, ctx.member_id, ctx.tenant_id, now.year)
    mine = await tx.all(
        "SELECT first_day, last_day, days, kind, state, note FROM leave_requests WHERE member_id = :m AND last_day >= :d ORDER BY first_day LIMIT 20",
        m=ctx.member_id,
        d=now - timedelta(days=60),
    )
    away = await tx.all(
        "SELECT m.display_name, l.first_day, l.last_day FROM leave_requests l JOIN members m ON m.id = l.member_id WHERE l.state = 'approved' "
        "AND l.last_day >= :d AND l.first_day <= :e AND l.member_id <> :m ORDER BY l.first_day LIMIT 40",
        d=now,
        e=now + timedelta(days=45),
        m=ctx.member_id,
    )
    waiting = await tx.all(
        "SELECT m.display_name, l.first_day, l.last_day, l.days FROM leave_requests l JOIN members m ON m.id = l.member_id WHERE l.state = 'waiting' "
        "AND EXISTS (SELECT 1 FROM deciders(l.member_id) d WHERE d.member_id = :m) ORDER BY l.first_day LIMIT 40",
        m=ctx.member_id,
    )
    out = [
        f"Today is {now}. {left['left']} of {left['days']} days are left in {left['year']} ({left['taken']} approved, {left['waiting']} waiting)."
    ]
    out += [
        f"- mine: {r['first_day']} to {r['last_day']}, {r['days']} days, {r['kind']}, {r['state']}"
        + (f" ({r['note']})" if r["note"] else "")
        for r in mine
    ]
    out += [f"- away: {r['display_name']}, {r['first_day']} to {r['last_day']}" for r in away] or [
        "Nobody else is away in the next 45 days."
    ]
    out += [
        f"- waits for your human's decision on the page Approvals: {r['display_name']}, {r['first_day']} to {r['last_day']}, {r['days']} days"
        for r in waiting
    ]
    return wrap_untrusted("leave", "\n".join(out))


# ------------------------------------------------------------------ people decide about leave


async def decide_leave(tx: Tx, who: Any, leave_id: UUID, yes: bool, note: str | None) -> Row:
    """Only who decides for this person today, looked up now."""
    r = await tx.one("SELECT * FROM leave_requests WHERE id = :i FOR UPDATE", i=leave_id)
    if not r or not await tx.value(
        "SELECT 1 FROM deciders(:p) WHERE member_id = :m", p=r["member_id"], m=who.member_id
    ):
        raise RecordProblem("there is no such request for you to decide", 404)
    if r["state"] != "waiting":
        raise RecordProblem(f"this was already {r['state']}", 409)
    row = await tx.one(
        "UPDATE leave_requests SET state = :s, decided_by = :m, decided_at = now(), note = :n WHERE id = :i RETURNING *",
        s="approved" if yes else "refused",
        m=who.member_id,
        n=(note or "").strip()[:500] or None,
        i=leave_id,
    )
    assert row
    name = await tx.value("SELECT display_name FROM members WHERE id = :m", m=who.member_id)
    said = f"{name} {'approved' if yes else 'refused'} your leave, {row['first_day']} to {row['last_day']}." + (
        f' "{row["note"]}"' if row["note"] else ""
    )
    await notify(tx, row["tenant_id"], row["member_id"], "update", said)
    return row


async def leave_to_decide(tx: Tx, member_id: UUID) -> list[Row]:
    """With what a decision needs: the reason, the days left, and who of the same team is away then."""
    rows = await tx.all(
        "SELECT l.id, l.member_id, m.display_name AS name, l.kind, l.first_day, l.last_day, l.days, l.reason, l.created_at, a.name AS agent "
        "FROM leave_requests l JOIN members m ON m.id = l.member_id LEFT JOIN agents a ON a.id = l.agent_id WHERE l.state = 'waiting' "
        "AND m.status = 'active' AND EXISTS (SELECT 1 FROM deciders(l.member_id) d WHERE d.member_id = :m) ORDER BY l.first_day LIMIT 100",
        m=member_id,
    )
    for r in rows:
        tenant = await tx.value("SELECT tenant_id FROM members WHERE id = :m", m=r["member_id"])
        r["balance"] = await records.leave_left(tx, r["member_id"], tenant, r["first_day"].year)
        r["away_too"] = [
            x["display_name"]
            for x in await tx.all(
                "SELECT DISTINCT o.display_name FROM members me JOIN members o ON o.team_id = me.team_id AND o.id <> me.id JOIN leave_requests l "
                "ON l.member_id = o.id AND l.state = 'approved' AND l.last_day >= :a AND l.first_day <= :b WHERE me.id = :m ORDER BY 1",
                a=r["first_day"],
                b=r["last_day"],
                m=r["member_id"],
            )
        ]
    return rows
