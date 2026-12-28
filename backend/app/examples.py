"""The ready agents: the first three of config/examples.yaml and the rest in config/gallery.yaml.

The first three come with a new workspace, or with a button on the Agents page. All of them can be added one at a
time on the page "Ready agents". What is there already is left alone, so pressing a button again never overwrites
something you changed.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app import schedules
from app.config import load
from app.db import Tx


def gallery() -> list[dict[str, Any]]:
    return load("examples.yaml")["agents"] + load("gallery.yaml")["agents"]


async def _agent(tx: Tx, tenant: UUID, member: UUID, a: dict[str, Any]) -> UUID | None:
    aid = await tx.value(
        "INSERT INTO agents (tenant_id, owner_member_id, name, instructions, visibility) VALUES (:t, :m, :n, :i, 'workspace') "
        "ON CONFLICT DO NOTHING RETURNING id",
        t=tenant,
        m=member,
        n=a["name"],
        i=a["instructions"],
    )
    if not aid:
        return None
    await tx.run(
        "INSERT INTO agent_versions (tenant_id, agent_id, version, instructions) VALUES (:t, :a, 1, :i)",
        t=tenant,
        a=aid,
        i=a["instructions"],
    )
    if lim := a.get("limits"):
        await tx.run(
            "INSERT INTO agent_limits (agent_id, tenant_id, tools, sites, ai_usd_a_day, steps, set_by) "
            "VALUES (:a, :t, :tools, :sites, CAST(:usd AS numeric), :steps, :m)",
            a=aid,
            t=tenant,
            tools=lim.get("tools"),
            sites=lim.get("sites"),
            usd=lim.get("ai_usd_a_day"),
            steps=lim.get("steps"),
            m=member,
        )
    if s := a.get("schedule"):  # switched off: it starts when you say so
        zone = await tx.value("SELECT timezone FROM members WHERE id = :m", m=member)
        await tx.run(
            "INSERT INTO schedules (tenant_id, agent_id, member_id, name, cron, timezone, prompt, enabled, next_run_at) "
            "VALUES (:t, :a, :m, :n, :c, :z, :p, false, :x)",
            t=tenant,
            a=aid,
            m=member,
            n=s["name"],
            c=s["cron"],
            z=zone,
            p=s["prompt"],
            x=schedules.next_run(s["cron"], zone),
        )
    return aid


async def _skill(tx: Tx, tenant: UUID, s: dict[str, Any]) -> bool:
    sid = await tx.value(
        "INSERT INTO skills (tenant_id, name, description, body) VALUES (:t, :n, :d, :b) ON CONFLICT DO NOTHING RETURNING id",
        t=tenant,
        n=s["name"],
        d=s["description"],
        b=s["body"],
    )
    if sid:
        await tx.run(
            "INSERT INTO skill_versions (tenant_id, skill_id, version, body) VALUES (:t, :s, 1, :b)",
            t=tenant,
            s=sid,
            b=s["body"],
        )
    return bool(sid)


async def add(tx: Tx, tenant: UUID, member: UUID) -> list[str]:
    """The first three, with their skills. Returns what was new."""
    data = load("examples.yaml")
    new = [a["name"] for a in data["agents"] if await _agent(tx, tenant, member, a)]
    return new + [s["name"] for s in data["skills"] if await _skill(tx, tenant, s)]


async def add_one(tx: Tx, tenant: UUID, member: UUID, a: dict[str, Any]) -> UUID | None:
    """One of the gallery, with the skills it follows. None when an agent of that name is there already."""
    if aid := await _agent(tx, tenant, member, a):
        for s in load("examples.yaml")["skills"]:
            if s["name"] in a.get("skills", ()):
                await _skill(tx, tenant, s)
    return aid
