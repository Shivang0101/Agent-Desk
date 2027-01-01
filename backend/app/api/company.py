"""The company's documents and records, for people. Agents reach the same rows through the guard (app/guard/desk.py).

Everybody in the workspace sees documents, customers and tickets. A task for oneself and the reason of a leave are seen by
their owner alone, which the database checks too (0009_records.sql). Leave is decided in the guard.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import documents, records
from app.api.deps import Tr, Who, need
from app.db import Row, audit
from app.domain import Person
from app.records import Actor, RecordProblem

router = APIRouter(prefix="/v1")


def _by(who: Person) -> Actor:
    return Actor(who.tenant_id, who.member_id)


# ------------------------------------------------------------------ documents


@router.get("/documents")
async def list_documents(tx: Tr, who: Who) -> dict[str, Any]:
    rows = await tx.all(
        "SELECT d.id, d.title, d.kind, d.file_name, d.version, d.pages, d.size_bytes, d.state, d.problem, d.updated_at, m.display_name AS uploaded_by "
        "FROM documents d LEFT JOIN members m ON m.id = d.uploaded_by ORDER BY lower(d.title)"
    )
    return {"documents": rows, "you_can_change": who.at_least("admin"), "largest": documents.LARGEST}


@router.post("/documents", status_code=201)
async def upload(
    request: Request,
    tx: Tr,
    who: Who,
    title: str = Query(min_length=1, max_length=200),
    file_name: str = Query(min_length=1, max_length=200),
    kind: Literal["policy", "prices", "guide", "other"] = "other",
) -> Row:
    """The file itself is the body. The same title again is a new version: agents answer from the old one until the new
    one is read."""
    need(who, "admin")
    data, name = await request.body(), documents.title_of(title)
    if not name:
        raise HTTPException(422, "Give the document a title.")
    if not data:
        raise HTTPException(422, "This file is empty.")
    if len(data) > documents.LARGEST:
        raise HTTPException(
            413, f"A file can have {documents.LARGEST // 1_000_000} MB at most. Upload it in parts."
        )
    if await tx.value("SELECT count(*) FROM documents WHERE lower(title) <> lower(:t)", t=name) >= documents.MOST:
        raise HTTPException(409, f"There are {documents.MOST} documents already. Delete some first.")
    d = await tx.one(
        "INSERT INTO documents (tenant_id, title, kind, file_name, size_bytes, uploaded_by) VALUES (:t, :n, :k, :f, :s, :m) "
        "ON CONFLICT (tenant_id, lower(title)) DO UPDATE SET title = EXCLUDED.title, kind = EXCLUDED.kind, file_name = EXCLUDED.file_name, "
        "size_bytes = EXCLUDED.size_bytes, uploaded_by = EXCLUDED.uploaded_by, version = documents.version + 1, state = 'reading', "
        "problem = NULL, updated_at = now() RETURNING id, title, version, state",
        t=who.tenant_id,
        n=name,
        k=kind,
        f=file_name[-200:],
        s=len(data),
        m=who.member_id,
    )
    assert d
    await tx.run("DELETE FROM document_files WHERE document_id = :d", d=d["id"])  # one that nobody has read yet
    await tx.run(
        "INSERT INTO document_files (document_id, tenant_id, bytes, created_at) VALUES (:d, :t, :b, clock_timestamp())",
        d=d["id"],
        t=who.tenant_id,
        b=data,
    )
    await audit(tx, who.tenant_id, who.member_id, "document.uploaded", d["id"], title=name, version=d["version"])
    return d


@router.get("/documents/search")
async def search_documents(tx: Tr, who: Who, q: str = Query(min_length=2, max_length=300)) -> list[Row]:
    """What an agent would find with these words. By words only: the api has no key for an AI."""
    rows = await documents.find(tx, q)
    return [
        {
            "document_id": r["document_id"],
            "title": r["title"],
            "page": r["page"],
            "heading": r["heading"],
            "text": r["content"],
        }
        for r in rows[:8]
    ]


@router.get("/documents/{document_id}")
async def get_document(document_id: UUID, tx: Tr, who: Who) -> dict[str, Any]:
    """The text as agents read it, page by page."""
    d = await tx.one(
        "SELECT id, title, kind, file_name, version, pages, state, problem, updated_at FROM documents WHERE id = :d",
        d=document_id,
    )
    if not d:
        raise HTTPException(404, "there is no such document")
    rows = await tx.all(
        "SELECT page, heading, content FROM document_pieces WHERE document_id = :d ORDER BY seq LIMIT 3000",
        d=document_id,
    )
    return {**d, "pieces": rows}


@router.delete("/documents/{document_id}")
async def delete_document(document_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    need(who, "admin")
    title = await tx.value("DELETE FROM documents WHERE id = :d RETURNING title", d=document_id)
    if title is None:
        raise HTTPException(404, "there is no such document")
    await audit(tx, who.tenant_id, who.member_id, "document.deleted", document_id, title=title)
    return {"ok": True}


# ------------------------------------------------------------------ customers


class CustomerIn(BaseModel):
    name: str | None = Field(None, max_length=200)
    company: str | None = Field(None, max_length=200)
    email: str | None = Field(None, max_length=200)
    phone: str | None = Field(None, max_length=60)
    stage: Literal["lead", "customer", "past"] | None = None
    notes: str | None = Field(None, max_length=4000)
    owner_id: UUID | None = None


@router.get("/customers")
async def list_customers(
    tx: Tr, who: Who, q: str = Query("", max_length=200), stage: Literal["lead", "customer", "past"] | None = None
) -> list[Row]:
    return await records.find_customers(tx, q, stage)


@router.post("/customers", status_code=201)
async def add_customer(b: CustomerIn, tx: Tr, who: Who) -> Row:
    need(who, "member")
    return (await records.save_customer(tx, _by(who), b.model_dump(exclude_unset=True)))[0]


@router.get("/customers/{customer_id}")
async def get_customer(customer_id: UUID, tx: Tr, who: Who) -> dict[str, Any]:
    c = await records.customer(tx, customer_id)
    tickets = await tx.all(
        "SELECT number, subject, status, updated_at FROM tickets WHERE customer_id = :c ORDER BY updated_at DESC LIMIT 50",
        c=customer_id,
    )
    offers = await tx.all(
        "SELECT d.percent::float AS percent, d.what, d.why, d.until, m.display_name AS decided_by, d.created_at FROM discounts d "
        "LEFT JOIN members m ON m.id = d.decided_by WHERE d.customer_id = :c ORDER BY d.created_at DESC LIMIT 50",
        c=customer_id,
    )
    return {**c, "tickets": tickets, "discounts": offers}


@router.patch("/customers/{customer_id}")
async def change_customer(customer_id: UUID, b: CustomerIn, tx: Tr, who: Who) -> Row:
    need(who, "member")
    return (await records.save_customer(tx, _by(who), b.model_dump(exclude_unset=True), customer_id))[0]


@router.delete("/customers/{customer_id}")
async def delete_customer(customer_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    """With their tickets, for good: people have a right to be forgotten. The history says who did it, not whom it was about."""
    need(who, "admin")
    if not await tx.run("DELETE FROM customers WHERE id = :c", c=customer_id):
        raise HTTPException(404, "there is no such customer")
    await audit(tx, who.tenant_id, who.member_id, "customer.deleted", customer_id)
    return {"ok": True}


# ------------------------------------------------------------------ tickets


class TicketIn(BaseModel):
    customer_id: UUID
    subject: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=10_000)
    priority: Literal["low", "normal", "high"] = "normal"
    request_id: UUID | None = None


class TicketPatch(BaseModel):
    status: Literal["open", "waiting", "solved"] | None = None
    priority: Literal["low", "normal", "high"] | None = None
    assignee_id: UUID | None = None
    request_id: UUID | None = None


class TicketMessageIn(BaseModel):
    kind: Literal["customer", "reply", "note"]
    text: str = Field(min_length=1, max_length=10_000)


@router.get("/tickets")
async def list_tickets(
    tx: Tr,
    who: Who,
    q: str = Query("", max_length=200),
    status: Literal["open", "waiting", "solved"] | None = None,
    mine: bool = False,
) -> list[Row]:
    return await records.list_tickets(
        tx, status or (None if q else "not solved"), q, who.member_id if mine else None
    )


@router.post("/tickets", status_code=201)
async def add_ticket(b: TicketIn, tx: Tr, who: Who) -> Row:
    need(who, "member")
    return await records.open_ticket(tx, _by(who), b.customer_id, b.subject, b.text, b.priority, b.request_id)


@router.get("/tickets/{number}")
async def get_ticket(number: int, tx: Tr, who: Who) -> dict[str, Any]:
    t = await records.ticket(tx, number)
    offers = await tx.all(
        "SELECT percent::float AS percent, what, until FROM discounts WHERE customer_id = :c AND until >= current_date",
        c=t["customer_id"],
    )
    return {**t, "messages": await records.ticket_messages(tx, t["id"]), "discounts": offers}


@router.patch("/tickets/{number}")
async def change_ticket(number: int, b: TicketPatch, tx: Tr, who: Who) -> Row:
    need(who, "member")
    before = await records.ticket(tx, number)
    t, _ = await records.change_ticket(tx, _by(who), number, b.model_dump(exclude_unset=True))
    if t["assignee_id"] not in (None, who.member_id, before["assignee_id"]):
        await _tell(tx, who, t["assignee_id"], f"gave you ticket {t['number']}: {t['subject']}")
    return t


@router.post("/tickets/{number}/messages", status_code=201)
async def write_in_ticket(number: int, b: TicketMessageIn, tx: Tr, who: Who) -> Row:
    need(who, "member")
    return await records.write_in_ticket(tx, _by(who), number, b.kind, b.text)


@router.post("/tickets/{number}/messages/{message_id}/sent")
async def mark_sent(number: int, message_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    """Agent Desk has no mailbox of its own: a person sends the answer and says so here."""
    need(who, "member")
    t = await records.ticket(tx, number)
    n = await tx.run(
        "UPDATE ticket_messages SET sent_at = coalesce(sent_at, now()) WHERE id = :i AND ticket_id = :t AND kind = 'reply'",
        i=message_id,
        t=t["id"],
    )
    if not n:
        raise HTTPException(404, "there is no such reply")
    return {"ok": True}


async def _tell(tx: Tr, who: Person, member_id: UUID, words: str) -> None:
    me = await tx.value("SELECT display_name FROM members WHERE id = :m", m=who.member_id)
    await tx.run("SELECT tell(:p, :w)", p=member_id, w=f"{me} {words}")


# ------------------------------------------------------------------ tasks for people


class TodoIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    notes: str = Field("", max_length=4000)
    assignee_id: UUID | None = None
    due: date | None = None


class TodoPatch(BaseModel):
    title: str | None = Field(None, max_length=200)
    notes: str | None = Field(None, max_length=4000)
    assignee_id: UUID | None = None
    due: date | None = None
    state: Literal["open", "doing", "done"] | None = None


@router.get("/todos")
async def list_todos(
    tx: Tr, who: Who, whose: Literal["mine", "given", "all"] = "mine", done: bool = False
) -> list[Row]:
    rows = await records.list_todos(
        tx, _by(who), who.member_id if whose == "mine" else None, "done" if done else "not done"
    )
    return [
        r
        for r in rows
        if whose != "given" or (r["given_by"] == who.member_id and r["assignee_id"] != who.member_id)
    ]


@router.post("/todos", status_code=201)
async def add_todo(b: TodoIn, tx: Tr, who: Who) -> Row:
    need(who, "member")
    d, _ = await records.add_todo(tx, _by(who), b.title, b.notes, b.assignee_id, b.due)
    if b.assignee_id not in (None, who.member_id):
        await _tell(tx, who, b.assignee_id, f"gave you a task: {d['title']}{f', due {b.due}' if b.due else ''}")  # type: ignore[arg-type]
    return d


@router.patch("/todos/{todo_id}")
async def change_todo(todo_id: UUID, b: TodoPatch, tx: Tr, who: Who) -> Row:
    need(who, "member")
    before = await records.todo(tx, _by(who), todo_id)
    change = {
        k: v for k, v in b.model_dump(exclude_unset=True).items() if v is not None or k in ("assignee_id", "due")
    }
    d = await records.change_todo(tx, _by(who), todo_id, change, admin=who.at_least("admin"))
    if d["assignee_id"] not in (None, who.member_id, before["assignee_id"]):
        await _tell(tx, who, d["assignee_id"], f"gave you a task: {d['title']}")
    return d


@router.delete("/todos/{todo_id}")
async def delete_todo(todo_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    need(who, "member")
    d = await records.todo(tx, _by(who), todo_id)
    if d["given_by"] != who.member_id and not who.at_least("admin"):
        raise HTTPException(403, "only who gave this task can delete it")
    await tx.run("DELETE FROM todos WHERE id = :i", i=todo_id)
    return {"ok": True}


# ------------------------------------------------------------------ leave


class LeaveIn(BaseModel):
    kind: Literal["holiday", "sick", "other"] = "holiday"
    first_day: date
    last_day: date
    reason: str = Field("", max_length=500)


@router.get("/leave")
async def my_leave(tx: Tr, who: Who) -> dict[str, Any]:
    now = await records.today(tx, who.tenant_id)
    mine = await tx.all(
        "SELECT l.id, l.kind, l.first_day, l.last_day, l.days, l.reason, l.state, l.note, m.display_name AS decided_by, l.created_at FROM leave_requests l "
        "LEFT JOIN members m ON m.id = l.decided_by WHERE l.member_id = :m ORDER BY l.first_day DESC LIMIT 100",
        m=who.member_id,
    )
    away = await tx.all(
        "SELECT w.member_id, m.display_name AS name, t.name AS team, w.first_day, w.last_day FROM who_is_away(:a, :b) w JOIN members m ON m.id = w.member_id "
        "LEFT JOIN teams t ON t.id = m.team_id WHERE m.status = 'active' ORDER BY w.first_day, m.display_name LIMIT 300",
        a=now,
        b=now + timedelta(days=60),
    )
    return {
        "today": now,
        "balance": await records.leave_left(tx, who.member_id, who.tenant_id, now.year),
        "mine": mine,
        "away": away,
    }


@router.post("/leave", status_code=201)
async def ask_leave(b: LeaveIn, tx: Tr, who: Who) -> Row:
    need(who, "member")
    row, new = await records.ask_leave(tx, _by(who), b.kind, b.first_day, b.last_day, b.reason)
    if new:
        me = await tx.value("SELECT display_name FROM members WHERE id = :m", m=who.member_id)
        await tx.run(
            "SELECT ask_deciders(:w)",
            w=f"{me} asks for leave, {b.first_day} to {b.last_day}. You decide on the page Approvals.",
        )
    return row


@router.post("/leave/{leave_id}/cancel")
async def cancel_leave(leave_id: UUID, tx: Tr, who: Who) -> dict[str, bool]:
    """Take a request back, also an approved one that has not ended."""
    row = await tx.one("SELECT state, last_day FROM leave_requests WHERE id = :i FOR UPDATE", i=leave_id)
    if not row:
        raise HTTPException(404, "there is no such request")
    if row["state"] not in ("waiting", "approved") or row["last_day"] < await records.today(tx, who.tenant_id):
        raise HTTPException(409, "this is over already")
    await tx.run("UPDATE leave_requests SET state = 'cancelled' WHERE id = :i", i=leave_id)
    if row["state"] == "approved":
        me = await tx.value("SELECT display_name FROM members WHERE id = :m", m=who.member_id)
        await tx.run(
            "SELECT ask_deciders(:w)",
            w=f"{me} took approved leave back: it ended before {row['last_day']} or did not start.",
        )
    return {"ok": True}


def refused(request: Request, exc: Exception) -> JSONResponse:
    from app.web.http import problem

    assert isinstance(exc, RecordProblem)
    return problem(exc.status, f"{str(exc)[:1].upper()}{str(exc)[1:]}.")
