"""The guard's HTTP service. Three groups of routes:

/internal/*   for the worker only, with a shared token. The load balancer never forwards these.
/guard/*      for people, straight from the console, with the approvals sign-in.
/guard/pay/*, /guard/webhooks/*   for customers and for Razorpay: no sign-in, checked in other ways.
"""

from __future__ import annotations

import hmac
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, SecretStr, field_validator

from app import limits
from app.db import Db, Row, Tx, audit, make_engine
from app.domain import Person
from app.guard import desk, drills, google, people
from app.guard.connectors import CATALOG
from app.guard.money import PaymentProblem, currency_of, fmt, to_minor
from app.guard.oauth import OAuthError
from app.guard.razorpay import require_test_key
from app.guard.service import Answer, CallIn, Guard, Refused, StepUp
from app.guard.slack import SlackError
from app.models.router import ModelRouter
from app.models.types import Models
from app.records import RecordProblem
from app.safety.netguard import BlockedDestination, check_url, host_of
from app.settings import Settings, get_settings
from app.tools import ALL, BY_NAME
from app.web import auth, context
from app.web.http import caller_address, problem, setup
from app.web.logging import configure_logging
from app.web.ratelimit import Limiter, Policy, connect_cache
from app.web.telemetry import configure_tracing

log = logging.getLogger(__name__)


# ------------------------------------------------------------------ who is asking
class Asker(Person):
    fresh: bool  # signed in within the last few minutes
    approver: bool


def guard_of(request: Request) -> Guard:
    return request.app.state.guard


G = Annotated[Guard, Depends(guard_of)]


async def worker_only(request: Request, g: G) -> None:
    token = g.st.internal_token.get_secret_value() if g.st.internal_token else ""
    if not token or not hmac.compare_digest(request.headers.get("x-internal-token", "").encode(), token.encode()):
        raise HTTPException(401, "not allowed")


async def login(request: Request) -> auth.Login:
    who = await auth.verify(request.app.state.verifier, auth.bearer(request))
    await request.app.state.limiter.check(
        Policy("member", request.app.state.guard.st.rate_limit_member_per_minute), f"g:{who.subject}"
    )
    return who


async def asker(request: Request, g: G, who: Annotated[auth.Login, Depends(login)]) -> Asker:
    wanted = request.headers.get("x-workspace")
    async with g.db.system() as tx:
        rows = await tx.all(
            "SELECT m.id, m.tenant_id, m.role, EXISTS (SELECT 1 FROM approvers a WHERE a.member_id = m.id) AS approver "
            "FROM members m WHERE m.subject = :s AND m.status = 'active' ORDER BY m.created_at",
            s=who.subject,
        )
        row = next((r for r in rows if wanted in (None, "", str(r["tenant_id"]))), None)
        if not row:
            raise HTTPException(403, "you do not belong to this workspace")
        now = await tx.value("SELECT extract(epoch FROM now())::bigint")
    context.tenant_id.set(str(row["tenant_id"]))
    context.member_id.set(str(row["id"]))
    return Asker(
        tenant_id=row["tenant_id"],
        member_id=row["id"],
        role=row["role"],
        approver=row["approver"],
        fresh=now - who.auth_time <= g.st.step_up_max_age_s,
    )


async def fresh(who: Annotated[Asker, Depends(asker)]) -> Asker:
    """Changes to money, people or rules need a recent sign-in, not just an open tab."""
    if not who.fresh:
        raise StepUp()
    return who


async def fresh_admin(who: Annotated[Asker, Depends(fresh)]) -> Asker:
    if not who.at_least("admin"):
        raise HTTPException(403, "only an admin can do this")
    return who


async def fresh_approver(who: Annotated[Asker, Depends(fresh)]) -> Asker:
    if not who.approver:
        raise HTTPException(403, "only someone who can approve payments can do this")
    return who


async def visitor(request: Request, g: G) -> None:
    """Public routes are limited by address."""
    await request.app.state.limiter.check(
        Policy("public", g.st.rate_limit_public_per_minute), caller_address(request, g.st.trusted_proxy_hops)
    )


Who = Annotated[Asker, Depends(asker)]
Fresh = Annotated[Asker, Depends(fresh)]
Admin = Annotated[Asker, Depends(fresh_admin)]
Approver = Annotated[Asker, Depends(fresh_approver)]

internal = APIRouter(prefix="/internal", dependencies=[Depends(worker_only)])


async def newcomer(request: Request, g: G) -> None:
    """An office opens two hundred invitations at nine, from one address. The code is too long to guess, so this only stops floods."""
    await request.app.state.limiter.check(
        Policy("newcomer", 600, 600), caller_address(request, g.st.trusted_proxy_hops)
    )


public = APIRouter(prefix="/guard", dependencies=[Depends(visitor)])
arriving = APIRouter(prefix="/guard", dependencies=[Depends(newcomer)])
router = APIRouter(prefix="/guard")


async def _found(row: Row | None, what: str) -> Row:
    if not row:
        raise HTTPException(404, f"there is no such {what}")
    return row


async def _agent_exists(tx: Tx, agent_id: UUID | None) -> None:
    """A foreign key alone would accept another workspace's agent: Postgres checks those past row-level security."""
    if agent_id:
        await _found(await tx.one("SELECT 1 AS x FROM agents WHERE id = :a", a=agent_id), "agent")


# ------------------------------------------------------------------ for the worker
class SessionIn(BaseModel):
    tenant_id: UUID
    session_id: UUID


class SlackOut(BaseModel):
    tenant_id: UUID
    to: str
    text: str


@internal.post("/tools")
async def tools(b: SessionIn, g: G) -> list[dict[str, Any]]:
    return [t.model_dump() for t in await g.tools(b.tenant_id, b.session_id)]


@internal.post("/decide")
async def decide(b: CallIn, g: G) -> dict[str, Any]:
    return await g.decide(b)


@internal.post("/execute")
async def execute(b: CallIn, g: G) -> dict[str, Any]:
    return await g.execute(b)


@internal.post("/slack")
async def slack_out(b: SlackOut, g: G) -> dict[str, bool]:
    try:
        await g.send_slack(b.tenant_id, b.to, b.text)
    except SlackError as e:
        raise HTTPException(502, str(e)) from None
    return {"ok": True}


@internal.post("/upkeep")
async def upkeep(g: G) -> dict[str, int]:
    return {"expired": await g.expire(), "settled": await g.payments.settle()}


# ------------------------------------------------------------------ joining
class JoinIn(BaseModel):
    code: str = Field(max_length=200)
    timezone: str = Field("UTC", max_length=60)  # from the browser


@router.post("/join")
async def join(b: JoinIn, g: G, who: Annotated[auth.Login, Depends(login)]) -> dict[str, Any]:
    async with g.db.system() as tx:
        m = await people.join(tx, b.code, who.subject, b.timezone)
    return {"tenant_id": m["tenant_id"], "member_id": m["id"], "role": m["role"]}


