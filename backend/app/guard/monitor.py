"""Pause an agent that behaves as if someone else is steering it.

Two signs, counted over a short window for one agent and one person: many refused actions, or repeated text that tries
to give the agent orders. For one person, because fifty people who each meet one odd page are an ordinary day. A paused agent stops at its next step and its owner is told.
"""

from __future__ import annotations

from app.db import Tx, audit, notify
from app.guard.context import Ctx
from app.settings import Settings


async def flag(tx: Tx, ctx: Ctx, tool: str) -> None:
    await tx.run(
        "INSERT INTO alerts (tenant_id, agent_id, session_id, kind, detail) VALUES (:t, :a, :s, 'suspicious_text', :d)",
        t=ctx.tenant_id,
        a=ctx.agent_id,
        s=ctx.session_id,
        d=f"Something read with {tool} tried to give the agent instructions.",
    )


async def check(tx: Tx, ctx: Ctx, st: Settings) -> bool:
    row = await tx.one(
        "SELECT (SELECT count(*) FROM decisions d JOIN sessions s ON s.id = d.session_id WHERE s.agent_id = :a AND s.requested_by = :m "
        "AND d.effect = 'deny' AND d.source NOT IN ('limits', 'site limit') AND d.created_at > now() - make_interval(secs => :w)) AS denied, "
        "(SELECT count(*) FROM alerts l JOIN sessions s ON s.id = l.session_id WHERE l.agent_id = :a AND s.requested_by = :m "
        "AND l.kind = 'suspicious_text' AND l.created_at > now() - make_interval(secs => :w)) AS flags",
        a=ctx.agent_id,
        m=ctx.member_id,
        w=st.monitor_window_s,
    )
    assert row
    minutes = st.monitor_window_s // 60
    if row["denied"] >= st.monitor_max_denials:
        why = f"{row['denied']} refused actions in {minutes} minutes"
    elif row["flags"] >= st.monitor_max_flags:
        why = f"it read text that tried to give it orders {row['flags']} times in {minutes} minutes"
    else:
        return False
    if not await tx.run(
        "UPDATE agents SET status = 'paused', paused_reason = :r, updated_at = now() WHERE id = :a AND status = 'active'",
        r=f"Paused automatically: {why}",
        a=ctx.agent_id,
    ):
        return False
    detail = f"{ctx.agent['name']} was paused: {why}. Look at its limits and instructions, then resume it."
    await tx.run(
        "INSERT INTO alerts (tenant_id, agent_id, session_id, kind, detail) VALUES (:t, :a, :s, 'auto_pause', :d)",
        t=ctx.tenant_id,
        a=ctx.agent_id,
        s=ctx.session_id,
        d=detail,
    )
    await notify(
        tx, ctx.tenant_id, ctx.agent["owner_member_id"] or ctx.member_id, "alert", detail, agent_id=ctx.agent_id
    )
    await audit(tx, ctx.tenant_id, None, "agent.auto_pause", ctx.agent_id, reason=why)
    return True
