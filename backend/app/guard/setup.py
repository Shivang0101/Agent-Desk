"""Make the first workspace. Runs as a one-off command with the table owner's rights, because until it
has run there is nobody who could be allowed to do it."""

from __future__ import annotations

from importlib.resources import files
from uuid import UUID

import yaml
from sqlalchemy.ext.asyncio import create_async_engine

from app.cli import owner_url
from app.db import Db, Tx, audit
from app.guard.people import invite


async def create(name: str, person: str, examples: bool) -> str:
    url, args = owner_url()
    db = Db(create_async_engine(url, connect_args=args))
    try:
        async with db.system() as tx:
            tenant = await tx.value("INSERT INTO tenants (name) VALUES (:n) RETURNING id", n=name)
            member = await tx.value(
                "INSERT INTO members (tenant_id, display_name, role) VALUES (:t, :n, 'owner') RETURNING id",
                t=tenant,
                n=person,
            )
            code = await invite(tx, tenant, member, True, None)
            if examples:
                await _examples(tx, tenant, member)
            await audit(tx, tenant, None, "workspace.created", tenant)
        return code
    finally:
        await db.close()


async def _examples(tx: Tx, tenant: UUID, member: UUID) -> None:
    data = yaml.safe_load((files("app.config") / "examples.yaml").read_text())
    for a in data["agents"]:
        aid = await tx.value(
            "INSERT INTO agents (tenant_id, owner_member_id, name, instructions, visibility) VALUES (:t, :m, :n, :i, 'workspace') RETURNING id",
            t=tenant,
            m=member,
            n=a["name"],
            i=a["instructions"],
        )
        await tx.run(
            "INSERT INTO agent_versions (tenant_id, agent_id, version, instructions) VALUES (:t, :a, 1, :i)",
            t=tenant,
            a=aid,
            i=a["instructions"],
        )
    for s in data["skills"]:
        sid = await tx.value(
            "INSERT INTO skills (tenant_id, name, description, body) VALUES (:t, :n, :d, :b) RETURNING id",
            t=tenant,
            n=s["name"],
            d=s["description"],
            b=s["body"],
        )
        await tx.run(
            "INSERT INTO skill_versions (tenant_id, skill_id, version, body) VALUES (:t, :s, 1, :b)",
            t=tenant,
            s=sid,
            b=s["body"],
        )
