"""Everything else in a workspace: the inbox, schedules, skills, memory, keys, costs and history."""

from __future__ import annotations

import hashlib
import secrets
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from app import memory, schedules
from app.api.deps import KEY_PREFIX, Tr, Who, agent_for, need, signed_in
from app.db import Row, Tx, audit
from app.domain import Person
from app.text import timezone as current_name
from app.usage import allowance
from app.web import auth
from app.web.idempotency import once

router = APIRouter(prefix="/v1")


def found(rows: int | Row | None, what: str) -> None:
    if not rows:
        raise HTTPException(404, f"there is no such {what}")


# ------------------------------------------------------------------ me and the workspace
class MeIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=100)
    timezone: str

    _real = field_validator("timezone")(current_name)


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    daily_cost_limit_usd: float | None = Field(None, ge=0, le=100_000)
    timezone: str = "UTC"  # when a day starts, for the daily limits

    _real = field_validator("timezone")(current_name)


@router.get("/me")
async def me(tx: Tr, who: Who, request: Request) -> dict[str, Any]:
    m = await tx.one(
        "SELECT id, display_name, role, timezone, away_until, memory_on, (SELECT name FROM teams t WHERE t.id = members.team_id) AS team, (SELECT count(*) FROM notifications n WHERE n.member_id = members.id AND n.read_at IS NULL) "
        "AS unread, (SELECT count(*) FROM room_people p WHERE p.member_id = members.id AND EXISTS (SELECT 1 FROM messages x WHERE x.thread_id = p.room_id "
        "AND x.created_at > p.read_at)) AS rooms_unread, (SELECT count(*) FROM job_steps s JOIN jobs j ON j.id = s.job_id AND j.state IN ('running', 'paused') "
        "WHERE s.member_id = members.id AND s.state = 'doing') AS my_steps FROM members WHERE id = :m",
        m=who.member_id,
    )
    t = await tx.one(
        "SELECT id, name, status, timezone, daily_cost_limit_usd::float AS daily_cost_limit_usd, "
        "person_ai_usd_a_day::float AS person_ai_usd_a_day, trusted_hosts FROM tenants"
    )
    assert t and m
    m["allowance"] = await allowance(tx, who.member_id, request.app.state.st)
    st = request.app.state.st
    usual = {"usual_daily_limit_usd": st.daily_cost_limit_usd, "usual_person_share": st.person_share}
    return {"member": m, "workspace": {**t, **usual}}


@router.get("/workspaces")
async def workspaces(request: Request, login: Annotated[auth.Login, Depends(signed_in)]) -> list[dict[str, Any]]:
    async with request.app.state.db.anonymous() as tx:
        rows = await tx.all("SELECT tenant_id, tenant_name FROM lookup_memberships(:s)", s=login.subject)
    return [{"id": r["tenant_id"], "name": r["tenant_name"]} for r in rows]


@router.patch("/me")
async def update_me(b: MeIn, tx: Tr, who: Who) -> dict[str, bool]:
    await tx.run(
        "UPDATE members SET display_name = :n, timezone = :z WHERE id = :m",
        n=b.display_name,
        z=b.timezone,
        m=who.member_id,
    )
    return {"ok": True}


@router.patch("/workspace")
async def update_workspace(b: WorkspaceIn, tx: Tr, who: Who) -> dict[str, bool]:
    need(who, "admin")
    if not await tx.value("SELECT 1 FROM pg_timezone_names WHERE name = :z", z=b.timezone):
        raise HTTPException(422, "the database does not know that time zone")  # the limits are counted there
    await tx.run(
        "UPDATE tenants SET name = :n, daily_cost_limit_usd = :c, timezone = :z WHERE id = :t",
        n=b.name,
        z=b.timezone,
        c=b.daily_cost_limit_usd,
        t=who.tenant_id,
    )
    await audit(tx, who.tenant_id, who.member_id, "workspace.updated", None, **b.model_dump())
    return {"ok": True}


