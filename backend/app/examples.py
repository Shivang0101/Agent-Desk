"""The example agents, skills and schedules of config/examples.yaml.

Added with a new workspace, or later with a button on the Agents page. What is there already is left
alone, so pressing it again never overwrites something you changed.
"""

from __future__ import annotations

from importlib.resources import files
from uuid import UUID

import yaml

from app import schedules
from app.db import Tx


async def add(tx: Tx, tenant: UUID, member: UUID) -> list[str]:
    """Returns what was new."""
    data, new = yaml.safe_load((files("app.config") / "examples.yaml").read_text("utf-8")), []
    zone = await tx.value("SELECT timezone FROM members WHERE id = :m", m=member)
    for a in data["agents"]:
        aid = await tx.value(
            "INSERT INTO agents (tenant_id, owner_member_id, name, instructions, visibility) VALUES (:t, :m, :n, :i, 'workspace') "
            "ON CONFLICT DO NOTHING RETURNING id",
            t=tenant,
            m=member,
            n=a["name"],
            i=a["instructions"],
        )
        if not aid:
            continue
        new.append(a["name"])
        await tx.run(
            "INSERT INTO agent_versions (tenant_id, agent_id, version, instructions) VALUES (:t, :a, 1, :i)",
            t=tenant,
            a=aid,
            i=a["instructions"],
        )
        if s := a.get("schedule"):  # switched off: it starts when you say so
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
    for s in data["skills"]:
        sid = await tx.value(
            "INSERT INTO skills (tenant_id, name, description, body) VALUES (:t, :n, :d, :b) ON CONFLICT DO NOTHING RETURNING id",
            t=tenant,
            n=s["name"],
            d=s["description"],
            b=s["body"],
        )
        if not sid:
            continue
        new.append(s["name"])
        await tx.run(
            "INSERT INTO skill_versions (tenant_id, skill_id, version, body) VALUES (:t, :s, 1, :b)",
            t=tenant,
            s=sid,
            b=s["body"],
        )
    return new
