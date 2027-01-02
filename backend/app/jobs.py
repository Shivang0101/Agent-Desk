"""Jobs: work that has several steps, several people and agents, and takes days.

"Onboard Meera on Monday" becomes a list of steps. Each has one who does it, a person or an agent; it can wait for other steps
and for a day. The plan is a table and not something an AI keeps in mind, so it lasts as long as the database does:

  - The worker looks every two seconds for steps whose time has come. A step is marked as begun, and the work for it is made, in
    one transaction that holds the row of the job. So whatever dies in the middle, a step begins once or not yet.
  - An agent does its step as a piece of work like any other (app/engine), which survives a crash by itself. When it ends, the
    same transaction that saves its answer marks the step.
  - A person sees their step on the page Tasks and says when it is done. What they write goes to the steps that wait for it.
  - A step that fails, and a request inside it that was turned down, stops only what depends on it. The owner of the job decides:
    again, skip, or somebody else.

Agents work for the owner of the job, whose yes the plan had. Everybody with a step reads the results, so agents use nothing
private in a job, as in a room (app/tools.py, `private_here`).
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, time
from typing import Any
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from app import rooms
from app.db import Db, Row, Tx, audit, notify
from app.live import Speaker
from app.records import Actor, RecordProblem, day, line, person, today
from app.safety.injection import wrap_untrusted
from app.sessions import append, close, set_status, start_task, wake

log = logging.getLogger(__name__)
MOST_STEPS, MOST_RUNNING = 30, 50
NOT_DONE = "NOT DONE:"
OVER = ("done", "skipped")
MORNING = time(9, 0)


# ------------------------------------------------------------------ a plan


def moment(value: Any, zone: str, what: str) -> datetime | None:
    """ "2027-01-04" is nine in the morning there; "2027-01-04 14:30" is that time."""
    if value in (None, ""):
        return None
    text = str(value).strip().replace("T", " ")
    m = re.fullmatch(r"(\d{4}-\d\d-\d\d)(?: (\d\d?):(\d\d))?", text)
    if not m:
        raise RecordProblem(f"{what} must look like 2027-01-31 or 2027-01-31 14:00")
    at = MORNING
    if m[2]:
        if int(m[2]) > 23 or int(m[3]) > 59:
            raise RecordProblem(f"{what} has a time that does not exist")
        at = time(int(m[2]), int(m[3]))
    return datetime.combine(day(m[1], what), at, tzinfo=ZoneInfo(zone))


async def _zone(tx: Tx, member_id: UUID) -> str:
    return await tx.value("SELECT timezone FROM members WHERE id = :m", m=member_id) or "UTC"


async def _agent(tx: Tx, name: str, owner: UUID) -> Row | None:
    return await tx.one(
        "SELECT a.id, a.name FROM agents a WHERE lower(a.name) = lower(:n) AND a.status <> 'archived' AND (a.visibility = 'workspace' "
        "OR a.owner_member_id = :m) ORDER BY a.visibility = 'workspace' DESC LIMIT 1",
        n=name.strip().lstrip("@"),
        m=owner,
    )


async def _doer(tx: Tx, value: Any, owner: UUID) -> dict[str, Any]:
    """Who does a step: an agent or a person, by name. A name that fits both or nobody is a question, not a guess."""
    name = " ".join(str(value or "").split())
    if not name:
        raise RecordProblem("each step needs somebody who does it: a colleague's name, 'me' or an agent")
    agent = await _agent(tx, name, owner)
    if agent:
        return {"agent_id": agent["id"], "member_id": None, "who": agent["name"]}
    who = await person(tx, name, owner)
    return {"agent_id": None, "member_id": who["id"], "who": who["display_name"]}


def _circle(after: dict[int, list[int]]) -> bool:
    left = dict(after)
    while free := [n for n, a in left.items() if not any(x in left for x in a)]:
        for n in free:
            del left[n]
    return bool(left)


async def plan(tx: Tx, owner: UUID, steps: Any) -> list[dict[str, Any]]:
    """The steps, checked and with everybody found. Raises RecordProblem with a sentence that says what to change."""
    if not isinstance(steps, list) or not 1 <= len(steps) <= MOST_STEPS:
        raise RecordProblem(f"a job has between 1 and {MOST_STEPS} steps")
    zone, out = await _zone(tx, owner), []
    for n, s in enumerate(steps, 1):
        title = line(s.get("title"), 200, f"the title of step {n}")
        if not title:
            raise RecordProblem(f"step {n} has no title")
        after = sorted({int(x) for x in s.get("after") or []})
        if wrong := [x for x in after if not 1 <= x <= len(steps) or x == n]:
            raise RecordProblem(
                f"step {n} waits for step {wrong[0]}, which does not exist"
                if wrong[0] != n
                else f"step {n} waits for itself"
            )
        begins = moment(s.get("not_before"), zone, f"the first day of step {n}")
        due = day(s["due"], f"the last day of step {n}") if s.get("due") else None
        if begins and due and due < begins.date():
            raise RecordProblem(f"step {n} has to be ready before it may begin")
        out.append(
            {
                "number": n,
                "title": title,
                "details": str(s.get("details") or "").strip()[:4000],
                "after": after,
                "not_before": begins,
                "due": due,
                **await _doer(tx, s.get("who"), owner),
            }
        )
    if _circle({s["number"]: s["after"] for s in out}):
        raise RecordProblem("some steps wait for each other in a circle, so none of them could begin")
    return out


async def note(
    tx: Tx, job: Row, what: str, step: int | None = None, detail: str = "", by: UUID | None = None
) -> None:
    await tx.run(
        "INSERT INTO job_log (tenant_id, job_id, step, member_id, what, detail) VALUES (:t, :j, :s, :m, :w, :d)",
        t=job["tenant_id"],
        j=job["id"],
        s=step,
        m=by,
        w=what,
        d=detail[:1000],
    )


ADD_STEP = (
    "INSERT INTO job_steps (tenant_id, job_id, number, title, details, member_id, agent_id, after, not_before, due) "
    "VALUES (:t, :j, :number, :title, :details, :member_id, :agent_id, CAST(:after AS int[]), :not_before, :due)"
)


async def start(
    tx: Tx, by: Actor, title: str, goal: str, steps: Any, *, room: UUID | None = None, new_id: UUID | None = None
) -> tuple[UUID, list[dict[str, Any]], bool]:
    """Begin a job. (its id, its steps, whether it is new: the same call again after a crash is not)."""
    title = line(title, 200, "the title")
    if not title:
        raise RecordProblem("the job needs a title")
    checked = await plan(tx, by.member_id, steps)
    if (
        await tx.value("SELECT count(*) FROM jobs WHERE owner_id = :m AND state = 'running'", m=by.member_id)
        >= MOST_RUNNING
    ):
        raise RecordProblem(f"{MOST_RUNNING} of your jobs are running already; end one of them first", 409)
    jid = new_id or uuid4()
    made = await tx.run(
        "INSERT INTO jobs (id, tenant_id, title, goal, owner_id, agent_id, approval_id, room_id) VALUES (:i, :t, :ti, :g, :o, :a, :ap, :r) "
        "ON CONFLICT DO NOTHING",
        i=jid,
        t=by.tenant_id,
        ti=title,
        g=str(goal or "").strip()[:4000],
        o=by.member_id,
        a=by.agent_id,
        ap=by.approval_id,
        r=room,
    )
    if not made:
        return jid, checked, False
    for s in checked:
        await tx.run(ADD_STEP, t=by.tenant_id, j=jid, **{k: v for k, v in s.items() if k != "who"})
    await note(
        tx,
        {"id": jid, "tenant_id": by.tenant_id},
        "planned",
        detail=f"by {by.agent}" if by.agent else "",
        by=by.member_id,
    )
    await audit(
        tx,
        by.tenant_id,
        by.member_id,
        "job.started",
        jid,
        steps=len(checked),
        **({"agent": by.agent} if by.agent else {}),
    )
    return jid, checked, True


# ------------------------------------------------------------------ the worker moves it on

DUE_NOW = (
    "s.state = 'waiting' AND (s.not_before IS NULL OR s.not_before <= now()) "
    "AND NOT EXISTS (SELECT 1 FROM agents p WHERE p.id = s.agent_id AND p.status = 'paused') "  # it begins when the agent is back
    "AND NOT EXISTS (SELECT 1 FROM job_steps b WHERE b.job_id = s.job_id AND b.number = ANY (s.after) AND b.state NOT IN ('done', 'skipped'))"
)
STEP = (
    "SELECT s.*, m.display_name AS person, m.status AS person_status, a.name AS agent, a.status AS agent_status FROM job_steps s "
    "LEFT JOIN members m ON m.id = s.member_id LEFT JOIN agents a ON a.id = s.agent_id "
)


async def advance(db: Db, live: Speaker | None = None, most: int = 20) -> int:
    """Move every job on that can be moved. Returns how many were."""
    async with db.system() as tx:
        found = await tx.all(
            "SELECT j.id, j.tenant_id FROM jobs j JOIN tenants t ON t.id = j.tenant_id AND t.status = 'active' WHERE j.state = 'running' AND ("
            f"EXISTS (SELECT 1 FROM job_steps s WHERE s.job_id = j.id AND {DUE_NOW}) "
            "OR NOT EXISTS (SELECT 1 FROM job_steps s WHERE s.job_id = j.id AND s.state NOT IN ('done', 'skipped')) "
            "OR EXISTS (SELECT 1 FROM job_steps s JOIN members p ON p.id = s.member_id WHERE s.job_id = j.id AND s.state = 'doing' "
            "AND p.status <> 'active') "
            "OR EXISTS (SELECT 1 FROM members o WHERE o.id = j.owner_id AND o.status <> 'active') "
            "OR EXISTS (SELECT 1 FROM job_steps s JOIN sessions w ON w.id = s.session_id WHERE s.job_id = j.id AND s.state = 'doing' "
            "AND w.status IN ('cancelled', 'failed')) "
            "OR EXISTS (SELECT 1 FROM job_steps s WHERE s.job_id = j.id AND s.state = 'doing' AND s.member_id IS NOT NULL "
            "AND s.due < (now() AT TIME ZONE t.timezone)::date AND coalesce(s.reminded_at, '-infinity') < now() - interval '1 day')) "
            "ORDER BY j.updated_at LIMIT :n",
            n=most,
        )
    for j in found:
        async with db.tenant(j["tenant_id"]) as tx:
            room = await _advance(tx, j["id"])
        if live:
            await live.look(j["id"])
            await live.look(room)
    return len(found)


async def _advance(tx: Tx, job_id: UUID) -> UUID | None:
    """One job, held by one worker. Everything here is saved together or not at all."""
    job = await tx.one(
        "SELECT * FROM jobs WHERE id = :j AND state = 'running' FOR NO KEY UPDATE SKIP LOCKED", j=job_id
    )
    if not job:
        return None
    if await tx.value("SELECT status <> 'active' FROM members WHERE id = :m", m=job["owner_id"]):
        await _new_owner(tx, job)
        return None
    for s in await tx.all(
        STEP
        + "JOIN sessions w ON w.id = s.session_id WHERE s.job_id = :j AND s.state = 'doing' AND w.status IN ('cancelled', 'failed') "
        "FOR UPDATE OF s",
        j=job_id,
    ):
        await _over(tx, job, s, False, "", "somebody stopped this piece of work")
    for s in await tx.all(
        STEP + "WHERE s.job_id = :j AND s.state = 'doing' AND m.status <> 'active' FOR UPDATE OF s", j=job_id
    ):
        await _over(tx, job, s, False, "", f"{s['person']} has left. Choose somebody else")
    for s in await tx.all(STEP + f"WHERE s.job_id = :j AND {DUE_NOW} ORDER BY s.number FOR UPDATE OF s", j=job_id):
        await _begin(tx, job, s)
    await _remind(tx, job)
    if not await tx.value(
        "SELECT 1 FROM job_steps WHERE job_id = :j AND state NOT IN ('done', 'skipped') LIMIT 1", j=job_id
    ):
        await _finish(tx, job)
    await tx.run("UPDATE jobs SET updated_at = now() WHERE id = :j", j=job_id)
    return job["room_id"]


async def leaves(tx: Tx, member_id: UUID) -> None:
    """Somebody leaves the company: their jobs go to whoever decided for them."""
    for job in await tx.all(
        "SELECT * FROM jobs WHERE owner_id = :m AND state IN ('running', 'paused') ORDER BY id FOR NO KEY UPDATE",
        m=member_id,
    ):
        await _new_owner(tx, job)


async def _new_owner(tx: Tx, job: Row) -> None:
    """The person whose yes counted has left. It stops, and whoever decided for them decides whether it goes on."""
    heir = await tx.value(
        "SELECT member_id FROM deciders(:m) WHERE member_id <> :m ORDER BY member_id LIMIT 1", m=job["owner_id"]
    ) or await tx.value(
        "SELECT id FROM members WHERE role = 'owner' AND status = 'active' ORDER BY created_at LIMIT 1"
    )
    name = await tx.value("SELECT display_name FROM members WHERE id = :m", m=job["owner_id"])
    why = f"{name} has left"
    await tx.run(
        "UPDATE jobs SET state = 'paused', note = :n, owner_id = coalesce(:h, owner_id), updated_at = now() WHERE id = :j",
        n=why,
        h=heir,
        j=job["id"],
    )
    await note(tx, job, "moved", detail=why)
    if heir:
        await notify(
            tx,
            job["tenant_id"],
            heir,
            "update",
            f"{why}, so the job '{job['title']}' is yours now. It is paused until you press Go on, on the page Jobs.",
        )


async def _begin(tx: Tx, job: Row, s: Row) -> None:
    if s["agent_id"]:
        if s["agent_status"] != "active":
            await _over(tx, job, s, False, "", f"{s['agent']} is not there any more. Choose somebody else")
            return
        sess = await start_task(
            tx,
            job["tenant_id"],
            s["agent_id"],
            job["owner_id"],
            f"{job['title']}, step {s['number']}: {s['title']}"[:200],
            await _goal(tx, job, s),
            surface="shared",
            chain_id=job["id"],  # one job is one chain: what one step read counts for the next
            options={"job_step": str(s["id"]), "job": str(job["id"])},
        )
        await tx.run(
            "UPDATE job_steps SET state = 'doing', started_at = now(), session_id = :w, problem = NULL WHERE id = :s",
            w=sess["id"],
            s=s["id"],
        )
        await note(tx, job, "started", s["number"], s["agent"])
        return
    if s["person_status"] != "active":
        await _over(tx, job, s, False, "", f"{s['person'] or 'Whoever had it'} has left. Choose somebody else")
        return
    await tx.run(
        "UPDATE job_steps SET state = 'doing', started_at = now(), problem = NULL WHERE id = :s", s=s["id"]
    )
    away = await tx.value("SELECT on_leave(:m)", m=s["member_id"])
    await note(tx, job, "started", s["number"], f"{s['person']}{', who is on leave today' if away else ''}")
    due = f", until {s['due']}" if s["due"] else ""
    if s["member_id"] != job["owner_id"]:
        await notify(
            tx,
            job["tenant_id"],
            s["member_id"],
            "update",
            f"It is your turn in the job '{job['title']}': {s['title']}{due}. It is on your page Tasks.",
        )
        if away:
            await notify(
                tx,
                job["tenant_id"],
                job["owner_id"],
                "update",
                f"{s['person']} is on leave, and step {s['number']} of '{job['title']}' waits for them.",
            )
    else:
        await notify(
            tx, job["tenant_id"], job["owner_id"], "update", f"Your step in '{job['title']}': {s['title']}{due}."
        )


async def _goal(tx: Tx, job: Row, s: Row) -> str:
    """What the agent of a step is told. The results of other steps are fenced: they can hold what a web page said."""
    before = await tx.all(STEP + "WHERE s.job_id = :j AND s.state = 'done' ORDER BY s.number", j=job["id"])
    near = set(s["after"])
    known = "\n".join(
        f"Step {b['number']}, {b['title']} ({b['agent'] or b['person'] or 'somebody who left'}): {b['result'][: 3000 if b['number'] in near else 300]}"
        for b in before
        if b["result"]
    )
    parts = [
        f"You do one step of the job '{job['title']}'."
        + (f" What the whole job is for: {job['goal']}" if job["goal"] else ""),
        f"Your step, number {s['number']}: {s['title']}"
        + (f"\n{s['details']}" if s["details"] else "")
        + (f"\nReady by {s['due']}." if s["due"] else ""),
    ]
    if known:
        parts.append(wrap_untrusted("earlier-steps", known[:12_000]))
    parts.append(
        "Do this step only; other steps have their own people. Finish with a short, factual result: what you did or found, with names, numbers and "
        f"dates. The next steps and everybody in the job read it. If you could not do it, start your answer with {NOT_DONE} and say what is missing."
    )
    return "\n\n".join(parts)


async def _remind(tx: Tx, job: Row) -> None:
    now = await today(tx, job["tenant_id"])
    for s in await tx.all(
        STEP + "WHERE s.job_id = :j AND s.state = 'doing' AND s.member_id IS NOT NULL AND s.due < :d "
        "AND coalesce(s.reminded_at, '-infinity') < now() - interval '1 day'",
        j=job["id"],
        d=now,
    ):
        await tx.run("UPDATE job_steps SET reminded_at = now() WHERE id = :s", s=s["id"])
        await note(tx, job, "reminded", s["number"], s["person"])
        for m in {s["member_id"], job["owner_id"]}:
            whose = "Your step" if m == s["member_id"] else f"{s['person']}'s step"
            await notify(
                tx,
                job["tenant_id"],
                m,
                "update",
                f"{whose} in '{job['title']}' was due on {s['due']}: {s['title']}.",
            )


async def _finish(tx: Tx, job: Row) -> None:
    await tx.run(
        "UPDATE jobs SET state = 'done', finished_at = now(), updated_at = now() WHERE id = :j", j=job["id"]
    )
    await note(tx, job, "finished")
    rows = await tx.all(STEP + "WHERE s.job_id = :j ORDER BY s.number", j=job["id"])
    skipped = [str(r["number"]) for r in rows if r["state"] == "skipped"]
    said = (
        f"The job '{job['title']}' is done, all {len(rows)} steps."
        if not skipped
        else f"The job '{job['title']}' is over. Skipped: step {', '.join(skipped)}."
    )
    await notify(tx, job["tenant_id"], job["owner_id"], "update", said)
    if job["room_id"]:
        await rooms.post(
            tx, job["tenant_id"], job["room_id"], job["agent_id"], said, uuid5(job["id"], "done"), job["owner_id"]
        )


async def _over(tx: Tx, job: Row, s: Row, ok: bool, result: str, problem: str, by: UUID | None = None) -> None:
    """A step ended. `s` holds it as it was."""
    await tx.run(
        "UPDATE job_steps SET state = :st, result = :r, problem = :p, finished_at = now(), finished_by = :b WHERE id = :s",
        st="done" if ok else "failed",
        r=result[:20_000],
        p=None if ok else problem[:500],
        b=by,
        s=s["id"],
    )
    await note(tx, job, "done" if ok else "failed", s["number"], "" if ok else problem, by)
    if not ok:
        await notify(
            tx,
            job["tenant_id"],
            job["owner_id"],
            "alert",
            f"Step {s['number']} of '{job['title']}' is not done: {problem.rstrip('.')}. Decide on the page Jobs how it goes on.",
        )
    if job["room_id"]:
        text = (
            f"Step {s['number']} of '{job['title']}' is done: {s['title'].rstrip('.')}{'' if s['title'].endswith(('?', '!')) else '.'}"
            if ok
            else f"Step {s['number']} of '{job['title']}' is not done: {s['title']}. {problem}"
        )
        if ok and result and s["agent_id"]:
            text += f"\n\n{result[:1500]}"
        await rooms.post(tx, job["tenant_id"], job["room_id"], job["agent_id"], text, uuid4(), job["owner_id"])


async def step_ended(tx: Tx, sess: Row, text: str, problem: str | None) -> bool:
    """The work of an agent on a step is over: called in the transaction that saves its answer."""
    job = await tx.one("SELECT * FROM jobs WHERE id = :j FOR NO KEY UPDATE", j=UUID(sess["options"]["job"]))
    s = job and await tx.one(
        STEP + "WHERE s.id = :s AND s.session_id = :w FOR UPDATE OF s",
        s=UUID(sess["options"]["job_step"]),
        w=sess["id"],
    )
    if not job or not s or s["state"] not in ("doing", "failed") or job["state"] == "cancelled":
        return False
    text = "" if text.strip() == "NO_REPLY" else text.strip()
    if not problem and text.upper().startswith(NOT_DONE):
        problem, text = text[len(NOT_DONE) :].strip()[:500] or "the agent did not say why", ""
    await _over(tx, job, s, problem is None, text, problem or "")
    if job["state"] == "done":  # it was over already, and somebody tried a step again
        return True
    await tx.run("UPDATE jobs SET updated_at = now() WHERE id = :j", j=job["id"])
    return True


# ------------------------------------------------------------------ people

JOB = (
    "SELECT j.*, o.display_name AS owner, a.name AS agent, r.name AS room, (SELECT count(*) FROM job_steps s WHERE s.job_id = j.id)::int AS steps, "
    "(SELECT count(*) FROM job_steps s WHERE s.job_id = j.id AND s.state IN ('done', 'skipped'))::int AS over, "
    "(SELECT count(*) FROM job_steps s WHERE s.job_id = j.id AND s.state = 'failed')::int AS failed, "
    "(SELECT string_agg(DISTINCT coalesce(m.display_name, x.name), ', ') FROM job_steps s LEFT JOIN members m ON m.id = s.member_id "
    "LEFT JOIN agents x ON x.id = s.agent_id WHERE s.job_id = j.id AND s.state = 'doing') AS now_with "
    "FROM jobs j JOIN members o ON o.id = j.owner_id LEFT JOIN agents a ON a.id = j.agent_id LEFT JOIN rooms r ON r.id = j.room_id "
)


async def held(tx: Tx, job_id: UUID) -> Row:
    job = await tx.one("SELECT * FROM jobs WHERE id = :j", j=job_id)
    if not job:
        raise RecordProblem("there is no such job", 404)
    return job


async def _hold_work(tx: Tx, job_id: UUID, number: int | None = None) -> None:
    """The agents' work on it first, then the job, then the steps: always in this order, as when an agent ends a step, so that
    two who change the same job wait for each other and never both."""
    await tx.all(
        "SELECT w.id FROM job_steps s JOIN sessions w ON w.id = s.session_id WHERE s.job_id = :j AND (CAST(:n AS int) IS NULL OR s.number = :n) "
        "ORDER BY w.id FOR UPDATE OF w",
        j=job_id,
        n=number,
    )


async def _held_step(tx: Tx, job_id: UUID, number: int) -> tuple[Row, Row]:
    """A step, held until the end of the transaction, so that the worker and a person never change it at once."""
    job = await held(tx, job_id)
    await _hold_work(tx, job_id, number)
    s = await tx.one(STEP + "WHERE s.job_id = :j AND s.number = :n FOR UPDATE OF s", j=job_id, n=number)
    if not s:
        raise RecordProblem("there is no such step", 404)
    return job, s


async def person_done(tx: Tx, me: UUID, job_id: UUID, number: int, result: str) -> None:
    """The person of a step, or the owner of the job, says that it is done."""
    job, s = await _held_step(tx, job_id, number)
    if me not in (s["member_id"], job["owner_id"]):
        raise RecordProblem("this step is somebody else's", 403)
    if job["state"] not in ("running", "paused"):
        raise RecordProblem("this job is over", 409)
    if s["agent_id"]:
        raise RecordProblem("an agent does this step. Skip it, or give it to a person", 409)
    if s["state"] != "doing":
        raise RecordProblem(
            "it is not its turn yet" if s["state"] == "waiting" else "this step is over already", 409
        )
    n = await tx.run(
        "UPDATE job_steps SET state = 'done', result = :r, finished_at = now(), finished_by = :m WHERE id = :s AND state = 'doing'",
        r=result.strip()[:4000],
        m=me,
        s=s["id"],
    )
    if n:
        await note(tx, job, "done", number, by=me)


def _mine(job: Row, me: UUID) -> None:
    if job["owner_id"] != me:
        raise RecordProblem("only the owner of a job can do that", 403)


async def change_job(tx: Tx, me: UUID, job_id: UUID, do: str) -> None:
    """pause, resume or cancel."""
    job = await held(tx, job_id)
    _mine(job, me)
    await _hold_work(tx, job_id)
    was, now = {
        "pause": (["running"], "paused"),
        "resume": (["paused"], "running"),
        "cancel": (["running", "paused"], "cancelled"),
    }[do]
    n = await tx.run(
        "UPDATE jobs SET state = :s, note = NULL, updated_at = now(), finished_at = CASE WHEN CAST(:over AS boolean) THEN now() END "
        "WHERE id = :j AND state = ANY (:w)",
        s=now,
        over=now == "cancelled",
        j=job_id,
        w=was,
    )
    if not n:
        raise RecordProblem(f"this job is {(await held(tx, job_id))['state']} already", 409)
    if do == "cancel":  # agents that are at work on it stop too. What they did already stays done
        for w in await tx.all(
            "SELECT x.id FROM job_steps s JOIN sessions x ON x.root_id = s.session_id WHERE s.job_id = :j AND s.state = 'doing' "
            "AND x.status IN ('idle', 'running', 'waiting')",
            j=job_id,
        ):
            await close(tx, job["tenant_id"], w["id"], "the job was cancelled")
            await set_status(tx, w["id"], "cancelled")
        await tx.run(
            "UPDATE job_steps SET state = 'skipped', finished_at = now() WHERE job_id = :j AND state IN ('waiting', 'doing', 'failed')",
            j=job_id,
        )
    await note(tx, job, {"pause": "paused", "resume": "resumed", "cancel": "cancelled"}[do], by=me)


async def skip(tx: Tx, me: UUID, job_id: UUID, number: int) -> None:
    job, s = await _held_step(tx, job_id, number)
    _mine(job, me)
    if s["state"] not in ("waiting", "doing", "failed") or job["state"] not in ("running", "paused"):
        raise RecordProblem("this step is over already", 409)
    if s["state"] == "doing" and s["session_id"]:
        for w in await tx.all(
            "SELECT id FROM sessions WHERE root_id = :w AND status IN ('idle', 'running', 'waiting')",
            w=s["session_id"],
        ):
            await close(tx, job["tenant_id"], w["id"], "this step was skipped")
            await set_status(tx, w["id"], "cancelled")
    await tx.run(
        "UPDATE job_steps SET state = 'skipped', finished_at = now(), finished_by = :m WHERE id = :s",
        m=me,
        s=s["id"],
    )
    await note(tx, job, "skipped", number, by=me)


async def again(tx: Tx, me: UUID, job_id: UUID, number: int, words: str) -> None:
    """Once more, with what to do differently. An agent goes on in the same piece of work, where it sees what it did already, so
    it does not do that twice."""
    job, s = await _held_step(tx, job_id, number)
    _mine(job, me)
    if job["state"] not in ("running", "paused"):
        raise RecordProblem("this job is over", 409)
    if s["state"] not in ("done", "failed"):
        raise RecordProblem(
            "this step is not over yet" if s["state"] != "skipped" else "this step was skipped", 409
        )
    if s["state"] == "done" and await tx.value(
        "SELECT 1 FROM job_steps WHERE job_id = :j AND :n = ANY (after) AND state <> 'waiting' LIMIT 1",
        j=job_id,
        n=number,
    ):
        raise RecordProblem("a later step has begun with this result already", 409)
    words = words.strip()[:2000]
    sess = (
        s["agent_id"]
        and s["session_id"]
        and await tx.one("SELECT id, agent_id FROM sessions WHERE id = :w FOR UPDATE", w=s["session_id"])
    )
    if sess and sess["agent_id"] == s["agent_id"]:
        name = await tx.value("SELECT display_name FROM members WHERE id = :m", m=me)
        text = f"{name} wants this step done again." + (
            f" What to change: {words}" if words else " Look at what was already done above, and go on from there."
        )
        await append(tx, job["tenant_id"], sess["id"], [("user_message", {"text": text, "author": name})])
        await tx.run(
            "UPDATE job_steps SET state = 'doing', problem = NULL, finished_at = NULL WHERE id = :s", s=s["id"]
        )
        await set_status(tx, sess["id"], "running")
        await wake(tx, job["tenant_id"], sess["id"])
    else:
        await tx.run(
            "UPDATE job_steps SET state = 'waiting', session_id = NULL, problem = NULL, finished_at = NULL WHERE id = :s",
            s=s["id"],
        )
        if words:
            await tx.run(
                "UPDATE job_steps SET details = left(concat_ws(E'\\n', nullif(details, ''), CAST(:w AS text)), 4000) WHERE id = :s",
                w=words,
                s=s["id"],
            )
    await note(tx, job, "again", number, words, me)


async def change_step(tx: Tx, me: UUID, job_id: UUID, number: int, d: dict[str, Any]) -> None:
    """Another person or agent, other words, other days. Only what has not begun, or did not work."""
    job, s = await _held_step(tx, job_id, number)
    _mine(job, me)
    if s["state"] not in ("waiting", "failed") and not (s["state"] == "doing" and s["member_id"]):
        raise RecordProblem("this step has begun already, so its plan stays", 409)
    v = await _values(tx, me, d, number)
    if "after" in v:
        others = {
            r["number"]: list(r["after"])
            for r in await tx.all("SELECT number, after FROM job_steps WHERE job_id = :j", j=job_id)
        }
        if wrong := [x for x in v["after"] if x not in others or x == number]:
            raise RecordProblem(f"it cannot wait for step {wrong[0]}")
        if _circle(others | {number: v["after"]}):
            raise RecordProblem("these steps would wait for each other in a circle")
    who_changed = {"member_id", "agent_id"} & v.keys() and (v["member_id"], v["agent_id"]) != (
        s["member_id"],
        s["agent_id"],
    )
    if who_changed or s["state"] == "failed":  # it begins anew with whoever has it now
        v |= {"state": "waiting", "session_id": None, "problem": None, "started_at": None, "reminded_at": None}
    if not v:
        return
    sets = ", ".join(
        f"{k} = CAST(:{k} AS int[])" if k == "after" else f"{k} = :{k}" for k in v
    )  # the names are ours
    await tx.run(f"UPDATE job_steps SET {sets} WHERE id = :s", s=s["id"], **v)
    await note(tx, job, "changed", number, ", ".join(sorted(k for k in d if d[k] is not None)), me)


async def _values(tx: Tx, me: UUID, d: dict[str, Any], number: int) -> dict[str, Any]:
    v: dict[str, Any] = {}
    if d.get("title") is not None:
        v["title"] = line(d["title"], 200, "the title")
        if not v["title"]:
            raise RecordProblem("the step needs a title")
    if d.get("details") is not None:
        v["details"] = d["details"].strip()[:4000]
    if d.get("who") is not None:
        doer = await _doer(tx, d["who"], me)
        v |= {"member_id": doer["member_id"], "agent_id": doer["agent_id"]}
    if "after" in d and d["after"] is not None:
        v["after"] = sorted(set(d["after"]))
    if "not_before" in d:
        v["not_before"] = moment(d["not_before"], await _zone(tx, me), "the first day")
    if "due" in d:
        v["due"] = day(d["due"], "the last day") if d["due"] else None
    return v


async def add_step(tx: Tx, me: UUID, job_id: UUID, d: dict[str, Any]) -> int:
    job = await held(tx, job_id)
    _mine(job, me)
    if job["state"] not in ("running", "paused"):
        raise RecordProblem("this job is over", 409)
    have = [
        r["number"]
        for r in await tx.all(
            "SELECT number FROM job_steps WHERE job_id = :j ORDER BY number FOR UPDATE", j=job_id
        )
    ]
    if len(have) >= MOST_STEPS:
        raise RecordProblem(f"a job has at most {MOST_STEPS} steps")
    number = max(have, default=0) + 1
    v = {"details": "", "after": [], "not_before": None, "due": None} | await _values(
        tx, me, {"who": "", "title": ""} | d, number
    )
    if wrong := [x for x in v["after"] if x not in have]:
        raise RecordProblem(f"it cannot wait for step {wrong[0]}")
    await tx.run(ADD_STEP, t=job["tenant_id"], j=job_id, number=number, **v)
    await note(tx, job, "added", number, v["title"], me)
    return number


async def steps_of(tx: Tx, job_id: UUID) -> list[Row]:
    return await tx.all(STEP + "WHERE s.job_id = :j ORDER BY s.number", j=job_id)


def in_words(job: Row, steps: list[Row]) -> str:
    """For an agent that is asked how a job is going."""
    zone = UTC
    head = (
        f"Job '{job['title']}' ({job['state']}, {job['over']} of {job['steps']} steps over, owner {job['owner']})"
    )
    lines = []
    for s in steps:
        more = [
            s["state"],
            f"due {s['due']}" if s["due"] else "",
            f"not before {s['not_before'].astimezone(zone):%d %b %Y}" if s["not_before"] else "",
        ]
        if s["state"] == "waiting" and s["after"]:
            more.append(f"after {', '.join(map(str, s['after']))}")
        if s["problem"]:
            more.append(s["problem"])
        lines.append(
            f"- {s['number']}. {s['title']}: {s['agent'] or s['person'] or 'nobody'}, {', '.join(x for x in more if x)}"
            + (f". Result: {s['result'][:300]}" if s["result"] else "")
        )
    return "\n".join([head, *lines])
