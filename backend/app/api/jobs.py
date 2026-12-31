"""Jobs, for people: the plan, how far it is, and the steps that wait for me (app/jobs.py)."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints
from starlette.background import BackgroundTask

from app import jobs
from app.api.deps import Tr, Who, need
from app.api.rooms import tell_pages
from app.db import Row, audit
from app.records import Actor, RecordProblem
from app.web.idempotency import once

router = APIRouter(prefix="/v1")
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Number = Annotated[int, Field(ge=1, le=99)]


class StepIn(BaseModel):
    title: Title
    who: str = Field(min_length=1, max_length=100)
    details: str = Field("", max_length=4000)
    after: list[Number] = Field(default_factory=list, max_length=30)
    not_before: str | None = Field(None, max_length=20)
    due: str | None = Field(None, max_length=10)


class JobIn(BaseModel):
    title: Title
    goal: str = Field("", max_length=4000)
    steps: list[StepIn] = Field(min_length=1, max_length=jobs.MOST_STEPS)


class StepChange(BaseModel):
    title: Title | None = None
    who: str | None = Field(None, min_length=1, max_length=100)
    details: str | None = Field(None, max_length=4000)
    after: list[Number] | None = Field(None, max_length=30)
    not_before: str | None = Field(None, max_length=20)
    due: str | None = Field(None, max_length=10)


class StepDo(BaseModel):
    do: Literal["done", "skip", "again"]
    words: str = Field("", max_length=4000)


def _news(request: Request, job: UUID) -> BackgroundTask:
    return BackgroundTask(tell_pages, request.app, job)


@router.get("/jobs")
async def list_jobs(tx: Tr, who: Who) -> dict[str, list[Row]]:
    """The database shows only those I started, have a step in, or share a room with. Running ones first."""
    rows = await tx.all(
        jobs.JOB + "ORDER BY j.state IN ('running', 'paused') DESC, j.updated_at DESC LIMIT 200",
    )
    return {"jobs": [{k: r[k] for k in _SHOWN} for r in rows], "my_steps": await my_steps(tx, who.member_id)}


_SHOWN = (
    *("id", "title", "goal", "state", "note", "owner", "owner_id", "agent", "room", "room_id"),
    *("steps", "over", "failed", "now_with", "created_at", "updated_at", "finished_at"),
)


async def my_steps(tx: Tr, member_id: UUID) -> list[Row]:
    """What waits for me now, for the page Tasks."""
    return await tx.all(
        "SELECT j.id AS job_id, j.title AS job, s.number, s.title, s.details, s.due, s.started_at, o.display_name AS owner, "
        "coalesce(s.due < (now() AT TIME ZONE t.timezone)::date, false) AS late FROM job_steps s JOIN jobs j ON j.id = s.job_id "
        "JOIN tenants t ON t.id = j.tenant_id JOIN members o ON o.id = j.owner_id WHERE s.member_id = :m AND s.state = 'doing' "
        "AND j.state IN ('running', 'paused') ORDER BY s.due NULLS LAST, s.started_at",
        m=member_id,
    )


@router.post("/jobs", status_code=201)
async def create_job(b: JobIn, request: Request, tx: Tr, who: Who) -> JSONResponse:
    need(who, "member")

    async def work() -> dict[str, Any]:
        steps = [s.model_dump() for s in b.steps]
        jid, _, _ = await jobs.start(tx, Actor(who.tenant_id, who.member_id), b.title, b.goal, steps)
        return {"id": jid, "title": b.title}

    return await once(tx, who, request, work)


@router.get("/jobs/{job_id}")
async def get_job(job_id: UUID, tx: Tr, who: Who) -> dict[str, Any]:
    j = await tx.one(jobs.JOB + "WHERE j.id = :j", j=job_id)
    if not j:
        raise RecordProblem("there is no such job", 404)
    mine = j["owner_id"] == who.member_id
    keep = (
        "number",
        "title",
        "details",
        "person",
        "agent",
        "member_id",
        "after",
        "not_before",
        "due",
        "state",
        "result",
        "problem",
    )
    steps = [
        {
            **{k: s[k] for k in (*keep, "started_at", "finished_at")},
            "mine": s["member_id"] == who.member_id,
            "session_id": s["session_id"]
            if mine
            else None,  # how the agent did it is seen by the person it worked for
        }
        for s in await jobs.steps_of(tx, job_id)
    ]
    waiting = (
        await tx.all(  # what an agent of this job asks: only the owner is shown it
            "SELECT s.number, v.id, v.summary FROM job_steps s JOIN sessions w ON w.root_id = s.session_id JOIN approvals v ON v.session_id = w.id "
            "WHERE s.job_id = :j AND v.status = 'waiting' AND NOT call_closed(v.session_id, v.call_id) ORDER BY v.created_at",
            j=job_id,
        )
        if mine
        else []
    )
    log = await tx.all(
        "SELECT l.step, l.what, l.detail, l.created_at, m.display_name AS by FROM job_log l LEFT JOIN members m ON m.id = l.member_id "
        "WHERE l.job_id = :j ORDER BY l.id DESC LIMIT 200",
        j=job_id,
    )
    return {**{k: j[k] for k in _SHOWN}, "you_own_it": mine, "plan": steps, "waiting": waiting, "log": log}


@router.post("/jobs/{job_id}/{do}")
async def change_job(
    job_id: UUID, do: Literal["pause", "resume", "cancel"], request: Request, tx: Tr, who: Who
) -> JSONResponse:
    await jobs.change_job(tx, who.member_id, job_id, do)
    await audit(tx, who.tenant_id, who.member_id, f"job.{do}", job_id)
    return JSONResponse({"ok": True}, background=_news(request, job_id))


@router.post("/jobs/{job_id}/steps/new", status_code=201)
async def add_step(job_id: UUID, b: StepIn, request: Request, tx: Tr, who: Who) -> JSONResponse:
    n = await jobs.add_step(tx, who.member_id, job_id, b.model_dump())
    return JSONResponse({"number": n}, 201, background=_news(request, job_id))


@router.patch("/jobs/{job_id}/steps/{number}")
async def change_step(
    job_id: UUID, number: int, b: StepChange, request: Request, tx: Tr, who: Who
) -> JSONResponse:
    await jobs.change_step(tx, who.member_id, job_id, number, b.model_dump(exclude_unset=True))
    return JSONResponse({"ok": True}, background=_news(request, job_id))


@router.post("/jobs/{job_id}/steps/{number}")
async def do_step(job_id: UUID, number: int, b: StepDo, request: Request, tx: Tr, who: Who) -> JSONResponse:
    match b.do:
        case "done":
            await jobs.person_done(tx, who.member_id, job_id, number, b.words)
        case "skip":
            await jobs.skip(tx, who.member_id, job_id, number)
        case "again":
            await jobs.again(tx, who.member_id, job_id, number, b.words)
    return JSONResponse({"ok": True}, background=_news(request, job_id))
