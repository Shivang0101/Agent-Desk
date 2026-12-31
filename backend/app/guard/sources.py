"""Where did this come from? For each detail of a payment, the places where the same value was read.

The guard works this out from what was recorded while the work went on: the person's own messages, and the
results of the tools it ran itself. The AI is never asked. Two things it does not claim: a value that was
read somewhere is not proof of why the AI chose it, and a value found nowhere is shown as just that.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from app.db import Row, Tx
from app.guard.context import Ctx

# person: someone here wrote or saved it. outside: a web page, an app, an email. unclear: an agent wrote it
# down earlier, and where it had it from was not kept.
Kind = Literal["person", "outside", "unclear"]
OUTSIDE = "(d.tool_name IN ('web_fetch', 'web_search', 'read_inbox') OR d.tool_name LIKE 'mcp\\_%')"
_NUMBER = re.compile(
    r"(?<![\d_#/-])(?<!\d[.,])\d[\d,]*(?:\.\d+)?(?!\d|[.,]\d|_|\s*(?:k|lakh|crore|m|million)\b)", re.IGNORECASE
)
_FENCE = re.compile(r'<untrusted source="([^"]*)"')


@dataclass(frozen=True)
class Place:
    kind: Kind
    name: str
    text: str
    at: datetime

    def shown(self) -> dict[str, str]:
        return {"kind": self.kind, "name": self.name, "at": self.at.isoformat()}


def _fenced(tool: str, text: str) -> str:
    m = _FENCE.search(text)
    return (m[1] if m else tool).removeprefix("connector:")


async def places(tx: Tx, ctx: Ctx) -> list[Place]:
    """Everything that was read in this work, and in the work that started it (they share one chain)."""
    written = await tx.all(  # a goal counts as a person's only when no agent started the task
        "SELECT e.type, e.payload->>'text' AS text, coalesce(e.payload->>'author', m.display_name) AS who, s.kind, e.created_at AS at "
        "FROM events e JOIN sessions s ON s.id = e.session_id JOIN members m ON m.id = s.requested_by WHERE s.chain_id = :c "
        "AND (e.type = 'user_message' OR (e.type = 'note' AND s.kind IN ('task', 'scheduled') AND s.id = s.chain_id)) ORDER BY e.created_at",
        c=ctx.session["chain_id"],
    )
    read = await tx.all(  # the guard's own record of what it fetched, not the worker's copy
        "SELECT d.tool_name AS tool, d.result->>'content' AS text, d.created_at AS at FROM decisions d JOIN sessions s ON s.id = d.session_id "
        f"WHERE s.chain_id = :c AND d.exec_state = 'done' AND d.result->>'is_error' = 'false' AND {OUTSIDE} ORDER BY d.created_at",
        c=ctx.session["chain_id"],
    )
    planned = await tx.all(  # in a job, the plan and what people wrote into it
        "SELECT CASE WHEN j.agent_id IS NULL THEN 'person' ELSE 'unclear' END AS kind, 'the plan of the job' AS name, "
        "concat_ws(' ; ', j.title, j.goal, (SELECT string_agg(concat_ws(' ; ', s.title, s.details), ' ; ') FROM job_steps s WHERE s.job_id = j.id)) "
        "AS text, j.created_at AS at FROM jobs j WHERE j.id = :c UNION ALL "
        "SELECT 'person', concat(m.display_name, ', in a step of the job'), s.result, s.finished_at FROM job_steps s "
        "JOIN members m ON m.id = s.finished_by WHERE s.job_id = :c AND s.agent_id IS NULL AND s.result <> ''",
        c=ctx.session["chain_id"],
    )
    kept = await tx.all(
        "SELECT e.payload->>'name' AS tool, e.payload->>'content' AS text, e.created_at AS at FROM events e JOIN sessions s ON s.id = e.session_id "
        "WHERE s.chain_id = :c AND e.type = 'tool_result' AND e.payload->>'name' IN ('read_list', 'search_memory', 'load_skill', 'list_payments') "
        "ORDER BY e.created_at",
        c=ctx.session["chain_id"],
    )
    out = [
        Place(
            "person",
            f"{r['who']}'s {'message' if r['type'] == 'user_message' else r['kind'].replace('scheduled', 'schedule')}",
            r["text"],
            r["at"],
        )
        for r in written
    ]
    out += [Place(**r) for r in planned]
    out += [Place("outside", _fenced(r["tool"], r["text"]), r["text"], r["at"]) for r in read]
    words = {
        "read_list": "a list an agent keeps",
        "search_memory": "the agent's own notes",
        "load_skill": "a skill",
        "list_payments": "an earlier payment",
    }
    out += [Place("unclear", words[r["tool"]], r["text"], r["at"]) for r in kept]
    return out


def says_amount(text: str, amount: Decimal) -> bool:
    for m in _NUMBER.finditer(text):
        try:
            if Decimal(m[0].replace(",", "")) == amount:
                return True
        except InvalidOperation:
            continue
    return False


def says_words(text: str, value: str) -> bool:
    words = [re.escape(w) for w in value.split()]
    return bool(words) and re.search(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)", text, re.IGNORECASE) is not None


def says_purpose(text: str, purpose: str) -> bool:
    """The whole phrase, or every part with a number in it, such as an invoice number."""
    numbers = [w.strip(".,;:()") for w in purpose.split() if re.search(r"\d", w)]
    return says_words(text, purpose) or (bool(numbers) and all(says_words(text, n) for n in numbers))


def detail(name: str, value: str, found: list[Place]) -> dict[str, Any]:
    kinds = {p.kind for p in found}
    if "person" in kinds:
        level, note = "ok", ""
    elif "outside" in kinds:
        level, note = "outside", "Only outside text says this. Nobody here wrote it."
    elif kinds:
        level, note = "unknown", "An agent wrote this down earlier. Where it had it from was not kept."
    else:
        level, note = "unknown", "Not found in anything this agent read. It may have made this up."
    order = {"person": 0, "outside": 1, "unclear": 2}
    seen = {(p.kind, p.name): p for p in reversed(found)}  # the first time each place said it
    return {
        "name": name,
        "value": value,
        "level": level,
        "note": note,
        "found": [p.shown() for p in sorted(seen.values(), key=lambda p: (order[p.kind], p.at))][:4],
    }


async def account(tx: Tx, payee: Row) -> dict[str, Any]:
    """The bank account never comes from an agent: it is the saved payee's. So the question is who saved it,
    and whether outside text had brought it, or the name, up before that."""
    who = await tx.value("SELECT display_name FROM members WHERE id = :m", m=payee["created_by"])
    out = {
        "name": "Bank account",
        "value": payee["fund_account_id"],
        "level": "ok" if who else "unknown",
        "note": "" if who else "Who saved this payee was not recorded.",
        "found": [{"kind": "person", "name": f"saved by {who}", "at": payee["created_at"].isoformat()}]
        if who
        else [],
    }
    before = await tx.all(
        "SELECT d.tool_name AS tool, d.result->>'content' AS text, d.created_at AS at FROM decisions d "
        f"WHERE d.exec_state = 'done' AND d.result->>'is_error' = 'false' AND {OUTSIDE} AND d.created_at < :saved "
        "AND d.created_at > :saved - interval '30 days' AND (strpos(d.result->>'content', :account) > 0 "
        "OR strpos(lower(d.result->>'content'), lower(:payee)) > 0) ORDER BY d.created_at LIMIT 200",
        saved=payee["created_at"],
        account=payee["fund_account_id"],
        payee=payee["name"],
    )
    for value, text in (
        (payee["fund_account_id"], "This account was in outside text before it was saved here."),
        (payee["name"], "Outside text named this payee before it was saved here."),
    ):
        if hit := next((r for r in before if len(value) > 5 and says_words(r["text"], value)), None):
            place = Place("outside", _fenced(hit["tool"], hit["text"]), "", hit["at"])
            return out | {
                "level": "danger",
                "note": f"{text} Check it with them on a phone number you already had.",
                "found": [place.shown(), *out["found"]],
            }
    return out


async def of_payment(
    tx: Tx, ctx: Ctx, payee: Row, amount: Decimal, shown: str, purpose: str
) -> list[dict[str, Any]]:
    read = await places(tx, ctx)
    return [
        detail("Pay to", payee["name"], [p for p in read if says_words(p.text, payee["name"])]),
        await account(tx, payee),
        detail("Amount", shown, [p for p in read if says_amount(p.text, amount)]),
        detail("For", purpose, [p for p in read if says_purpose(p.text, purpose)]),
    ]


async def of_refund(
    tx: Tx, ctx: Ctx, request: Row, amount: Decimal, shown: str, reason: str
) -> list[dict[str, Any]]:
    read = await places(tx, ctx)
    paid = {
        "kind": "person",
        "name": "the payment they made",
        "at": (request["paid_at"] or request["created_at"]).isoformat(),
    }
    return [
        {"name": "Back to", "value": request["customer_name"], "level": "ok", "note": "", "found": [paid]},
        detail("Amount", shown, [p for p in read if says_amount(p.text, amount)]),
        detail("Because", reason, [p for p in read if says_purpose(p.text, reason)]),
    ]
