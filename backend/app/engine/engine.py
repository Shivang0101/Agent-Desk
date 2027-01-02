"""Run a session: look at its events, do the next thing, write down what happened, repeat.

Surviving a crash comes from the order things are written in, not from the worker staying alive:
  - a model answer that was never saved is simply asked for again;
  - a tool call is saved as `tool_call`, then `tool_started` just before it runs, then `tool_result`.
    If a worker dies between the last two, the next one repeats the call only if repeating is harmless.
    Otherwise it tells the model that the outcome is unknown.
Every write carries the worker's lease (see queue/leases.py). A worker that lost its lease cannot write.
"""

from __future__ import annotations

import logging
import os
import re
import socket
from typing import Any
from uuid import UUID, uuid4, uuid5

from app import checks, documents, honest, limits, memory, rooms
from app.db import Db, J, Row, Tx, notify
from app.domain import ToolCall, ToolResult, ToolSpec
from app.engine import context
from app.engine.builtin import Builtins, spawn_helpers, spawn_team
from app.engine.guard_client import GuardClient
from app.engine.prompt import NO_REPLY, about_person, compaction_point, offered, size, summarize, system_prompt
from app.live import Speaker, Writing
from app.models.router import AllModelsFailed
from app.models.types import ChatRequest, ChatResponse, Models
from app.sessions import INPUTS, Call, Event, LostRace, State, append, close, fold, hand_back, load, set_status
from app.settings import Settings
from app.text import clean
from app.tools import ALL, BY_NAME, validate_args
from app.usage import allowance, day_budget, record_usage
from app.web.telemetry import span

log = logging.getLogger(__name__)
TO_OUTSIDE = ("reply_to_ticket", "draft_message")  # what these write is read by people outside the company
ME = f"{socket.gethostname()[:12]}-{uuid4().hex[:4]}"  # which worker this is; new each time one starts


def _tidy(resp: ChatResponse, state: State) -> ChatResponse:
    """Models send the odd broken character, a tool name of a thousand letters, or the same call id twice.
    From here on, ids are unique in the session and short enough for every provider."""
    resp.text, seen = clean(resp.text), set(state.calls)
    renamed: dict[int, str] = {}
    for i, c in enumerate(resp.tool_calls):
        cid = c.id if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", c.id) and c.id not in seen else ""
        if not cid:
            cid = renamed[i] = f"call_{state.last_seq}_{i}"
        seen.add(cid)
        args = clean(c.args)
        if c.name in TO_OUTSIDE and isinstance(args.get("text"), str):
            args["text"] = documents.without_marks(args["text"])
        resp.tool_calls[i] = ToolCall(id=cid, name=clean(c.name)[:64], args=args)
    if resp.raw and renamed:
        if resp.raw.get("provider") == "anthropic":
            resp.raw = None  # may not be edited, so it is not sent back
        else:
            for i, cid in renamed.items():
                resp.raw["tool_calls"][i]["id"] = cid
    return resp


def _turned_down(sess: Row, state: State) -> str | None:
    """A step of a job whose last request a person refused, or did not answer, is not done, however the agent words it."""
    if not sess["options"].get("job_step"):
        return None
    asked = [c for c in state.calls.values() if c.approval and c.model_seq > state.run_seq]
    if not asked or asked[-1].approval["decision"] == "allow":  # type: ignore[index]
        return None
    note = asked[-1].approval.get("note")  # type: ignore[union-attr]
    said = "was not answered in time" if asked[-1].approval["decision"] == "expired" else "was turned down"  # type: ignore[index]
    return f"a request in it {said}" + (f": {note}" if note else "")


