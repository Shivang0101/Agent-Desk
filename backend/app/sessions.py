"""The session log: what an agent did, as a list of events that is only ever added to.

A session is one run of work. Its events are the single source of truth: `fold` replays them into
"what the model should see" and "what still has to happen". A worker keeps nothing in memory that it
could not rebuild from here, which is why any worker can pick up a session after another one died.

Event types, and the fields they carry:
  user_message      text, author                     a person wrote
  agent_message     text, from_agent, kind           another agent asked or answered
                    (both, in a room: room, upto     what others said there since the last one, and until when)
  note              text                             given by the system: a task's goal, a schedule's prompt
  model_response    text, tool_calls, usage, served_by, raw
  tool_call         call_id, name, args              checked, about to be judged
  decision          call_id, effect, reason, approval_id
  approval_resolved call_id, decision, note          a person answered, or it expired
  tool_started      call_id                          written just before a tool runs
  tool_result       call_id, name, content, is_error, outcome
  helpers_started   call_id, children
  helper_result     call_id, child_id, text, key
  delivered         model_seq, to
  compaction        upto_seq, summary
  stopped           reason
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from app.db import J, Row, Tx, enqueue
from app.domain import Msg, ToolCall
from app.safety.injection import looks_like_injection

INPUTS = {"user_message", "agent_message", "note"}


class LostRace(Exception):
    """Someone else wrote first, or this worker no longer holds the session. Reload and look again."""


@dataclass(frozen=True)
class Event:
    seq: int
    type: str
    payload: dict[str, Any]
    created_at: datetime | None = None


async def create(
    tx: Tx,
    tenant_id: UUID,
    agent_id: UUID,
    kind: str,
    requested_by: UUID,
    *,
    thread_id: UUID | None = None,
    surface: str = "private",
    parent: Row | None = None,
    schedule_id: UUID | None = None,
    chain_id: UUID | None = None,
    hop: int = 0,
    title: str | None = None,
    options: dict[str, Any] | None = None,
    unattended: bool = False,
) -> Row:
    sid = uuid4()
    row = await tx.one(
        "INSERT INTO sessions (id, tenant_id, agent_id, kind, requested_by, thread_id, surface, parent_id, root_id, schedule_id, "
        "depth, chain_id, hop, title, options, unattended) VALUES (:id, :t, :a, :k, :rb, :th, :sf, :p, :r, :sc, :d, :c, :h, :ti, "
        ":o, :u) RETURNING *",
        id=sid,
        t=tenant_id,
        a=agent_id,
        k=kind,
        rb=requested_by,
        th=thread_id,
        sf=surface,
        p=parent["id"] if parent else None,
        r=parent["root_id"] if parent else sid,
        sc=schedule_id,
        d=parent["depth"] + 1 if parent else 0,
        c=chain_id or sid,
        h=hop,
        ti=(title or "")[:200] or None,
        o=J(options or {}),
        u=unattended,
    )
    assert row
    return row


async def append(
    tx: Tx,
    tenant_id: UUID,
    session_id: UUID,
    events: list[tuple[str, dict[str, Any]]],
    *,
    lease: UUID | None = None,
    expected_seq: int | None = None,
) -> int:
    """Add events and return the last number. With `lease`, only if this worker still holds the session."""
    where, params = "", {}
    if lease is not None:
        where, params = " AND lease_token = :lease", {"lease": lease}
    if expected_seq is not None:
        where, params = where + " AND last_seq = :exp", params | {"exp": expected_seq}
    last = await tx.value(
        f"UPDATE sessions SET last_seq = last_seq + :n, updated_at = now() WHERE id = :id{where} "
        "RETURNING last_seq",
        n=len(events),
        id=session_id,
        **params,
    )
    if last is None:
        raise LostRace(str(session_id))
    await tx.many(
        "INSERT INTO events (tenant_id, session_id, seq, type, payload) VALUES (:t, :s, :q, :ty, :p)",
        [
            {"t": tenant_id, "s": session_id, "q": last - len(events) + 1 + i, "ty": ty, "p": J(p)}
            for i, (ty, p) in enumerate(events)
        ],
    )
    return int(last)


async def load(tx: Tx, session_id: UUID, after: int = 0) -> list[Event]:
    rows = await tx.all(
        "SELECT seq, type, payload, created_at FROM events WHERE session_id = :s AND seq > :a ORDER BY seq",
        s=session_id,
        a=after,
    )
    return [Event(**r) for r in rows]


async def wake(tx: Tx, tenant_id: UUID, session_id: UUID) -> None:
    """Ask a worker to look at this session. Only a hint: the events say what there is to do. If the hint
    gets lost, `leases.recover` notices that the session was woken and nothing came of it."""
    await tx.run(
        "UPDATE sessions SET woken_at = now(), status = CASE WHEN status = 'idle' THEN 'running' ELSE status END "
        "WHERE id = :id",
        id=session_id,
    )
    await enqueue(tx, tenant_id, "session.wake", {"session_id": str(session_id)})


async def set_status(tx: Tx, session_id: UUID, status: str) -> None:
    done = status in ("done", "failed", "cancelled")
    await tx.run(
        "UPDATE sessions SET status = :s, updated_at = now(), "
        "finished_at = CASE WHEN CAST(:d AS boolean) THEN now() ELSE NULL END WHERE id = :id",
        s=status,
        d=done,
        id=session_id,
    )


async def close(tx: Tx, tenant_id: UUID, session_id: UUID, reason: str) -> None:
    """Stop where it is: every open tool call gets a result, so the conversation can go on later without
    picking up what was stopped. A worker that is still busy with one of them finds its result ignored."""
    results = [
        (
            "tool_result",
            {
                "call_id": c.call.id,
                "name": c.call.name,
                "content": f"Stopped ({reason}). "
                + ("It may or may not have happened." if c.started else "It did not run."),
                "is_error": True,
                "outcome": "unknown" if c.started else "error",
            },
        )
        for c in fold(await load(tx, session_id)).open_calls
    ]
    await append(tx, tenant_id, session_id, [*results, ("stopped", {"reason": reason[:500]})])


async def hand_back(tx: Tx, sess: Row, agent_name: str, text: str, problem: str | None = None) -> str | None:
    """Give a result to whoever is waiting for it, if somebody is: another session, or the job that this was a step of.
    `problem` says why it did not work. Returns who got it."""
    if sess["options"].get("job_step"):
        from app import jobs  # which builds on this module

        await jobs.step_ended(tx, sess, text, problem)
        return "job"
    if sess["options"].get("check_result"):
        from app import checks

        await checks.answered(tx, sess, text, problem)
        return "check"
    if sess["kind"] == "subagent":
        to, kind = sess["parent_id"], "helper_result"
        payload = {
            "call_id": sess["options"]["parent_call_id"],
            "child_id": str(sess["id"]),
            "text": text or "(no result)",
        }
    elif reply_to := sess["options"].get("reply_to"):
        to, kind = UUID(reply_to), "agent_message"
        payload = {"text": text or "(no answer)", "from_agent": agent_name, "kind": "reply"}
    else:
        return None
    await append(tx, sess["tenant_id"], to, [(kind, payload)])
    await wake(tx, sess["tenant_id"], to)
    return "parent" if kind == "helper_result" else "agent"


async def say(tx: Tx, who: Any, agent: Row, text: str, thread: Row, author: str) -> tuple[Row, UUID]:
    """A person writes in a thread: save the message, add it to the thread's session, wake the agent."""
    msg = await tx.one(
        "INSERT INTO messages (tenant_id, thread_id, author_kind, author_id, content) "
        "VALUES (:t, :th, 'member', :m, :c) RETURNING id, author_kind, author_id, content, session_id, created_at",
        t=who.tenant_id,
        th=thread["id"],
        m=who.member_id,
        c=text,
    )
    # One session per person per thread: in a shared channel, consent and accounts never mix between people.
    sess = await tx.one(
        "SELECT * FROM sessions WHERE thread_id = :th AND kind = 'chat' AND requested_by = :m "
        "AND status NOT IN ('cancelled', 'failed') "
        "ORDER BY created_at LIMIT 1",
        th=thread["id"],
        m=who.member_id,
    )
    if not sess:
        sess = await create(
            tx,
            who.tenant_id,
            agent["id"],
            "chat",
            who.member_id,
            thread_id=thread["id"],
            surface=thread["surface"],
        )
    await append(tx, who.tenant_id, sess["id"], [("user_message", {"text": text, "author": author})])
    await tx.run(
        "UPDATE threads SET updated_at = now(), title = coalesce(title, :ti) WHERE id = :th",
        ti=text[:80],
        th=thread["id"],
    )
    await wake(tx, who.tenant_id, sess["id"])
    assert msg
    return msg, sess["id"]