@router.get("/members")
async def members(tx: Tr, who: Who) -> list[Row]:
    rows = await tx.all(
        "SELECT m.id, m.display_name, m.email, m.role, m.subject IS NOT NULL AS joined, m.created_at, m.team_id, t.name AS team, "
        "m.away_until, m.ai_usd_a_day::float AS ai_usd_a_day, "
        "EXISTS (SELECT 1 FROM approvers a WHERE a.member_id = m.id) AS approver FROM members m LEFT JOIN teams t ON t.id = m.team_id "
        "WHERE m.status = 'active' ORDER BY m.created_at, m.display_name"
    )
    if not who.at_least("admin"):
        for r in rows:
            del r["email"], r["ai_usd_a_day"]
    return rows


@router.get("/teams")
async def teams(tx: Tr, who: Who) -> list[Row]:
    """Who decides for whom is no secret. Changing it is the guard's work, like everything about whose yes counts."""
    return await tx.all(
        "SELECT t.id, t.name, t.manager_id, m.display_name AS manager, t.stand_in_id, s.display_name AS stand_in, "
        "coalesce(m.away_until > now(), false) AS manager_away, (SELECT count(*) FROM members x WHERE x.team_id = t.id AND x.status = 'active') AS people "
        "FROM teams t LEFT JOIN members m ON m.id = t.manager_id LEFT JOIN members s ON s.id = t.stand_in_id ORDER BY t.name"
    )


# ------------------------------------------------------------------ inbox
class ReadIn(BaseModel):
    ids: list[UUID] = Field(max_length=200)


@router.get("/notifications")
async def notifications(tx: Tr, who: Who) -> list[Row]:
    return await tx.all(
        "SELECT n.id, n.kind, n.ref_id, n.body, n.read_at, n.created_at, a.name AS agent FROM notifications n "
        "LEFT JOIN agents a ON a.id = n.agent_id WHERE n.member_id = :m ORDER BY n.created_at DESC LIMIT 100",
        m=who.member_id,
    )


@router.post("/notifications/read")
async def mark_read(b: ReadIn, tx: Tr, who: Who) -> dict[str, int]:
    return {
        "read": await tx.run(
            "UPDATE notifications SET read_at = now() WHERE member_id = :m AND id = ANY(:i) AND read_at IS NULL",
            m=who.member_id,
            i=b.ids,
        )
    }


# ------------------------------------------------------------------ schedules
class ScheduleIn(BaseModel):
    agent_id: UUID
    name: str = Field(min_length=1, max_length=100)
    cron: str = Field(max_length=100)
    timezone: str = Field("UTC", max_length=60)
    prompt: str = Field(min_length=1, max_length=20_000)
    enabled: bool = True


@router.get("/schedules")
async def list_schedules(tx: Tr, who: Who) -> list[Row]:
    return await tx.all(
        "SELECT s.*, a.name AS agent, m.display_name AS runs_for FROM schedules s JOIN agents a ON a.id = s.agent_id "
        "JOIN members m ON m.id = s.member_id WHERE s.member_id = :m ORDER BY s.created_at",
        m=who.member_id,
    )


@router.post("/schedules", status_code=201)
async def create_schedule(b: ScheduleIn, tx: Tr, who: Who) -> Row:
    need(who, "member")
    await agent_for(tx, who, b.agent_id)
    if wrong := schedules.check(b.cron, b.timezone):
        raise HTTPException(422, wrong)
    row = await tx.one(
        "INSERT INTO schedules (tenant_id, agent_id, member_id, name, cron, timezone, prompt, enabled, next_run_at) VALUES "
        "(:t, :a, :m, :n, :c, :z, :p, :e, :x) ON CONFLICT (agent_id, name) DO NOTHING RETURNING *",
        t=who.tenant_id,
        a=b.agent_id,
        m=who.member_id,
        n=b.name,
        c=b.cron,
        z=current_name(b.timezone),
        p=b.prompt,
        e=b.enabled,
        x=schedules.next_run(b.cron, b.timezone),
    )
    if not row:
        raise HTTPException(409, "this agent already has a schedule with that name")
    await audit(tx, who.tenant_id, who.member_id, "schedule.created", row["id"], name=b.name, cron=b.cron)
    return row


