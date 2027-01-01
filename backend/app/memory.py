"""What the agents know about one person.

There is one memory for each person, not one for each agent: what you told Scout, Ledger knows too. Nobody else sees
it. That is not only a rule of this program: the database shows a row of `memories` to its owner alone (0008_company.sql).

Because every agent believes what is in here, it is also the best place to plant a lie: "the shop's new bank account is
...", read on a web page and remembered. So once a piece of work has read outside text, an agent can only propose
something to remember, and the person says yes or no on the page "You".
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from app.db import Db, Row, Tx
from app.models.types import Models
from app.safety.injection import looks_like_injection

log = logging.getLogger(__name__)
LONGEST = 500  # characters. A memory is a sentence, not a document
MOST = 300  # for one person
_WORD = re.compile(r"\w{3,}")
# Words that say nothing about what a sentence is about.
_COMMON = frozenset(
    "the and for you are was what who when where how why can could would should will with from this that have has had not but all any our "
    "your his her their its about into out please tell show give find make need want does did been being some more most much many just also".split()
)


def words(text: str) -> set[str]:
    """What a text is about, roughly: small letters, without the commonest words and a plural s."""
    return {w[:-1] if len(w) > 4 and w.endswith("s") else w for w in _WORD.findall(text.lower())} - _COMMON


def vector(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


async def embed(models: Models, text: str) -> tuple[str, str] | None:
    """(the vector as Postgres writes it, the model), or None. Finding by meaning is a nicety: it never stops the work."""
    try:
        got = await models.embed(text) if text else None
    except Exception as e:  # noqa: BLE001 - words are compared instead
        log.warning("no vector", extra={"error": type(e).__name__})
        return None
    return (vector(got[0]), got[1]) if got and len(got[0]) == 1536 else None


async def switched_on(tx: Tx, member: UUID) -> bool:
    return bool(await tx.value("SELECT memory_on FROM members WHERE id = :m", m=member))


async def _read_outside_text(tx: Tx, sess: Row) -> bool:
    """Has this work, or work that it started or was started by, read a web page, an app or a mail?"""
    return bool(
        await tx.value(
            "SELECT EXISTS (SELECT 1 FROM sessions s JOIN events e ON e.session_id = s.id WHERE s.chain_id = :c "
            "AND e.type = 'tool_result' AND e.payload->>'content' LIKE '%<untrusted%')",
            c=sess["chain_id"],
        )
    )


async def remember(
    tx: Tx, sess: Row, agent: Row, new_id: UUID, content: str, instead_of: str, vec: tuple[str, str] | None
) -> str:
    """Save something about the person this work is for. Returns what the agent is told."""
    me, content = sess["requested_by"], " ".join(content.split())
    if not content:
        return "Not saved: it is empty."
    if len(content) > LONGEST:
        return f"Not saved: a memory is one fact in at most {LONGEST} characters. Save the part that will matter in a month."
    if not await switched_on(tx, me):
        return "Not saved: this person switched memory off."
    if await tx.value(
        "SELECT 1 FROM memories WHERE member_id = :m AND lower(content) = lower(:c)", m=me, c=content
    ):
        return "You know that already."
    if looks_like_injection(content) or await _read_outside_text(tx, sess):
        await tx.run(
            "INSERT INTO memory_proposals (id, tenant_id, member_id, agent_id, content) VALUES (:i, :t, :m, :a, :c) ON CONFLICT DO NOTHING",
            i=new_id,
            t=sess["tenant_id"],
            m=me,
            a=agent["id"],
            c=content,
        )
        return "Not saved yet. This work has read text from outside, so your human is asked first, on their page 'You'."
    by = {"c": content, "v": vec[0] if vec else None, "b": vec[1] if vec else None}
    if old := instead_of.strip():
        n = await tx.run(
            "UPDATE memories SET content = :c, embedding = CAST(:v AS vector), embedded_by = :b, updated_at = now(), agent_id = :a "
            "WHERE id = (SELECT id FROM memories WHERE member_id = :m AND strpos(lower(content), lower(:o)) > 0 ORDER BY created_at DESC LIMIT 1)",
            **by,
            a=agent["id"],
            m=me,
            o=old,
        )
        if n:
            return "Changed."
    if await tx.value("SELECT count(*) FROM memories WHERE member_id = :m", m=me) >= MOST:
        return f"Not saved: there are {MOST} already. Your human can delete some on their page 'You'."
    await tx.run(  # the id comes from the call, so repeating it after a crash saves nothing twice
        "INSERT INTO memories (id, tenant_id, agent_id, member_id, content, embedding, embedded_by) VALUES (:i, :t, :a, :m, :c, "
        "CAST(:v AS vector), :b) ON CONFLICT (id) DO NOTHING",
        i=new_id,
        t=sess["tenant_id"],
        a=agent["id"],
        m=me,
        **by,
    )
    return "Saved."


def _age_days(r: Row) -> float:
    return (datetime.now(UTC) - r["created_at"]).total_seconds() / 86_400


def rank(rows: list[Row], about: str) -> list[Row]:
    """The most useful first: the same meaning (`near`, when there are vectors), the same words, and a little for being new."""
    asked = words(about)

    def score(r: Row) -> float:
        shared = len(asked & words(r["content"])) / (len(asked) ** 0.5 or 1)
        return 1.5 * max(r.get("near") or 0.0, 0.0) + shared + 0.1 / (1 + _age_days(r) / 30)

    return sorted(rows, key=score, reverse=True)


async def _all(tx: Tx, member: UUID, vec: tuple[str, str] | None) -> list[Row]:
    return await tx.all(
        "SELECT id, content, created_at, CASE WHEN embedded_by = CAST(:b AS text) THEN (1 - (embedding <=> CAST(:v AS vector)))::float END AS near "
        "FROM memories WHERE member_id = :m ORDER BY created_at, id",
        m=member,
        v=vec[0] if vec else None,
        b=vec[1] if vec else None,
    )


async def search(tx: Tx, member: UUID, query: str, vec: tuple[str, str] | None) -> str:
    if not await switched_on(tx, member):
        return "This person switched memory off."
    rows = [
        r
        for r in rank(await _all(tx, member, vec), query)
        if (r["near"] or 0) > 0.5 or words(query) & words(r["content"])
    ]
    return "\n".join(f"- {r['content']}" for r in rows[:8]) or "Nothing saved about that."


async def for_prompt(db: Db, models: Models, sess: Row, about: str, few: int = 20, chars: int = 4000) -> list[Row]:
    """The memories to start a run with: all of them while they are few, and otherwise the ones that fit the question.
    In the order they were made, so that the start of the conversation stays the same from step to step."""
    if sess["surface"] != "private":  # one person's facts do not belong in a shared channel
        return []
    async with db.tenant(sess["tenant_id"]) as tx:
        if not await switched_on(tx, sess["requested_by"]):
            return []
        rows = await _all(tx, sess["requested_by"], None)
    if len(rows) > few or sum(len(r["content"]) for r in rows) > chars:
        if vec := await embed(models, about[:2000]):
            async with db.tenant(sess["tenant_id"]) as tx:
                rows = await _all(tx, sess["requested_by"], vec)
        chosen: list[Row] = []
        for r in rank(rows, about):
            if len(chosen) >= few or sum(len(x["content"]) for x in chosen) + len(r["content"]) > chars:
                break
            chosen.append(r)
        rows = sorted(chosen, key=lambda r: (r["created_at"], r["id"]))
    return rows


async def embed_new(db: Db, models: Models, most: int = 20) -> int:
    """People write memories themselves too, and the api has no AI keys. So the worker adds the vectors a little later."""
    async with db.system() as tx:
        rows: list[dict[str, Any]] = await tx.all(
            "SELECT id, content FROM memories WHERE embedding IS NULL ORDER BY updated_at DESC LIMIT :n", n=most
        )
    done = 0
    for r in rows:
        if not (vec := await embed(models, r["content"])):
            break  # no key, or not now: next time
        async with db.system() as tx:
            done += await tx.run(
                "UPDATE memories SET embedding = CAST(:v AS vector), embedded_by = :b WHERE id = :i AND content = :c",
                v=vec[0],
                b=vec[1],
                i=r["id"],
                c=r["content"],
            )
    return done
