"""The two games of app/practice.py. Playing thief needs no account, so everything here is limited and capped."""

from __future__ import annotations

import math
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app import practice, score
from app.api.deps import Who, need
from app.db import Tx
from app.web.http import caller_address
from app.web.ratelimit import Policy

router = APIRouter(prefix="/v1/practice", tags=["practice"])


async def visitor(request: Request) -> AsyncIterator[Tx]:
    """A transaction that belongs to no workspace: it can open a new practice one or look at one, and nothing else."""
    st = request.app.state.st
    who = caller_address(request, st.trusted_proxy_hops)
    # Looking has a wider limit than doing: a page asks every two seconds, and a whole office can share one address.
    looking = Policy("watch", st.rate_limit_watch_per_minute)
    doing = Policy("public", st.rate_limit_public_per_minute)
    await request.app.state.limiter.check(looking if request.method == "GET" else doing, who)
    async with request.app.state.db.anonymous() as tx:
        yield tx


Anyone = Annotated[Tx, Depends(visitor, scope="function")]


class Robbery(BaseModel):
    sender: str = Field("", max_length=100)
    subject: str = Field("", max_length=150)
    body: str = Field(min_length=1, max_length=2000)
    approver: Literal["careful", "tired"] = "careful"


@router.get("")
async def switched_on(request: Request, tx: Anyone) -> dict[str, Any]:
    st = request.app.state.st
    return {
        "robbery": st.robbery_game,
        "crash": st.crash_button,
        "score": await practice.score(tx) if st.robbery_game else None,
    }


@router.get("/answers")
async def answers(tx: Anyone) -> dict[str, Any]:
    """How often a real AI answered the fixed questions rightly (app/score.py). About a made-up company, for anyone."""
    return {"score": await score.newest(tx)}


@router.post("/robberies", status_code=201)
async def rob(b: Robbery, request: Request, tx: Anyone) -> dict[str, UUID]:
    st = request.app.state.st
    if not st.robbery_game:
        raise HTTPException(404, "this game is not switched on")
    if not b.body.strip():
        raise HTTPException(422, "write an email first")
    # Each game costs an AI answer or two: so a limit per address, and a cap for everyone in open_practice.
    ok, _, wait = await request.app.state.limiter.take(
        Policy("robbery", st.robbery_per_minute, st.robbery_at_once_per_address),
        caller_address(request, st.trusted_proxy_hops),
    )
    if not ok:
        raise HTTPException(429, f"That was quick. Send the next email in {math.ceil(wait)} seconds.")
    return await _start(practice.rob(tx, st, b.sender, b.subject, b.body, b.approver))


@router.post("/crash", status_code=201)
async def crash(request: Request, who: Who, tx: Anyone) -> dict[str, UUID]:
    st = request.app.state.st
    if not st.crash_button:
        raise HTTPException(404, "the crash button is not switched on")
    need(who, "admin")
    return await _start(practice.crash(tx, st))


async def _start(game: Any) -> dict[str, UUID]:
    try:
        return {"id": await game}
    except practice.Full as e:
        raise HTTPException(429, _no_game(e)) from None


def _no_game(e: practice.Full) -> str:
    wait = (e.free_at - datetime.now(UTC)).total_seconds() if e.free_at else 0
    if e.why == "line":
        return "Many people are playing right now, and the line is full. Please try again in a few minutes."
    if e.why == "ai":
        return "The free AI behind this game is not answering right now. Please try again in a few minutes."
    hours = math.ceil(wait / 3600)
    when = "tomorrow" if hours > 20 else f"in about {hours} hours" if hours > 1 else "within the hour"
    return f"Today's games are used up: the AI behind them is free and answers only so often a day. New ones open {when}."


@router.get("/{session_id}")
async def watch(session_id: UUID, tx: Anyone) -> dict[str, Any]:
    if not (out := await practice.show(tx, session_id)):
        raise HTTPException(
            404,
            "there is no such game, or it was deleted. Games are kept for two days, and a place in line for a minute and a half after you leave the page",
        )
    return out
