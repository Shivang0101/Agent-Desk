"""One worker per session, no more sessions per agent than its limit, and a fair turn for every person.

A queue delivers "at least once", so two workers can be told about the same session. Before working on
one, a worker takes a lease: a random token and an end time on the session's row. Every write the
worker makes checks that token. A worker that froze and came back after its lease ran out finds the
token changed and cannot write, so it cannot damage what its replacement is doing.

Fairness: the queue hands out work in the order it came. If that were all, one person who starts a hundred tasks would
make everybody else wait for a hundred tasks. So a session whose person is busy enough is not run and not put back into
the queue either: it keeps its place in the database (`queued_at`), and `let_in` wakes the next one when there is room,
first for the person who has the least going on.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID, uuid4

from app.db import Db, enqueue, notify
from app.sessions import close, hand_back, set_status, wake


async def acquire(
    db: Db, tenant_id: UUID, session_id: UUID, seconds: int, fair: tuple[int, int] = (2, 5)
) -> UUID | Literal["busy", "full", "gone"]:
    async with db.tenant(tenant_id) as tx:
        whose = await tx.one("SELECT agent_id, requested_by FROM sessions WHERE id = :s", s=session_id)
        if whose is None:
            return "gone"
        agent = whose["agent_id"]
        # Counting and taking happen under one lock per person and per agent, always in this order; otherwise two workers
        # could both see room for one more.
        await tx.run(
            "SELECT pg_advisory_xact_lock(hashtext('person'), hashtext(:p))", p=str(whose["requested_by"])
        )
        await tx.run("SELECT pg_advisory_xact_lock(hashtext('agent'), hashtext(:a))", a=str(agent))
        s = await tx.one("SELECT lease_until > now() AS held FROM sessions WHERE id = :s FOR UPDATE", s=session_id)
        assert s
        if s["held"]:
            await tx.run(
                "UPDATE sessions SET dirty = true WHERE id = :s", s=session_id
            )  # its worker will look again before leaving
            return "busy"
        if not await tx.value(
            f"SELECT {ROOM} FROM sessions s WHERE s.id = :s", s=session_id, few=fair[0], most=fair[1]
        ):
            await tx.run(
                # the two times being equal means: not in the queue any more, wake it as soon as there is room
                "UPDATE sessions SET queued_at = coalesce(queued_at, woken_at, now()), woken_at = coalesce(queued_at, woken_at, now()) "
                "WHERE id = :s",
                s=session_id,
            )
            return "full"
        token = uuid4()
        await tx.run(
            "UPDATE sessions SET lease_token = :tok, lease_until = now() + make_interval(secs => :n), dirty = false, "
            "queued_at = NULL WHERE id = :s",
            tok=token,
            n=seconds,
            s=session_id,
        )
        return token


# Whether session `s` may start now. The agent has room, and so has the person: up to :few while a colleague waits, up to
# :most otherwise. A conversation gets one place more, so that someone can still talk while their own tasks run. What another
# agent does for a conversation counts as conversation, because somebody sits there and waits for it.
TALK = "((SELECT r.kind FROM sessions r WHERE r.id = s.root_id) = 'chat')"
ROOM = (
    "((SELECT count(*) FROM sessions x WHERE x.agent_id = s.agent_id AND x.lease_token IS NOT NULL AND x.lease_until > now()) < "
    "(SELECT a.max_concurrency FROM agents a WHERE a.id = s.agent_id) AND "
    "(SELECT count(*) FROM sessions x WHERE x.requested_by = s.requested_by AND x.lease_token IS NOT NULL AND x.lease_until > now()) "
    f"- ({TALK})::int < CASE WHEN EXISTS (SELECT 1 FROM sessions o WHERE o.tenant_id = s.tenant_id AND o.status = 'running' "
    "AND o.lease_token IS NULL AND o.requested_by <> s.requested_by AND (o.queued_at IS NOT NULL OR o.woken_at > now() - interval '10 minutes')) "
    "THEN CAST(:few AS int) ELSE CAST(:most AS int) END)"
)


async def let_in(db: Db, fair: tuple[int, int] = (2, 5), tenant_id: UUID | None = None, most: int = 1) -> int:
    """Wake the next sessions that waited for room: first those of the person with the least running, conversations before
    background work, and then in the order they came. Called when work ends, and every few seconds in case a worker died."""
    async with db.tenant(tenant_id) if tenant_id else db.system() as tx:
        rows = await tx.all(
            # MATERIALIZED: as a plain subquery Postgres may run it once for each row, and then more are let in than there is room for
            "WITH next AS MATERIALIZED (SELECT s.id FROM sessions s WHERE s.queued_at IS NOT NULL "
            "AND s.lease_token IS NULL AND (s.woken_at <= s.queued_at OR s.woken_at < now() - interval '30 seconds') "
            f"AND s.status NOT IN ('cancelled', 'failed') AND {ROOM} "
            "ORDER BY (SELECT count(*) FROM sessions x WHERE x.requested_by = s.requested_by AND x.lease_token IS NOT NULL), "
            f"NOT {TALK}, s.queued_at LIMIT :n FOR UPDATE OF s SKIP LOCKED) "
            "UPDATE sessions w SET woken_at = now() FROM next WHERE w.id = next.id RETURNING w.id, w.tenant_id",
            n=most,
            few=fair[0],
            most=fair[1],
        )
        for r in rows:
            await enqueue(tx, r["tenant_id"], "session.wake", {"session_id": str(r["id"])})
    return len(rows)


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
            "AND queued_at IS NULL AND coalesce(woken_at, updated_at) < now() - interval '10 minutes') "
            "LIMIT 100 FOR UPDATE SKIP LOCKED) RETURNING id, tenant_id"
        )
        for r in rows:
            await enqueue(tx, r["tenant_id"], "session.wake", {"session_id": str(r["id"])})
    return len(rows)


async def send_again(db: Db) -> int:
    """The queue is a new and empty one. Wake what was woken lately and nobody has begun: its message is gone, and `recover` would
    only notice after ten minutes. Waking something twice does no harm. Slack's messages go again too; those keep a note of what
    was done, so none is answered twice."""
    async with db.system() as tx:
        rows = await tx.all(
            "UPDATE sessions SET woken_at = now() WHERE lease_token IS NULL AND queued_at IS NULL AND status IN ('running', 'waiting') "
            "AND coalesce(woken_at, updated_at) > now() - interval '15 minutes' RETURNING id, tenant_id"
        )
        for r in rows:
            await enqueue(tx, r["tenant_id"], "session.wake", {"session_id": str(r["id"])})
        return len(rows) + await tx.run(
            "UPDATE outbox SET published_at = NULL WHERE topic = 'slack.message' AND published_at > now() - interval '15 minutes'"
        )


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
        if await hand_back(tx, s, s["agent"], sorry, reason):
            return
        if s["thread_id"]:
            await tx.run(
                "INSERT INTO messages (tenant_id, thread_id, author_kind, author_id, content, session_id, asked_by) "
                "VALUES (:t, :th, 'agent', :a, :c, :s, :m)",
                m=s["requested_by"] if s["options"].get("room") else None,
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
