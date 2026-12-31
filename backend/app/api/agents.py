"""Agents, and who may use them."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from app import checks, examples, limits
from app.api.checks import save_version
from app.api.deps import VISIBLE, Tr, Who, agent_for, need
from app.db import J, Row, audit
from app.models.router import parse_chain

router = APIRouter(prefix="/v1/agents")


class AgentIn(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,39}$")
    instructions: str = Field("", max_length=20_000)
    visibility: Literal["private", "workspace"] = "private"
    auto_review: bool = True
    max_concurrency: int = Field(10, ge=1, le=50)
    model_overrides: dict[Literal["main"], str] = Field(default_factory=dict)
    about: str | None = Field(None, max_length=300)  # one line, also for agents that hand work to it

    @field_validator("model_overrides")
    @classmethod
    def _known(cls, v: dict[str, str]) -> dict[str, str]:
        for chain in v.values():
            if not parse_chain(chain):
                raise ValueError("name at least one model, as provider:model")
        return v


class AccessIn(BaseModel):
    member_id: UUID
    role: Literal["manager", "collaborator"]


@router.get("")
async def list_agents(tx: Tr, who: Who) -> list[Row]:
    return await tx.all(VISIBLE + "ORDER BY a.name", m=who.member_id, admin=who.at_least("admin"))


@router.post("", status_code=201)
async def create_agent(b: AgentIn, tx: Tr, who: Who) -> Row:
    need(who, "member")
    a = await tx.one(
        "INSERT INTO agents (tenant_id, owner_member_id, name, instructions, visibility, auto_review, max_concurrency, model_overrides, about) "
        "VALUES (:t, :m, :n, :i, :v, :r, :c, :o, :d) ON CONFLICT DO NOTHING RETURNING *",
        t=who.tenant_id,
        m=who.member_id,
        n=b.name,
        i=b.instructions,
        v=b.visibility,
        r=b.auto_review,
        c=b.max_concurrency,
        o=J(b.model_overrides),
        d=(b.about or "").strip(),
    )
    if not a:
        raise HTTPException(409, "there is already an agent with that name")
    await save_version(tx, who, a)
    await audit(tx, who.tenant_id, who.member_id, "agent.created", a["id"], name=b.name)
    return a


@router.post("/examples")
async def add_examples(tx: Tr, who: Who) -> dict[str, list[str]]:
    need(who, "admin")  # skills belong to the whole workspace
    new = await examples.add(tx, who.tenant_id, who.member_id)
    await audit(tx, who.tenant_id, who.member_id, "examples.added", None, new=new)
    return {"new": new}


@router.get("/gallery")
async def gallery(tx: Tr, who: Who) -> list[dict[str, Any]]:
    """Agents that are ready to add, with what each may do. `here` is one of that name that you have."""
    mine = {
        a["name"].lower(): a["id"] for a in await tx.all(VISIBLE, m=who.member_id, admin=who.at_least("admin"))
    }
    now = {
        r.pop("agent_id"): r
        for r in await tx.all(
            "SELECT agent_id, tools, sites, ai_usd_a_day::float AS ai_usd_a_day, steps, asks FROM agent_limits"
        )
    }
    shown = ("name", "team", "company", "does", "ask", "instructions", "limits")
    return [
        {k: a.get(k) for k in shown}
        | {
            "runs": (a.get("schedule") or {}).get("name"),
            "here": (here := mine.get(a["name"].lower())),
            "limits_now": now.get(here, limits.NONE)
            if here
            else None,  # someone may have changed them, or it is older than limits
        }
        for a in examples.gallery()
    ]


@router.post("/company-team", status_code=201)
async def add_company_team(tx: Tr, who: Who) -> dict[str, list[str]]:
    """The eight agents of a company, without those that are here already."""
    need(who, "admin")
    new = await examples.add_company(tx, who.tenant_id, who.member_id)
    await audit(tx, who.tenant_id, who.member_id, "examples.added", None, new=new)
    return {"new": new}


@router.post("/gallery/{name}", status_code=201)
async def add_ready_agent(name: str, tx: Tr, who: Who) -> dict[str, UUID]:
    need(who, "admin")  # it brings skills, which belong to the whole workspace
    ready = next((a for a in examples.gallery() if a["name"] == name), None)
    if not ready:
        raise HTTPException(404, "there is no such ready agent")
    aid = await examples.add_one(tx, who.tenant_id, who.member_id, ready)
    if not aid:
        raise HTTPException(409, f"There is an agent called {name} already. Use that one, or rename it first.")
    await audit(tx, who.tenant_id, who.member_id, "agent.created", aid, name=name, ready=True)
    return {"id": aid}


@router.get("/{agent_id}")
async def get_agent(agent_id: UUID, tx: Tr, who: Who) -> dict[str, Any]:
    a = await agent_for(tx, who, agent_id)
    access = await tx.all(
        "SELECT x.member_id, m.display_name, x.role FROM agent_access x JOIN members m ON m.id = x.member_id WHERE x.agent_id = :a",
        a=agent_id,
    )
    versions = await tx.all(
        "SELECT version, created_at, instructions FROM agent_versions WHERE agent_id = :a ORDER BY version DESC LIMIT 20",
        a=agent_id,
    )
    # Only those who look after it get an answer to these two.
    waits = await tx.one(
        "SELECT id, state, instructions, model_overrides FROM agent_drafts WHERE agent_id = :a AND state IN ('checking', 'held')",
        a=agent_id,
    )
    n = await tx.value("SELECT count(*) FROM checks WHERE agent_id = :a AND state = 'on'", a=agent_id)
    return {**a, "access": access, "versions": versions, "waits": waits, "checks": n}


@router.put("/{agent_id}")
async def update_agent(agent_id: UUID, b: AgentIn, tx: Tr, who: Who) -> Row:
    """What the agent says depends on its instructions and its AI. When it has checks, a change of these waits until they pass, and
    everything else counts at once."""
    await agent_for(tx, who, agent_id, manage=True)
    # Read under the lock: another one may save now, or a version that waited may go into use.
    before = await tx.one("SELECT * FROM agents WHERE id = :a FOR UPDATE", a=agent_id)
    assert before
    changed = b.instructions != before["instructions"] or b.model_overrides != before["model_overrides"]
    if changed:
        await checks.drop_draft(tx, agent_id)
    waits = changed and await tx.value(
        "SELECT 1 FROM checks WHERE agent_id = :a AND state = 'on' LIMIT 1", a=agent_id
    )
    if await tx.value(
        "SELECT 1 FROM agents WHERE lower(name) = lower(:n) AND id <> :a AND status <> 'archived'",
        n=b.name,
        a=agent_id,
    ):
        raise HTTPException(409, "there is already an agent with that name")
    others = ("name", "visibility", "auto_review", "max_concurrency", "about")
    same = all(getattr(b, k) in (None, before[k]) for k in others)
    a = (
        before
        if waits and same
        else await tx.one(
            "UPDATE agents SET name = :n, instructions = :i, visibility = :v, auto_review = :r, max_concurrency = :c, model_overrides = :o, "
            "about = coalesce(:d, about), version = version + 1, updated_at = now() WHERE id = :a RETURNING *",
            n=b.name,
            i=before["instructions"] if waits else b.instructions,
            v=b.visibility,
            r=b.auto_review,
            c=b.max_concurrency,
            o=J(before["model_overrides"] if waits else b.model_overrides),
            d=b.about.strip() if b.about is not None else None,
            a=agent_id,
        )
    )
    assert a
    if a is not before:
        await save_version(tx, who, a)
        await audit(tx, who.tenant_id, who.member_id, "agent.updated", agent_id, version=a["version"])
    if waits:
        a["draft"] = await tx.value(
            "INSERT INTO agent_drafts (tenant_id, agent_id, instructions, model_overrides, made_by) VALUES (:t, :a, :i, :o, :m) RETURNING id",
            t=who.tenant_id,
            a=agent_id,
            i=b.instructions,
            o=J(b.model_overrides),
            m=who.member_id,
        )
        await checks.start(tx, a, who.member_id, "change", draft=a["draft"])
    return a


@router.put("/{agent_id}/access")
async def give_access(agent_id: UUID, b: AccessIn, tx: Tr, who: Who) -> dict[str, bool]:
    await agent_for(tx, who, agent_id, manage=True)
    if not await tx.value("SELECT 1 FROM members WHERE id = :m AND status = 'active'", m=b.member_id):
        raise HTTPException(404, "there is no such member")
    await tx.run(
        "INSERT INTO agent_access (tenant_id, agent_id, member_id, role) VALUES (:t, :a, :m, :r) ON CONFLICT (agent_id, member_id) "
        "DO UPDATE SET role = EXCLUDED.role",
        t=who.tenant_id,
        a=agent_id,
        m=b.member_id,
        r=b.role,
    )
    await audit(
        tx, who.tenant_id, who.member_id, "agent.access_given", agent_id, member=str(b.member_id), role=b.role
    )
    return {"ok": True}


@router.delete("/{agent_id}/access/{member_id}")
async def take_access(agent_id: UUID, member_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    await agent_for(tx, who, agent_id, manage=True)
    await tx.run("DELETE FROM agent_access WHERE agent_id = :a AND member_id = :m", a=agent_id, m=member_id)
    await audit(tx, who.tenant_id, who.member_id, "agent.access_removed", agent_id, member=str(member_id))
    return {"ok": True}