async def _mine(tx: Tx, who: Person, schedule_id: UUID) -> Row:
    s = await tx.one("SELECT * FROM schedules WHERE id = :s AND member_id = :m", s=schedule_id, m=who.member_id)
    found(s, "schedule of yours")
    assert s
    return s


@router.put("/schedules/{schedule_id}")
async def change_schedule(schedule_id: UUID, b: ScheduleIn, tx: Tr, who: Who) -> dict[str, bool]:
    need(who, "member")
    await _mine(tx, who, schedule_id)
    await agent_for(tx, who, b.agent_id)
    if wrong := schedules.check(b.cron, b.timezone):
        raise HTTPException(422, wrong)
    if await tx.value(
        "SELECT 1 FROM schedules WHERE agent_id = :a AND name = :n AND id <> :s",
        a=b.agent_id,
        n=b.name,
        s=schedule_id,
    ):
        raise HTTPException(409, "this agent already has a schedule with that name")
    await tx.run(
        "UPDATE schedules SET agent_id = :a, name = :n, cron = :c, timezone = :z, prompt = :p, enabled = :e, next_run_at = :x WHERE id = :s",
        a=b.agent_id,
        n=b.name,
        c=b.cron,
        z=current_name(b.timezone),
        p=b.prompt,
        e=b.enabled,
        x=schedules.next_run(b.cron, b.timezone),
        s=schedule_id,
    )
    await audit(tx, who.tenant_id, who.member_id, "schedule.changed", schedule_id, name=b.name, cron=b.cron)
    return {"ok": True}


@router.post("/schedules/{schedule_id}/run", status_code=201)
async def run_schedule(schedule_id: UUID, request: Request, tx: Tr, who: Who) -> JSONResponse:
    """Once now, also when it is switched off. The next time by the clock stays as it is."""
    need(who, "member")
    s = await _mine(tx, who, schedule_id)
    await agent_for(tx, who, s["agent_id"])

    async def work() -> dict[str, Any]:
        await tx.run("UPDATE schedules SET last_run_at = now() WHERE id = :s", s=schedule_id)
        return {"id": (await schedules.start(tx, s))["id"]}

    return await once(tx, who, request, work)


@router.post("/schedules/{schedule_id}/{state}")
async def toggle_schedule(schedule_id: UUID, state: str, tx: Tr, who: Who) -> dict[str, bool]:
    if state not in ("on", "off"):
        raise HTTPException(404, "use on or off")
    s = await tx.one(
        "SELECT cron, timezone FROM schedules WHERE id = :s AND member_id = :m", s=schedule_id, m=who.member_id
    )
    found(s, "schedule")
    assert s
    await tx.run(
        "UPDATE schedules SET enabled = :e, next_run_at = :x WHERE id = :s",
        e=state == "on",
        x=schedules.next_run(s["cron"], s["timezone"]),
        s=schedule_id,
    )
    return {"ok": True}


@router.delete("/schedules/{schedule_id}")
async def delete_schedule(schedule_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    found(
        await tx.run(
            "DELETE FROM schedules WHERE id = :s AND member_id = :m",
            s=schedule_id,
            m=who.member_id,
        ),
        "schedule",
    )
    await audit(tx, who.tenant_id, who.member_id, "schedule.deleted", schedule_id)
    return {"ok": True}


# ------------------------------------------------------------------ skills
class SkillIn(BaseModel):
    description: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=20_000)


@router.get("/skills")
async def list_skills(tx: Tr, who: Who) -> list[Row]:
    return await tx.all("SELECT id, name, description, body, version, updated_at FROM skills ORDER BY name")


