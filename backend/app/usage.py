"""What every model call cost, by agent and session. The spending caps read this table."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from app.db import Tx, notify
from app.models.types import Usage
from app.settings import Settings


async def record_usage(
    tx: Tx, tenant_id: UUID, agent_id: UUID, session_id: UUID, kind: str, model: str, u: Usage
) -> None:
    await tx.run(
        "INSERT INTO usage_events (tenant_id, agent_id, session_id, kind, model, tokens_in, tokens_out, tokens_cached, cost_usd, "
        "price_known) VALUES (:t, :a, :s, :k, :m, :i, :o, :c, :usd, :p)",
        t=tenant_id,
        a=agent_id,
        s=session_id,
        k=kind,
        m=model,
        i=u.tokens_in,
        o=u.tokens_out,
        c=u.tokens_cached,
        usd=u.cost_usd,
        p=u.price_known,
    )


async def allowance(tx: Tx, member_id: UUID, st: Settings) -> dict[str, float] | None:
    """What this person may use of today's AI money, and has used: their own amount, or the one for everybody, or a fixed
    share of the workspace's. None for someone who is alone, because then there is nobody to share with."""
    row = await tx.one(
        "SELECT coalesce(m.ai_usd_a_day, t.person_ai_usd_a_day, coalesce(t.daily_cost_limit_usd, CAST(:d AS numeric)) * CAST(:share AS numeric))::float AS most, "
        "coalesce((SELECT sum(u.cost_usd) FROM usage_events u WHERE u.member_id = m.id AND u.created_at >= (SELECT period_start('day', t.id))), 0)::float AS used, "
        "m.ai_usd_a_day IS NOT NULL OR t.person_ai_usd_a_day IS NOT NULL AS chosen, "
        "(SELECT count(*) FROM members x WHERE x.tenant_id = t.id AND x.status = 'active') AS people "
        "FROM members m JOIN tenants t ON t.id = m.tenant_id WHERE m.id = :m",
        d=st.daily_cost_limit_usd,
        share=st.person_share,
        m=member_id,
    )
    if not row or (row["people"] < 2 and not row["chosen"]):
        return None
    return {"most": row["most"], "used": row["used"]}


async def day_budget(tx: Tx, tenant_id: UUID, usual: float) -> bool:
    """Is there AI budget left today, on the workspace's own clock? Admins are told once a day when four
    fifths are gone, while there is still time to raise it, and once when it is all gone."""
    row = await tx.one(
        "SELECT coalesce(t.daily_cost_limit_usd, CAST(:d AS numeric)) AS cap, period_start('day', t.id) AS today, "
        # In a SELECT of its own, so that it is worked out once. Without that Postgres did it again for every row of the day.
        "coalesce((SELECT sum(cost_usd) FROM usage_events WHERE tenant_id = t.id AND created_at >= (SELECT period_start('day', t.id))), 0) AS spent "
        "FROM tenants t WHERE t.id = :t",
        t=tenant_id,
        d=usual,
    )
    assert row
    cap, spent = row["cap"], row["spent"]
    if spent < cap * Decimal("0.8"):
        return True
    kind, text = (
        ("ai_budget_low", f"Agents have used ${spent:.2f} of today's ${cap:.2f} AI budget.")
        if spent < cap
        else (
            "ai_budget_gone",
            f"Today's AI budget of ${cap:.2f} is used up. Agents stop until tomorrow or a new limit.",
        )
    )
    await tx.run("SELECT pg_advisory_xact_lock(hashtext('ai_budget'), hashtext(:t))", t=str(tenant_id))
    told = await tx.value(  # a raised limit that is used up as well is worth saying again
        "SELECT 1 FROM alerts WHERE tenant_id = :t AND kind = :k AND created_at >= :s AND detail LIKE :c",
        t=tenant_id,
        k=kind,
        s=row["today"],
        c=f"%${cap:.2f}%",
    )
    if not told:
        await tx.run(
            "INSERT INTO alerts (tenant_id, kind, detail) VALUES (:t, :k, :d)", t=tenant_id, k=kind, d=text
        )
        for m in await tx.all(
            "SELECT id FROM members WHERE tenant_id = :t AND role IN ('owner', 'admin') AND status = 'active'",
            t=tenant_id,
        ):
            await notify(tx, tenant_id, m["id"], "alert", f"{text} You can change the limit on the Admin page.")
    return spent < cap
