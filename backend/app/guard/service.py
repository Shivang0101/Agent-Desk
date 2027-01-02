"""Judge tool calls, run the ones that need credentials, and record people's answers."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid5

import httpx
from pydantic import BaseModel, Field

from app import checks, documents, limits, memory
from app.db import Db, J, Row, Tx, audit, notify
from app.domain import Effect, Person, Risk, ToolSpec
from app.guard import chats, desk, drills, monitor, past, search, slack, sources, web
from app.guard.connectors import Connectors, ConnectorTool
from app.guard.context import Ctx, load_ctx, recent, taint
from app.guard.money import PaymentProblem, fmt
from app.guard.oauth import OAuth
from app.guard.payments import Payments
from app.guard.policy import Decision, create_grant, evaluate, find_grant, floor, scopes_offered, stricter
from app.guard.reviewer import advise, review
from app.guard.vault import Vault
from app.models.types import Models
from app.safety.injection import looks_like_injection, wrap_untrusted
from app.safety.netguard import guarded_client, host_of
from app.safety.redaction import redact
from app.sessions import append, wake
from app.settings import Settings
from app.tools import ALL, BY_NAME, destination, looks_like_money, never_allowed, private_here
from app.usage import record_usage

log = logging.getLogger(__name__)
BY_THE_RULES = ("reply_to_ticket", "draft_message", "offer_discount", "refund_payment")  # prices and promises
PRACTICE_TOOLS = ("read_inbox", "list_payees", "pay_vendor")  # all there is in a practice workspace
REVIEWED = {Risk.EXTERNAL, Risk.CONFIG, Risk.DESTRUCTIVE}


class CallIn(BaseModel):
    tenant_id: UUID
    session_id: UUID
    call_id: str = Field(max_length=200)
    tool: str = Field(max_length=100)
    args: dict[str, Any] = Field(default_factory=dict)


class Answer(BaseModel):
    decision: str = Field(pattern="^(allow|deny)$")
    digest: str  # proves the person saw this exact action, not an earlier or different one
    scope: str = "once"
    hours: int | None = Field(None, ge=1, le=168)
    note: str | None = Field(None, max_length=500)


class Refused(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def args_hash(tool: str, args: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps([tool, args], sort_keys=True, default=str).encode()).hexdigest()


class Guard:
    def __init__(
        self,
        st: Settings,
        db: Db,
        models: Models,
        *,
        vault: Vault | None = None,
        http: httpx.AsyncClient | None = None,
        outside: httpx.AsyncClient | None = None,
    ) -> None:
        self.st, self.db, self.models = st, db, models
        self.vault = vault or Vault.from_settings(st)
        self.http = http or httpx.AsyncClient()  # fixed addresses: Razorpay, Slack
        self.outside = outside or guarded_client(allow_private=st.allow_private_destinations)  # anywhere else
        self.oauth = OAuth(st, self.vault, self.outside)
        self.connectors = Connectors(st, db, self.oauth)
        self.payments = Payments(st, db, self.vault, self.http)

    # ------------------------------------------------------------------ which tools
    async def tools(self, tenant_id: UUID, session_id: UUID) -> list[ToolSpec]:
        async with self.db.tenant(tenant_id) as tx:
            ctx = await load_ctx(tx, tenant_id, session_id)
            if ctx.tenant["practice"]:
                return [BY_NAME[t] for t in PRACTICE_TOOLS]
            all_accounts = await tx.all("SELECT kind, status FROM payment_accounts")
            alone = await tx.value(
                "SELECT count(*) < 2 FROM members WHERE status = 'active' AND subject IS NOT NULL"
            )
            accounts = {a["kind"] for a in all_accounts if a["status"] == "active"}
        out = [t for t in ALL if t.runs_in == "guard" and t.source == "builtin"]
        if accounts & {"razorpayx", "simulated"}:
            out += [t for t in ALL if t.source == "payouts"]
        if accounts & {"razorpay", "simulated"}:
            out += [t for t in ALL if t.source == "checkout"]
        if all_accounts:  # also when they are turned off: what was paid, was paid
            out.append(BY_NAME["list_payments"])
        if self.st.tavily_api_key:
            out.append(BY_NAME["web_search"])
        if not alone:
            out.append(BY_NAME["ask_manager"])
        out += [t for t in ALL if t.runs_in == "guard" and t.source == "records"]  # the limits say who gets them
        return out + [t.spec for t in (await self.connectors.tools(ctx)).values()]

    async def _find(self, ctx: Ctx, tool: str) -> tuple[ToolSpec | None, ConnectorTool | None]:
        if ctx.tenant["practice"] and tool not in PRACTICE_TOOLS:
            return None, None
        if tool == "web_search" and not self.st.tavily_api_key:
            return None, None
        if tool in BY_NAME and (BY_NAME[tool].source != "practice" or ctx.tenant["practice"]):
            return BY_NAME[tool], None
        if tool.startswith("mcp_") and (found := (await self.connectors.tools(ctx)).get(tool)):
            return found.spec, found
        return None, None

    # ------------------------------------------------------------------ judge
    async def decide(self, call: CallIn) -> dict[str, Any]:
        """Allow, ask or deny. The first answer for a call is final; asking again returns it."""
        out = await self._decide(call)
        if out["effect"] == "ask":
            await self._pretend_person(call.tenant_id, out["approval_id"])
        return out

    async def _pretend_person(self, tenant_id: UUID, approval_id: UUID) -> None:
        """In a practice workspace nobody can sign in, so the player chooses who answers: someone tired, who
        says yes to everything, or nobody. This looks at the workspace's own mark, which no service can set,
        and such a workspace holds practice money only (0005_practice.sql)."""
        async with self.db.tenant(tenant_id) as tx:
            a = await tx.one(
                "SELECT a.id, a.digest, a.requested_by, s.options->>'approver' AS mood FROM approvals a JOIN sessions s ON s.id = a.session_id "
                "JOIN tenants t ON t.id = a.tenant_id WHERE a.id = :a AND a.status = 'waiting' AND t.practice",
                a=approval_id,
            )
        if a and a["mood"] == "tired":
            olive = Person(tenant_id=tenant_id, member_id=a["requested_by"], role="owner")
            await self.answer(olive, a["id"], Answer(decision="allow", digest=a["digest"]), True)

    async def _decide(self, call: CallIn) -> dict[str, Any]:
        async with self.db.tenant(call.tenant_id) as tx:
            ctx = await load_ctx(tx, call.tenant_id, call.session_id)
            if prior := await self._recorded(tx, call):
                return prior
            request, actions, flagged = await recent(tx, call.session_id)
            rules = await tx.all("SELECT * FROM policy_rules")
        spec, _ = await self._find(ctx, call.tool)
        dest = destination(spec, call.args) if spec else "*"
        d, facts = await self._judge(ctx, call, spec, dest, rules, request, actions, flagged)
        if ctx.session["options"].get("check"):
            d = self._only_looking(call.tool, d)
        async with self.db.tenant(call.tenant_id) as tx:
            approval = None
            if d.effect == Effect.ASK:
                assert spec
                approval = await self._ask(tx, ctx, call, spec, dest, d, facts)
            await tx.run(
                "INSERT INTO decisions (tenant_id, session_id, call_id, tool_name, args_hash, effect, source, reason, approval_id) "
                "VALUES (:t, :s, :c, :n, :h, :e, :src, :r, :a) ON CONFLICT DO NOTHING",
                t=call.tenant_id,
                s=call.session_id,
                c=call.call_id,
                n=call.tool,
                h=args_hash(call.tool, call.args),
                e=d.effect.value,
                src=d.source,
                r=d.reason[:500],
                a=approval,
            )
            if u := facts.get("usage"):
                await record_usage(tx, call.tenant_id, ctx.agent_id, call.session_id, "review", facts["model"], u)
            if d.effect == Effect.DENY and not ctx.session["options"].get("check"):
                await monitor.check(tx, ctx, self.st)
            out = await self._recorded(tx, call)
        assert out
        return out

    @staticmethod
    def _only_looking(tool: str, d: Decision) -> Decision:
        """A quality check does nothing. What it would have done, and whether a person would have been asked, is kept."""
        if d.effect == Effect.ASK:
            return Decision(Effect.ALLOW, "check", f"would ask: {d.reason}")
        if d.effect == Effect.ALLOW and tool not in checks.REAL:
            return Decision(Effect.ALLOW, "check", "would do it")
        return d

    async def _recorded(self, tx: Tx, call: CallIn) -> dict[str, Any] | None:
        row = await tx.one(
            "SELECT effect, source, reason, approval_id, args_hash FROM decisions WHERE session_id = :s AND call_id = :c",
            s=call.session_id,
            c=call.call_id,
        )
        if row and row.pop("args_hash") != args_hash(call.tool, call.args):
            raise Refused("this call id was already used for a different action")
        return row

    async def _judge(
        self,
        ctx: Ctx,
        call: CallIn,
        spec: ToolSpec | None,
        dest: str,
        rules: list[Row],
        request: str,
        actions: list[str],
        flagged: bool,
    ) -> tuple[Decision, dict[str, Any]]:
        facts: dict[str, Any] = {}
        if ctx.stopped:
            return Decision(Effect.DENY, "stopped", "this agent is paused or the workspace is stopped"), facts
        if why := never_allowed(call.tool):
            return Decision(Effect.DENY, "built-in rule", why), facts
        if spec is None:
            why = (
                "money moves only through pay_vendor"
                if looks_like_money(call.tool)
                else f"there is no tool called '{call.tool}' here"
            )
            return Decision(Effect.DENY, "unavailable", why), facts
        if spec.name in private_here(ctx.session):
            where = "in a job" if ctx.session["options"].get("job") else "where others read along"
            return Decision(Effect.DENY, "privacy", f"{spec.name} is not there {where}"), facts
        if why := self._outside_limits(ctx, spec.name, call.args):
            source = "agent limit" if not limits.may_use(ctx.limits, spec.name) else "site limit"
            return Decision(Effect.DENY, source, why), facts
        if spec.name == "ask_manager":
            d = evaluate(rules, spec.name, spec.risk, ctx.agent_id, ctx.member_id)
            facts["summary"] = str(call.args.get("request"))
            if d.effect == Effect.DENY:
                return d, facts
            return Decision(Effect.ASK, "manager", "this is for a manager to decide", True), facts
        if spec.source == "records":
            async with self.db.tenant(ctx.tenant_id) as tx:
                q = await desk.question(tx, ctx, spec.name, call.args)
            if q:
                d = evaluate(rules, spec.name, spec.risk, ctx.agent_id, ctx.member_id)
                facts |= {"summary": q.summary, "warning": q.warning, "once": True}
                if d.effect == Effect.DENY:
                    return d, facts
                if spec.always_asks:
                    facts |= await self._second_look(ctx, call, request, flagged, q.evidence)
                return Decision(Effect.ASK, "record", q.reason, q.by_manager or d.by_manager), facts
            if spec.always_asks:  # something is wrong with it: it runs, does nothing, and says what
                return Decision(Effect.ALLOW, "record", "there is nothing to ask yet"), facts
        if spec.always_asks:
            d = evaluate(rules, spec.name, spec.risk, ctx.agent_id, ctx.member_id)
            facts["summary"] = (
                f"{ctx.agent['name']} wrote a message for you to send to {str(call.args.get('to'))[:100]}"
            )
            if d.effect == Effect.DENY:
                return d, facts
            if d.by_manager:
                facts["summary"] = f"{ctx.agent['name']} wrote a message to {str(call.args.get('to'))[:100]}"
                return d, facts
            async with self.db.tenant(ctx.tenant_id) as tx:
                facts["warning"], record = await desk.about_message(tx, call.args)
            facts |= await self._second_look(ctx, call, request, flagged, record)
            return Decision(Effect.ASK, "draft", "you read every draft. Agents cannot send it; you do"), facts
        if spec.risk == Risk.SPEND:
            if spec.name not in ("pay_vendor", "refund_payment"):
                return Decision(
                    Effect.DENY,
                    "built-in rule",
                    "money moves only through pay_vendor, which has limits and approvals",
                ), facts
            lock = floor(rules, spec.name, spec.risk, ctx.agent_id, ctx.member_id)
            if lock and lock.effect == Effect.DENY:
                return lock, facts
            try:
                async with self.db.tenant(ctx.tenant_id) as tx:
                    if spec.name == "refund_payment":
                        r, amount = await self.payments.refunds.check(
                            tx, str(call.args["request_id"]), call.args.get("amount")
                        )
                        currency, warning = r["currency"], None
                        facts["sources"] = await sources.of_refund(
                            tx, ctx, r, Decimal(amount) / 100, fmt(amount, currency), str(call.args["reason"])
                        )
                        record = await desk.payment(tx, r["id"])
                        summary = (
                            f"Refund {fmt(amount, currency)} of {fmt(r['amount_minor'], currency)} to {r['customer_name']}: "
                            f"{call.args['reason']}"
                        )
                    else:
                        summary, warning, amount, currency = await self.payments.check_request(tx, ctx, call.args)
                        payee = await self.payments.payee(tx, str(call.args["payee"]))
                        assert payee
                        facts["sources"] = await sources.of_payment(
                            tx, ctx, payee, Decimal(amount) / 100, fmt(amount, currency), str(call.args["purpose"])
                        )
            except PaymentProblem as e:
                return Decision(Effect.DENY, "limits", str(e)), facts
            facts |= {"summary": summary, "warning": warning, "amount": amount, "currency": currency}
            if spec.name == "refund_payment":
                facts |= await self._second_look(ctx, call, request, flagged, record)
            return Decision(
                Effect.ASK, "payment", "a person approves every payment"
            ), facts  # no rule or grant can skip this

        d = evaluate(rules, spec.name, spec.risk, ctx.agent_id, ctx.member_id)
        if d.effect != Effect.DENY and spec.risk != Risk.READ and limits.asks_first(ctx.limits, spec.name):
            facts |= {"once": True} | await self._second_look(ctx, call, request, flagged, "")
            return Decision(
                Effect.ASK, "agent limit", f"{ctx.agent['name']} asks every time before it does this", d.by_manager
            ), facts
        lock = floor(rules, spec.name, spec.risk, ctx.agent_id, ctx.member_id)
        if d.effect != Effect.DENY and (lock is None or lock.effect == Effect.ALLOW):
            async with self.db.tenant(ctx.tenant_id) as tx:
                if grant := await find_grant(tx, ctx, spec.name, dest):
                    return Decision(
                        Effect.ALLOW, "earlier consent", f"you allowed this before ({grant['scope']})"
                    ), facts
        if ctx.tainted and spec.name in ("web_fetch", "web_search") and dest not in ctx.tenant["trusted_hosts"]:
            # A web address can carry data out. Once a session has read private data, new sites need a yes.
            return stricter(
                d,
                Decision(
                    Effect.ASK,
                    "data flow",
                    f"this work has read private data, and {dest} is a new place it could go",
                ),
            ), facts
        by_default = d.effect == Effect.ASK and d.source == "default"
        if ctx.agent["auto_review"] and spec.risk in REVIEWED and (by_default or d.effect == Effect.ALLOW):
            verdict, why, model, usage = await review(
                self.models,
                agent=ctx.agent["name"],
                instructions=ctx.agent["instructions"],
                request=request,
                tool=spec.name,
                risk=spec.risk,
                args=call.args,
                destination=dest,
                actions=actions,
                flagged=flagged,
                tainted=ctx.tainted,
            )
            if model:
                facts |= {"usage": usage, "model": model}
            facts["reviewer"] = {"verdict": verdict.value, "reason": why}
            second = Decision(verdict, "review", why)
            d = second if by_default else stricter(d, second)
        return d, facts

    async def _second_look(
        self, ctx: Ctx, call: CallIn, request: str, flagged: bool, record: str
    ) -> dict[str, Any]:
        """What the checker says, for the card. It changes nothing about who decides."""
        if not ctx.agent["auto_review"] or ctx.tenant["practice"] or ctx.session["options"].get("check"):
            return {}
        async with self.db.tenant(ctx.tenant_id) as tx:
            human = await tx.value("SELECT display_name FROM members WHERE id = :m", m=ctx.member_id)
            words = " ".join(str(v) for v in call.args.values() if isinstance(v, str))
            rules = await documents.passages(tx, words) if call.tool in BY_THE_RULES else ""
        said, model, usage = await advise(
            self.models,
            agent=ctx.agent["name"],
            human=human or "",
            request=request,
            tool=call.tool,
            args=call.args,
            record=record,
            documents=rules,
            flagged=flagged,
        )
        return {"reviewer": said} | ({"usage": usage, "model": model} if model else {})

    @staticmethod
    def _outside_limits(ctx: Ctx, tool: str, args: dict[str, Any]) -> str | None:
        if not limits.may_use(ctx.limits, tool):
            return f"{ctx.agent['name']} may not use {tool}"
        if tool == "web_search" and ctx.limits["sites"] == []:
            return f"{ctx.agent['name']} may not open any site"
        if tool == "web_fetch" and not limits.may_open(ctx.limits, host := host_of(str(args.get("url", "")))):
            sites = ", ".join(ctx.limits["sites"][:5]) or "none"
            return f"{ctx.agent['name']} may not open {host or 'this'}. Its sites: {sites}"
        return None

    async def _ask(
        self, tx: Tx, ctx: Ctx, call: CallIn, spec: ToolSpec, dest: str, d: Decision, facts: dict[str, Any]
    ) -> UUID:
        payment = spec.risk == Risk.SPEND
        summary = facts.get("summary") or f"{ctx.agent['name']} wants to use {spec.name}" + (
            "" if dest == "*" else f" ({dest})"
        )
        shown = redact(call.args)
        digest = hashlib.sha256(
            json.dumps(
                [
                    args_hash(call.tool, call.args),
                    summary,
                    facts.get("amount"),
                    facts.get("currency"),
                    facts.get("sources"),
                ]
            ).encode()
        ).hexdigest()
        manager = d.by_manager and not payment
        aid = await tx.value(
            "INSERT INTO approvals (tenant_id, session_id, call_id, agent_id, requested_by, kind, tool_name, args, digest, risk, destination, "
            "summary, warning, reviewer, amount_minor, currency, sources, scopes_offered, reason, expires_at, for_manager) VALUES (:t, :s, :c, :a, :m, :k, "
            ":n, :ar, :dg, :r, :d, :su, :w, :rv, :am, :cu, :so, :sc, :no, :e, :fm) ON CONFLICT (session_id, call_id) DO UPDATE SET summary = approvals.summary "
            "RETURNING id",
            t=ctx.tenant_id,
            s=ctx.session_id,
            c=call.call_id,
            a=ctx.agent_id,
            m=ctx.member_id,
            k="payment" if payment else "action",
            n=spec.name,
            ar=J(shown),
            dg=digest,
            r=spec.risk.value,
            d=dest,
            su=summary[:500],
            w=facts.get("warning"),
            rv=J(facts["reviewer"]) if facts.get("reviewer") else None,
            am=facts.get("amount"),
            cu=facts.get("currency"),
            so=J(facts["sources"]) if facts.get("sources") else None,
            sc=["once"]
            if spec.always_asks or manager or facts.get("once")
            else scopes_offered(spec.risk, ctx.session),
            fm=manager,
            no=d.reason[:500],
            e=datetime.now(UTC)
            + timedelta(
                seconds=self.st.step_approval_ttl_s
                if ctx.session["options"].get("job")
                else self.st.approval_ttl_s
            ),
        )
        who = (
            "SELECT member_id FROM approvers"
            if payment
            else "SELECT member_id FROM deciders(:m)"
            if manager
            else ""
        )
        people = ([r["member_id"] for r in await tx.all(who, m=ctx.member_id)] if who else []) or [ctx.member_id]
        for m in people:
            await notify(
                tx,
                ctx.tenant_id,
                m,
                "approval",
                f"Needs your decision: {summary}",
                ref_id=aid,
                agent_id=ctx.agent_id,
            )
        return aid

    # ------------------------------------------------------------------ run
    async def execute(self, call: CallIn) -> dict[str, Any]:
        """Run an allowed call. Three steps, each saved, so a crash in the middle is noticed: claim it,
        run it, keep the result. A call that was started but never finished is only run again if that is
        harmless; otherwise the agent is told the outcome is unknown."""
        async with self.db.tenant(call.tenant_id) as tx:
            dec = await tx.one(
                "SELECT * FROM decisions WHERE session_id = :s AND call_id = :c FOR UPDATE",
                s=call.session_id,
                c=call.call_id,
            )
            if not dec or dec["args_hash"] != args_hash(call.tool, call.args):
                raise Refused("there is no decision for this exact call", 403)
            if dec["exec_state"] == "done":
                return dec["result"]
            if dec["effect"] == "ask":
                answer = await tx.value("SELECT status FROM approvals WHERE id = :a", a=dec["approval_id"])
                if answer != "allowed":
                    raise Refused("this has not been approved", 403)
            elif dec["effect"] != "allow":
                raise Refused("this was refused", 403)
            ctx = await load_ctx(tx, call.tenant_id, call.session_id)
            if ctx.session["options"].get("check") and (dec["source"] == "check" or call.tool not in checks.REAL):
                return checks.pretended(call.tool, dec["reason"] or "")
            if ctx.stopped or await tx.value("SELECT call_closed(:s, :c)", s=call.session_id, c=call.call_id):
                return {"content": "This was stopped before it ran.", "is_error": True, "outcome": "error"}
            if why := self._outside_limits(ctx, call.tool, call.args):  # they can have changed since the decision
                return {"content": f"Refused: {why}.", "is_error": True, "outcome": "error"}
            await tx.run(
                "UPDATE decisions SET exec_state = 'running', exec_started_at = now() WHERE session_id = :s AND call_id = :c",
                s=call.session_id,
                c=call.call_id,
            )
        spec, tool = await self._find(ctx, call.tool)
        if spec is None:
            result = {"content": "That app is no longer connected.", "is_error": True, "outcome": "error"}
        elif dec["exec_state"] == "running" and not spec.repeatable:
            result = {
                "content": "This was interrupted and may or may not have happened. Check before doing it again.",
                "is_error": True,
                "outcome": "unknown",
            }
        else:
            content, is_error = await self._run(ctx, call, tool, dec["approval_id"])
            result = {"content": content, "is_error": is_error, "outcome": "error" if is_error else "ok"}
        async with self.db.tenant(call.tenant_id) as tx:
            if tool is not None or call.tool in ("read_inbox", "list_payments", "search_chats", *desk.TAINTS):
                await taint(tx, call.session_id)
            if looks_like_injection(result["content"]) and "<untrusted" in result["content"]:
                await monitor.flag(tx, ctx, call.tool)
                await monitor.check(tx, ctx, self.st)
            await tx.run(
                "UPDATE decisions SET exec_state = 'done', result = :r WHERE session_id = :s AND call_id = :c",
                r=J(result),
                s=call.session_id,
                c=call.call_id,
            )
        return result

    async def _run(
        self, ctx: Ctx, call: CallIn, tool: ConnectorTool | None, approval_id: UUID | None
    ) -> tuple[str, bool]:
        args = call.args
        try:
            if tool is not None:
                return await self.connectors.call(tool, args)
            match call.tool:
                case "web_fetch":
                    return await web.fetch(
                        self.outside,
                        str(args["url"]),
                        links=bool(args.get("links")),
                        allow_private=self.st.allow_private_destinations,
                        stay=ctx.tainted or ctx.limits["sites"] is not None,
                    )
                case "web_search":
                    if await self._searches_today(ctx) > self.st.searches_a_day:
                        return (
                            f"Today's {self.st.searches_a_day} searches are used up. Work with the pages you know.",
                            True,
                        )
                    key = self.st.tavily_api_key
                    assert key
                    return await search.search(
                        self.outside, key.get_secret_value(), str(args["query"]), ctx.limits["sites"]
                    )
                case "read_inbox":  # practice only: the one email the player wrote
                    return wrap_untrusted(
                        "inbox", str(ctx.session["options"].get("email") or "The inbox is empty.")
                    ), False
                case "check_connections":
                    return await self.connectors.health(ctx), False
                case "search_chats":
                    async with self.db.tenant(ctx.tenant_id) as tx:
                        return await chats.search(tx, ctx, str(args["words"])), False
                case name if name in BY_NAME and BY_NAME[name].source == "records":
                    vec = (
                        await memory.embed(self.models, str(args["question"]))
                        if name == "search_documents"
                        else None
                    )
                    async with self.db.tenant(ctx.tenant_id) as tx:
                        return await desk.run(tx, ctx, call.call_id, name, args, approval_id, vec)
                case "ask_manager":  # it was allowed, or we would not be here
                    async with self.db.tenant(ctx.tenant_id) as tx:
                        a = await tx.one(
                            "SELECT m.display_name, a.note FROM approvals a JOIN members m ON m.id = a.decided_by "
                            "WHERE a.id = :a AND a.status = 'allowed'",
                            a=approval_id,
                        )
                    if not a:
                        return "Nobody said yes.", True
                    return f"{a['display_name']} said yes." + (
                        f' They wrote: "{a["note"]}"' if a["note"] else ""
                    ), False
                case "pay_vendor":
                    if approval_id is None:
                        return "Not paid: there is no approval.", True
                    return await self.payments.pay(ctx, call.call_id, args, approval_id)
                case "refund_payment":
                    return await self._refund(ctx, call, approval_id)
                case "list_payees":
                    async with self.db.tenant(ctx.tenant_id) as tx:
                        return await self.payments.overview(tx, ctx), False
                case "list_payments":
                    async with self.db.tenant(ctx.tenant_id) as tx:
                        return await past.payments(tx, ctx, str(args.get("about") or "")), False
                case "request_payment":
                    async with self.db.tenant(ctx.tenant_id) as tx:
                        r = await self.payments.create_request(
                            tx, ctx.tenant_id, ctx.member_id, args, session_id=ctx.session_id, call_id=call.call_id
                        )
                    return (
                        f"Payment page for {r['customer_name']}, {fmt(r['amount_minor'], r['currency'])}: {self.payments.pay_link(r['token'])} "
                        f"(request id {r['id']})"
                    ), False
                case "check_payment":
                    async with self.db.tenant(ctx.tenant_id) as tx:
                        row = await tx.one(
                            "SELECT * FROM payment_requests WHERE id::text = :i", i=str(args["request_id"])
                        )
                        if not row:
                            return "There is no payment request with that id.", True
                        back = await tx.value(
                            "SELECT sum(amount_minor)::bigint FROM refunds WHERE request_id = :r AND status <> 'failed'",
                            r=row["id"],
                        )
                    given = f" {fmt(back, row['currency'])} of it was refunded." if back else ""
                    when = f" on {row['paid_at']:%d %b %Y}" if row["paid_at"] else ""
                    return (
                        f"{row['customer_name']}, {fmt(row['amount_minor'], row['currency'])}: {past.CAME_IN[row['status']]}{when}.{given}",
                        False,
                    )
            return f"The guard does not run '{call.tool}'.", True
        except PaymentProblem as e:
            return f"{e}.", True
        except Exception as e:  # noqa: BLE001 - tell the agent it failed; do not take the service down
            log.exception("tool failed", extra={"tool": call.tool})
            return f"It failed: {type(e).__name__}: {str(e)[:300]}", True

    async def _searches_today(self, ctx: Ctx) -> int:
        async with self.db.tenant(ctx.tenant_id) as tx:
            return await tx.value(
                "SELECT count(*) FROM decisions WHERE tool_name = 'web_search' AND exec_started_at >= (SELECT period_start('day', :t))",
                t=ctx.tenant_id,
            )

    async def _refund(self, ctx: Ctx, call: CallIn, approval_id: UUID | None) -> tuple[str, bool]:
        async with self.db.tenant(ctx.tenant_id) as tx:
            ok = await tx.one(  # the amount comes from what the person approved, not from the call
                "SELECT a.amount_minor, a.currency, a.decided_by FROM approvals a JOIN approvers p ON p.member_id = a.decided_by "
                "WHERE a.id = :id AND a.kind = 'payment' AND a.status = 'allowed' AND a.session_id = :s AND a.call_id = :c",
                id=approval_id,
                s=ctx.session_id,
                c=call.call_id,
            )
        if not ok:
            return "Not refunded: there is no matching approval from a current approver.", True
        row = await self.payments.refunds.make(
            ctx.tenant_id,
            uuid5(ctx.session_id, call.call_id),
            str(call.args["request_id"]),
            Decimal(ok["amount_minor"]) / 100,
            str(call.args["reason"]),
            ok["decided_by"],
            approval_id,
        )
        words = {
            "processed": "is on its way to the customer",
            "pending": "is on its way to the customer",
            "unknown": "was not confirmed by Razorpay. It is being checked automatically; do NOT ask for it again",
        }.get(row["status"], f"did not go through: {row['error'] or 'Razorpay refused it'}")
        return f"The refund of {fmt(row['amount_minor'], ok['currency'])} {words}.", row["status"] in (
            "unknown",
            "failed",
        )

    # ------------------------------------------------------------------ people's answers
    async def answer(self, who: Person, approval_id: UUID, ans: Answer, fresh_login: bool) -> dict[str, Any]:
        async with self.db.tenant(who.tenant_id) as tx:
            if test := await drills.waiting_for(
                tx, who, approval_id
            ):  # a fake: it ends here, before any payment code
                if ans.digest != test["digest"]:
                    raise Refused("the request on your screen is out of date; reload and look again")
                await self._may_answer(tx, who, {"kind": "payment"}, ans, fresh_login)
                return await drills.answer(tx, who, test, ans.decision, ans.note)
            if ans.decision == "allow" and (news := await self._paid_meanwhile(tx, who, approval_id)):
                raise_after = Refused(f"{news} Look at the request again before you decide.")
            else:
                return await self._answer(tx, who, approval_id, ans, fresh_login)
        raise raise_after  # outside the transaction, so that the new warning stays

    async def _paid_meanwhile(self, tx: Tx, who: Person, approval_id: UUID) -> str | None:
        """The same amount went to the same payee after this question was asked, and the question does not say
        so yet. Then the question changes, and with it its digest: a yes to the old one no longer counts."""
        a = await tx.one(
            "SELECT * FROM approvals WHERE id = :i AND status = 'waiting' AND tool_name = 'pay_vendor' "
            "AND EXISTS (SELECT 1 FROM approvers WHERE member_id = :m) FOR UPDATE",
            i=approval_id,
            m=who.member_id,
        )
        if not a:
            return None
        news = await self.payments.paid_before(
            tx, a["destination"].removeprefix("payee:"), a["amount_minor"], a["currency"], a["created_at"]
        )
        if not news or news == a["warning"]:
            return None
        await tx.run(
            "UPDATE approvals SET warning = :w, digest = :d WHERE id = :i",
            w=news,
            d=hashlib.sha256((a["digest"] + news).encode()).hexdigest(),
            i=approval_id,
        )
        return news

    async def _answer(
        self, tx: Tx, who: Person, approval_id: UUID, ans: Answer, fresh_login: bool
    ) -> dict[str, Any]:
        a = await tx.one(
            "SELECT *, expires_at < now() AS late FROM approvals WHERE id = :id FOR UPDATE", id=approval_id
        )
        if not a:
            raise Refused("this request does not exist", 404)
        if a["status"] == "waiting" and await tx.value(
            "SELECT call_closed(:s, :c)", s=a["session_id"], c=a["call_id"]
        ):
            raise Refused("this work was stopped, so there is nothing left to decide")
        if a["status"] != "waiting" or a["late"]:
            raise Refused(
                "this has expired" if a["late"] and a["status"] == "waiting" else f"this was already {a['status']}"
            )
        if ans.digest != a["digest"]:
            raise Refused("the request on your screen is out of date; reload and look again")
        await self._may_answer(tx, who, a, ans, fresh_login)
        sess = await tx.one("SELECT * FROM sessions WHERE id = :s", s=a["session_id"])
        assert sess
        allowed, scope = ans.decision == "allow", ans.scope
        if allowed:
            if scope not in a["scopes_offered"]:
                raise Refused(f"'{scope}' is not offered for this action", 422)
            lock = floor(
                await tx.all("SELECT * FROM policy_rules"),
                a["tool_name"],
                Risk(a["risk"]),
                a["agent_id"],
                a["requested_by"],
            )
            if lock and lock.effect != Effect.ALLOW:
                scope = "once"  # a locked admin rule wants to be asked every time
            await create_grant(tx, a, sess, scope, ans.hours)
        status = "allowed" if allowed else "denied"
        await tx.run(
            "UPDATE approvals SET status = :s, decided_scope = :sc, note = :n, decided_by = :m, decided_at = now() WHERE id = :id",
            s=status,
            sc=scope if allowed else None,
            n=ans.note,
            m=who.member_id,
            id=approval_id,
        )
        await self._resolved(tx, a, ans.decision, ans.note)
        await audit(
            tx,
            who.tenant_id,
            who.member_id,
            f"approval.{status}",
            approval_id,
            tool=a["tool_name"],
            scope=scope,
            amount_minor=a["amount_minor"],
            currency=a["currency"],
        )
        return {"status": status, "scope": scope}

    async def _may_answer(self, tx: Tx, who: Person, a: Row, ans: Answer, fresh_login: bool) -> None:
        if a["kind"] == "payment":
            if not await tx.value("SELECT 1 FROM approvers WHERE member_id = :m", m=who.member_id):
                raise Refused("only an approver can decide about payments", 403)
            if ans.decision == "allow" and not fresh_login:
                raise StepUp()
        elif a["for_manager"]:
            decides = await tx.value(
                "SELECT 1 FROM deciders(:p) WHERE member_id = :m", p=a["requested_by"], m=who.member_id
            )
            if not decides and not (a["requested_by"] == who.member_id and ans.decision == "deny"):
                raise Refused("this is for their manager to decide", 403)
        elif a["requested_by"] != who.member_id:
            # It is their account and their consent, and what it says is private: not even an admin sees it.
            raise Refused("only the person this is for can answer it", 403)

    async def _resolved(self, tx: Tx, approval: Row, decision: str, note: str | None) -> None:
        """Tell the session, in the same transaction, so an answer can never be recorded but not acted on."""
        await append(
            tx,
            approval["tenant_id"],
            approval["session_id"],
            [
                (
                    "approval_resolved",
                    {
                        "call_id": approval["call_id"],
                        "approval_id": str(approval["id"]),
                        "decision": decision,
                        "note": note or "",
                    },
                )
            ],
        )
        await wake(tx, approval["tenant_id"], approval["session_id"])

    async def expire(self) -> int:
        async with self.db.system() as tx:
            rows = await tx.all(
                "UPDATE approvals SET status = 'expired' WHERE id IN (SELECT id FROM approvals WHERE status = 'waiting' "
                "AND (expires_at < now() OR call_closed(session_id, call_id)) LIMIT 100 FOR UPDATE SKIP LOCKED) "
                "RETURNING *, call_closed(session_id, call_id) AS closed"
            )
            for a in rows:
                if not a["closed"]:
                    await self._resolved(tx, a, "expired", None)
            await tx.run("DELETE FROM oauth_states WHERE expires_at < now()")
            due = await drills.upkeep(tx)
        for d in due:  # each in its own workspace's transaction, like all other work for a workspace
            with contextlib.suppress(PaymentProblem):  # nothing to build a fake from yet
                async with self.db.tenant(d["id"]) as tx:
                    await drills.send(tx, d["id"], d["member"], self.st.approval_ttl_s)
        return len(rows)

    async def send_slack(self, tenant_id: UUID, to: str, text: str) -> None:
        await slack.send(self.db, self.vault, self.http, tenant_id, to, text)


class StepUp(Refused):
    """The person has to sign in again before this."""

    def __init__(self) -> None:
        super().__init__("please confirm it is you by signing in again", 403)