async def start_task(
    tx: Tx,
    tenant_id: UUID,
    agent_id: UUID,
    member_id: UUID,
    title: str,
    goal: str,
    *,
    kind: str = "task",
    start: bool = True,
    **kw: Any,
) -> Row:
    sess = await create(tx, tenant_id, agent_id, kind, member_id, title=title, unattended=True, **kw)
    await append(tx, tenant_id, sess["id"], [("note", {"text": goal})])
    if start:
        await wake(tx, tenant_id, sess["id"])
    return sess


# --------------------------------------------------------------------------- replay


@dataclass
class Call:
    call: ToolCall
    model_seq: int
    announced: bool = False
    decision: dict[str, Any] | None = None
    approval: dict[str, Any] | None = None
    started: bool = False
    result: dict[str, Any] | None = None
    children: list[str] | None = None
    child_results: dict[str, str] = field(default_factory=dict)


@dataclass
class State:
    last_seq: int = 0
    messages: list[Msg] = field(default_factory=list)
    calls: dict[str, Call] = field(default_factory=dict)
    model: dict[str, Any] | None = None  # the latest answer from the model
    model_seq: int = 0
    delivered: set[int] = field(default_factory=set)
    input_seq: int = 0
    result_seq: int = 0
    stopped: str | None = None
    compacted_upto: int = 0
    # spent since the message that started this run; the limits are per run
    steps: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    started_at: datetime | None = None
    run_seq: int = 0

    @property
    def open_calls(self) -> list[Call]:
        return [c for c in self.calls.values() if c.model_seq == self.model_seq and c.result is None]

    @property
    def needs_delivery(self) -> bool:
        """The model answered without asking for a tool, and nobody has been shown the answer."""
        return bool(
            self.model
            and not self.model.get("tool_calls")
            and self.model_seq not in self.delivered
            and not self.stopped
        )

    @property
    def needs_model(self) -> bool:
        if self.stopped or self.open_calls:
            return False
        if self.input_seq > self.model_seq:
            return True
        return bool(self.model and self.model.get("tool_calls")) and self.result_seq > self.model_seq

    @property
    def last_text(self) -> str:
        return next((m.content for m in reversed(self.messages) if m.role == "assistant" and m.content), "")