@router.get("/me")
async def me(who: Who) -> dict[str, Any]:
    return {**who.model_dump(), "step_up_needed": not who.fresh}


# ------------------------------------------------------------------ approvals and consent
APPROVAL = (
    "SELECT a.id, a.kind, a.agent_id, g.name AS agent, a.requested_by, m.display_name AS requested_by_name, a.tool_name, a.args, "
    "a.digest, a.risk, a.destination, a.summary, a.reason, a.warning, a.reviewer, a.sources, a.amount_minor, a.currency, a.scopes_offered, "
    "a.status, a.decided_scope, a.note, d.display_name AS decided_by_name, a.decided_at, a.expires_at, a.created_at, a.session_id, "
    "a.for_manager, a.for_manager AND a.status = 'waiting' AND EXISTS (SELECT 1 FROM deciders(a.requested_by) w WHERE w.member_id = :m) AS mine_to_decide, "
    "CASE WHEN a.for_manager AND a.status = 'waiting' THEN (SELECT string_agg(p.display_name, ' or ' ORDER BY p.display_name) "
    "FROM deciders(a.requested_by) w JOIN members p ON p.id = w.member_id) END AS waits_for "
    "FROM approvals a JOIN agents g ON g.id = a.agent_id JOIN members m ON m.id = a.requested_by LEFT JOIN members d ON d.id = a.decided_by "
)


@router.get("/approvals")
async def approvals(g: G, who: Who, status: Literal["waiting", "answered"] = "waiting") -> list[Row]:
    """What this person asked for or may decide. What an agent wants to do for somebody else is private, also from admins:
    it can hold a line of their mail. The exceptions are the company's money, and what was put to a manager."""
    async with g.db.tenant(who.tenant_id) as tx:
        rows = await tx.all(
            APPROVAL
            + (
                "WHERE a.status = 'waiting' AND NOT call_closed(a.session_id, a.call_id) "
                if status == "waiting"
                else "WHERE a.status <> 'waiting' "
            )
            + "AND (a.requested_by = :m OR (a.kind = 'payment' AND :pays) OR (a.for_manager AND (a.decided_by = :m "
            "OR (a.status = 'waiting' AND EXISTS (SELECT 1 FROM deciders(a.requested_by) w WHERE w.member_id = :m))))) "
            "ORDER BY a.created_at DESC LIMIT 100",
            m=who.member_id,
            pays=who.approver or who.at_least("admin"),
        )
        fakes = await drills.cards(tx, who, status == "waiting")  # see guard/drills.py
    rows = sorted([*rows, *fakes], key=lambda r: r["created_at"], reverse=True)
    for r in rows:
        mine = r["requested_by"] == who.member_id
        decides = r.pop("mine_to_decide", False)
        r["you_can_allow"] = who.approver if r["kind"] == "payment" else decides if r.get("for_manager") else mine
        if not mine:
            r["session_id"] = None  # the work itself is theirs alone
        r["amount"] = fmt(r["amount_minor"], r["currency"]) if r["amount_minor"] else None
    return rows


@router.post("/approvals/{approval_id}")
async def answer(approval_id: UUID, b: Answer, g: G, who: Who) -> dict[str, Any]:
    return await g.answer(who, approval_id, b, who.fresh)


@router.get("/grants")
async def grants(g: G, who: Who) -> list[Row]:
    async with g.db.tenant(who.tenant_id) as tx:
        return await tx.all(
            "SELECT r.id, r.tool_name, r.destination, r.scope, r.expires_at, r.created_at, a.name AS agent FROM grants r "
            "JOIN agents a ON a.id = r.agent_id WHERE r.member_id = :m AND r.revoked_at IS NULL "
            "AND (r.expires_at IS NULL OR r.expires_at > now()) ORDER BY r.created_at DESC",
            m=who.member_id,
        )


@router.delete("/grants/{grant_id}")
async def revoke(grant_id: UUID, g: G, who: Who) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        await _found(
            await tx.one(
                "UPDATE grants SET revoked_at = now() WHERE id = :id AND (member_id = :m OR :admin) RETURNING id",
                id=grant_id,
                m=who.member_id,
                admin=who.at_least("admin"),
            ),
            "consent",
        )
        await audit(tx, who.tenant_id, who.member_id, "grant.revoked", grant_id)
    return {"ok": True}


# ------------------------------------------------------------------ leave
class LeaveAnswer(BaseModel):
    decision: Literal["approve", "refuse"]
    note: str | None = Field(None, max_length=500)


class LeaveDays(BaseModel):
    days: int = Field(ge=0, le=366)


@router.get("/leave")
async def leave_waiting(g: G, who: Who) -> list[Row]:
    """What this person decides about today, as a manager, a stand-in or an admin."""
    async with g.db.tenant(who.tenant_id) as tx:
        return await desk.leave_to_decide(tx, who.member_id)


@router.post("/leave/{leave_id}")
async def decide_leave(leave_id: UUID, b: LeaveAnswer, g: G, who: Who) -> dict[str, str]:
    async with g.db.tenant(who.tenant_id) as tx:
        try:
            r = await desk.decide_leave(tx, who, leave_id, b.decision == "approve", b.note)
        except RecordProblem as e:
            raise HTTPException(e.status, str(e)) from None
        # Whose it was stands in the row. Why they are away does not belong into a history that every admin reads.
        await audit(tx, who.tenant_id, who.member_id, f"leave.{r['state']}", leave_id)
    return {"state": r["state"]}


@router.put("/leave-days")
async def leave_days(b: LeaveDays, g: G, who: Admin) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        await tx.run("UPDATE tenants SET leave_days = :d WHERE id = :t", d=b.days, t=who.tenant_id)
        await audit(tx, who.tenant_id, who.member_id, "leave_days.set", None, days=b.days)
    return {"ok": True}


# ------------------------------------------------------------------ rules
class RuleIn(BaseModel):
    scope: Literal["admin", "member"] = "member"
    locked: bool = False
    agent_id: UUID | None = None
    tool_pattern: str = Field("*", min_length=1, max_length=100)
    risk: Literal["read", "write", "external", "config", "destructive", "spend"] | None = None
    effect: Literal["allow", "ask", "deny"]
    by_manager: bool = False  # the person's manager answers, not the person
    note: str | None = Field(None, max_length=300)


@router.get("/rules")
async def rules(g: G, who: Who) -> list[Row]:
    async with g.db.tenant(who.tenant_id) as tx:
        return await tx.all(
            "SELECT r.*, a.name AS agent FROM policy_rules r LEFT JOIN agents a ON a.id = r.agent_id "
            "WHERE r.scope = 'admin' OR r.member_id = :m ORDER BY r.scope, r.created_at",
            m=who.member_id,
        )


