"""Who is calling the api, and which agents they may use."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, HTTPException, Request

from app.db import Db, Row, Tx
from app.domain import Person
from app.settings import Settings
from app.web import auth, context
from app.web.ratelimit import Policy

KEY_PREFIX = "ak_"


async def authenticate(app: Any, authorization: str, workspace: str | None) -> Person:
    """A sign-in token or an API key. Either way the caller is one member of one workspace."""
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise auth.unauthorized("please sign in")
    db: Db = app.state.db
    token = token.strip()
    async with db.anonymous() as tx:
        if token.startswith(KEY_PREFIX):
            prefix = token[len(KEY_PREFIX) :].partition("_")[0]
            row = await tx.one("SELECT * FROM lookup_api_key(:p)", p=prefix)
            if not row or not hmac.compare_digest(row["key_hash"], hashlib.sha256(token.encode()).hexdigest()):
                raise auth.unauthorized("this API key is not valid")
        else:
            login = await auth.verify(app.state.verifier, token)
            rows = await tx.all("SELECT * FROM lookup_memberships(:s)", s=login.subject)
            row = next((r for r in rows if workspace in (None, "", str(r["tenant_id"]))), None)
            if not row:
                raise HTTPException(403, "you do not belong to a workspace yet; use your invitation link")
    who = Person(tenant_id=row["tenant_id"], member_id=row["member_id"], role=row["role"])
    context.tenant_id.set(str(who.tenant_id))
    context.member_id.set(str(who.member_id))
    st: Settings = app.state.st
    # The person first, then the workspace: only real members can use up a workspace's share.
    await app.state.limiter.check(Policy("member", st.rate_limit_member_per_minute), str(who.member_id))
    await app.state.limiter.check(Policy("workspace", st.rate_limit_workspace_per_minute), str(who.tenant_id))
    return who


async def signed_in(request: Request) -> auth.Login:
    """Only that the token is good; for the one question that comes before choosing a workspace."""
    return await auth.verify(request.app.state.verifier, auth.bearer(request))


async def person(request: Request) -> Person:
    return await authenticate(
        request.app, request.headers.get("authorization", ""), request.headers.get("x-workspace")
    )


Who = Annotated[Person, Depends(person)]


async def transaction(request: Request, who: Who) -> AsyncIterator[Tx]:
    """One transaction per request, limited by the database to this member's workspace."""
    async with request.app.state.db.member(who.tenant_id, who.member_id) as tx:
        yield tx


Tr = Annotated[Tx, Depends(transaction, scope="function")]  # committed before the answer is sent


def need(who: Person, role: str) -> None:
    if not who.at_least(role):
        raise HTTPException(403, f"this needs the {role} role")


# Agents a person can use: shared ones, their own, and ones they were given. Admins see them all.
VISIBLE = (
    "SELECT a.*, CASE WHEN a.owner_member_id = :m OR :admin THEN 'owner' ELSE coalesce(x.role, 'collaborator') END AS my_role "
    "FROM agents a LEFT JOIN agent_access x ON x.agent_id = a.id AND x.member_id = :m "
    "WHERE a.status <> 'archived' AND (a.visibility = 'workspace' OR a.owner_member_id = :m OR x.role IS NOT NULL OR :admin) "
)


async def agent_for(tx: Tx, who: Person, agent_id: UUID, manage: bool = False) -> Row:
    row = await tx.one(VISIBLE + "AND a.id = :a", m=who.member_id, admin=who.at_least("admin"), a=agent_id)
    if not row:
        raise HTTPException(404, "there is no such agent")
    if manage and row["my_role"] == "collaborator":
        raise HTTPException(403, "only the agent's owner or a manager can change it")
    return row


async def thread_for(tx: Tx, who: Person, thread_id: UUID) -> Row:
    """Private threads belong to the person who started them; shared ones to anyone who took part."""
    row = await tx.one(
        "SELECT * FROM threads t WHERE t.id = :th AND NOT t.room AND (t.created_by = :m OR (t.surface = 'shared' AND EXISTS "
        "(SELECT 1 FROM sessions s WHERE s.thread_id = t.id AND s.requested_by = :m)))",
        th=thread_id,
        m=who.member_id,
    )
    if not row:
        raise HTTPException(404, "there is no such conversation")
    return row
