"""Search in one person's own earlier conversations, for the tool search_chats.

It runs here and not in the worker because what it finds may be private, for example something an agent read in the
person's own mail last week. The guard marks the work as having read private data, so opening a new web site asks first.
"""

from __future__ import annotations

from app.db import Tx
from app.guard.context import Ctx
from app.memory import words
from app.text import clean

EACH, MOST = 600, 6


async def search(tx: Tx, ctx: Ctx, asked: str) -> str:
    wanted = sorted(words(asked))[:8]
    if not wanted:
        return "Name a few words that were probably used."
    rows = await tx.all(
        # Only conversations that this person started, and never the one we are in: the agent has that already.
        "SELECT m.content, m.created_at, m.author_kind, coalesce(a.name, 'The agent') AS agent, t.title, "
        "(SELECT count(*) FROM unnest(CAST(:w AS text[])) x WHERE strpos(lower(m.content), x) > 0) AS hits "
        "FROM messages m JOIN threads t ON t.id = m.thread_id LEFT JOIN agents a ON a.id = t.agent_id "
        "WHERE t.created_by = :m AND t.surface = 'private' AND t.id IS DISTINCT FROM CAST(:here AS uuid) "
        "AND lower(m.content) LIKE ANY(:like) ORDER BY hits DESC, m.created_at DESC LIMIT :n",
        w=wanted,
        like=[f"%{w}%" for w in wanted],
        m=ctx.member_id,
        here=ctx.session["thread_id"],
        n=MOST,
    )
    if not rows:
        return "Nothing was said about that in earlier conversations."
    out = []
    for r in rows:
        who = "Your human" if r["author_kind"] == "member" else r["agent"]
        text = clean(" ".join(r["content"].split()))
        at = max(min((p for w in wanted if (p := text.lower().find(w)) >= 0), default=0) - 150, 0)
        part = ("..." if at else "") + text[at : at + EACH] + ("..." if len(text) > at + EACH else "")
        out.append(f'[{r["created_at"]:%d %b %Y}, conversation "{r["title"] or "untitled"}"] {who}: {part}')
    return "\n".join(out)