@router.put("/skills/{name}")
async def save_skill(name: str, b: SkillIn, tx: Tr, who: Who) -> dict[str, Any]:
    need(who, "admin")
    if not name.replace("-", "").isalnum() or name != name.lower() or len(name) > 60:
        raise HTTPException(422, "use small letters, numbers and dashes in the name")
    row = await tx.one(
        "INSERT INTO skills (tenant_id, name, description, body) VALUES (:t, :n, :d, :b) ON CONFLICT (tenant_id, name) DO UPDATE SET "
        "description = EXCLUDED.description, body = EXCLUDED.body, version = skills.version + 1, updated_at = now() RETURNING id, version",
        t=who.tenant_id,
        n=name,
        d=b.description,
        b=b.body,
    )
    assert row
    await tx.run(
        "INSERT INTO skill_versions (tenant_id, skill_id, version, body) VALUES (:t, :s, :v, :b)",
        t=who.tenant_id,
        s=row["id"],
        v=row["version"],
        b=b.body,
    )
    await audit(tx, who.tenant_id, who.member_id, "skill.saved", name, version=row["version"])
    return row


@router.delete("/skills/{name}")
async def delete_skill(name: str, tx: Tr, who: Who) -> dict[str, bool]:
    need(who, "admin")
    found(await tx.run("DELETE FROM skills WHERE name = :n", n=name), "skill")
    await audit(tx, who.tenant_id, who.member_id, "skill.deleted", name)
    return {"ok": True}


# ------------------------------------------------------------------ memory: people see and delete what is kept about them
@router.get("/memories")
async def list_memories(tx: Tr, who: Who) -> list[Row]:
    return await tx.all(
        "SELECT r.id, a.name AS agent, r.content, r.created_at, r.updated_at FROM memories r LEFT JOIN agents a ON a.id = r.agent_id "
        "WHERE r.member_id = :m ORDER BY r.created_at DESC LIMIT 500",
        m=who.member_id,
    )


class MemoryIn(BaseModel):
    content: str = Field(min_length=1, max_length=memory.LONGEST)

    @field_validator("content")
    @classmethod
    def _something(cls, v: str) -> str:
        if not (v := " ".join(v.split())):
            raise ValueError("write something to remember")
        return v


async def _add_memory(tx: Tx, who: Person, content: str) -> dict[str, UUID]:
    have = await tx.one(
        "SELECT count(*) AS n, (SELECT id FROM memories WHERE member_id = :m AND lower(content) = lower(:c) LIMIT 1) AS same "
        "FROM memories WHERE member_id = :m",
        m=who.member_id,
        c=content,
    )
    assert have
    if have["same"]:
        return {"id": have["same"]}
    if have["n"] >= memory.MOST:
        raise HTTPException(409, f"{memory.MOST} is the most. Delete some that do not matter any more")
    return {
        "id": await tx.value(
            "INSERT INTO memories (tenant_id, member_id, content) VALUES (:t, :m, :c) RETURNING id",
            t=who.tenant_id,
            m=who.member_id,
            c=content,
        )
    }


@router.post("/memories", status_code=201)
async def add_memory(b: MemoryIn, tx: Tr, who: Who) -> dict[str, UUID]:
    """Something that every agent should know about this person."""
    return await _add_memory(tx, who, b.content)


class MemorySwitch(BaseModel):
    on: bool


@router.put("/memories/switch")
async def memory_switch(b: MemorySwitch, tx: Tr, who: Who) -> dict[str, bool]:
    """Off: agents are told nothing about this person and save nothing. What is there stays until it is deleted."""
    await tx.run("UPDATE members SET memory_on = :o WHERE id = :m", o=b.on, m=who.member_id)
    return {"ok": True}


@router.get("/memories/proposed")
async def proposed(tx: Tr, who: Who) -> list[Row]:
    return await tx.all(
        "SELECT r.id, a.name AS agent, r.content, r.created_at FROM memory_proposals r LEFT JOIN agents a ON a.id = r.agent_id "
        "WHERE r.member_id = :m ORDER BY r.created_at DESC LIMIT 100",
        m=who.member_id,
    )


@router.post("/memories/proposed/{memory_id}/{answer}")
async def answer_proposed(memory_id: UUID, answer: str, tx: Tr, who: Who) -> dict[str, bool]:
    if answer not in ("yes", "no"):
        raise HTTPException(404, "answer yes or no")
    row = await tx.one(
        "DELETE FROM memory_proposals WHERE id = :i AND member_id = :m RETURNING content",
        i=memory_id,
        m=who.member_id,
    )
    found(row, "proposal")
    assert row
    if answer == "yes":
        await _add_memory(tx, who, row["content"])
    return {"ok": True}


