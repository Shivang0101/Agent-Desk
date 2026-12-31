"""Past payments, for an agent that is asked about them.

It shows no more than the Payments page would show to the person the agent works for: everything to approvers
and admins, and to others only what they asked for themselves. The answer says so, because an agent that sees
nothing would otherwise report that nothing was paid.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from app.db import Row, Tx
from app.guard.context import Ctx
from app.guard.money import PaymentProblem, fmt
from app.safety.injection import wrap_untrusted

# Everything that has moved money, or may have.
COUNTED = "('sending', 'unknown', 'processing', 'processed')"
SHOWN = 20
WENT_OUT = {
    "sending": "being sent",
    "unknown": "not confirmed, it may have gone through",
    "processing": "on its way",
    "processed": "paid",
    "failed": "did not go through",
    "reversed": "came back",
}
CAME_IN = {
    "open": "not paid yet",
    "verifying": "being confirmed, not final yet",
    "paid": "paid",
    "cancelled": "cancelled",
}


async def sees_all(tx: Tx, ctx: Ctx) -> bool:
    """The same rule as for the Payments page."""
    return bool(
        await tx.value(
            "SELECT 1 FROM members m WHERE m.id = :m AND (m.role IN ('owner', 'admin') "
            "OR EXISTS (SELECT 1 FROM approvers p WHERE p.member_id = m.id))",
            m=ctx.member_id,
        )
    )


async def spent(tx: Tx, currency: str, agent_id: object) -> Row:
    """What counts against the limits, today and this month. agent_id None: all agents together."""
    row = await tx.one(
        "WITH since AS MATERIALIZED (SELECT period_start('day', id) AS day, period_start('month', id) AS month FROM tenants) "
        "SELECT coalesce(sum(amount_minor) FILTER (WHERE created_at >= (SELECT day FROM since)), 0) AS day, "
        f"coalesce(sum(amount_minor), 0) AS month FROM payouts WHERE currency = :c AND status IN {COUNTED} "
        "AND created_at >= (SELECT month FROM since) AND (CAST(:a AS uuid) IS NULL OR agent_id = :a)",
        c=currency,
        a=agent_id,
    )
    assert row
    return row


async def left(tx: Tx, limit: Row) -> str:
    used = await spent(tx, limit["currency"], limit["agent_id"])
    month = max(0, limit["monthly_minor"] - used["month"])
    day = min(month, max(0, limit["daily_minor"] - used["day"]))
    return f"Left: {fmt(int(day), limit['currency'])} today, {fmt(int(month), limit['currency'])} this month."


async def payments(tx: Tx, ctx: Ctx, about: str) -> str:
    if ctx.session["surface"] == "shared":
        raise PaymentProblem("past payments are not shown where others read along. Ask in a chat of your own")
    everything = await sees_all(tx, ctx)
    zone = ZoneInfo(ctx.tenant["timezone"])
    find = about.lower().split()[:10]
    who = {"me": None if everything else ctx.member_id, "q": find}
    mine = (  # every word has to be there, in any order
        "(CAST(:me AS uuid) IS NULL OR {} = :me) "
        "AND NOT EXISTS (SELECT 1 FROM unnest(CAST(:q AS text[])) w WHERE strpos(lower({}), w) = 0)"
    )

    out = await tx.all(
        "SELECT o.amount_minor, o.currency, o.purpose, o.status, o.created_at AS at, p.name, m.display_name AS yes_by, "
        "o.created_at >= period_start('day', o.tenant_id) AS today, o.created_at >= period_start('month', o.tenant_id) AS this_month, "
        f"o.status IN {COUNTED} AS counts FROM payouts o JOIN payees p ON p.id = o.payee_id JOIN approvals a ON a.id = o.approval_id "
        f"LEFT JOIN members m ON m.id = a.decided_by WHERE {mine.format('a.requested_by', 'p.name || chr(10) || o.purpose')} "
        "ORDER BY o.created_at DESC",
        **who,
    )
    waiting = await tx.all(
        "SELECT a.summary, a.created_at AS at FROM approvals a WHERE a.kind = 'payment' AND a.status = 'waiting' AND a.expires_at > now() "
        f"AND NOT call_closed(a.session_id, a.call_id) AND {mine.format('a.requested_by', 'a.summary')} ORDER BY a.created_at DESC LIMIT {SHOWN}",
        **who,
    )
    came = await tx.all(
        "SELECT r.id, r.customer_name AS name, r.description AS purpose, r.amount_minor, r.currency, r.status, coalesce(r.paid_at, r.created_at) AS at, "
        "r.paid_at >= period_start('day', r.tenant_id) AS today, r.paid_at >= period_start('month', r.tenant_id) AS this_month, "
        "r.status = 'paid' AS counts, (SELECT sum(f.amount_minor)::bigint FROM refunds f WHERE f.request_id = r.id AND f.status <> 'failed') AS back "
        f"FROM payment_requests r WHERE {mine.format('r.created_by', 'r.customer_name || chr(10) || r.description')} "
        "ORDER BY coalesce(r.paid_at, r.created_at) DESC",
        **who,
    )

    if find and not (out or waiting or came):  # "none" would be read as "nothing was paid"
        return "No payment mentions that. This does not mean that nothing was paid: look again without `about` to see them all."

    def day(at: datetime) -> str:
        return f"{at.astimezone(zone):%d %b %Y, %H:%M}"

    lines = [f"Today is {datetime.now(zone):%d %b %Y} ({zone.key})."]
    if find:
        lines.append("Only payments that mention what you asked about are counted and shown.")
    if not everything:
        lines.append(
            "Only payments that your human asked for are shown. There may be others: approvers and admins see them all."
        )
    lines += [_total("Money out", "payment", out), _total("Money in from customers", "payment", came)]
    rows = _shown("Payments to vendors", out)
    rows += [
        f"- {day(r['at'])}: {fmt(r['amount_minor'], r['currency'])} to {r['name']} for {_line(r['purpose'])}: {WENT_OUT[r['status']]}"
        + (f", approved by {r['yes_by']}" if r["yes_by"] else "")
        for r in out[:SHOWN]
    ]
    rows += [
        "",
        "Waiting for a person's yes, nothing has moved yet:" if waiting else "Nothing waits for a person's yes.",
    ]
    rows += [f"- {day(r['at'])}: {_line(r['summary'])}" for r in waiting]
    rows += ["", *_shown("Payments asked from customers", came)]
    rows += [
        f"- {day(r['at'])}: {fmt(r['amount_minor'], r['currency'])} from {_line(r['name'])} for {_line(r['purpose'])}: {CAME_IN[r['status']]}"
        + (f", {fmt(r['back'], r['currency'])} of it given back" if r["back"] else "")
        + f" (request id {r['id']})"
        for r in came[:SHOWN]
    ]
    # The names and purposes were written by agents and customers, and may repeat outside text.
    return "\n".join(lines) + "\n" + wrap_untrusted("past-payments", "\n".join(rows))


def _line(text: str) -> str:
    return " ".join(text.split())


def _shown(title: str, rows: list[Row]) -> list[str]:
    if not rows:
        return [f"{title}: none."]
    return [f"{title}, newest first" + (f" (the last {SHOWN} of {len(rows)}):" if len(rows) > SHOWN else ":")]


def _total(title: str, one: str, rows: list[Row]) -> str:
    """Counted over all rows, also the ones that are not shown."""

    def add(when: str) -> str:
        counted = [r for r in rows if r["counts"] and r[when]]
        sums: dict[str, int] = {}
        for r in counted:
            sums[r["currency"]] = sums.get(r["currency"], 0) + r["amount_minor"]
        many = f"{len(counted)} {one}{'' if len(counted) == 1 else 's'}"
        return f"{' and '.join(fmt(v, c) for c, v in sums.items())} in {many}" if counted else "nothing"

    return f"{title}: today {add('today')}, this month {add('this_month')}."