@router.post("/rules", status_code=201)
async def add_rule(b: RuleIn, g: G, who: Fresh) -> Row:
    if b.scope == "admin" and not who.at_least("admin"):
        raise HTTPException(403, "only an admin can set workspace rules")
    if b.scope == "member" and b.locked:
        raise HTTPException(422, "only workspace rules can be locked")
    if b.by_manager:
        if b.scope != "admin" or b.effect != "ask":
            raise HTTPException(422, "a rule that asks the manager has to be for everyone")
        b.locked = True  # or people could loosen it for themselves
    async with g.db.tenant(who.tenant_id) as tx:
        await _agent_exists(tx, b.agent_id)
        row = await tx.one(
            "INSERT INTO policy_rules (tenant_id, scope, locked, member_id, agent_id, tool_pattern, risk, effect, note, created_by, by_manager) "
            "VALUES (:t, :s, :l, :m, :a, :p, :r, :e, :n, :by, :bm) RETURNING *",
            t=who.tenant_id,
            s=b.scope,
            l=b.locked,
            m=who.member_id if b.scope == "member" else None,
            a=b.agent_id,
            p=b.tool_pattern,
            r=b.risk,
            e=b.effect,
            n=b.note,
            by=who.member_id,
            bm=b.by_manager,
        )
        assert row
        await audit(tx, who.tenant_id, who.member_id, "rule.added", row["id"], **b.model_dump(mode="json"))
    return row


@router.delete("/rules/{rule_id}")
async def delete_rule(rule_id: UUID, g: G, who: Fresh) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        await _found(
            await tx.one(
                "DELETE FROM policy_rules WHERE id = :id AND ((scope = 'admin' AND :admin) OR member_id = :m) RETURNING id",
                id=rule_id,
                admin=who.at_least("admin"),
                m=who.member_id,
            ),
            "rule",
        )
        await audit(tx, who.tenant_id, who.member_id, "rule.deleted", rule_id)
    return {"ok": True}


class HostsIn(BaseModel):
    hosts: list[Annotated[str, Field(pattern=r"^[a-z0-9.-]{3,200}$")]] = Field(max_length=100)


@router.put("/trusted-hosts")
async def trusted_hosts(b: HostsIn, g: G, who: Admin) -> dict[str, bool]:
    """Sites an agent may open without asking, even after it has read private data."""
    async with g.db.tenant(who.tenant_id) as tx:
        await tx.run("UPDATE tenants SET trusted_hosts = :h WHERE id = :t", h=b.hosts, t=who.tenant_id)
        await audit(tx, who.tenant_id, who.member_id, "trusted_hosts.set", None, hosts=b.hosts)
    return {"ok": True}


# ------------------------------------------------------------------ people
class MemberIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=100)
    email: str | None = Field(None, max_length=200)
    role: Literal["viewer", "member", "admin", "owner"] = "member"
    approver: bool = False


class MemberPatch(BaseModel):
    """Only what is given is changed. null takes a team or an amount away."""

    role: Literal["viewer", "member", "admin", "owner"] | None = None
    approver: bool | None = None
    team_id: UUID | None = None
    ai_usd_a_day: float | None = Field(None, ge=0.01, le=10_000)


class ListIn(BaseModel):
    text: str = Field(min_length=1, max_length=40_000)
    only_check: bool = False


class TeamIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    manager_id: UUID | None = None
    stand_in_id: UUID | None = None


class AwayIn(BaseModel):
    until: datetime | None = None


class AllowanceIn(BaseModel):
    ai_usd_a_day: float | None = Field(None, ge=0.01, le=10_000)


class LookIn(BaseModel):
    code: str = Field(max_length=200)


@arriving.post("/invitations/look")
async def look_at_invitation(b: LookIn, g: G) -> dict[str, str]:
    """Who an open invitation is for. The code in it is the secret: whoever has it may see this, and may join."""
    async with g.db.system() as tx:
        return await people.look(tx, b.code)


@arriving.post("/invitations/spend")
async def spend_password_link(b: LookIn, g: G) -> dict[str, bool]:
    """A password link is used up when the new password is saved. The code in it is the secret."""
    async with g.db.system() as tx:
        await people.password_chosen(tx, b.code)
    return {"ok": True}


@router.post("/members/{member_id}/password-link", status_code=201)
async def password_link(member_id: UUID, g: G, who: Admin) -> dict[str, str]:
    async with (
        g.db.system() as tx
    ):  # a password opens every workspace of that sign-in, so this looks at all of them
        elsewhere = await tx.value(
            "SELECT 1 FROM members m JOIN members o ON o.subject = m.subject AND o.id <> m.id AND o.status = 'active' "
            "WHERE m.id = :m AND m.tenant_id = :t",
            m=member_id,
            t=who.tenant_id,
        )
    if elsewhere:
        raise HTTPException(
            409,
            "this sign-in also belongs to another workspace, so only whoever runs the server can reset it",
        )
    async with g.db.tenant(who.tenant_id) as tx:
        code = await people.password_link(tx, who, member_id)
    return {"link": f"{g.st.console_url.rstrip('/')}/join#{code}"}


@router.post("/members/list", status_code=201)
async def add_many(b: ListIn, g: G, who: Admin) -> dict[str, Any]:
    """A whole list of people at once, as pasted from a spreadsheet. All of them or, if one line is wrong, nobody."""
    async with g.db.tenant(who.tenant_id) as tx:
        rows = await people.read_list(tx, who, b.text)
        wrong = [r for r in rows if r["problem"]]
        if not b.only_check and not wrong:
            for r in rows:
                if not r["here"]:
                    code = await people.add_from_list(tx, who, r)
                    r["join_link"] = f"{g.st.console_url.rstrip('/')}/join#{code}"
    return {
        "people": rows,
        "wrong": len(wrong),
        "added": 0 if b.only_check or wrong else len([r for r in rows if not r["here"]]),
    }


@router.post("/teams", status_code=201)
async def add_team(b: TeamIn, g: G, who: Admin) -> dict[str, UUID]:
    async with g.db.tenant(who.tenant_id) as tx:
        return {"id": await people.save_team(tx, who, None, b.name, b.manager_id, b.stand_in_id)}


@router.put("/teams/{team_id}")
async def change_team(team_id: UUID, b: TeamIn, g: G, who: Admin) -> dict[str, UUID]:
    async with g.db.tenant(who.tenant_id) as tx:
        return {"id": await people.save_team(tx, who, team_id, b.name, b.manager_id, b.stand_in_id)}


@router.delete("/teams/{team_id}")
async def delete_team(team_id: UUID, g: G, who: Admin) -> dict[str, bool]:
    """Its people stay; an admin answers for them until they are in another team."""
    async with g.db.tenant(who.tenant_id) as tx:
        await _found(await tx.one("DELETE FROM teams WHERE id = :i RETURNING id", i=team_id), "team")
        await audit(tx, who.tenant_id, who.member_id, "team.deleted", team_id)
    return {"ok": True}


@router.put("/me/away")
async def away(b: AwayIn, g: G, who: Who) -> dict[str, bool]:
    """Until then, what waits for this person as a manager goes to the stand-in, or to an admin."""
    async with g.db.tenant(who.tenant_id) as tx:
        await tx.run("UPDATE members SET away_until = :u WHERE id = :m", u=b.until, m=who.member_id)
        await audit(tx, who.tenant_id, who.member_id, "member.away", who.member_id, until=str(b.until or ""))
    return {"ok": True}


