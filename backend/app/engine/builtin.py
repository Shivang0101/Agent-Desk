"""Tools that need no credentials and run in the worker itself."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID, uuid5

from app import checks, honest, lists, memory
from app.db import Db, Row, Tx, notify
from app.domain import ToolResult
from app.models.types import Models
from app.sessions import append, create, start_task, wake
from app.settings import Settings
from app.tools import place_of


class Builtins:
    def __init__(self, st: Settings, db: Db, models: Models) -> None:
        self.st, self.db, self.models = st, db, models

    async def run(self, sess: Row, agent: Row, call_id: str, name: str, args: dict[str, Any]) -> ToolResult:
        if sess["options"].get("check") and name not in checks.REAL:
            return ToolResult(**checks.pretended(name, ""))
        vec = None
        if name in ("remember", "search_memory"):
            vec = await memory.embed(self.models, args.get("content") or args.get("query") or "")
        async with self.db.tenant(sess["tenant_id"]) as tx:
            match name:
                case "load_skill":
                    return await self._load_skill(tx, args)
                case "remember":
                    new_id, old = uuid5(sess["id"], call_id), str(args.get("instead_of") or "")
                    seen = await honest.look(tx, sess)
                    if seen.unopened and seen.invented(args["content"]):
                        return ToolResult(content=seen.refusal(), is_error=True)
                    return ToolResult(
                        content=await memory.remember(tx, sess, agent, new_id, args["content"], old, vec)
                    )
                case "search_memory":
                    return ToolResult(content=await memory.search(tx, sess["requested_by"], args["query"], vec))
                case "save_to_list" | "read_list":
                    try:
                        if name == "read_list" and args.get("keys") is not None:
                            text = await lists.known(tx, sess["requested_by"], args["list"], args["keys"])
                        elif name == "read_list":
                            text = await lists.read(
                                tx, sess["requested_by"], args["list"], args.get("limit") or 100
                            )
                        else:
                            seen = await honest.look(tx, sess)
                            if seen.unopened and seen.unfounded(
                                v for r in args["rows"] for v in [r.get("key"), *(r.get("data") or {}).values()]
                            ):
                                return ToolResult(content=seen.refusal(), is_error=True)
                            text = await lists.save(tx, sess, agent["id"], call_id, args["list"], args["rows"])
                    except lists.ListProblem as e:
                        return ToolResult(content=f"Not done: {e}.", is_error=True)
                    return ToolResult(content=text)
                case "draft_message":  # runs only after a person approved exactly these words
                    row = {"key": args["about"], "data": {"to": args["to"], "message": args["text"]}}
                    try:
                        await lists.save(tx, sess, agent["id"], call_id, "approved messages", [row])
                    except lists.ListProblem as e:
                        return ToolResult(content=f"Approved, but not kept: {e}.", is_error=True)
                    return ToolResult(
                        content="Approved and kept for your human, who sends it. You have not sent anything."
                    )
                case "save_skill":
                    return await self._save_skill(tx, sess, args)
                case "notify_human":
                    await notify(
                        tx,
                        sess["tenant_id"],
                        sess["requested_by"],
                        "update",
                        f"{agent['name']}: {args['text']}",
                        ref_id=sess["id"],
                        agent_id=agent["id"],
                    )
                    return ToolResult(content="Sent.")
                case "start_task":
                    if await self._chain_full(tx, sess):
                        return ToolResult(content="Not started: too many tasks in the last hour.", is_error=True)
                    task = await start_task(
                        tx,
                        sess["tenant_id"],
                        agent["id"],
                        sess["requested_by"],
                        args["title"],
                        args["goal"],
                        thread_id=sess["thread_id"],
                        surface=sess["surface"],
                        chain_id=sess["chain_id"],
                        hop=sess["hop"],
                        options=place_of(sess),
                    )
                    return ToolResult(
                        content=f"Started (task {task['id']}). Its report will arrive in this conversation."
                    )
                case "ask_agent":
                    return await self._ask_agent(tx, sess, agent, args)
        return ToolResult(content=f"There is no tool called '{name}'.", is_error=True)

    async def _chain_full(self, tx: Tx, sess: Row) -> bool:
        """Work that starts more work must end somewhere. Counted over an hour, because a conversation can
        last for months."""
        n = await tx.value(
            "SELECT count(*) FROM sessions WHERE chain_id = :c AND id <> :s AND kind = 'task' AND NOT options ? 'job_step' "
            "AND created_at > now() - interval '1 hour'",
            c=sess["chain_id"],
            s=sess["id"],
        )
        return n >= self.st.max_chain_handoffs

    async def _load_skill(self, tx: Tx, args: dict[str, Any]) -> ToolResult:
        row = await tx.one("SELECT name, body, version FROM skills WHERE name = :n", n=args["name"])
        return (
            ToolResult(content=f"# {row['name']} (version {row['version']})\n\n{row['body']}")
            if row
            else ToolResult(content=f"There is no skill called '{args['name']}'.", is_error=True)
        )

    async def _save_skill(self, tx: Tx, sess: Row, args: dict[str, Any]) -> ToolResult:
        name = re.sub(r"[^a-z0-9]+", "-", args["name"].lower()).strip("-")[:60]
        if not name:
            return ToolResult(content="The skill needs a name.", is_error=True)
        row = await tx.one(
            "INSERT INTO skills (tenant_id, name, description, body) VALUES (:t, :n, :d, :b) ON CONFLICT (tenant_id, name) DO UPDATE SET "
            "description = EXCLUDED.description, body = EXCLUDED.body, version = skills.version + 1, updated_at = now() RETURNING id, version",
            t=sess["tenant_id"],
            n=name,
            d=args["description"][:300],
            b=args["body"][:20_000],
        )
        assert row
        await tx.run(
            "INSERT INTO skill_versions (tenant_id, skill_id, version, body) VALUES (:t, :s, :v, :b)",
            t=sess["tenant_id"],
            s=row["id"],
            v=row["version"],
            b=args["body"][:20_000],
        )
        return ToolResult(content=f"Saved the skill '{name}' (version {row['version']}).")

    async def _ask_agent(self, tx: Tx, sess: Row, agent: Row, args: dict[str, Any]) -> ToolResult:
        # Two limits keep agents from talking in circles: how far a chain may go, and how many asks it may hold.
        if sess["hop"] >= self.st.max_hops:
            return ToolResult(
                content="Not sent: this request has already been passed along too many times.", is_error=True
            )
        if await self._chain_full(tx, sess):
            return ToolResult(
                content="Not sent: too many requests to other agents in the last hour. Answer with what you have.",
                is_error=True,
            )
        others = await visible_agents(tx, agent["id"], sess["requested_by"])
        wanted = args["agent"].strip().lstrip("@").lower()
        target = next((a for a in others if a["name"].lower() == wanted), None)
        if not target:
            return ToolResult(
                content=f"There is no agent called '{args['agent']}'. You can ask: {', '.join(a['name'] for a in others) or 'nobody'}.",
                is_error=True,
            )
        # The other agent works for the same person in the same kind of place, so asking around gains no extra access.
        task = await create(
            tx,
            sess["tenant_id"],
            target["id"],
            "task",
            sess["requested_by"],
            surface=sess["surface"],
            chain_id=sess["chain_id"],
            hop=sess["hop"] + 1,
            title=f"Asked by {agent['name']}",
            unattended=True,
            options={"reply_to": str(sess["id"])} | place_of(sess),
        )
        await append(
            tx,
            sess["tenant_id"],
            task["id"],
            [("agent_message", {"text": args["message"], "from_agent": agent["name"], "kind": "request"})],
        )
        await wake(tx, sess["tenant_id"], task["id"])
        return ToolResult(content=f"Sent to {target['name']}. The answer will arrive as a new message.")


async def visible_agents(tx: Tx, agent_id: UUID, member_id: UUID) -> list[Row]:
    """The other agents that work for this person can be asked, and no others."""
    return await tx.all(
        "SELECT a.id, a.name, a.about, left(a.instructions, 160) AS start FROM agents a WHERE a.status = 'active' AND a.id <> :me "
        "AND (a.visibility = 'workspace' OR a.owner_member_id = :m "
        "OR EXISTS (SELECT 1 FROM agent_access x WHERE x.agent_id = a.id AND x.member_id = :m)) ORDER BY a.name",
        me=agent_id,
        m=member_id,
    )


async def spawn_team(
    tx: Tx, st: Settings, sess: Row, agent: Row, call_id: str, parts: list[Any], used: int, limits: dict[str, Any]
) -> list[UUID] | str:
    """Like helpers, but each part goes to another agent with its own instructions, tools and limits. They work for the same
    person, so nobody reaches more by asking around."""
    if not parts:
        return "Give at least one part."
    if used + len(parts) > st.max_subagents:
        return f"Only {max(st.max_subagents - used, 0)} more parts can be given away for this request."
    if sess["hop"] >= st.max_hops:
        return "Not sent: this request has been passed along too many times already. Answer with what you have."
    lately = await tx.value(
        "SELECT count(*) FROM sessions WHERE chain_id = :c AND kind = 'subagent' AND created_at > now() - interval '1 hour'",
        c=sess["chain_id"],
    )
    if lately + len(parts) > st.max_chain_handoffs * 2:
        return "Not sent: too many requests to other agents in the last hour. Answer with what you have."
    others = await visible_agents(tx, agent["id"], sess["requested_by"])
    chosen = []
    for p in parts:
        name = str(p.get("agent", "")).strip().lstrip("@").lower()
        target = next((a for a in others if a["name"].lower() == name), None)
        if not target:
            return f"There is no agent called '{p.get('agent')}'. You can ask: {', '.join(a['name'] for a in others) or 'nobody'}."
        chosen.append((target, str(p.get("message", ""))))
    children = []
    for target, text in chosen:
        child = await create(
            tx,
            sess["tenant_id"],
            target["id"],
            "subagent",
            sess["requested_by"],
            surface=sess["surface"],
            parent=sess,
            chain_id=sess["chain_id"],
            hop=sess["hop"] + 1,
            title=text[:120],
            unattended=sess["unattended"],
            options={"parent_call_id": call_id, "limits": limits, "asked_by": agent["name"]} | place_of(sess),
        )
        asked = {"text": text, "from_agent": agent["name"], "kind": "request"}
        await append(tx, sess["tenant_id"], child["id"], [("agent_message", asked)])
        await wake(tx, sess["tenant_id"], child["id"])
        children.append(child["id"])
    return children


async def spawn_helpers(
    tx: Tx, st: Settings, sess: Row, agent: Row, call_id: str, tasks: list[Any], used: int, limits: dict[str, Any]
) -> list[UUID] | str:
    """Start one short-lived helper per part of the job. Returns their session ids, or what is wrong."""
    if not tasks:
        return "Give at least one task."
    if used + len(tasks) > st.max_subagents:
        return f"Only {max(st.max_subagents - used, 0)} more helpers are allowed in this session."
    children = []
    for t in tasks:
        text = str(t.get("task", "")) + (f"\n\nContext:\n{t['context']}" if t.get("context") else "")
        child = await create(
            tx,
            sess["tenant_id"],
            agent["id"],
            "subagent",
            sess["requested_by"],
            surface=sess["surface"],
            parent=sess,
            chain_id=sess["chain_id"],
            hop=sess["hop"],
            title=text[:120],
            unattended=sess["unattended"],
            options={"parent_call_id": call_id, "limits": limits} | place_of(sess),
        )
        await append(tx, sess["tenant_id"], child["id"], [("note", {"text": text})])
        await wake(tx, sess["tenant_id"], child["id"])
        children.append(child["id"])
    return children
