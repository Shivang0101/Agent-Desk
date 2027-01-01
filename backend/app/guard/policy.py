"""The rules that decide whether an action runs, asks, or is refused.

From strongest to weakest:
  1. Built-in rules nobody can change (app/config/policy.yaml), and payments, which always ask.
  2. Locked admin rules: a floor. Nobody below can loosen it, only tighten it.
  3. A person's own rules, and the consent they gave on earlier approvals.
  4. Ordinary admin rules: the workspace's defaults.
  5. Defaults by how risky the action is.
Where several rules of one layer match, the strictest wins.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from app.db import Row, Tx
from app.domain import STRICTNESS, Effect, Risk
from app.guard.context import Ctx

DEFAULTS = {
    Risk.READ: Effect.ALLOW,
    Risk.WRITE: Effect.ALLOW,
    Risk.EXTERNAL: Effect.ASK,
    Risk.CONFIG: Effect.ASK,
    Risk.DESTRUCTIVE: Effect.ASK,
    Risk.SPEND: Effect.ASK,
}


@dataclass(frozen=True)
class Decision:
    effect: Effect
    source: str  # which rule layer decided; shown to people
    reason: str = ""
    by_manager: bool = False  # who is asked


def stricter(a: Decision, b: Decision) -> Decision:
    return a if STRICTNESS[a.effect] >= STRICTNESS[b.effect] else b


def _strictest(rules: list[Row], source: str) -> Decision | None:
    if not rules:
        return None
    r = max(rules, key=lambda r: (STRICTNESS[Effect(r["effect"])], r["by_manager"]))
    why = r["note"] or f"a rule about '{r['tool_pattern']}'"
    return Decision(Effect(r["effect"]), source, why, r["by_manager"] and r["effect"] == "ask")


def _matching(rules: list[Row], tool: str, risk: Risk, agent_id: UUID, member_id: UUID) -> list[Row]:
    return [
        r
        for r in rules
        if (r["agent_id"] in (None, agent_id))
        and (r["scope"] == "admin" or r["member_id"] == member_id)
        and fnmatch.fnmatchcase(tool, r["tool_pattern"])
        and r["risk"] in (None, risk.value)
    ]


def floor(rules: list[Row], tool: str, risk: Risk, agent_id: UUID, member_id: UUID) -> Decision | None:
    return _strictest([r for r in _matching(rules, tool, risk, agent_id, member_id) if r["locked"]], "locked rule")


def evaluate(rules: list[Row], tool: str, risk: Risk, agent_id: UUID, member_id: UUID) -> Decision:
    hits = _matching(rules, tool, risk, agent_id, member_id)
    base = (
        _strictest([r for r in hits if r["scope"] == "member"], "your rule")
        or _strictest([r for r in hits if r["scope"] == "admin" and not r["locked"]], "workspace rule")
        or Decision(DEFAULTS[risk], "default", f"the default for {risk.value} actions")
    )
    lock = floor(rules, tool, risk, agent_id, member_id)
    return stricter(lock, base) if lock else base


# ------------------------------------------------------------------ consent given on an approval


def scopes_offered(risk: Risk, session: Row) -> list[str]:
    """How far a yes may reach. The riskier the action, the shorter the reach."""
    if risk == Risk.SPEND:
        return ["once"]
    if risk == Risk.DESTRUCTIVE:
        return ["once", "session"]
    out = ["once", "session", "task", "hours", "always"]
    if session["schedule_id"]:
        out.insert(3, "schedule")
    return out


async def find_grant(tx: Tx, ctx: Ctx, tool: str, dest: str) -> Row | None:
    """Earlier consent that covers this call: same agent, person, tool and destination."""
    return await tx.one(
        "SELECT * FROM grants WHERE agent_id = :a AND member_id = :m AND tool_name = :tool AND destination = :d "
        "AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now()) AND (scope IN ('hours', 'always') "
        "OR (scope = 'session' AND session_id = :s) OR (scope = 'task' AND root_session_id = :r) "
        "OR (scope = 'schedule' AND schedule_id = CAST(:sc AS uuid))) LIMIT 1",
        a=ctx.agent_id,
        m=ctx.member_id,
        tool=tool,
        d=dest,
        s=ctx.session_id,
        r=ctx.session["root_id"],
        sc=ctx.session["schedule_id"],
    )


async def create_grant(tx: Tx, approval: Row, session: Row, scope: str, hours: int | None) -> UUID | None:
    if scope == "once":
        return None  # that is the approval itself
    expires = datetime.now(UTC) + timedelta(hours=hours or 8) if scope == "hours" else None
    params: dict[str, Any] = {"t": approval["tenant_id"], "a": approval["agent_id"], "m": approval["requested_by"]}
    return await tx.value(
        "INSERT INTO grants (tenant_id, agent_id, member_id, tool_name, destination, scope, session_id, root_session_id, schedule_id, "
        "approval_id, expires_at) VALUES (:t, :a, :m, :tool, :d, :sc, :s, :r, :sch, :ap, :e) RETURNING id",
        **params,
        tool=approval["tool_name"],
        d=approval["destination"],
        sc=scope,
        s=session["id"],
        r=session["root_id"],
        sch=session["schedule_id"],
        ap=approval["id"],
        e=expires,
    )