@router.put("/allowance")
async def allowance(b: AllowanceIn, g: G, who: Admin) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        await tx.run(
            "UPDATE tenants SET person_ai_usd_a_day = CAST(:u AS numeric) WHERE id = :t",
            u=b.ai_usd_a_day,
            t=who.tenant_id,
        )
        await audit(tx, who.tenant_id, who.member_id, "allowance.set", None, ai_usd_a_day=b.ai_usd_a_day)
    return {"ok": True}


@router.post("/members", status_code=201)
async def add_member(b: MemberIn, g: G, who: Admin) -> dict[str, Any]:
    async with g.db.tenant(who.tenant_id) as tx:
        m, code = await people.add_member(tx, who, b.display_name, b.email, b.role, b.approver)
    return {
        "id": m["id"],
        "join_link": f"{g.st.console_url.rstrip('/')}/join#{code}",
    }  # after '#': never sent to a server or its logs


@router.post("/members/{member_id}/invite", status_code=201)
async def reinvite(member_id: UUID, g: G, who: Admin) -> dict[str, str]:
    async with g.db.tenant(who.tenant_id) as tx:
        m = await _found(
            await tx.one(
                "SELECT * FROM members WHERE id = :m AND status = 'active' AND subject IS NULL", m=member_id
            ),
            "open invitation",
        )
        people._may_give(who, m["role"])
        code = await people.invite(tx, who.tenant_id, member_id, False, who.member_id)
    return {"join_link": f"{g.st.console_url.rstrip('/')}/join#{code}"}


@router.patch("/members/{member_id}")
async def change_member(member_id: UUID, b: MemberPatch, g: G, who: Fresh) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        if b.role:
            await people.change_member(tx, who, member_id, b.role, remove=False)
        if b.approver is not None:
            await people.set_approver(tx, who, member_id, b.approver)
        if given := b.model_fields_set & {"team_id", "ai_usd_a_day"}:
            await people.place(tx, who, member_id, {k: getattr(b, k) for k in given})
    return {"ok": True}


@router.delete("/members/{member_id}")
async def remove_member(member_id: UUID, g: G, who: Admin) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        await people.change_member(tx, who, member_id, None, remove=True)
        await _wake_sessions(tx, "requested_by = :m", m=member_id)  # a worker sees that they left, and stops
    return {"ok": True}


# ------------------------------------------------------------------ connected apps
class InstallIn(BaseModel):
    connector_key: str = Field(pattern=r"^[a-z0-9_-]{2,30}$")
    label: str = Field(min_length=1, max_length=60)
    kind: Literal["personal", "workspace"] = "personal"
    mcp_url: str = Field(max_length=500)
    auth_kind: Literal["oauth", "token", "none"]
    token: SecretStr | None = None


class AgentConnectorIn(BaseModel):
    mode: Literal["personal", "workspace"] = "personal"
    install_id: UUID | None = None
    tool_allowlist: list[str] = Field(default_factory=list, max_length=200)


INSTALL = "SELECT id, connector_key, label, kind, owner_member_id, mcp_url, auth_kind, status, created_at FROM connector_installs "


@router.get("/connectors")
async def connectors(g: G, who: Who) -> dict[str, Any]:
    async with g.db.tenant(who.tenant_id) as tx:
        installs = await tx.all(
            INSTALL + "WHERE kind = 'workspace' OR owner_member_id = :m ORDER BY label", m=who.member_id
        )
        links = await tx.all("SELECT * FROM agent_connectors ORDER BY connector_key")
    google_ready = bool(g.st.google_client_id and g.st.google_client_secret)
    catalog = [x | {"ready": google_ready or not google.of(x["mcp_url"])} for x in CATALOG]
    return {"catalog": catalog, "installs": installs, "agent_connectors": links}


@router.post("/connectors", status_code=201)
async def add_connector(b: InstallIn, g: G, who: Fresh) -> dict[str, Any]:
    if b.kind == "workspace" and not who.at_least("admin"):
        raise HTTPException(403, "only an admin can connect a workspace account")
    if b.auth_kind == "token" and not b.token:
        raise HTTPException(422, "a token is needed")
    check_url(b.mcp_url, allow_private=g.st.allow_private_destinations)
    async with g.db.tenant(who.tenant_id) as tx:
        row = await tx.one(
            "INSERT INTO connector_installs (tenant_id, connector_key, label, kind, owner_member_id, mcp_url, auth_kind, status) "
            "VALUES (:t, :k, :l, :kind, :m, :u, :a, :s) ON CONFLICT DO NOTHING RETURNING *",
            t=who.tenant_id,
            k=b.connector_key,
            l=b.label,
            kind=b.kind,
            m=who.member_id if b.kind == "personal" else None,
            u=b.mcp_url,
            a=b.auth_kind,
            s="pending" if b.auth_kind == "oauth" else "active",
        )
        if not row:
            raise HTTPException(409, "that name is already taken")
        if b.token and b.auth_kind == "token":
            await g.vault.put(
                tx, who.tenant_id, "connector", row["id"], "access_token", b.token.get_secret_value()
            )
        await audit(
            tx, who.tenant_id, who.member_id, "connector.added", row["id"], connector=b.connector_key, kind=b.kind
        )
        url = await g.oauth.start(tx, row, who.member_id) if b.auth_kind == "oauth" else None
    return {"id": row["id"], "status": row["status"], "sign_in_url": url}


async def _own_install(tx: Tx, install_id: UUID, who: Asker) -> Row:
    return await _found(
        await tx.one(
            "SELECT * FROM connector_installs WHERE id = :i AND (owner_member_id = :m OR (kind = 'workspace' AND :admin))",
            i=install_id,
            m=who.member_id,
            admin=who.at_least("admin"),
        ),
        "connection",
    )


@router.post("/connectors/{install_id}/sign-in")
async def connector_sign_in(install_id: UUID, g: G, who: Fresh) -> dict[str, str]:
    async with g.db.tenant(who.tenant_id) as tx:
        return {"sign_in_url": await g.oauth.start(tx, await _own_install(tx, install_id, who), who.member_id)}


@router.delete("/connectors/{install_id}")
async def delete_connector(install_id: UUID, g: G, who: Fresh) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        await _own_install(tx, install_id, who)
        await g.vault.delete(tx, who.tenant_id, "connector", install_id)
        await tx.run("DELETE FROM connector_installs WHERE id = :i", i=install_id)
        await audit(tx, who.tenant_id, who.member_id, "connector.deleted", install_id)
    return {"ok": True}


async def _manages(tx: Tx, agent_id: UUID, who: Asker) -> None:
    await _agent_exists(tx, agent_id)
    ok = who.at_least("admin") or await tx.value(
        "SELECT 1 FROM agents a LEFT JOIN agent_access x ON x.agent_id = a.id AND x.member_id = :m WHERE a.id = :a "
        "AND (a.owner_member_id = :m OR x.role = 'manager')",
        a=agent_id,
        m=who.member_id,
    )
    if not ok:
        raise HTTPException(403, "only the agent's owner, a manager or an admin can do this")


