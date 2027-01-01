"""Conversations, background tasks and what happened in them."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints
from starlette.background import BackgroundTask

from app import sessions
from app.api.deps import Tr, Who, agent_for, need, thread_for
from app.db import Row, Tx, audit
from app.domain import Person
from app.web.idempotency import once

router = APIRouter(prefix="/v1")


class ThreadIn(BaseModel):
    agent_id: UUID


Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]  # providers refuse an empty message


class MessageIn(BaseModel):
    text: Words = Field(max_length=50_000)


class TaskIn(BaseModel):
    agent_id: UUID
    title: Words = Field(max_length=200)
    goal: Words = Field(max_length=50_000)


async def _active_agent(tx: Tx, who: Person, agent_id: UUID) -> Row:
    need(who, "member")
    a = await agent_for(tx, who, agent_id)
    if a["status"] != "active":
        raise HTTPException(409, f"{a['name']} is paused")
    return a


# Who has to press a button before this work can go on: `all` agents are stopped, or only this `agent`.
STOPPED = (
    "CASE WHEN (SELECT w.status FROM tenants w WHERE w.id = a.tenant_id) = 'stopped' THEN 'all' "
    "WHEN a.status = 'paused' THEN 'agent' END"
)


@router.get("/threads")
async def list_threads(tx: Tr, who: Who, agent_id: UUID | None = None) -> list[Row]:
    return await tx.all(
        "SELECT t.id, t.agent_id, a.name AS agent, t.title, t.channel, t.surface, t.updated_at, "
        "EXISTS (SELECT 1 FROM sessions s WHERE s.thread_id = t.id AND s.status IN ('running', 'waiting')) AS busy "
        "FROM threads t JOIN agents a ON a.id = t.agent_id WHERE NOT t.room AND t.created_by = :m AND (CAST(:a AS uuid) IS NULL OR t.agent_id = :a) "
        "ORDER BY t.updated_at DESC LIMIT 100",
        m=who.member_id,
        a=agent_id,
    )


@router.post("/threads", status_code=201)
async def create_thread(b: ThreadIn, request: Request, tx: Tr, who: Who) -> JSONResponse:
    await _active_agent(tx, who, b.agent_id)

    async def work() -> Row | None:
        return await tx.one(
            "INSERT INTO threads (tenant_id, agent_id, created_by) VALUES (:t, :a, :m) RETURNING id, agent_id, title, updated_at",
            t=who.tenant_id,
            a=b.agent_id,
            m=who.member_id,
        )

    return await once(tx, who, request, work)


@router.get("/threads/{thread_id}/messages")
async def read_thread(thread_id: UUID, tx: Tr, who: Who, before: datetime | None = None) -> dict[str, Any]:
    """The newest 200 messages, or the 200 before a given time."""
    t = await thread_for(tx, who, thread_id)
    rows = await tx.all(
        "SELECT m.id, m.author_kind, m.author_id, coalesce(a.name, p.display_name) AS author, m.content, m.session_id, m.sources, m.created_at "
        "FROM messages m LEFT JOIN agents a ON m.author_kind = 'agent' AND a.id = m.author_id "
        "LEFT JOIN members p ON m.author_kind = 'member' AND p.id = m.author_id WHERE m.thread_id = :th "
        "AND (CAST(:b AS timestamptz) IS NULL OR m.created_at < :b) ORDER BY m.created_at DESC LIMIT 200",
        th=thread_id,
        b=before,
    )
    # What the page needs to show "working..." or "waiting for approval", with the last thing that happened.
    work = await tx.all(
        "SELECT s.id, s.kind, s.status, s.title, (SELECT count(*) FROM approvals v JOIN sessions x ON x.id = v.session_id WHERE x.root_id = s.root_id "
        "AND v.status = 'waiting' AND NOT call_closed(v.session_id, v.call_id)) AS waiting_approvals, "
        # the agents that were given a part and are still at it
        "(SELECT coalesce(jsonb_agg(jsonb_build_object('agent', ha.name, 'status', h.status) ORDER BY h.created_at), '[]') FROM sessions h "
        "JOIN agents ha ON ha.id = h.agent_id WHERE h.root_id = s.root_id AND h.id <> s.id AND h.options ? 'asked_by' "
        "AND h.status IN ('running', 'waiting')) AS helpers, (SELECT e.payload->>'name' FROM events e WHERE e.session_id = s.id AND e.type = 'tool_call' "
        "ORDER BY e.seq DESC LIMIT 1) AS last_tool, "
        # which AI is being asked, unless something happened since then
        "CASE WHEN s.status = 'running' AND s.doing_since >= (SELECT max(e.created_at) FROM events e WHERE e.session_id = s.id) "
        "THEN s.doing END AS doing, extract(epoch FROM now() - s.doing_since)::int AS doing_s, "
        "CASE WHEN s.status = 'running' AND s.lease_token IS NULL THEN waiting_before(s.id) END AS before_you, "
        + STOPPED
        + " AS stopped FROM sessions s JOIN agents a ON a.id = s.agent_id WHERE s.thread_id = :th AND s.requested_by = :m "
        "AND s.status IN ('running', 'waiting') ORDER BY s.created_at",
        th=thread_id,
        m=who.member_id,
    )
    return {
        "thread": {k: t[k] for k in ("id", "agent_id", "title", "channel", "surface")},
        "messages": rows[::-1],
        "work": work,
    }


@router.post("/threads/{thread_id}/messages", status_code=201)
async def post_message(thread_id: UUID, b: MessageIn, request: Request, tx: Tr, who: Who) -> JSONResponse:
    t = await thread_for(tx, who, thread_id)
    agent = await _active_agent(tx, who, t["agent_id"])

    async def work() -> dict[str, Any]:
        name = await tx.value("SELECT display_name FROM members WHERE id = :m", m=who.member_id)
        msg, session_id = await sessions.say(tx, who, agent, b.text, t, name)
        return {**msg, "session_id": session_id, "author": name}

    out = await once(tx, who, request, work)
    out.background = BackgroundTask(
        request.app.state.live.look, thread_id
    )  # for the same chat, open somewhere else
    return out


@router.post("/tasks", status_code=201)
async def create_task(b: TaskIn, request: Request, tx: Tr, who: Who) -> JSONResponse:
    a = await _active_agent(tx, who, b.agent_id)

    async def work() -> dict[str, Any]:
        s = await sessions.start_task(tx, who.tenant_id, a["id"], who.member_id, b.title, b.goal)
        return {"id": s["id"], "status": s["status"], "title": s["title"]}

    return await once(tx, who, request, work)


# ------------------------------------------------------------------ looking at work
SHOWN = 300


def _short(v: Any) -> Any:
    return v[:4000] + " ..." if isinstance(v, str) and len(v) > 4000 else v


def _can_retry(s: Row, st: sessions.State) -> bool:
    """Background work that did not finish. In a conversation, people just write again."""
    return (
        s["kind"] in ("task", "scheduled")
        and not s["options"].get("job_step")
        and not s["options"].get("check")
        and (s["status"] in ("failed", "cancelled") or (s["status"] == "done" and bool(st.stopped)))
    )


async def _session(tx: Tx, who: Person, session_id: UUID) -> Row:
    # Only the person it is for: a session may contain what the agent read in their own accounts.
    s = await tx.one(
        "SELECT s.*, t.title AS thread_title, a.name AS agent, " + STOPPED + " AS stopped FROM sessions s "
        "JOIN agents a ON a.id = s.agent_id LEFT JOIN threads t ON t.id = s.thread_id WHERE s.id = :s AND s.requested_by = :m",
        s=session_id,
        m=who.member_id,
    )
    if not s:
        raise HTTPException(404, "there is no such piece of work")
    s["title"] = s["title"] or s["thread_title"]
    return s


@router.get("/sessions")
async def list_sessions(
    tx: Tr,
    who: Who,
    agent_id: UUID | None = None,
    kind: str | None = Query(None, pattern="^(chat|task|subagent|scheduled)$"),
    status: str | None = Query(None, pattern="^(running|waiting|idle|done|failed|cancelled)$"),
) -> list[Row]:
    return await tx.all(
        "SELECT s.id, s.agent_id, a.name AS agent, s.kind, s.status, coalesce(s.title, t.title) AS title, s.thread_id, s.created_at, s.updated_at, "
        "(SELECT coalesce(sum(u.cost_usd), 0) FROM usage_events u WHERE u.session_id = s.id)::float AS cost_usd "
        "FROM sessions s JOIN agents a ON a.id = s.agent_id LEFT JOIN threads t ON t.id = s.thread_id WHERE s.requested_by = :m AND s.kind <> 'subagent' AND NOT s.options ? 'check' "
        "AND (CAST(:a AS uuid) IS NULL OR s.agent_id = :a) AND (CAST(:k AS text) IS NULL OR s.kind = :k) "
        "AND (CAST(:s AS text) IS NULL OR s.status = :s) ORDER BY s.updated_at DESC LIMIT 100",
        m=who.member_id,
        a=agent_id,
        k=kind,
        s=status,
    )


@router.get("/sessions/{session_id}")
async def get_session(session_id: UUID, tx: Tr, who: Who) -> dict[str, Any]:
    """What happened, step by step. A long conversation shows its newest events, each cut to a length a
    person would read; the full log stays in the database."""
    s = await _session(tx, who, session_id)
    spent = await tx.one(  # helpers included
        "SELECT coalesce(sum(u.cost_usd), 0)::float AS cost_usd, coalesce(sum(u.tokens_in + u.tokens_out), 0)::bigint AS tokens "
        "FROM usage_events u JOIN sessions x ON x.id = u.session_id WHERE x.root_id = :r",
        r=s["root_id"],
    )
    assert spent
    events = await sessions.load(tx, session_id)
    st = sessions.fold(events)
    # The log holds only which memories an agent was given. What they say is looked up now, so a deleted one is gone here too.
    known = {
        str(m["id"]): m["content"]
        for m in await tx.all("SELECT id, content FROM memories WHERE member_id = :m", m=who.member_id)
    }
    shown = [
        {
            "seq": e.seq,
            "type": e.type,
            "at": e.created_at,
            **{k: _short(v) for k, v in e.payload.items() if k != "raw"},
        }
        for e in events[-SHOWN:]
    ]
    return {
        "id": s["id"],
        "agent": s["agent"],
        "kind": s["kind"],
        "status": s["status"],
        "title": s["title"],
        "read_private_data": s["tainted"],
        "answer": st.last_text,
        "steps": st.steps,
        "cost_usd": round(spent["cost_usd"], 4),
        "tokens": spent["tokens"],
        "run_started_at": st.started_at,
        "last_event_at": events[-1].created_at if events else None,
        "doing": s["doing"]
        if s["status"] == "running" and s["doing_since"] and events and s["doing_since"] >= events[-1].created_at
        else None,
        "doing_since": s["doing_since"],
        "can_retry": _can_retry(s, st),
        "stopped": s["stopped"],
        "left_out": max(0, len(events) - SHOWN),
        "events": shown,
        "memories": {
            i: known.get(i) for e in shown if e.get("given") for i in e["given"].get("memories", []) if i in known
        },
    }


@router.post("/sessions/{session_id}/cancel")
async def cancel(session_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    s = await _session(tx, who, session_id)
    # Helpers go with it. A payment that was already sent is not undone by this.
    rows = await tx.all(
        "SELECT id, kind FROM sessions WHERE root_id = :r AND status IN ('idle', 'running', 'waiting')",
        r=s["root_id"],
    )
    for r in rows:
        await sessions.close(tx, who.tenant_id, r["id"], "stopped by a person")
        # A conversation is only interrupted: the next message goes on with everything said so far.
        await sessions.set_status(tx, r["id"], "idle" if r["kind"] == "chat" else "cancelled")
    await audit(tx, who.tenant_id, who.member_id, "session.cancelled", session_id)
    return {"ok": True}


@router.post("/sessions/{session_id}/retry")
async def retry(session_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    """Go on with work that failed or was stopped. It is the same session with its whole history, not a new
    one, so the agent sees what it already did and does not, for example, ask to pay the same bill again."""
    s = await _session(tx, who, session_id)
    await _active_agent(tx, who, s["agent_id"])
    await tx.run("SELECT 1 FROM sessions WHERE id = :s FOR UPDATE", s=session_id)  # two presses, one retry
    s = await _session(tx, who, session_id)
    if not _can_retry(s, sessions.fold(await sessions.load(tx, session_id))):
        raise HTTPException(409, "only work that failed or was stopped can be tried again")
    note = "Your human asks you to try again. Look at what was already done above, and go on from there."
    await sessions.append(tx, who.tenant_id, session_id, [("note", {"text": note})])
    await sessions.set_status(tx, session_id, "running")
    await sessions.wake(tx, who.tenant_id, session_id)
    await audit(tx, who.tenant_id, who.member_id, "session.retried", session_id)
    return {"ok": True}
