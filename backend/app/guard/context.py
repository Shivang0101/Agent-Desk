"""What the guard knows about a tool call, read from the database itself.

The worker only says "session X wants to call tool Y with these arguments". Who asked, whose accounts
apply, and what the session has read so far are looked up here, not taken from the worker.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app import checks, limits
from app.db import Row, Tx
from app.sessions import Event, flagged, load


class UnknownSession(Exception):
    pass


@dataclass
class Ctx:
    tenant_id: UUID
    session: Row
    agent: Row
    tenant: Row
    tainted: bool  # this work, or any other in the same chain, has read private data
    limits: Row  # this agent's own; app/limits.py

    @property
    def stopped(self) -> bool:
        return (
            (self.agent["status"] != "active" and not self.session["options"].get("check"))  # a check does nothing
            or self.tenant["status"] != "active"
            or self.session["person_status"] != "active"
        )

    @property
    def session_id(self) -> UUID:
        return self.session["id"]

    @property
    def agent_id(self) -> UUID:
        return self.agent["id"]

    @property
    def member_id(self) -> UUID:
        """The person this work is for. Their consent counts, and only their own accounts are used."""
        return self.session["requested_by"]


async def load_ctx(tx: Tx, tenant_id: UUID, session_id: UUID) -> Ctx:
    sess = await tx.one(
        "SELECT s.*, m.status AS person_status FROM sessions s JOIN members m ON m.id = s.requested_by "
        "WHERE s.id = :id AND s.tenant_id = :t",
        id=session_id,
        t=tenant_id,
    )
    if not sess:
        raise UnknownSession(str(session_id))
    agent = await tx.one("SELECT * FROM agents WHERE id = :a", a=sess["agent_id"])
    tenant = await tx.one("SELECT * FROM tenants WHERE id = :t", t=tenant_id)
    # The whole chain, not only this session: what one agent read comes to the next one in a question or an answer.
    tainted = await tx.value("SELECT bool_or(tainted) FROM sessions WHERE chain_id = :c", c=sess["chain_id"])
    assert agent and tenant
    agent = await checks.as_checked(tx, sess, agent)
    return Ctx(tenant_id, sess, agent, tenant, bool(tainted), await limits.of(tx, sess["agent_id"]))


async def recent(tx: Tx, session_id: UUID) -> tuple[str, list[str], bool]:
    """(what the person asked for, the last actions, whether outside text tried to give orders)."""
    events: list[Event] = await load(tx, session_id)
    request = next(
        (e.payload["text"] for e in reversed(events) if e.type in ("user_message", "agent_message", "note")), ""
    )
    actions = [
        f"{e.payload['name']} -> {e.payload.get('outcome', 'ok')}" for e in events if e.type == "tool_result"
    ][-10:]
    return request, actions, flagged(events)


async def taint(tx: Tx, session_id: UUID) -> None:
    await tx.run(
        "UPDATE sessions SET tainted = true, updated_at = now() WHERE id = :id AND NOT tainted", id=session_id
    )