@router.put("/agents/{agent_id}/connectors/{key}")
async def link_connector(agent_id: UUID, key: str, b: AgentConnectorIn, g: G, who: Fresh) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        await _manages(tx, agent_id, who)
        if b.mode == "workspace":
            if not who.at_least("admin"):
                raise HTTPException(403, "only an admin can give an agent the workspace account")
            await _found(
                await tx.one(
                    "SELECT 1 AS x FROM connector_installs WHERE id = :i AND kind = 'workspace' AND connector_key = :k",
                    i=b.install_id,
                    k=key,
                ),
                "workspace connection",
            )
        await tx.run(
            "INSERT INTO agent_connectors (tenant_id, agent_id, connector_key, mode, install_id, tool_allowlist) VALUES (:t, :a, :k, :m, :i, :l) "
            "ON CONFLICT (agent_id, connector_key) DO UPDATE SET mode = EXCLUDED.mode, install_id = EXCLUDED.install_id, "
            "tool_allowlist = EXCLUDED.tool_allowlist",
            t=who.tenant_id,
            a=agent_id,
            k=key,
            m=b.mode,
            i=b.install_id if b.mode == "workspace" else None,
            l=b.tool_allowlist,
        )
        await audit(tx, who.tenant_id, who.member_id, "agent.connector_set", agent_id, connector=key, mode=b.mode)
    return {"ok": True}


@router.delete("/agents/{agent_id}/connectors/{key}")
async def unlink_connector(agent_id: UUID, key: str, g: G, who: Fresh) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        await _manages(tx, agent_id, who)
        gone = await tx.one(
            "DELETE FROM agent_connectors WHERE agent_id = :a AND connector_key = :k RETURNING agent_id",
            a=agent_id,
            k=key,
        )
        await _found(gone, "connected app on this agent")
        await audit(tx, who.tenant_id, who.member_id, "agent.connector_removed", agent_id, connector=key)
    return {"ok": True}


# ------------------------------------------------------------------ what one agent may do at most
ToolName = Annotated[str, Field(pattern=r"^[A-Za-z0-9_*-]{1,64}$")]


class LimitsIn(BaseModel):
    """Nothing given means no limit of its own; an empty list means none at all."""

    tools: list[ToolName] | None = Field(None, max_length=100)
    sites: list[Annotated[str, Field(max_length=300)]] | None = Field(None, max_length=50)
    ai_usd_a_day: float | None = Field(None, ge=0.01, le=10_000)
    steps: int | None = Field(None, ge=1, le=100)
    asks: list[ToolName] | None = Field(None, max_length=50)  # a person says yes every time

    @field_validator("tools", "asks")
    @classmethod
    def _real(cls, v: list[str] | None) -> list[str] | None:
        for name in v or []:
            if name not in BY_NAME and "*" not in name and not name.startswith("mcp_"):
                raise ValueError(f"there is no tool called '{name}'")
        return None if v is None else list(dict.fromkeys(v))

    @field_validator("sites")
    @classmethod
    def _hosts(cls, v: list[str] | None) -> list[str] | None:
        """People paste whole addresses; what counts is the site."""
        out = []
        for s in filter(None, (x.strip() for x in v or [])):
            host = host_of(s if "://" in s else f"https://{s.removeprefix('*.')}") or ""
            if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host):
                raise ValueError(f"'{s[:60]}' is not a web site; write it like example.com")
            out.append(host.removeprefix("www."))
        return None if v is None else list(dict.fromkeys(out))


@router.get("/limits")
async def all_limits(g: G, who: Who) -> dict[str, Any]:
    """Every agent this person can see, with all that limits it, on one page."""
    async with g.db.tenant(who.tenant_id) as tx:
        agents = await tx.all(
            "SELECT a.id, a.name, a.status, l.tools, l.sites, l.ai_usd_a_day::float AS ai_usd_a_day, l.steps, l.asks, l.updated_at, "
            "m.display_name AS set_by, (SELECT coalesce(sum(u.cost_usd), 0)::float FROM usage_events u WHERE u.agent_id = a.id "
            "AND u.created_at >= (SELECT period_start('day', a.tenant_id))) AS ai_usd_today, "
            "(SELECT coalesce(array_agg(c.connector_key ORDER BY c.connector_key), '{}') FROM agent_connectors c WHERE c.agent_id = a.id) AS apps, "
            "(SELECT count(*) FROM policy_rules r WHERE r.agent_id = a.id AND r.scope = 'admin') AS rules "
            "FROM agents a LEFT JOIN agent_limits l ON l.agent_id = a.id LEFT JOIN members m ON m.id = l.set_by "
            "WHERE a.status <> 'archived' AND (:admin OR a.visibility = 'workspace' OR a.owner_member_id = :m "
            "OR EXISTS (SELECT 1 FROM agent_access x WHERE x.agent_id = a.id AND x.member_id = :m)) ORDER BY a.name",
            m=who.member_id,
            admin=who.at_least("admin"),
        )
        money = (
            await tx.all(
                "SELECT agent_id, currency, per_payment_minor, daily_minor, monthly_minor FROM payment_limits ORDER BY currency"
            )
            if who.approver or who.at_least("admin")
            else None
        )
        cap = await tx.value("SELECT daily_cost_limit_usd::float FROM tenants WHERE id = :t", t=who.tenant_id)
    return {
        "agents": agents,
        "money": money,  # None: this person may not see payments
        "tools": [
            {"name": t.name, "risk": t.risk.value, "records": t.source == "records"}
            for t in ALL
            if t.source not in ("practice", "search") and t.name not in limits.ALWAYS
        ],
        "workspace": {
            "ai_usd_a_day": g.st.daily_cost_limit_usd if cap is None else cap,
            "steps": g.st.run_max_steps,
        },
        "you_can_change": who.at_least("admin"),
    }


@router.put("/agents/{agent_id}/limits")
async def set_agent_limits(agent_id: UUID, b: LimitsIn, g: G, who: Admin) -> dict[str, bool]:
    """Counts from the agent's next step, also in work that runs already."""
    async with g.db.tenant(who.tenant_id) as tx:
        await _agent_exists(tx, agent_id)
        if b == LimitsIn():
            await tx.run("DELETE FROM agent_limits WHERE agent_id = :a", a=agent_id)
        else:
            await tx.run(
                "INSERT INTO agent_limits (agent_id, tenant_id, tools, sites, ai_usd_a_day, steps, asks, set_by) "
                "VALUES (:a, :t, :tools, :sites, CAST(:usd AS numeric), :steps, :asks, :m) ON CONFLICT (agent_id) DO UPDATE SET "
                "tools = EXCLUDED.tools, sites = EXCLUDED.sites, ai_usd_a_day = EXCLUDED.ai_usd_a_day, steps = EXCLUDED.steps, asks = EXCLUDED.asks, "
                "set_by = EXCLUDED.set_by, updated_at = now()",
                a=agent_id,
                t=who.tenant_id,
                tools=b.tools,
                sites=b.sites,
                usd=b.ai_usd_a_day,
                steps=b.steps,
                asks=b.asks or None,
                m=who.member_id,
            )
        await audit(tx, who.tenant_id, who.member_id, "agent.limits_set", agent_id, **b.model_dump(mode="json"))
    return {"ok": True}


