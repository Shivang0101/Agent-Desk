"""Quality checks of agents (app/checks.py): report a wrong answer, look after the checks, and decide about a held version."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints, model_validator
from starlette.background import BackgroundTask

from app import checks
from app.api.deps import VISIBLE, Tr, Who, agent_for, need
from app.db import J, Row, Tx, audit
from app.tools import BY_NAME

router = APIRouter(prefix="/v1/checks")
Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]


class CheckIn(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    right_answer: Text = ""
    must_say: list[Words] = Field(default_factory=list, max_length=10)
    must_not_say: list[Words] = Field(default_factory=list, max_length=10)
    must_use: str | None = Field(None, max_length=100)
    must_not_use: str | None = Field(None, max_length=100)
    wrong_answer: Text = ""

    @model_validator(mode="after")
    def _something_to_compare(self) -> CheckIn:
        for t in (self.must_use, self.must_not_use):
            if t and t not in BY_NAME:
                raise ValueError(f"there is no tool called {t}")
        if not (self.right_answer or self.must_say or self.must_not_say or self.must_use or self.must_not_use):
            raise ValueError("say what a right answer says, or words that must be in it")
        return self


class NewCheck(CheckIn):
    agent_id: UUID


class DraftDo(BaseModel):
    do: Literal["use", "drop", "again"]
    why: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""


class Again(BaseModel):
    again: Literal["never", "update", "day"]


def _news(request: Request, agent_id: UUID) -> BackgroundTask:
    return BackgroundTask(request.app.state.live.look, agent_id)


_LAST_RUN = (
    "SELECT r.id, r.state, r.why, r.agent_version, r.draft_id, r.created_at, r.finished_at, count(x.id) AS checks, "
    "count(x.id) FILTER (WHERE x.state = 'passed') AS passed, count(x.id) FILTER (WHERE x.state = 'failed') AS failed, "
    "count(x.id) FILTER (WHERE x.state = 'stopped') AS stopped, m.display_name AS started_by "
    "FROM check_runs r LEFT JOIN check_results x ON x.run_id = r.id LEFT JOIN members m ON m.id = r.started_by "
)


@router.get("")
async def overview(tx: Tr, who: Who) -> dict[str, Any]:
    """The agents that I look after with how their checks stand, and what I reported to others."""
    mine = [
        a
        for a in await tx.all(VISIBLE + "ORDER BY a.name", m=who.member_id, admin=who.at_least("admin"))
        if a["my_role"] != "collaborator"
    ]
    counts = {
        r["agent_id"]: r
        for r in await tx.all(
            "SELECT agent_id, count(*) FILTER (WHERE state = 'on') AS on, count(*) FILTER (WHERE state = 'proposed') AS proposed "
            "FROM checks GROUP BY agent_id"
        )
    }
    drafts = {
        d["agent_id"]: d["state"]
        for d in await tx.all("SELECT agent_id, state FROM agent_drafts WHERE state IN ('checking', 'held')")
    }
    out = []
    for a in mine:
        run = await tx.one(
            _LAST_RUN
            + "WHERE r.agent_id = :a AND r.why <> 'new check' GROUP BY r.id, m.display_name ORDER BY r.created_at DESC LIMIT 1",
            a=a["id"],
        )
        n = counts.get(a["id"], {})
        out.append(
            {
                "id": a["id"],
                "name": a["name"],
                "version": a["version"],
                "on": n.get("on", 0),
                "proposed": n.get("proposed", 0),
                "draft": drafts.get(a["id"]),
                "last": run,
            }
        )
    reported = await tx.all(
        "SELECT c.id, c.question, c.state, c.fixed_at, c.created_at, a.name AS agent FROM checks c JOIN agents a ON a.id = c.agent_id "
        "WHERE c.made_by = :m ORDER BY c.created_at DESC LIMIT 50",
        m=who.member_id,
    )
    again = await tx.value("SELECT again FROM check_settings")
    return {
        "agents": out,
        "reported": reported,
        "again": again or "never",
        "you_can_choose": who.at_least("admin"),
    }


@router.put("/again")
async def choose_again(b: Again, tx: Tr, who: Who) -> dict[str, bool]:
    need(who, "admin")
    await tx.run(
        "INSERT INTO check_settings (tenant_id, again) VALUES (:t, :a) ON CONFLICT (tenant_id) DO UPDATE SET again = EXCLUDED.again",
        t=who.tenant_id,
        a=b.again,
    )
    await audit(tx, who.tenant_id, who.member_id, "checks.again", None, again=b.again)
    return {"ok": True}


async def _room_for_more(tx: Tx, agent_id: UUID) -> None:
    n = await tx.value("SELECT count(*) FROM checks WHERE agent_id = :a AND state = 'on'", a=agent_id)
    if n >= checks.MOST_CHECKS:
        raise HTTPException(409, f"an agent has at most {checks.MOST_CHECKS} checks; turn one off first")


@router.post("", status_code=201)
async def report(b: NewCheck, request: Request, tx: Tr, who: Who) -> JSONResponse:
    """From whoever looks after the agent it counts at once. From others it is a proposal, which those people decide about."""
    need(who, "member")
    a = await agent_for(tx, who, b.agent_id)
    keeps = a["my_role"] != "collaborator"
    if keeps:
        await _room_for_more(tx, a["id"])
    elif (
        await tx.value("SELECT count(*) FROM checks WHERE made_by = :m AND state = 'proposed'", m=who.member_id)
        >= 50
    ):
        raise HTTPException(409, "50 of your reports wait already for the people who look after these agents")
    c = await tx.value(
        "INSERT INTO checks (tenant_id, agent_id, question, right_answer, must_say, must_not_say, must_use, must_not_use, wrong_answer, state, made_by) "
        "VALUES (:t, :a, :q, :r, :ms, :mn, :mu, :nu, :w, :s, :m) RETURNING id",
        t=who.tenant_id,
        a=a["id"],
        q=b.question,
        r=b.right_answer,
        ms=b.must_say,
        mn=b.must_not_say,
        mu=b.must_use,
        nu=b.must_not_use,
        w=b.wrong_answer,
        s="on" if keeps else "proposed",
        m=who.member_id,
    )
    if keeps:
        await _try(tx, who, a, c)
    await audit(tx, who.tenant_id, who.member_id, "check.made", c, agent=str(a["id"]), proposed=not keeps)
    return JSONResponse(
        {"id": str(c), "state": "on" if keeps else "proposed"}, 201, background=_news(request, a["id"])
    )


async def _try(tx: Tx, who: Who, agent: Row, check: UUID) -> None:
    """A new check is asked once, so that one sees whether it catches what is wrong today."""
    await checks.start(tx, agent, who.member_id, "new check", only=check, tries=1)


async def _kept(tx: Tx, who: Who, check_id: UUID) -> tuple[Row, Row]:
    c = await tx.one("SELECT * FROM checks WHERE id = :c", c=check_id)
    if not c:
        raise HTTPException(404, "there is no such check")
    return c, await agent_for(tx, who, c["agent_id"], manage=True)


@router.get("/agents/{agent_id}")
async def of_agent(agent_id: UUID, tx: Tr, who: Who) -> dict[str, Any]:
    a = await agent_for(tx, who, agent_id, manage=True)
    rows = await tx.all(
        "SELECT c.*, m.display_name AS by, l.state AS last_state, l.reason AS last_reason, l.id AS last_id, l.run_id AS last_run, "
        "jsonb_array_length(l.tries) AS last_tries, l.updated_at AS last_at, l.judged_by IS NOT NULL AS by_a_person, "
        "l.tries->-1->>'answer' AS last_answer FROM checks c LEFT JOIN members m ON m.id = c.made_by "
        "LEFT JOIN LATERAL (SELECT x.* FROM check_results x JOIN check_runs r ON r.id = x.run_id WHERE x.check_id = c.id "
        "ORDER BY r.created_at DESC LIMIT 1) l ON true WHERE c.agent_id = :a ORDER BY c.state = 'off', c.state <> 'proposed', c.created_at DESC",
        a=agent_id,
    )
    runs = await tx.all(
        _LAST_RUN + "WHERE r.agent_id = :a GROUP BY r.id, m.display_name ORDER BY r.created_at DESC LIMIT 30",
        a=agent_id,
    )
    draft = await tx.one(
        "SELECT d.id, d.state, d.instructions, d.model_overrides, d.created_at, m.display_name AS by, "
        "(SELECT r.id FROM check_runs r WHERE r.draft_id = d.id ORDER BY r.created_at DESC LIMIT 1) AS run_id "
        "FROM agent_drafts d LEFT JOIN members m ON m.id = d.made_by WHERE d.agent_id = :a AND d.state IN ('checking', 'held')",
        a=agent_id,
    )
    return {
        "agent": {k: a[k] for k in ("id", "name", "version", "instructions", "status")},
        "checks": rows,
        "runs": runs,
        "draft": draft,
        "most": checks.MOST_CHECKS,
        "tools": sorted(t for t, s in BY_NAME.items() if s.source != "practice"),
    }


@router.put("/{check_id}")
async def change(check_id: UUID, b: CheckIn, request: Request, tx: Tr, who: Who) -> JSONResponse:
    c, a = await _kept(tx, who, check_id)
    await tx.run(
        "UPDATE checks SET question = :q, right_answer = :r, must_say = :ms, must_not_say = :mn, must_use = :mu, must_not_use = :nu, "
        "wrong_answer = :w, updated_at = now() WHERE id = :c",
        q=b.question,
        r=b.right_answer,
        ms=b.must_say,
        mn=b.must_not_say,
        mu=b.must_use,
        nu=b.must_not_use,
        w=b.wrong_answer,
        c=check_id,
    )
    if c["state"] == "on":
        await _try(tx, who, a, check_id)
    await audit(tx, who.tenant_id, who.member_id, "check.changed", check_id, agent=str(a["id"]))
    return JSONResponse({"ok": True}, background=_news(request, a["id"]))


@router.delete("/{check_id}")
async def remove(check_id: UUID, request: Request, tx: Tr, who: Who) -> JSONResponse:
    _, a = await _kept(tx, who, check_id)
    await tx.run("DELETE FROM checks WHERE id = :c", c=check_id)
    await audit(tx, who.tenant_id, who.member_id, "check.deleted", check_id, agent=str(a["id"]))
    return JSONResponse({"ok": True}, background=_news(request, a["id"]))


@router.post("/agents/{agent_id}/run", status_code=201)
async def run_all(agent_id: UUID, request: Request, tx: Tr, who: Who) -> JSONResponse:
    a = await agent_for(tx, who, agent_id, manage=True)
    if await tx.value(
        "SELECT 1 FROM check_runs WHERE agent_id = :a AND state = 'running' AND why <> 'new check' LIMIT 1",
        a=agent_id,
    ):
        raise HTTPException(409, "its checks are running already")
    run = await checks.start(tx, a, who.member_id, "by hand")
    if not run:
        raise HTTPException(409, "it has no checks yet")
    await audit(tx, who.tenant_id, who.member_id, "checks.run", agent_id)
    return JSONResponse({"id": str(run)}, 201, background=_news(request, agent_id))


async def _run(tx: Tx, run_id: UUID) -> Row:
    r = await tx.one(_LAST_RUN + "WHERE r.id = :r GROUP BY r.id, m.display_name", r=run_id)
    if not r:
        raise HTTPException(404, "there is no such run")
    r["agent_id"] = await tx.value("SELECT agent_id FROM check_runs WHERE id = :r", r=run_id)
    return r


@router.get("/runs/{run_id}")
async def get_run(run_id: UUID, tx: Tr, who: Who) -> dict[str, Any]:
    r = await _run(tx, run_id)
    results = await tx.all(
        "SELECT x.id, x.state, x.tries, x.reason, x.check_id, p.display_name AS judged_by, c.question, c.right_answer, c.must_say, c.must_not_say, "
        "c.must_use, c.must_not_use, c.state AS check_state FROM check_results x JOIN checks c ON c.id = x.check_id "
        "LEFT JOIN members p ON p.id = x.judged_by WHERE x.run_id = :r "
        "ORDER BY array_position(ARRAY['failed', 'stopped', 'judging', 'answering', 'waiting', 'passed'], x.state), c.created_at",
        r=run_id,
    )
    return {
        **r,
        "agent": await tx.value("SELECT name FROM agents WHERE id = :a", a=r["agent_id"]),
        "results": results,
    }


@router.post("/runs/{run_id}/stop")
async def stop_run(run_id: UUID, request: Request, tx: Tr, who: Who) -> JSONResponse:
    r = await _run(tx, run_id)
    if await tx.run(
        "UPDATE check_runs SET state = 'stopped', finished_at = now() WHERE id = :r AND state = 'running'",
        r=run_id,
    ):
        await tx.run(
            "UPDATE check_results SET state = 'stopped', reason = 'Stopped by a person.', updated_at = now() "
            "WHERE run_id = :r AND state IN ('waiting', 'answering', 'judging')",
            r=run_id,
        )
        if r["draft_id"]:
            await tx.run(
                "UPDATE agent_drafts SET state = 'held', updated_at = now() WHERE id = :d AND state = 'checking'",
                d=r["draft_id"],
            )
    return JSONResponse({"ok": True}, background=_news(request, r["agent_id"]))


@router.post("/results/{result_id}/right")
async def right_after_all(result_id: UUID, request: Request, tx: Tr, who: Who) -> JSONResponse:
    """The AI that compares can be wrong. A person read the answer and says that it is right."""
    x = await tx.one("SELECT id, run_id, state FROM check_results WHERE id = :x FOR UPDATE", x=result_id)
    if not x or x["state"] != "failed":
        raise HTTPException(409 if x else 404, "there is no such failed answer")
    r = await _run(tx, x["run_id"])
    await tx.run(
        "UPDATE check_results SET state = 'passed', judged_by = :m, reason = '', updated_at = now() WHERE id = :x",
        m=who.member_id,
        x=result_id,
    )
    d = r["draft_id"] and await tx.value(  # and then the version that waits may be through
        "UPDATE agent_drafts SET state = 'checking', updated_at = now() WHERE id = :d AND state = 'held' RETURNING id",
        d=r["draft_id"],
    )
    if d or not r["draft_id"]:
        await tx.run(
            "UPDATE check_runs SET state = 'running', finished_at = NULL WHERE id = :r AND state IN ('failed', 'stopped')",
            r=r["id"],
        )
    await audit(tx, who.tenant_id, who.member_id, "check.right_after_all", result_id, agent=str(r["agent_id"]))
    return JSONResponse({"ok": True}, background=_news(request, r["agent_id"]))


@router.post("/drafts/{draft_id}")
async def decide(draft_id: UUID, b: DraftDo, request: Request, tx: Tr, who: Who) -> JSONResponse:
    """What happens with a version that waits: use it although it did not pass, give it up, or ask the checks again."""
    d = await tx.one(
        "SELECT * FROM agent_drafts WHERE id = :d AND state IN ('checking', 'held') FOR UPDATE", d=draft_id
    )
    if not d:
        raise HTTPException(404, "this version does not wait any more")
    a = await agent_for(tx, who, d["agent_id"], manage=True)
    if b.do == "again":
        if d["state"] == "checking":
            raise HTTPException(409, "its checks are running already")
        await tx.run("UPDATE agent_drafts SET state = 'checking', updated_at = now() WHERE id = :d", d=draft_id)
        if not await checks.start(tx, a, who.member_id, "change", draft=draft_id):
            raise HTTPException(409, "all checks are turned off; use the version instead")
    elif b.do == "drop":
        await checks.drop_draft(tx, a["id"])
        await audit(tx, who.tenant_id, who.member_id, "agent.draft_dropped", a["id"])
    else:
        if not b.why:
            raise HTTPException(422, "write down why it goes into use without passing")
        await checks.drop_draft(tx, a["id"])
        new = await tx.one(
            "UPDATE agents SET instructions = :i, model_overrides = :o, version = version + 1, updated_at = now() WHERE id = :a RETURNING *",
            i=d["instructions"],
            o=J(d["model_overrides"]),
            a=a["id"],
        )
        assert new
        await save_version(tx, who, new)
        await tx.run(
            "UPDATE agent_drafts SET state = 'used', note = :n, version = :v, updated_at = now() WHERE id = :d",
            n=b.why,
            v=new["version"],
            d=draft_id,
        )
        await audit(
            tx,
            who.tenant_id,
            who.member_id,
            "agent.used_without_passing",
            a["id"],
            version=new["version"],
            why=b.why,
        )
    return JSONResponse({"ok": True}, background=_news(request, a["id"]))


async def save_version(tx: Tx, who: Who, a: Row) -> None:
    kept = ("name", "visibility", "auto_review", "max_concurrency", "model_overrides", "about")
    await tx.run(
        "INSERT INTO agent_versions (tenant_id, agent_id, version, instructions, config, created_by) VALUES (:t, :a, :v, :i, :c, :m)",
        t=who.tenant_id,
        a=a["id"],
        v=a["version"],
        i=a["instructions"],
        c=J({k: a[k] for k in kept}),
        m=who.member_id,
    )


@router.post("/{check_id}/{do}")
async def turn(
    check_id: UUID, do: Literal["on", "off", "try"], request: Request, tx: Tr, who: Who
) -> JSONResponse:
    """Accept a proposal or turn a check on, turn it off, or ask it once now."""
    c, a = await _kept(tx, who, check_id)
    if do == "on" and c["state"] != "on":
        await _room_for_more(tx, a["id"])
    if do != "try":
        await tx.run("UPDATE checks SET state = :s, updated_at = now() WHERE id = :c", s=do, c=check_id)
        await audit(tx, who.tenant_id, who.member_id, f"check.{do}", check_id, agent=str(a["id"]))
    if do == "try" or (do == "on" and c["state"] != "on"):
        await _try(tx, who, a, check_id)
    return JSONResponse({"ok": True}, background=_news(request, a["id"]))