class Run:
    """One session, held by one worker, from being woken until there is nothing more to do."""

    def __init__(
        self,
        st: Settings,
        db: Db,
        models: Models,
        guard: GuardClient,
        tenant_id: UUID,
        session_id: UUID,
        lease: UUID,
        live: Speaker | None = None,
    ) -> None:
        self.st, self.db, self.models, self.guard = st, db, models, guard
        self.live, self.place = live or Speaker(), None  # where people watch this: a conversation, a room or a job
        self.tenant_id, self.session_id, self.lease = tenant_id, session_id, lease
        self.builtins = Builtins(st, db, models)
        self.sess: Row = {}
        self.agent: Row = {}
        self.limits: Row = {}  # this agent's own; app/limits.py
        self.tools: dict[str, ToolSpec] | None = None
        self.asked: list[Event] = []  # what the answer that is about to go out is an answer to
        self.known: tuple[int, list[Row]] = (-1, [])  # the memories chosen for this run, and which run that was

    def _tx(self) -> Any:
        return self.db.tenant(self.tenant_id)

    async def _emit(
        self, *events: tuple[str, dict[str, Any]], tx: Tx | None = None, expected: int | None = None
    ) -> None:
        if tx is None:
            async with self._tx() as tx:
                await append(
                    tx, self.tenant_id, self.session_id, list(events), lease=self.lease, expected_seq=expected
                )
            await self.live.look(self.place)
        else:
            await append(
                tx, self.tenant_id, self.session_id, list(events), lease=self.lease, expected_seq=expected
            )

    async def _doing(self, model: str, failed: str | None) -> None:
        """Which AI is being asked, for the page that says "working". A slow or silent one is not a mystery then."""
        name, before = model.split(":", 1)[1].split("/")[-1], ""
        if failed:
            before = f"{failed.split(':', 1)[1].split('/')[-1]} did not answer. "
        async with self._tx() as tx:
            await tx.run(
                "UPDATE sessions SET doing = :d, doing_since = now() WHERE id = :s AND lease_token = :l",
                d=f"{before}Asking {name}",
                s=self.session_id,
                l=self.lease,
            )
        await self.live.look(self.place)

    async def _status(self, status: str) -> None:
        async with self._tx() as tx:
            await set_status(tx, self.session_id, status)
        await self.live.look(self.place)

    def _writing(self) -> Writing | None:
        """Show the answer while it is written: only the agent that people talk to, and only where they do."""
        if not (self.st.live_answers and self.sess["kind"] == "chat" and self.place):
            return None
        about = {"s": str(self.session_id), "agent": self.agent["name"], "for": str(self.sess["requested_by"])}
        return Writing(self.live, self.place, about, NO_REPLY)

    async def go(self) -> str:
        """Returns why it stopped; used by logs and tests."""
        while True:
            async with self._tx() as tx:
                sess = await tx.one("SELECT * FROM sessions WHERE id = :s", s=self.session_id)
                if not sess or sess["status"] in ("cancelled", "failed"):
                    return "gone"
                if sess["lease_token"] != self.lease:
                    raise LostRace("another worker has this session")
                agent = await tx.one("SELECT * FROM agents WHERE id = :a", a=sess["agent_id"])
                if await tx.value(
                    "SELECT status <> 'active' FROM members WHERE id = :m", m=sess["requested_by"]
                ):  # their accounts and their consent went with them
                    await close(tx, self.tenant_id, self.session_id, "the person this was for has left")
                    await set_status(tx, self.session_id, "cancelled")
                    return "gone"
                if sess["options"].get("room") and sess["thread_id"] and not await rooms.is_in(tx, sess):
                    await close(tx, self.tenant_id, self.session_id, "the person this was for left the room")
                    await set_status(tx, self.session_id, "cancelled")
                    return "gone"
                stopped = await tx.value("SELECT status <> 'active' FROM tenants WHERE id = :t", t=self.tenant_id)
                events = await load(tx, self.session_id)
                if self.place is None:
                    self.place = UUID(sess["options"]["job"]) if sess["options"].get("job") else sess["thread_id"]
                    if self.place is None and sess["root_id"] != sess["id"]:
                        self.place = await tx.value(
                            "SELECT thread_id FROM sessions WHERE id = :r", r=sess["root_id"]
                        )
                own = await limits.of(tx, sess["agent_id"])
                assert agent
                agent = await checks.as_checked(tx, sess, agent)
            self.sess, self.agent, self.limits, state = sess, agent, own, fold(events)
            if stopped or (agent["status"] != "active" and not sess["options"].get("check")):
                await self._status("waiting")  # picked up again when a person resumes it
                return "paused"
            if state.open_calls and not state.stopped:
                if not await self._advance(state):
                    await self._status("waiting")
                    return "waiting"
            elif state.needs_delivery:
                assert state.model
                self.asked = [e for e in events if e.seq >= state.run_seq and e.type in INPUTS]
                await self._deliver(
                    state.model.get("text", ""), state.model_seq, problem=_turned_down(sess, state)
                )
                return "done"
            elif not state.needs_model:
                if sess["status"] in ("running", "waiting"):
                    await self._status("idle" if sess["kind"] == "chat" else "done")
                return "idle"
            elif why := await self._over_budget(state):
                await self._stop(
                    state,
                    f"I stopped because {why}. So far: {state.last_text[:1200] or 'nothing finished yet'}",
                    why,
                )
                return "budget"
            elif not await self._think(events, state):
                return "failed"

    async def _load_tools(self) -> dict[str, ToolSpec]:
        if self.tools is None:
            specs = [t for t in ALL if t.runs_in != "guard"] + await self.guard.tools(
                self.tenant_id, self.session_id
            )
            specs = [t for t in specs if limits.may_use(self.limits, t.name)]
            self.tools = {t.name: t for t in offered(self.sess, specs, self.st.max_depth)}
        return self.tools

    # ------------------------------------------------------------------ ask the model
    async def _think(self, events: list[Event], state: State) -> bool:
        tools = await self._load_tools()
        run = self.sess["options"].get("limits") or {}
        # An answer about an address is not shown before it has been looked at: app/honest.py
        asked = " ".join(e.payload.get("text", "") for e in events if e.seq >= state.run_seq and e.type in INPUTS)
        writing = None if honest.addresses(asked) else self._writing()
        try:
            if size(state.messages) > self.st.compact_after_chars and (upto := compaction_point(events, state)):
                if await self._summarise(events, upto):
                    return True
            known = await self._memories(events, state)
            async with self._tx() as tx:
                await set_status(tx, self.session_id, "running")
                system = await system_prompt(tx, self.sess, self.agent, known, team="ask_team" in tools)
            memory_tokens = context.tokens(about_person("", known)) if known else 0

            def fit(req: ChatRequest, room: int | None) -> tuple[ChatRequest, dict[str, Any]]:
                most = min(room or self.st.context_tokens, self.st.context_tokens)
                return context.fit(req, most, memory_tokens)

            resp = await self.models.complete(
                "main",
                ChatRequest(
                    system=system,
                    messages=state.messages,
                    epoch=state.compacted_upto,
                    tools=[t.model_view() for t in tools.values()],
                    on_try=self._doing,
                    on_text=writing,
                    fit=fit,
                    **{k: v for k, v in run.items() if k in ("max_tokens", "within_s")},
                ),
                self.agent["model_overrides"],
            )
        except AllModelsFailed as e:
            log.error("no model answered", extra={"error": str(e)[:500]})
            await self._stop(state, f"I had to stop. {e.advice}", f"model error: {str(e)[:500]}", failed=True)
            return False
        async with self._tx() as tx:
            await record_usage(
                tx, self.tenant_id, self.agent["id"], self.session_id, "model", resp.served_by, resp.usage
            )
        resp = _tidy(resp, state)
        if writing and resp.tool_calls:
            await writing("")  # what it said on the way to a tool is not the answer
        try:
            await self._emit(
                (
                    "model_response",
                    {
                        "text": resp.text,
                        "tool_calls": [c.model_dump() for c in resp.tool_calls],
                        "usage": resp.usage.model_dump(),
                        "served_by": resp.served_by,
                        "failovers": resp.failovers,
                        # which memories, not what they say: a memory that is deleted has to be gone everywhere
                        "given": {**(resp.given or {}), "memories": [str(m["id"]) for m in known]},
                        "raw": resp.raw,
                    },
                ),
                expected=state.last_seq,
            )
        except LostRace:
            if writing:
                await writing("")
            # a new message arrived while thinking: look again and answer with it in view
        return True

    async def _summarise(self, events: list[Event], upto: int) -> bool:
        try:
            summary = await summarize(self.models, events, upto)
        except AllModelsFailed as e:  # not worth stopping for: old parts are left out instead
            log.warning("no summary", extra={"error": str(e)[:300]})
            return False
        async with self._tx() as tx:
            await self._emit(("compaction", {"upto_seq": upto, "summary": summary.text}), tx=tx)
            await record_usage(
                tx, self.tenant_id, self.agent["id"], self.session_id, "model", summary.served_by, summary.usage
            )
        return True

    async def _memories(self, events: list[Event], state: State) -> list[Row]:
        """Chosen once for each run, by what the person asked, so that all its steps start with the same words."""
        if self.known[0] != state.run_seq:
            asked = " ".join(
                e.payload.get("text", "") for e in events if e.seq >= state.run_seq and e.type in INPUTS
            )
            self.known = (state.run_seq, await memory.for_prompt(self.db, self.models, self.sess, asked[:4000]))
        return self.known[1]

    async def _over_budget(self, state: State) -> str | None:
        st, lim = self.st, self.sess["options"].get("limits") or {}
        steps, cost = int(lim.get("steps", st.run_max_steps)), float(lim.get("cost_usd", st.run_max_cost_usd))
        steps = min(steps, self.limits["steps"] or steps)
        if state.steps >= steps:
            return f"this run reached its limit of {steps} steps"
        if state.tokens >= st.run_max_tokens:
            return "this run reached its token limit"
        if state.cost_usd >= cost:
            return f"this run reached its limit of ${cost:.2f}"
        async with self._tx() as tx:
            left = await day_budget(tx, self.tenant_id, st.daily_cost_limit_usd)
            if (
                left
                and (mine := await allowance(tx, self.sess["requested_by"], st))
                and mine["used"] >= mine["most"]
            ):
                return f"you used up your own AI allowance for today, ${mine['most']:.2f}. An admin can change it"
            if left and (own := self.limits["ai_usd_a_day"]):
                if await limits.ai_spent_today(tx, self.tenant_id, self.agent["id"]) >= own:
                    return f"I used up my own AI budget for today, ${own:.2f}"
        return None if left else "the workspace reached today's AI budget"

    # ------------------------------------------------------------------ tool calls
    async def _advance(self, state: State) -> bool:
        """Move every open call forward as far as it can go. False when all that is left is waiting."""
        moved, tools = False, await self._load_tools()
        for c in state.open_calls:
            call, spec = c.call, tools.get(c.call.name)
            if not c.announced:
                announce = ("tool_call", {"call_id": call.id, "name": call.name, "args": call.args})
                moved = True
                if spec and (wrong := validate_args(spec.input_schema, call.args)):
                    await self._emit(
                        announce, self._result_event(call, ToolResult(content=f"Not run: {wrong}.", is_error=True))
                    )
                    continue
                await self._emit(announce)
            if spec is None and call.name in BY_NAME and limits.may_use(self.limits, call.name):
                await self._result(
                    call, ToolResult(content=f"'{call.name}' is not available here.", is_error=True)
                )
                moved = True
                continue
            if c.decision is None:
                # Unknown tools are judged too: the guard refuses them, and counts them as a warning sign.
                c.decision = await self.guard.decide(
                    self.tenant_id, self.session_id, call.id, call.name, call.args
                )
                await self._emit(("decision", {"call_id": call.id, **c.decision}))
                moved = True
            if spec is None or c.decision["effect"] == "deny":
                denied = c.decision["effect"] == "deny"
                why = c.decision["reason"] if denied else f"{self.agent['name']} may not use {call.name} any more"
                await self._result(
                    call,
                    ToolResult(
                        content=f"Refused: {why}. Do not try it again; say what you wanted to do and why.",
                        is_error=True,
                    ),
                )
                moved = True
                continue
            if c.decision["effect"] == "ask":
                if c.approval is None:
                    continue
                if c.approval["decision"] != "allow":
                    said = "was not answered in time" if c.approval["decision"] == "expired" else "was turned down"
                    note = f' They wrote: "{c.approval["note"]}".' if c.approval.get("note") else ""
                    again = "Do not try it again."
                    if note and spec.always_asks:  # a draft: the note is what to change
                        again = "If that says what to change, show them a new version."
                    await self._result(
                        call,
                        ToolResult(content=f"Not run: the request {said}.{note} {again}", is_error=True),
                    )
                    moved = True
                    continue
            if c.decision.get("source") == "check":  # only written down: app/checks.py
                await self._result(call, ToolResult(**checks.pretended(call.name, c.decision["reason"])))
                moved = True
                continue
            if spec.runs_in == "engine":
                moved = await self._split_work(state, c) or moved
                continue
            if c.started and spec.runs_in == "worker" and not spec.repeatable and call.name != "remember":
                await self._result(
                    call,
                    ToolResult(
                        content="This was interrupted and may or may not have happened. Check before doing it again.",
                        is_error=True,
                        outcome="unknown",
                    ),
                )
                moved = True
                continue
            await self._emit(
                ("tool_started", {"call_id": call.id, "worker": ME})
            )  # again, if another one died here
            with span("tool", tool=call.name):
                if spec.runs_in == "guard":  # the guard keeps its own record, so asking again is safe
                    result = await self.guard.execute(
                        self.tenant_id, self.session_id, call.id, call.name, call.args
                    )
                    if not c.started and self.sess["options"].get("crash"):
                        await self._crash()
                else:
                    try:
                        result = await self.builtins.run(self.sess, self.agent, call.id, call.name, call.args)
                    except (KeyError, ValueError, AttributeError, TypeError) as e:  # odd arguments from the model
                        result = ToolResult(content=f"Not run: {type(e).__name__}: {e}", is_error=True)
            await self._result(call, result)
            moved = True
        return moved

    async def _crash(self) -> None:
        """ "Kill it live": die at the worst moment. The payment is made, and nobody has written that down in
        the session. Only in a practice workspace, and only where the button is switched on."""
        async with self._tx() as tx:
            practice = await tx.value("SELECT practice FROM tenants WHERE id = :t", t=self.tenant_id)
        if practice and self.st.crash_button:
            log.warning("killed on purpose", extra={"session_id": str(self.session_id), "worker": ME})
            os._exit(1)  # no clean-up of any kind, like a power cut

    def _result_event(self, call: ToolCall, r: ToolResult) -> tuple[str, dict[str, Any]]:
        text, cap = r.content, self.st.tool_output_max_chars
        if len(text) > cap:
            text = f"{text[: cap * 2 // 3]}\n...[{len(text) - cap} characters left out]...\n{text[-cap // 3 :]}"
        return "tool_result", {
            "call_id": call.id,
            "name": call.name,
            "content": text,
            "is_error": r.is_error,
            "outcome": r.outcome or ("error" if r.is_error else "ok"),
        }

    async def _result(self, call: ToolCall, r: ToolResult) -> None:
        await self._emit(self._result_event(call, r))

    async def _split_work(self, state: State, c: Call) -> bool:
        if c.children is None:
            team = c.call.name == "ask_team"
            tasks = c.call.args["parts" if team else "tasks"]
            spawn = spawn_team if team else spawn_helpers
            used = sum(len(x.children or []) for x in state.calls.values() if x.model_seq > state.run_seq)
            share = {
                "steps": max(5, (self.st.run_max_steps - state.steps) // max(len(tasks), 1)),
                "cost_usd": round(max(0.05, (self.st.run_max_cost_usd - state.cost_usd) / max(len(tasks), 1)), 4),
            }
            async with self._tx() as tx:
                made = await spawn(tx, self.st, self.sess, self.agent, c.call.id, tasks, used, share)
                if not isinstance(made, str):  # the helpers and the note about them are saved together
                    await self._emit(
                        ("helpers_started", {"call_id": c.call.id, "children": [str(x) for x in made]}), tx=tx
                    )
                    return False
            await self._result(c.call, ToolResult(content=made, is_error=True))
            return True
        if len(c.child_results) < len(c.children):
            return False
        whose = (
            [f"Answer from {p.get('agent')}" for p in c.call.args["parts"]]
            if c.call.name == "ask_team"
            else [f"Result {i}" for i, _ in enumerate(c.children, 1)]
        )
        text = "\n\n".join(f"### {w}\n{c.child_results[k]}" for w, k in zip(whose, c.children, strict=True))
        await self._result(c.call, ToolResult(content=text))
        return True

    # ------------------------------------------------------------------ finish
    async def _stop(self, state: State, text: str, reason: str, failed: bool = False) -> None:
        await self._emit(("stopped", {"reason": reason}))
        ended = "failed" if failed and self.sess["kind"] != "chat" else None
        await self._deliver(text, -(state.last_seq + 1), ended, problem=reason)

    async def _deliver(
        self, text: str, model_seq: int, status: str | None = None, problem: str | None = None
    ) -> None:
        """Hand the answer to whoever is waiting for it. One transaction, so it arrives exactly once."""
        sess, agent, text = self.sess, self.agent, (text or "").strip()
        if not text and sess["kind"] != "subagent":  # silence is only right when the model chose it (NO_REPLY)
            text = "I finished without writing an answer. Ask me what I did if you expected one."
        if text == NO_REPLY and sess["kind"] == "subagent":
            text = ""  # the one who asked waits for a result; that there is none is said in words
        async with self._tx() as tx:
            to = "nobody"
            seen = await honest.look(tx, sess)  # before "delivered", which ends the request that it looks at
            if seen.unopened and seen.invented(text):
                text = seen.instead_of_an_answer()
            await self._emit(("delivered", {"model_seq": model_seq}), tx=tx)  # first: fails if we lost the lease
            if waiting := await hand_back(tx, sess, agent["name"], text, problem):
                to = waiting
            elif text != NO_REPLY:
                to = await self._post(tx, text, model_seq, problem is None, seen.unopened)
            await set_status(tx, sess["id"], status or ("idle" if sess["kind"] == "chat" else "done"))
        await self.live.say(self.place, {"t": "look", "said": str(sess["id"])})
        log.info("session answered", extra={"session_id": str(sess["id"]), "to": to})

    async def _post(self, tx: Tx, text: str, model_seq: int, passes_on: bool, unopened: list[str]) -> str:
        sess, agent = self.sess, self.agent
        if sess["kind"] != "chat":
            await notify(
                tx,
                self.tenant_id,
                sess["requested_by"],
                "task_done",
                f"{sess['title'] or 'Task'}: {text}",
                ref_id=sess["id"],
                agent_id=agent["id"],
            )
        if not sess["thread_id"]:
            return "inbox"
        named = await documents.sources(
            tx, sess["chain_id"], text
        )  # which pages it names, and whether it read them
        if unopened:
            named = (named or {}) | {"unopened": unopened}
        if sess["options"].get("room"):
            hop = max((e.payload.get("hop", 0) for e in self.asked), default=0)
            await rooms.answer(
                tx, self.st, sess, agent, text, model_seq, hop, J(named) if named else None, passes_on
            )
            return "room"
        await tx.run(
            "INSERT INTO messages (id, tenant_id, thread_id, author_kind, author_id, content, session_id, sources) "
            "VALUES (:id, :t, :th, 'agent', :a, :c, :s, :src)",
            src=J(named) if named else None,
            id=uuid5(sess["id"], str(model_seq)),
            t=self.tenant_id,
            th=sess["thread_id"],
            a=agent["id"],
            c=text,
            s=sess["id"],
        )
        await tx.run("UPDATE threads SET updated_at = now() WHERE id = :th", th=sess["thread_id"])
        ref = await tx.value(
            "SELECT external_ref FROM threads WHERE id = :th AND channel = 'slack'", th=sess["thread_id"]
        )
        if ref:
            await tx.run(
                "INSERT INTO outbox (tenant_id, topic, payload) VALUES (:t, 'slack.send', jsonb_build_object('to', CAST(:to AS text), 'text', CAST(:x AS text)))",
                t=self.tenant_id,
                to=ref,
                x=text,
            )
        return "thread"