def _input(e: Event) -> Msg:
    p, when = e.payload, f"[{e.created_at:%a %d %b %Y %H:%M} UTC] " if e.created_at else ""
    if p.get("room"):
        when = f"(Said in this room since your last answer; only the message below it is for you.)\n{p['room']}\n\n{when}"
    if e.type == "user_message":
        return Msg(role="user", content=f"{when}{p.get('author') or 'Your human'}: {p['text']}")
    if e.type == "agent_message":
        word = "Request" if p.get("kind") == "request" else "Answer"
        return Msg(role="user", content=f"{when}[{word} from the agent {p.get('from_agent')}] {p['text']}")
    return Msg(role="user", content=f"{when}{p['text']}")


def fold(events: list[Event]) -> State:
    st = State()
    summary = next((e for e in reversed(events) if e.type == "compaction"), None)
    if summary:
        st.compacted_upto = int(summary.payload["upto_seq"])
        st.messages.append(
            Msg(role="user", content=f"(Summary of earlier work in this session)\n{summary.payload['summary']}")
        )
    unanswered: set[str] = set()  # tool calls whose results the model has not seen yet
    held: list[Msg] = []  # messages that arrived meanwhile; providers want results before anything else

    for e in events:
        st.last_seq, p, visible = e.seq, e.payload, e.seq > st.compacted_upto
        if e.type in INPUTS:
            if not st.open_calls and (st.delivered or st.stopped or not st.started_at):
                st.steps, st.tokens, st.cost_usd, st.started_at = 0, 0, 0.0, e.created_at
                st.run_seq = e.seq
            st.input_seq, st.stopped = e.seq, None
            if visible:
                (held if unanswered else st.messages).append(_input(e))
        elif e.type == "model_response":
            calls = [ToolCall(**c) for c in p.get("tool_calls", [])]
            st.model, st.model_seq = p, e.seq
            u = p.get("usage") or {}
            st.steps += 1
            st.tokens += int(u.get("tokens_in", 0)) + int(u.get("tokens_out", 0))
            st.cost_usd += float(u.get("cost_usd", 0))
            st.calls |= {c.id: Call(c, e.seq) for c in calls}
            if visible:
                st.messages.append(
                    Msg(role="assistant", content=p.get("text", ""), tool_calls=calls, raw=p.get("raw"))
                )
                unanswered = {c.id for c in calls}
        elif e.type == "delivered":
            st.delivered.add(int(p["model_seq"]))
        elif e.type == "stopped":
            st.stopped = p.get("reason") or "stopped"
        elif call := st.calls.get(p.get("call_id", "")):
            match e.type:
                case "tool_call":
                    call.announced = True
                case "decision":
                    call.decision = p
                case "approval_resolved":
                    call.approval = p
                case "tool_started":
                    call.started = True
                case "helpers_started":
                    call.children = list(p["children"])
                case "helper_result":
                    call.child_results[p["child_id"]] = p["text"]
                case "tool_result":
                    if call.result is None:
                        call.result, st.result_seq = p, e.seq
                        if visible:
                            st.messages.append(
                                Msg(
                                    role="tool",
                                    content=p["content"],
                                    tool_call_id=call.call.id,
                                    is_error=bool(p.get("is_error")),
                                )
                            )
                            unanswered.discard(call.call.id)
                            if not unanswered:
                                st.messages, held = st.messages + held, []
    return st


def flagged(events: list[Event]) -> bool:
    """Has anything this session read tried to give the agent orders?"""
    return any(
        (e.type == "tool_result" and looks_like_injection(e.payload.get("content", "")))
        or (bool(e.payload.get("room")) and looks_like_injection(e.payload["room"]))
        for e in events
    )
