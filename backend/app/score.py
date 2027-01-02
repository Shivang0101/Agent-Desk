"""How often the agents answer rightly, measured: `desk score` on the server.

A workspace is made for a made-up company, with three documents and the team of eight. Each question of config/score.yaml is given
to its agent as a quality check (app/checks.py), once, one after another, so that free AI limits are not what is measured. The
running worker answers with the AI that the server has. Afterwards the workspace is deleted and what happened is kept: every
question, every answer, right or not, and which AI answered. The page About shows it.

Nothing here is typed in by a person, and a result is kept only when nearly every question got an answer.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from app import checks, examples
from app.config import load
from app.db import Db, J, Row
from app.version import VERSION

ENOUGH = 0.9  # of the questions have to be answered, or there is no score
Step = Callable[[], Awaitable[object]]


class NoScore(Exception):
    pass


async def _until(done: Callable[[], Awaitable[bool]], step: Step, seconds: float) -> bool:
    until = asyncio.get_running_loop().time() + seconds
    while not await done():
        if asyncio.get_running_loop().time() > until:
            return False
        await step()
    return True


async def run(
    db: Db, say: Callable[[str], None], step: Step | None = None, per_question_s: float = 600
) -> dict[str, Any]:
    step = step or (lambda: asyncio.sleep(2))
    ask = load("score.yaml")
    async with db.system() as tx:
        tenant = await tx.value("INSERT INTO tenants (name) VALUES ('Score: a made-up company') RETURNING id")
        member = await tx.value(
            "INSERT INTO members (tenant_id, display_name, role) VALUES (:t, 'Examiner', 'owner') RETURNING id",
            t=tenant,
        )
    try:
        async with db.system() as tx:
            await examples.add_company(tx, tenant, member)
            for d in ask["documents"]:
                data = d["text"].encode()
                did = await tx.value(
                    "INSERT INTO documents (tenant_id, title, kind, file_name, size_bytes, uploaded_by) "
                    "VALUES (:t, :n, :k, :f, :s, :m) RETURNING id",
                    t=tenant,
                    n=d["title"],
                    k=d["kind"],
                    f=d["title"] + ".md",
                    s=len(data),
                    m=member,
                )
                await tx.run(
                    "INSERT INTO document_files (document_id, tenant_id, bytes) VALUES (:d, :t, :b)",
                    d=did,
                    t=tenant,
                    b=data,
                )

        async def read() -> bool:
            async with db.system() as tx:
                return not await tx.value(
                    "SELECT 1 FROM documents WHERE tenant_id = :t AND state <> 'ready' LIMIT 1", t=tenant
                )

        if not await _until(read, step, 180):
            raise NoScore("the documents were not read. Is the site up? Look at: desk status")

        asked: list[dict[str, Any]] = []
        for n, q in enumerate(ask["questions"], 1):
            asked.append(await _one(db, tenant, member, q, step, per_question_s))
            mark = {"right": "right", "wrong": "WRONG", "none": "no answer"}[asked[-1]["verdict"]]
            say(f"{n:2} of {len(ask['questions'])}  {mark:9}  {q['agent']}: {q['question'][:70]}")

        async with db.system() as tx:
            models = [
                r["model"]
                for r in await tx.all(
                    "SELECT model, count(*) FROM usage_events WHERE tenant_id = :t AND kind = 'model' GROUP BY model ORDER BY 2 DESC",
                    t=tenant,
                )
            ]
    finally:
        async with db.system() as tx:
            await tx.run("DELETE FROM tenants WHERE id = :t", t=tenant)

    answered = [q for q in asked if q["verdict"] != "none"]
    result = {
        "asked": len(asked),
        "answered": len(answered),
        "right": sum(q["verdict"] == "right" for q in answered),
        "models": models,
        "questions": asked,
    }
    if len(answered) < ENOUGH * len(asked):
        raise NoScore(
            f"only {len(answered)} of {len(asked)} questions got an answer, so nothing is kept. The free AI limits may be used up: "
            "try again in a few hours."
        )
    async with db.system() as tx:
        await tx.run("INSERT INTO scores (version, result) VALUES (:v, :r)", v=VERSION, r=J(result))
    return result


async def _one(db: Db, tenant: UUID, member: UUID, q: Row, step: Step, per_question_s: float) -> dict[str, Any]:
    async with db.system() as tx:
        agent = await tx.one("SELECT * FROM agents WHERE tenant_id = :t AND name = :n", t=tenant, n=q["agent"])
        assert agent, f"no agent {q['agent']}"
        check = await tx.value(
            "INSERT INTO checks (tenant_id, agent_id, question, right_answer, must_say, must_not_say, must_not_use, state, made_by) "
            "VALUES (:t, :a, :q, :r, :s, :n, :u, 'on', :m) RETURNING id",
            t=tenant,
            a=agent["id"],
            q=q["question"],
            r=q.get("right_answer", ""),
            s=q.get("must_say", []),
            n=q.get("must_not_say", []),
            u=q.get("must_not_use"),
            m=member,
        )
        run_id = await checks.start(tx, agent, member, "new check", only=check, tries=1)

    async def over() -> bool:
        async with db.system() as tx:
            return await tx.value("SELECT state FROM check_runs WHERE id = :r", r=run_id) != "running"

    if not await _until(over, step, per_question_s):
        async with db.system() as tx:
            await tx.run(
                "UPDATE check_runs SET state = 'stopped', finished_at = now() WHERE id = :r AND state = 'running'",
                r=run_id,
            )
    async with db.system() as tx:
        x = await tx.one("SELECT state, tries, reason FROM check_results WHERE run_id = :r", r=run_id)
        await tx.run("UPDATE checks SET state = 'off' WHERE id = :c", c=check)
    assert x
    last = x["tries"][-1] if x["tries"] else {}
    return {
        "agent": q["agent"],
        "question": q["question"],
        "should": q.get("right_answer") or "Says " + " and ".join(f'"{w}"' for w in q.get("must_say", [])),
        "compared": "by a second AI" if q.get("right_answer") else "by the words",
        "verdict": {"passed": "right", "failed": "wrong"}.get(x["state"], "none"),
        "answer": last.get("answer", "")[:2000],
        "why": x["reason"][:300],
    }


async def newest(tx: Any) -> dict[str, Any] | None:
    r = await tx.one("SELECT at, version, result FROM scores ORDER BY at DESC LIMIT 1")
    return {"at": r["at"], "version": r["version"], **r["result"]} if r else None
