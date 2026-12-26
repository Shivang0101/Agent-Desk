"""One worker per session, and no more sessions per agent than its limit.

A queue delivers "at least once", so two workers can be told about the same session. Before working on
one, a worker takes a lease: a random token and an end time on the session's row. Every write the
worker makes checks that token. A worker that froze and came back after its lease ran out finds the
token changed and cannot write, so it cannot damage what its replacement is doing.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID, uuid4

from app.db import Db, enqueue, notify
from app.sessions import close, hand_back, set_status, wake


async def acquire(
    db: Db, tenant_id: UUID, session_id: UUID, seconds: int
) -> UUID | Literal["busy", "full", "gone"]:
    async with db.tenant(tenant_id) as tx:
        agent = await tx.value("SELECT agent_id FROM sessions WHERE id = :s", s=session_id)
        if agent is None:
            return "gone"
        # Counting and taking happen under one lock per agent; otherwise two workers could both see room for one more.
        await tx.run("SELECT pg_advisory_xact_lock(hashtext('agent'), hashtext(:a))", a=str(agent))
        s = await tx.one("SELECT lease_until > now() AS held FROM sessions WHERE id = :s FOR UPDATE", s=session_id)
        assert s
        if s["held"]:
            await tx.run(
                "UPDATE sessions SET dirty = true WHERE id = :s", s=session_id
            )  # its worker will look again before leaving
            return "busy"
        room = await tx.value(
            "SELECT (SELECT count(*) FROM sessions WHERE agent_id = :a AND lease_until > now()) < "
            "(SELECT max_concurrency FROM agents WHERE id = :a)",
            a=agent,
        )
        if not room:
            return "full"
        token = uuid4()
        await tx.run(
            "UPDATE sessions SET lease_token = :tok, lease_until = now() + make_interval(secs => :n), dirty = false WHERE id = :s",
            tok=token,
            n=seconds,
            s=session_id,
        )
        return token


async def extend(db: Db, tenant_id: UUID, session_id: UUID, token: UUID, seconds: int) -> bool:
    async with db.tenant(tenant_id) as tx:
        return bool(
            await tx.run(
                "UPDATE sessions SET lease_until = now() + make_interval(secs => :n) WHERE id = :s AND lease_token = :tok",
                n=seconds,
                s=session_id,
                tok=token,
            )
        )


async def release(db: Db, tenant_id: UUID, session_id: UUID, token: UUID) -> None:
    async with db.tenant(tenant_id) as tx:
        row = await tx.one(
            "SELECT dirty FROM sessions WHERE id = :s AND lease_token = :tok FOR UPDATE", s=session_id, tok=token
        )
        if row:
            await tx.run(
                "UPDATE sessions SET lease_token = NULL, lease_until = NULL, dirty = false WHERE id = :s",
                s=session_id,
            )
            if row["dirty"]:
                await wake(tx, tenant_id, session_id)


async def recover(db: Db) -> int:
    """Wake sessions that should be further along: their worker disappeared, or the queue lost the message
    about them (it drops one after six failures, for example while the database is down). A session that
    waits for a person is looked at too; that costs one read every ten minutes."""
    async with db.system() as tx:
        rows = await tx.all(
            "UPDATE sessions SET lease_token = NULL, lease_until = NULL, dirty = false, woken_at = now() WHERE id IN "
            "(SELECT id FROM sessions WHERE (lease_token IS NOT NULL AND lease_until < now()) "
            "OR (lease_token IS NULL AND status IN ('running', 'waiting') AND updated_at > now() - interval '7 days' "
            "AND coalesce(woken_at, updated_at) < now() - interval '10 minutes') "
            "LIMIT 100 FOR UPDATE SKIP LOCKED) RETURNING id, tenant_id"
        )
        for r in rows:
            await enqueue(tx, r["tenant_id"], "session.wake", {"session_id": str(r["id"])})
    return len(rows)


async def give_up(db: Db, tenant_id: UUID, session_id: UUID, reason: str) -> None:
    """After several crashes on the same session, stop retrying and tell whoever is waiting for it."""
    sorry = "This stopped because of a problem on our side. Nothing after that point was done."
    async with db.tenant(tenant_id) as tx:
        s = await tx.one(
            "SELECT s.*, a.name AS agent FROM sessions s JOIN agents a ON a.id = s.agent_id WHERE s.id = :s",
            s=session_id,
        )
        assert s
        await close(tx, tenant_id, session_id, reason)
        # A conversation stays open, so the next message goes on from here instead of starting from nothing.
        await set_status(tx, session_id, "idle" if s["kind"] == "chat" else "failed")
        if await hand_back(tx, s, s["agent"], sorry):
            return
        if s["thread_id"]:
            await tx.run(
                "INSERT INTO messages (tenant_id, thread_id, author_kind, author_id, content, session_id) "
                "VALUES (:t, :th, 'agent', :a, :c, :s)",
                t=tenant_id,
                th=s["thread_id"],
                a=s["agent_id"],
                c=sorry,
                s=session_id,
            )
        await notify(
            tx,
            tenant_id,
            s["requested_by"],
            "alert",
            f"{s['title'] or 'A conversation with ' + s['agent']}: {sorry}",
            ref_id=session_id,
            agent_id=s["agent_id"],
        )
