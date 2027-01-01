"""Rooms, and the news that open pages listen to."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints
from starlette.background import BackgroundTask

from app import rooms
from app.api.deps import Tr, Who, need, thread_for
from app.api.work import MessageIn
from app.db import Row, Tx, audit
from app.domain import Person
from app.live import Listeners, Speaker
from app.web.idempotency import once

router = APIRouter(prefix="/v1")
MOST_PEOPLE, MOST_AGENTS = 200, 20
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class RoomIn(BaseModel):
    name: Name
    about: str = Field("", max_length=500)
    open: bool = False
    people: list[UUID] = Field(default_factory=list, max_length=MOST_PEOPLE)
    agents: list[UUID] = Field(default_factory=list, max_length=MOST_AGENTS)


class RoomChange(BaseModel):
    name: Name | None = None
    about: str | None = Field(None, max_length=500)
    open: bool | None = None
    closed: bool | None = None


class PeopleIn(BaseModel):
    people: list[UUID] = Field(default_factory=list, max_length=MOST_PEOPLE)
    agents: list[UUID] = Field(default_factory=list, max_length=MOST_AGENTS)


async def tell_pages(app: Any, place: UUID, what: str = "look") -> None:
    speaker: Speaker = app.state.live
    await speaker.say(place, {"t": what})


def _news(request: Request, room: UUID, what: str = "look") -> BackgroundTask:
    """Said after the change is saved and the answer is sent, so that whoever looks then sees it."""
    return BackgroundTask(tell_pages, request.app, room, what)


async def _room(tx: Tx, who: Person, room_id: UUID, *, writing: bool = False, keeping: bool = False) -> Row:
    """A room that this person is in. Not being in it and there being none look the same."""
    r = await tx.one("SELECT * FROM rooms WHERE id = :r AND in_room(id)", r=room_id)
    if not r:
        raise HTTPException(404, "there is no such room, or you are not in it")
    if writing:
        need(who, "member")
        if r["closed_at"]:
            raise HTTPException(409, "this room is closed. It can still be read")
    if keeping and r["keeper_id"] != who.member_id:
        raise HTTPException(403, "only the person who keeps this room can do that")
    return r


async def _my_name(tx: Tx, who: Person) -> str:
    return await tx.value("SELECT display_name FROM members WHERE id = :m", m=who.member_id)


async def _bring(tx: Tx, who: Person, room: Row, b: PeopleIn) -> list[str]:
    """Add people and agents. Only agents that everybody here may use."""
    names = []
    have = await tx.value("SELECT count(*) FROM room_people WHERE room_id = :r", r=room["id"])
    if have + len(b.people) > MOST_PEOPLE:
        raise HTTPException(409, f"A room has room for {MOST_PEOPLE} people.")
    for m in dict.fromkeys(b.people):
        name = await tx.value("SELECT display_name FROM members WHERE id = :m AND status = 'active'", m=m)
        if not name:
            raise HTTPException(404, "there is no such colleague")
        new = await tx.run(
            "INSERT INTO room_people (room_id, tenant_id, member_id, added_by, read_at) VALUES (:r, :t, :m, :b, '-infinity') ON CONFLICT DO NOTHING",
            r=room["id"],
            t=who.tenant_id,
            m=m,
            b=who.member_id,
        )
        if new and m != who.member_id:
            names.append(name)
            await tx.run(
                "SELECT tell(:m, :w)",
                m=m,
                w=f"{await _my_name(tx, who)} brought you into the room {room['name']}.",
            )
    if (
        await tx.value("SELECT count(*) FROM room_agents WHERE room_id = :r", r=room["id"]) + len(b.agents)
        > MOST_AGENTS
    ):
        raise HTTPException(409, f"A room has room for {MOST_AGENTS} agents.")
    for a in dict.fromkeys(b.agents):
        name = await tx.value(
            "SELECT name FROM agents WHERE id = :a AND visibility = 'workspace' AND status <> 'archived'", a=a
        )
        if not name:
            raise HTTPException(422, "Only agents that everybody in the company can use may join a room.")
        if await tx.run(
            "INSERT INTO room_agents (room_id, tenant_id, agent_id) VALUES (:r, :t, :a) ON CONFLICT DO NOTHING",
            r=room["id"],
            t=who.tenant_id,
            a=a,
        ):
            names.append(name)
    return names


@router.get("/rooms")
async def list_rooms(tx: Tr, who: Who) -> dict[str, list[Row]]:
    """The rooms I am in, newest talk first, and the open ones that I could walk into."""
    mine = await tx.all(
        "SELECT r.id, r.name, r.about, r.open, r.closed_at, t.updated_at, (SELECT count(*) FROM room_people x WHERE x.room_id = r.id) AS people, "
        "(SELECT coalesce(jsonb_agg(a.name ORDER BY a.name), '[]') FROM room_agents x JOIN agents a ON a.id = x.agent_id WHERE x.room_id = r.id) "
        "AS agents, (SELECT count(*) FROM (SELECT 1 FROM messages m WHERE m.thread_id = r.id AND m.created_at > p.read_at LIMIT 100) n) AS unread "
        "FROM room_people p JOIN rooms r ON r.id = p.room_id JOIN threads t ON t.id = r.id WHERE p.member_id = :m "
        "ORDER BY r.closed_at IS NOT NULL, t.updated_at DESC LIMIT 200",
        m=who.member_id,
    )
    others = await tx.all(
        "SELECT r.id, r.name, r.about, (SELECT count(*) FROM room_people x WHERE x.room_id = r.id) AS people FROM rooms r "
        "WHERE r.open AND r.closed_at IS NULL AND NOT in_room(r.id) ORDER BY lower(r.name) LIMIT 200"
    )
    return {"mine": mine, "open": others}


@router.post("/rooms", status_code=201)
async def create_room(b: RoomIn, request: Request, tx: Tr, who: Who) -> JSONResponse:
    need(who, "member")

    async def work() -> dict[str, Any]:
        rid = uuid4()
        await tx.run(
            "INSERT INTO threads (id, tenant_id, created_by, surface, room, title) VALUES (:i, :t, :m, 'shared', true, :n)",
            i=rid,
            t=who.tenant_id,
            m=who.member_id,
            n=b.name,
        )
        await tx.run(
            "INSERT INTO rooms (id, tenant_id, name, about, open, keeper_id) VALUES (:i, :t, :n, :a, :o, :m)",
            i=rid,
            t=who.tenant_id,
            n=b.name,
            a=b.about.strip(),
            o=b.open,
            m=who.member_id,
        )
        await tx.run(
            "INSERT INTO room_people (room_id, tenant_id, member_id, added_by) VALUES (:r, :t, :m, :m)",
            r=rid,
            t=who.tenant_id,
            m=who.member_id,
        )
        people = [m for m in b.people if m != who.member_id]
        await _bring(tx, who, {"id": rid, "name": b.name}, PeopleIn(people=people, agents=b.agents))
        await audit(tx, who.tenant_id, who.member_id, "room.created", rid, open=b.open)
        return {"id": rid, "name": b.name}

    return await once(tx, who, request, work)


@router.get("/rooms/{room_id}")
async def read_room(room_id: UUID, tx: Tr, who: Who, before: datetime | None = None) -> dict[str, Any]:
    """The newest 200 messages, or the 200 before a given time, with who is here and who is at work."""
    r = await _room(tx, who, room_id)
    messages = await tx.all(
        "SELECT m.id, m.author_kind, m.author_id, coalesce(a.name, p.display_name) AS author, m.content, m.sources, m.created_at, "
        "f.display_name AS for_name, CASE WHEN m.asked_by = :me THEN m.session_id END AS session_id FROM messages m "
        "LEFT JOIN agents a ON m.author_kind = 'agent' AND a.id = m.author_id LEFT JOIN members p ON m.author_kind = 'member' AND p.id = m.author_id "
        "LEFT JOIN members f ON f.id = m.asked_by WHERE m.thread_id = :r AND (CAST(:b AS timestamptz) IS NULL OR m.created_at < :b) "
        "ORDER BY m.created_at DESC LIMIT 200",
        me=who.member_id,
        r=room_id,
        b=before,
    )
    working = [
        {
            **w,
            "mine": w["for_id"] == who.member_id,
            "session_id": w["session_id"] if w["for_id"] == who.member_id else None,
        }
        for w in await tx.all("SELECT * FROM room_work(:r)", r=room_id)
    ]
    return {
        "room": {
            **{k: r[k] for k in ("id", "name", "about", "open", "closed_at", "keeper_id")},
            "you_keep_it": r["keeper_id"] == who.member_id,
        },
        "people": await rooms.people_in(tx, room_id),
        "agents": await rooms.agents_in(tx, room_id),
        "messages": messages[::-1],
        "work": working,
        "jobs": await tx.all(
            "SELECT j.id, j.title, j.state FROM jobs j WHERE j.room_id = :r AND j.state IN ('running', 'paused') ORDER BY j.created_at DESC LIMIT 20",
            r=room_id,
        ),
    }


@router.post("/rooms/{room_id}/messages", status_code=201)
async def say(room_id: UUID, b: MessageIn, request: Request, tx: Tr, who: Who) -> JSONResponse:
    r = await _room(tx, who, room_id, writing=True)

    async def work() -> dict[str, Any]:
        name = await _my_name(tx, who)
        msg, asked, paused = await rooms.say(tx, who, r, name, b.text)
        return {**msg, "author": name, "asked": asked, "paused": paused}

    out = await once(tx, who, request, work)
    out.background = _news(request, room_id)
    return out


@router.post("/rooms/{room_id}/read")
async def mark_read(room_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    await _room(tx, who, room_id)
    await tx.run(
        "UPDATE room_people SET read_at = clock_timestamp() WHERE room_id = :r AND member_id = :m",
        r=room_id,
        m=who.member_id,
    )
    return {"ok": True}


@router.patch("/rooms/{room_id}")
async def change_room(room_id: UUID, b: RoomChange, request: Request, tx: Tr, who: Who) -> JSONResponse:
    r = await _room(tx, who, room_id, keeping=True)
    closed = r["closed_at"] is not None if b.closed is None else b.closed
    await tx.run(
        "UPDATE rooms SET name = :n, about = :a, open = :o, closed_at = CASE WHEN CAST(:c AS boolean) THEN coalesce(closed_at, now()) END WHERE id = :r",
        n=b.name or r["name"],
        a=r["about"] if b.about is None else b.about.strip(),
        o=r["open"] if b.open is None else b.open,
        c=closed,
        r=room_id,
    )
    await tx.run("UPDATE threads SET title = :n WHERE id = :r", n=b.name or r["name"], r=room_id)
    await audit(tx, who.tenant_id, who.member_id, "room.changed", room_id, closed=closed)
    return JSONResponse({"ok": True}, background=_news(request, room_id))


@router.post("/rooms/{room_id}/people")
async def bring(room_id: UUID, b: PeopleIn, request: Request, tx: Tr, who: Who) -> JSONResponse:
    """Everybody in a room can bring others in. They then see all that was said, which the page says too."""
    r = await _room(tx, who, room_id, writing=True)
    added = await _bring(tx, who, r, b)
    await audit(
        tx, who.tenant_id, who.member_id, "room.brought_in", room_id, people=len(b.people), agents=len(b.agents)
    )
    return JSONResponse({"added": added}, background=_news(request, room_id))


@router.post("/rooms/{room_id}/join")
async def join(room_id: UUID, request: Request, tx: Tr, who: Who) -> JSONResponse:
    need(who, "member")
    r = await tx.one(
        "SELECT id, name FROM rooms WHERE id = :r AND closed_at IS NULL AND (open OR in_room(id))", r=room_id
    )
    if not r:
        raise HTTPException(404, "there is no such room, or it is not open")
    await tx.run(
        "INSERT INTO room_people (room_id, tenant_id, member_id, added_by) VALUES (:r, :t, :m, :m) ON CONFLICT DO NOTHING",
        r=room_id,
        t=who.tenant_id,
        m=who.member_id,
    )
    return JSONResponse({"id": str(r["id"]), "name": r["name"]}, background=_news(request, room_id))


@router.delete("/rooms/{room_id}/people/{member_id}")
async def take_out(room_id: UUID, member_id: UUID, request: Request, tx: Tr, who: Who) -> JSONResponse:
    """Leave, or as the one who keeps the room take somebody out. What agents were doing there for them stops."""
    await _room(tx, who, room_id, keeping=member_id != who.member_id)
    if member_id == who.member_id:
        await rooms.stop_work(tx, who.tenant_id, room_id, member_id)
        heir = await tx.value(
            "SELECT member_id FROM room_people WHERE room_id = :r AND member_id <> :m ORDER BY joined_at, member_id LIMIT 1",
            r=room_id,
            m=member_id,
        )
        await tx.run(
            "UPDATE rooms SET keeper_id = :h, closed_at = CASE WHEN CAST(:h AS uuid) IS NULL THEN now() ELSE closed_at END "
            "WHERE id = :r AND keeper_id = :m",
            h=heir,
            r=room_id,
            m=member_id,
        )
    n = await tx.run("DELETE FROM room_people WHERE room_id = :r AND member_id = :m", r=room_id, m=member_id)
    if not n:
        raise HTTPException(404, "they are not in this room")
    await audit(tx, who.tenant_id, who.member_id, "room.taken_out", room_id, member=str(member_id))
    return JSONResponse({"ok": True}, background=_news(request, room_id, "again"))


@router.delete("/rooms/{room_id}/agents/{agent_id}")
async def take_agent_out(room_id: UUID, agent_id: UUID, request: Request, tx: Tr, who: Who) -> JSONResponse:
    await _room(tx, who, room_id, writing=True)
    if not await tx.run("DELETE FROM room_agents WHERE room_id = :r AND agent_id = :a", r=room_id, a=agent_id):
        raise HTTPException(404, "that agent is not in this room")
    return JSONResponse({"ok": True}, background=_news(request, room_id))


# ------------------------------------------------------------------ live


@router.get("/{kind}/{place}/live")
async def live(
    kind: Literal["threads", "rooms", "jobs", "checks"], place: UUID, request: Request, tx: Tr, who: Who
) -> StreamingResponse:
    """What is new here, for as long as the page is open (app/live.py). A page that is told no looks by itself."""
    listeners: Listeners = request.app.state.listeners

    async def may(tx: Tx) -> bool:
        if kind == "threads":
            try:
                return bool(await thread_for(tx, who, place))
            except HTTPException:
                return False
        ask = {"rooms": "in_room", "jobs": "sees_job", "checks": "manages_agent"}[kind]
        return bool(await tx.value(f"SELECT {ask}(:p)", p=place))

    async def still() -> bool:
        async with request.app.state.db.member(who.tenant_id, who.member_id) as tx:
            here = await tx.value("SELECT status = 'active' FROM members WHERE id = :m", m=who.member_id)
            return bool(here) and await may(tx)

    if not await may(tx):
        raise HTTPException(404, "there is nothing here for you")
    if not listeners.room_for(who.member_id):
        raise HTTPException(503, "too many open pages", {"Retry-After": "30"})
    return StreamingResponse(
        listeners.stream(place, who.member_id, still),
        media_type="text/event-stream",
        # no-transform: nobody between here and the page may collect it to make it smaller
        headers={"cache-control": "no-store, no-transform", "x-accel-buffering": "no"},
    )
