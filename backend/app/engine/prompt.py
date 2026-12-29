"""What the model is told about who it is, plus shrinking a long session into a summary."""

from __future__ import annotations

from app.db import Row, Tx
from app.domain import Msg, ToolSpec
from app.models.types import ChatRequest, ChatResponse, Models
from app.safety.injection import UNTRUSTED_RULES
from app.sessions import Event, State, fold

NO_REPLY = "NO_REPLY"


async def system_prompt(tx: Tx, sess: Row, agent: Row) -> str:
    """Kept free of anything that changes from call to call (such as the time), so providers can reuse
    the unchanged start of the conversation. Times are written on the messages instead."""
    workspace = await tx.value("SELECT name FROM tenants WHERE id = :t", t=sess["tenant_id"])
    person = await tx.one("SELECT display_name, timezone FROM members WHERE id = :m", m=sess["requested_by"])
    assert person
    if sess["kind"] == "subagent":
        opening = (
            f"You are a helper working for {agent['name']}, an AI agent at {workspace}. Do exactly the task you are given and finish with a "
            "short, factual result for the agent who gave it to you. You are not talking to a person."
        )
    else:
        opening = (
            f"You are {agent['name']}, an AI agent at {workspace}, working for {person['display_name']} (time zone {person['timezone']}). "
            "You do real work with your tools and come back with finished results."
        )
    parts = [opening]
    if agent["instructions"].strip():
        parts.append("## Your instructions\n" + agent["instructions"].strip())
    parts.append(
        "## How you work\n"
        f"- {UNTRUSTED_RULES}\n"
        "- Some actions need a person's approval. They see it by themselves; you just wait. If an action is refused or the approval "
        "expires, do not try it again: say what you wanted to do and why.\n"
        "- Money goes out only through pay_vendor, within limits, and a person approves every payment.\n"
        "- If a tool says the outcome is unknown, never repeat the action. Check, or say that it needs checking.\n"
        "- Look things up instead of relying on memory when it matters.\n"
        f"- If a message needs no answer, reply with exactly {NO_REPLY}.\n"
        "- Keep answers short: what you did, what you found, what still needs a decision."
    )
    skills = await tx.all("SELECT name, description FROM skills ORDER BY name")
    if skills:
        parts.append(
            "## Skills (call load_skill before following one)\n"
            + "\n".join(f"- {s['name']}: {s['description']}" for s in skills)
        )
    memories = await tx.all(
        "SELECT content FROM memories WHERE agent_id = :a AND member_id = :m ORDER BY created_at DESC, id LIMIT 25",
        a=agent["id"],
        m=sess["requested_by"],
    )
    if memories and sess["surface"] == "private":  # one person's facts do not belong in a shared channel
        parts.append(
            f"## What you remember about {person['display_name']}\n"
            + "\n".join(f"- {m['content']}" for m in reversed(memories))
        )
    if sess["kind"] == "task":
        parts.append(
            "## This task\nYou are working in the background. When finished, write a short report of what you did and what still needs a decision."
        )
    if sess["kind"] == "scheduled":
        parts.append(
            "## This run\nA schedule started this run and nobody may be watching. Prefer actions that need no approval, and say clearly what is waiting."
        )
    if sess["surface"] == "shared":
        parts.append("## This conversation\nOthers can read it. Personal accounts are not available here.")
    return "\n\n".join(parts)


def offered(sess: Row, specs: list[ToolSpec], max_depth: int) -> list[ToolSpec]:
    hidden: set[str] = set()
    if sess["kind"] == "subagent":
        hidden |= {"ask_agent", "start_task", "notify_human", "save_skill", "remember"}
    if sess["depth"] >= max_depth:
        hidden.add("split_work")
    if sess["surface"] == "shared":
        hidden |= {
            "remember",
            "search_memory",
            "save_to_list",
            "read_list",
            "draft_message",
            "list_payments",
        }  # these belong to one person
    if sess["options"].get("practice"):  # the guard refuses the rest anyway; this keeps them out of sight
        specs = [t for t in specs if t.runs_in == "guard"]
    return sorted(
        (t for t in specs if t.name not in hidden), key=lambda t: t.name
    )  # a steady order keeps the cache useful


def size(msgs: list[Msg]) -> int:
    return sum(len(m.content) + sum(len(str(c.args)) for c in m.tool_calls) for m in msgs)


def compaction_point(events: list[Event], st: State) -> int | None:
    """The end of a finished step about half way through, so the recent half stays word for word."""
    turns = [e for e in events if e.type == "model_response" and e.seq > st.compacted_upto]
    for e in reversed(turns[: len(turns) // 2]):
        calls = {c["id"] for c in e.payload.get("tool_calls", [])}
        done = [x.seq for x in events if x.type == "tool_result" and x.payload.get("call_id") in calls]
        if len(done) == len(calls):
            return max(done, default=e.seq)
    return None


async def summarize(models: Models, events: list[Event], upto: int) -> ChatResponse:
    older = fold([e for e in events if e.seq <= upto])
    transcript = "\n\n".join(
        f"[{m.role}] {m.content[:6000]}" + "".join(f"\n(called {c.name})" for c in m.tool_calls)
        for m in older.messages
    )
    return await models.complete(
        "fast",
        ChatRequest(
            system="Summarise this work log for the agent that wrote it. Keep facts, names, ids, numbers, links, decisions, open questions and what is "
            "still to do. Say which facts came from outside content. At most 500 words.",
            messages=[Msg(role="user", content=transcript[-300_000:])],
            max_tokens=6000,
        ),
    )