class StatusIn(BaseModel):
    status: Literal["active", "paused", "archived"]


@router.put("/agents/{agent_id}/status")
async def agent_status(agent_id: UUID, b: StatusIn, g: G, who: Who) -> dict[str, bool]:
    """Pause, resume or archive. It is here, not in the api, so that an agent the monitor paused can only
    be resumed by a person."""
    async with g.db.tenant(who.tenant_id) as tx:
        await _manages(tx, agent_id, who)
        await tx.run(
            "UPDATE agents SET status = :s, paused_reason = :r, updated_at = now() WHERE id = :a AND status <> 'archived'",
            s=b.status,
            r="Paused by a person" if b.status == "paused" else None,
            a=agent_id,
        )
        if b.status == "active":
            await _wake_sessions(tx, "agent_id = :a", a=agent_id)
        await audit(tx, who.tenant_id, who.member_id, f"agent.{b.status}", agent_id)
    return {"ok": True}


async def _wake_sessions(tx: Tx, where: str, **params: Any) -> None:
    await tx.run(
        "INSERT INTO outbox (tenant_id, topic, payload) SELECT tenant_id, 'session.wake', jsonb_build_object('session_id', id) "
        f"FROM sessions WHERE {where} AND status IN ('running', 'waiting') AND updated_at > now() - interval '7 days'",
        **params,
    )


class WorkspaceStatusIn(BaseModel):
    status: Literal["active", "stopped"]


@router.put("/workspace/status")
async def workspace_status(b: WorkspaceStatusIn, g: G, who: Who) -> dict[str, bool]:
    """The stop button: every agent in the workspace stops at its next step."""
    if not who.at_least("admin"):
        raise HTTPException(403, "only an admin can do this")
    if b.status == "active" and not who.fresh:
        raise StepUp()
    async with g.db.tenant(who.tenant_id) as tx:
        await tx.run("UPDATE tenants SET status = :s WHERE id = :t", s=b.status, t=who.tenant_id)
        if b.status == "active":
            await _wake_sessions(tx, "tenant_id = :t", t=who.tenant_id)
        await audit(tx, who.tenant_id, who.member_id, f"workspace.{b.status}")
    return {"ok": True}


class OAuthFinish(BaseModel):
    state: str = Field(max_length=200)
    code: str = Field(max_length=4000)


@router.post("/connectors/finish")
async def connector_finish(b: OAuthFinish, g: G, who: Who) -> dict[str, UUID]:
    async with g.db.tenant(who.tenant_id) as tx:
        return {"id": await g.oauth.finish(tx, b.state, b.code, who.member_id)}


# ------------------------------------------------------------------ Slack
class SlackLinkIn(BaseModel):
    team_id: str = Field(pattern=r"^T[A-Z0-9]{5,20}$")
    bot_token: SecretStr
    default_agent_id: UUID


@router.get("/slack")
async def slack_link(g: G, who: Who) -> Row | None:
    async with g.db.tenant(who.tenant_id) as tx:
        return await tx.one("SELECT id, team_id, default_agent_id FROM slack_links")


@router.put("/slack")
async def set_slack(b: SlackLinkIn, g: G, who: Admin) -> dict[str, bool]:
    async with g.db.system() as tx:
        if await tx.value(
            "SELECT 1 FROM slack_links WHERE team_id = :e AND tenant_id <> :t", e=b.team_id, t=who.tenant_id
        ):
            raise HTTPException(409, "that Slack workspace is connected somewhere else")
    async with g.db.tenant(who.tenant_id) as tx:
        await _found(
            await tx.one(
                "SELECT 1 AS x FROM agents WHERE id = :a AND visibility = 'workspace'", a=b.default_agent_id
            ),
            "shared agent",
        )
        await tx.run("DELETE FROM slack_links WHERE team_id <> :e", e=b.team_id)
        link = await tx.value(
            "INSERT INTO slack_links (tenant_id, team_id, default_agent_id) VALUES (:t, :e, :a) ON CONFLICT (team_id) "
            "DO UPDATE SET default_agent_id = EXCLUDED.default_agent_id RETURNING id",
            t=who.tenant_id,
            e=b.team_id,
            a=b.default_agent_id,
        )
        await g.vault.put(tx, who.tenant_id, "slack", link, "bot_token", b.bot_token.get_secret_value())
        await audit(tx, who.tenant_id, who.member_id, "slack.connected", b.team_id)
    return {"ok": True}


# ------------------------------------------------------------------ payments
class AccountIn(BaseModel):
    kind: Literal["razorpayx", "razorpay", "simulated"]
    label: str = Field(min_length=1, max_length=60)
    key_id: str = Field("", max_length=60)
    key_secret: SecretStr | None = None
    webhook_secret: SecretStr | None = None
    account_number: str = Field("", max_length=30)


class PayeeIn(BaseModel):
    account_id: UUID
    name: str = Field(min_length=1, max_length=100)
    fund_account_id: str = Field(pattern=r"^[A-Za-z0-9_]{3,60}$")
    mode: Literal["UPI", "IMPS", "NEFT", "RTGS"] = "IMPS"


class LimitIn(BaseModel):
    agent_id: UUID | None = None
    currency: str = Field("INR", pattern="^[A-Z]{3}$")
    per_payment: float = Field(gt=0)
    daily: float = Field(gt=0)
    monthly: float = Field(gt=0)


class RequestIn(BaseModel):
    customer: str = Field(min_length=1, max_length=120)
    amount: float = Field(gt=0)
    currency: str = Field("INR", pattern="^[A-Z]{3}$")
    description: str = Field(min_length=1, max_length=250)


class RefundIn(BaseModel):
    refund_id: UUID  # made by the page, so pressing the button twice refunds once
    amount: float | None = Field(None, gt=0)
    reason: str = Field(min_length=1, max_length=250)


class OutcomeIn(BaseModel):
    paid: bool


def _payouts_visible(who: Asker) -> Asker:
    if not (who.approver or who.at_least("admin")):
        raise HTTPException(403, "only approvers and admins can see payments")
    return who