@router.put("/memories/{memory_id}")
async def change_memory(memory_id: UUID, b: MemoryIn, tx: Tr, who: Who) -> dict[str, bool]:
    found(
        await tx.run(
            "UPDATE memories SET content = :c, embedding = NULL, embedded_by = NULL, updated_at = now() WHERE id = :i AND member_id = :m",
            c=b.content,
            i=memory_id,
            m=who.member_id,
        ),
        "memory",
    )
    return {"ok": True}


@router.delete("/memories/{memory_id}")
async def delete_memory(memory_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    found(
        await tx.run("DELETE FROM memories WHERE id = :i AND member_id = :m", i=memory_id, m=who.member_id),
        "memory",
    )
    return {"ok": True}


# ------------------------------------------------------------------ lists agents fill in
@router.get("/lists")
async def lists(tx: Tr, who: Who) -> list[Row]:
    return await tx.all(
        "SELECT list, count(*) AS rows, max(updated_at) AS updated_at FROM list_rows WHERE member_id = :m GROUP BY list ORDER BY 3 DESC",
        m=who.member_id,
    )


@router.get("/lists/{list_name:path}")  # a name may hold a slash
async def read_list(list_name: str, tx: Tr, who: Who) -> list[Row]:
    return await tx.all(
        "SELECT id, key, data, created_at FROM list_rows WHERE member_id = :m AND list = :l ORDER BY created_at DESC, id",
        m=who.member_id,
        l=list_name,
    )


@router.delete("/lists/{list_name:path}")
async def delete_list(list_name: str, tx: Tr, who: Who) -> dict[str, bool]:
    gone = await tx.run("DELETE FROM list_rows WHERE member_id = :m AND list = :l", m=who.member_id, l=list_name)
    found(gone, "list")
    await audit(tx, who.tenant_id, who.member_id, "list.deleted", None, name=list_name, rows=gone)
    return {"ok": True}


# ------------------------------------------------------------------ keys and codes
class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)


@router.get("/api-keys")
async def list_keys(tx: Tr, who: Who) -> list[Row]:
    return await tx.all(
        "SELECT id, name, prefix, created_at, last_used_at FROM api_keys WHERE member_id = :m AND revoked_at IS NULL ORDER BY created_at",
        m=who.member_id,
    )


@router.post("/api-keys", status_code=201)
async def create_key(b: KeyIn, tx: Tr, who: Who) -> dict[str, str]:
    """For scripts and MCP clients. A key does what its owner can do here. It cannot approve anything:
    the guard only accepts the approvals sign-in."""
    prefix, key = (p := secrets.token_hex(6)), f"{KEY_PREFIX}{p}_{secrets.token_urlsafe(32)}"
    await tx.run(
        "INSERT INTO api_keys (tenant_id, member_id, name, prefix, key_hash) VALUES (:t, :m, :n, :p, :h)",
        t=who.tenant_id,
        m=who.member_id,
        n=b.name,
        p=prefix,
        h=hashlib.sha256(key.encode()).hexdigest(),
    )
    await audit(tx, who.tenant_id, who.member_id, "api_key.created", prefix, name=b.name)
    return {"key": key}  # shown once; only its fingerprint is kept


