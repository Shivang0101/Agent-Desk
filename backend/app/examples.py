"""The ready agents: the company's team in config/gallery.yaml and the first three of config/examples.yaml.

The first three come with a new workspace, or with a button on the Agents page. The company's team is added with one press
on the page "Ready agents", and each agent there also one at a time. What is there already is left alone, so pressing a button again never overwrites
something you changed.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app import schedules
from app.config import load
from app.db import Tx


def gallery() -> list[dict[str, Any]]:
    team = load("gallery.yaml")["agents"]
    return (
        [a for a in team if a.get("company")]
        + load("examples.yaml")["agents"]
        + [a for a in team if not a.get("company")]
    )


async def _agent(tx: Tx, tenant: UUID, member: UUID, a: dict[str, Any]) -> UUID | None:
    aid = await tx.value(
        "INSERT INTO agents (tenant_id, owner_member_id, name, instructions, about, visibility, max_concurrency) VALUES (:t, :m, :n, :i, :d, 'workspace', :c) "
        "ON CONFLICT DO NOTHING RETURNING id",
        t=tenant,
        m=member,
        n=a["name"],
        i=a["instructions"],
        d=a.get("does", ""),
        c=24 if a.get("company") else 10,  # everybody asks these; the fair turn is between people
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
            "INSERT INTO agent_limits (agent_id, tenant_id, tools, sites, ai_usd_a_day, steps, asks, set_by) "
            "VALUES (:a, :t, :tools, :sites, CAST(:usd AS numeric), :steps, :asks, :m)",
            a=aid,
            t=tenant,
            tools=lim.get("tools"),
            sites=lim.get("sites"),
            usd=lim.get("ai_usd_a_day"),
            steps=lim.get("steps"),
            asks=lim.get("asks"),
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
        for s in load("examples.yaml")["skills"] + load("gallery.yaml")["skills"]:
            if s["name"] in a.get("skills", ()):
                await _skill(tx, tenant, s)
    return aid


async def add_company(tx: Tx, tenant: UUID, member: UUID) -> list[str]:
    """The team of eight, without those that are there already."""
    return [a["name"] for a in gallery() if a.get("company") and await add_one(tx, tenant, member, a)]