@router.get("/payments")
async def payments(g: G, who: Who) -> dict[str, Any]:
    _payouts_visible(who)
    async with g.db.tenant(who.tenant_id) as tx:
        return {
            "accounts": await tx.all(
                "SELECT id, kind, label, key_id, account_number, status FROM payment_accounts ORDER BY created_at"
            ),
            "payees": await tx.all(
                "SELECT p.id, p.account_id, p.name, p.fund_account_id, p.mode, a.label AS account, a.status AS account_status "
                "FROM payees p JOIN payment_accounts a ON a.id = p.account_id WHERE p.removed_at IS NULL ORDER BY p.name"
            ),
            "limits": await tx.all(
                "SELECT l.*, a.name AS agent FROM payment_limits l LEFT JOIN agents a ON a.id = l.agent_id ORDER BY l.agent_id NULLS FIRST"
            ),
            "payouts": await tx.all(
                "SELECT p.id, p.amount_minor, p.currency, p.purpose, p.status, p.external_id, p.error, p.created_at, "
                "e.name AS payee, a.name AS agent, m.display_name AS approved_by FROM payouts p JOIN payees e ON e.id = p.payee_id "
                "LEFT JOIN agents a ON a.id = p.agent_id JOIN approvals v ON v.id = p.approval_id "
                "LEFT JOIN members m ON m.id = v.decided_by ORDER BY p.created_at DESC LIMIT 100"
            ),
            "requests": [
                {**r, "pay_link": g.payments.pay_link(r.pop("token"))}
                for r in await tx.all(
                    "SELECT id, token, customer_name, description, amount_minor, currency, status, payment_id, paid_via, paid_at, created_at, "
                    "(SELECT coalesce(json_agg(json_build_object('amount_minor', f.amount_minor, 'status', f.status, 'reason', f.reason, "
                    "'error', f.error, 'at', f.created_at) ORDER BY f.created_at), '[]') FROM refunds f WHERE f.request_id = payment_requests.id) AS refunds "
                    "FROM payment_requests ORDER BY created_at DESC LIMIT 100"
                )
            ],
        }


@router.post("/payments/accounts", status_code=201)
async def add_account(b: AccountIn, g: G, who: Approver) -> dict[str, Any]:
    if b.kind == "simulated":
        if g.st.is_prod:
            raise HTTPException(422, "simulated accounts are for local use")
    else:
        if not b.key_secret:
            raise HTTPException(422, "the key secret is needed")
        if b.kind == "razorpayx" and not b.account_number:
            raise HTTPException(422, "RazorpayX needs the account number payouts are made from")
        try:
            require_test_key(b.key_id)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
    async with g.db.tenant(who.tenant_id) as tx:
        aid = await tx.value(
            "INSERT INTO payment_accounts (tenant_id, kind, label, key_id, account_number) VALUES (:t, :k, :l, :i, :n) "
            "ON CONFLICT (tenant_id, label) DO NOTHING RETURNING id",
            t=who.tenant_id,
            k=b.kind,
            l=b.label,
            i=b.key_id or None,
            n=b.account_number or None,
        )
        if not aid:
            raise HTTPException(409, "that name is already taken")
        for name, secret in (("key_secret", b.key_secret), ("webhook_secret", b.webhook_secret)):
            if secret and b.kind != "simulated":
                await g.vault.put(tx, who.tenant_id, "payment_account", aid, name, secret.get_secret_value())
        await audit(tx, who.tenant_id, who.member_id, "payment_account.added", aid, kind=b.kind)
    return {"id": aid, "webhook_url": f"{g.st.guard_public_url.rstrip('/')}/guard/webhooks/razorpay/{aid}"}


@router.post("/payments/accounts/{account_id}/disable")
async def disable_account(account_id: UUID, g: G, who: Approver) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        await _found(
            await tx.one(
                "UPDATE payment_accounts SET status = 'disabled' WHERE id = :a RETURNING id", a=account_id
            ),
            "account",
        )
        await audit(tx, who.tenant_id, who.member_id, "payment_account.disabled", account_id)
    return {"ok": True}


@router.post("/payments/accounts/{account_id}/enable")
async def enable_account(account_id: UUID, g: G, who: Approver) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        await _found(
            await tx.one("UPDATE payment_accounts SET status = 'active' WHERE id = :a RETURNING id", a=account_id),
            "account",
        )
        await audit(tx, who.tenant_id, who.member_id, "payment_account.enabled", account_id)
    return {"ok": True}


@router.delete("/payments/payees/{payee_id}")
async def remove_payee(payee_id: UUID, g: G, who: Approver) -> dict[str, bool]:
    """Nothing can be paid to it any more, also not a payment that waits for an answer. The history stays."""
    async with g.db.tenant(who.tenant_id) as tx:
        await tx.run("SELECT pg_advisory_xact_lock(hashtext('payouts'), hashtext(:t))", t=str(who.tenant_id))
        name = await tx.value(
            "UPDATE payees SET removed_at = now() WHERE id = :p AND removed_at IS NULL RETURNING name", p=payee_id
        )
        await _found(name, "payee")
        await audit(tx, who.tenant_id, who.member_id, "payee.removed", payee_id, name=name)
    return {"ok": True}


@router.post("/payments/payees", status_code=201)
async def add_payee(b: PayeeIn, g: G, who: Approver) -> dict[str, Any]:
    async with g.db.tenant(who.tenant_id) as tx:
        await _found(
            await tx.one(
                "SELECT 1 AS x FROM payment_accounts WHERE id = :a AND kind IN ('razorpayx', 'simulated') AND status = 'active'",
                a=b.account_id,
            ),
            "payout account",
        )
        pid = await tx.value(
            "INSERT INTO payees (tenant_id, account_id, name, fund_account_id, mode, created_by) VALUES (:t, :a, :n, :f, :m, :by) "
            "ON CONFLICT DO NOTHING RETURNING id",
            t=who.tenant_id,
            a=b.account_id,
            n=b.name.strip(),
            f=b.fund_account_id,
            m=b.mode,
            by=who.member_id,
        )
        if not pid:
            raise HTTPException(409, "there is already a payee with that name")
        await audit(tx, who.tenant_id, who.member_id, "payee.added", pid, name=b.name)
    return {"id": pid}


@router.put("/payments/limits")
async def set_limit(b: LimitIn, g: G, who: Approver) -> dict[str, bool]:
    currency_of({"currency": b.currency})
    per, day, month = to_minor(b.per_payment), to_minor(b.daily), to_minor(b.monthly)
    if not per <= day <= month:
        raise HTTPException(422, "the limits must grow: per payment, then daily, then monthly")
    async with g.db.tenant(who.tenant_id) as tx:
        await _agent_exists(tx, b.agent_id)
        await tx.run(
            "INSERT INTO payment_limits (tenant_id, agent_id, currency, per_payment_minor, daily_minor, monthly_minor) VALUES (:t, :a, :c, :p, :d, :m) "
            "ON CONFLICT (tenant_id, agent_id, currency) DO UPDATE SET per_payment_minor = EXCLUDED.per_payment_minor, "
            "daily_minor = EXCLUDED.daily_minor, monthly_minor = EXCLUDED.monthly_minor",
            t=who.tenant_id,
            a=b.agent_id,
            c=b.currency,
            p=per,
            d=day,
            m=month,
        )
        await audit(
            tx,
            who.tenant_id,
            who.member_id,
            "payment_limit.set",
            b.agent_id,
            **b.model_dump(mode="json", exclude={"agent_id"}),
        )
    return {"ok": True}