@router.delete("/api-keys/{key_id}")
async def revoke_key(key_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    found(
        await tx.run(
            "UPDATE api_keys SET revoked_at = now() WHERE id = :k AND (member_id = :m OR :admin) AND revoked_at IS NULL",
            k=key_id,
            m=who.member_id,
            admin=who.at_least("admin"),
        ),
        "key",
    )
    await audit(tx, who.tenant_id, who.member_id, "api_key.revoked", key_id)
    return {"ok": True}


@router.post("/slack-code", status_code=201)
async def slack_code(tx: Tr, who: Who) -> dict[str, str]:
    code = secrets.token_urlsafe(12)
    await tx.run(
        "INSERT INTO link_codes (code_hash, tenant_id, member_id, expires_at) VALUES (:h, :t, :m, now() + interval '15 minutes')",
        h=hashlib.sha256(code.encode()).hexdigest(),
        t=who.tenant_id,
        m=who.member_id,
    )
    return {"send_this_to_the_bot": f"link {code}"}


# ------------------------------------------------------------------ costs, alerts, history
@router.get("/usage")
async def usage(tx: Tr, who: Who) -> dict[str, Any]:
    need(who, "admin")
    since = "FROM usage_events u LEFT JOIN agents a ON a.id = u.agent_id WHERE u.created_at > now() - interval '30 days'"
    return {
        "today_usd": await tx.value(
            "SELECT coalesce(sum(cost_usd), 0)::float FROM usage_events WHERE created_at >= (SELECT period_start('day', :t))",
            t=who.tenant_id,
        ),
        "by_day": await tx.all(
            f"SELECT (u.created_at AT TIME ZONE (SELECT timezone FROM tenants))::date AS day, sum(u.cost_usd)::float AS cost_usd {since} GROUP BY 1 ORDER BY 1"
        ),
        "by_agent": await tx.all(
            f"SELECT coalesce(a.name, 'deleted') AS agent, sum(u.cost_usd)::float AS cost_usd, count(*) AS calls {since} GROUP BY 1 ORDER BY 2 DESC"
        ),
        # How much, never what for. Someone who has left is still in the sum.
        "by_person": await tx.all(
            f"SELECT coalesce(m.display_name, 'someone who left') AS person, sum(u.cost_usd)::float AS cost_usd, count(*) AS calls, "
            "coalesce(sum(u.cost_usd) FILTER (WHERE u.created_at >= (SELECT period_start('day', :t))), 0)::float AS today_usd "
            f"{since.replace('WHERE', 'LEFT JOIN members m ON m.id = u.member_id WHERE')} GROUP BY m.id, m.display_name ORDER BY 2 DESC",
            t=who.tenant_id,
        ),
        "by_model": await tx.all(
            f"SELECT u.model, sum(u.tokens_in) AS tokens_in, sum(u.tokens_out) AS tokens_out, sum(u.cost_usd)::float AS cost_usd, "
            f"bool_and(u.price_known) AS price_known {since} GROUP BY 1 ORDER BY 4 DESC"
        ),
    }


@router.get("/alerts")
async def alerts(tx: Tr, who: Who) -> list[Row]:
    need(who, "admin")
    return await tx.all(
        "SELECT l.id, l.kind, l.detail, l.created_at, a.name AS agent, l.agent_id FROM alerts l LEFT JOIN agents a ON a.id = l.agent_id "
        "WHERE l.acknowledged_at IS NULL ORDER BY l.created_at DESC LIMIT 100"
    )


@router.post("/alerts/{alert_id}/ok")
async def acknowledge(alert_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    need(who, "admin")
    found(
        await tx.run(
            "UPDATE alerts SET acknowledged_at = now() WHERE id = :a AND acknowledged_at IS NULL", a=alert_id
        ),
        "alert",
    )
    return {"ok": True}


@router.get("/audit")
async def audit_log(tx: Tr, who: Who, before: Annotated[int | None, Query(ge=0, le=2**62)] = None) -> list[Row]:
    need(who, "admin")
    # The names of someone's own lists, schedules and work can say a lot, so an admin sees that there was something, not what.
    return await tx.all(
        "SELECT l.id, l.action, l.target_id, CASE WHEN l.actor_id IS DISTINCT FROM :me AND split_part(l.action, '.', 1) "
        "IN ('list', 'schedule', 'session') THEN '{}'::jsonb ELSE l.detail END AS detail, l.created_at, m.display_name AS who FROM audit_log l "
        "LEFT JOIN members m ON m.id = l.actor_id WHERE CAST(:b AS bigint) IS NULL OR l.id < :b ORDER BY l.id DESC LIMIT 100",
        b=before,
        me=who.member_id,
    )
