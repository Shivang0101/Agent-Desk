"""Make the first workspace. Runs as a one-off command with the table owner's rights, because until it
has run there is nobody who could be allowed to do it."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import create_async_engine

from app.cli import owner_url
from app.db import Db, audit
from app.examples import add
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
                await add(tx, tenant, member)
            await audit(tx, tenant, None, "workspace.created", tenant)
        return code
    finally:
        await db.close()