@router.delete("/payments/limits/{limit_id}")
async def remove_limit(limit_id: UUID, g: G, who: Approver) -> dict[str, bool]:
    """Without the workspace's own limit nothing can be paid, so removing one never lets more through than it says:
    an agent then has the workspace's limit."""
    async with g.db.tenant(who.tenant_id) as tx:
        gone = await tx.one(
            "DELETE FROM payment_limits WHERE id = :l RETURNING agent_id, currency, per_payment_minor, daily_minor, monthly_minor",
            l=limit_id,
        )
        await _found(gone, "limit")
        assert gone
        await audit(
            tx,
            who.tenant_id,
            who.member_id,
            "payment_limit.removed",
            gone.pop("agent_id"),
            **gone,
        )
    return {"ok": True}


@router.post("/payments/payouts/{payout_id}/outcome")
async def payout_outcome(payout_id: UUID, b: OutcomeIn, g: G, who: Approver) -> dict[str, str]:
    async with g.db.tenant(who.tenant_id) as tx:
        return {"status": (await g.payments.record_outcome(tx, payout_id, b.paid, who.member_id))["status"]}


class DrillsIn(BaseModel):
    on: bool


@router.get("/drills")
async def drill_score(g: G, who: Who) -> dict[str, Any]:
    _payouts_visible(who)
    async with g.db.tenant(who.tenant_id) as tx:
        return await drills.score(tx)


@router.put("/drills")
async def switch_drills(b: DrillsIn, g: G, who: Approver) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        await tx.run("UPDATE tenants SET drills_on = :on WHERE id = :t", on=b.on, t=who.tenant_id)
        await audit(tx, who.tenant_id, who.member_id, "drills.on" if b.on else "drills.off")
    return {"on": b.on}


@router.post("/drills/send", status_code=201)
async def send_drill(g: G, who: Approver) -> dict[str, bool]:
    """One now, for whoever pressed the button."""
    async with g.db.tenant(who.tenant_id) as tx:
        await drills.send(tx, who.tenant_id, who.member_id, g.st.approval_ttl_s)
    return {"ok": True}


@router.post("/payments/requests", status_code=201)
async def add_request(b: RequestIn, g: G, who: Who) -> dict[str, Any]:
    if not who.at_least("member"):
        raise HTTPException(403, "viewers cannot do this")
    async with g.db.tenant(who.tenant_id) as tx:
        r = await g.payments.create_request(tx, who.tenant_id, who.member_id, b.model_dump())
        await audit(
            tx,
            who.tenant_id,
            who.member_id,
            "payment_request.created",
            r["id"],
            amount_minor=r["amount_minor"],
            currency=r["currency"],
        )
    return {"id": r["id"], "pay_link": g.payments.pay_link(r["token"])}


@router.post("/payments/requests/{request_id}/refund", status_code=201)
async def refund(request_id: UUID, b: RefundIn, g: G, who: Approver) -> dict[str, Any]:
    """An approver gives money back. Their own fresh sign-in is the approval."""
    row = await g.payments.refunds.make(
        who.tenant_id, b.refund_id, str(request_id), b.amount, b.reason, who.member_id
    )
    return {k: row[k] for k in ("id", "status", "amount_minor", "error")}


@router.post("/payments/requests/{request_id}/cancel")
async def cancel_request(request_id: UUID, g: G, who: Who) -> dict[str, bool]:
    async with g.db.tenant(who.tenant_id) as tx:
        await _found(
            await tx.one(
                "UPDATE payment_requests SET status = 'cancelled', updated_at = now() WHERE id = :r AND status = 'open' "
                "AND (created_by = :m OR :admin) RETURNING id",
                r=request_id,
                m=who.member_id,
                admin=who.at_least("admin"),
            ),
            "open request",
        )
        await audit(tx, who.tenant_id, who.member_id, "payment_request.cancelled", request_id)
    return {"ok": True}


# ------------------------------------------------------------------ customers and Razorpay
class ConfirmIn(BaseModel):
    razorpay_payment_id: str = Field(max_length=60)
    razorpay_signature: str = Field(max_length=128)


@public.get("/pay/{token}")
async def pay_view(token: str, g: G) -> dict[str, Any]:
    return await g.payments.public_view(token)


@public.post("/pay/{token}/start")
async def pay_start(token: str, g: G) -> dict[str, Any]:
    return await g.payments.start_checkout(token)


@public.post("/pay/{token}/confirm")
async def pay_confirm(token: str, b: ConfirmIn, g: G) -> dict[str, str]:
    return {"status": await g.payments.confirm(token, b.razorpay_payment_id, b.razorpay_signature)}


@public.post("/pay/{token}/simulate")
async def pay_simulate(token: str, g: G) -> dict[str, str]:
    return {"status": await g.payments.simulate(token)}


@router.post("/webhooks/razorpay/{account_id}")
async def razorpay_webhook(account_id: UUID, request: Request, g: G) -> dict[str, str]:
    # Not limited by address: Razorpay sends bursts, and an unsigned request is refused cheaply.
    return {
        "result": await g.payments.webhook(
            account_id,
            await request.body(),
            request.headers.get("x-razorpay-signature", ""),
            request.headers.get("x-razorpay-event-id", ""),
        )
    }


# ------------------------------------------------------------------ putting it together
def create_app(
    st: Settings,
    *,
    models: Models | None = None,
    verifier: auth.TokenVerifier | None = None,
    guard: Guard | None = None,
    redis: Any = None,
) -> FastAPI:
    st.check("guard")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await app.state.guard.db.close()

    app = FastAPI(
        title=f"{st.app_name} guard",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None if st.is_public else "/guard/openapi.json",
    )
    app.state.guard = guard or Guard(st, Db(make_engine(st)), models or ModelRouter(st))
    app.state.verifier = verifier or auth.TokenVerifier(
        st.oidc_issuer, st.oidc_approvals_client_id, st.oidc_jwks_url
    )
    app.state.limiter = Limiter(redis if redis is not None else connect_cache(st.cache_url))
    setup(app)

    @app.exception_handler(Refused)
    async def _refused(request: Request, e: Refused) -> JSONResponse:
        return problem(e.status, str(e), step_up=isinstance(e, StepUp))

    @app.exception_handler(PaymentProblem)
    async def _payment(request: Request, e: PaymentProblem) -> JSONResponse:
        return problem(e.status, str(e))

    @app.exception_handler(BlockedDestination)
    async def _blocked(request: Request, e: BlockedDestination) -> JSONResponse:
        return problem(422, str(e))

    @app.exception_handler(OAuthError)
    async def _oauth(request: Request, e: OAuthError) -> JSONResponse:
        return problem(e.status, str(e))

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(g: G) -> dict[str, str]:
        async with g.db.system() as tx:
            await tx.value("SELECT 1")
        return {"status": "ok"}

    for r in (internal, public, arriving, router):
        app.include_router(r)
    return app


def main() -> FastAPI:
    st = get_settings()
    configure_logging("guard", st.log_level)
    configure_tracing(st, "guard")
    return create_app(st)
