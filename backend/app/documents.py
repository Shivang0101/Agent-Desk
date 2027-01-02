"""Company documents, and answering from them.

An admin uploads a file. The worker takes the text out of it (app/extract.py), cuts it into pieces that remember their
page, and swaps them in at once, so a new version is never half there. An agent looks for the pieces that fit a question,
by their words and, when there is an embedding model, by their meaning.

Each piece carries its mark, such as [Leave policy, page 2]. An agent is told to copy the mark behind what it says.
Models also invent marks, so the program looks up every one in what the agent really read before the page shows it as a
source (`sources` below).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

from app.db import Db, Row, Tx, notify
from app.memory import vector, words
from app.models.types import Models
from app.safety.injection import wrap_untrusted
from app.text import clean, usual

log = logging.getLogger(__name__)
KINDS = {"policy": "policy", "prices": "price list", "guide": "guide", "other": "document"}
LARGEST = 5_000_000  # bytes of one file
MOST = 300  # documents in one workspace
PIECE = 900  # characters. Enough for a rule with its exceptions, small enough to give an agent five of them
FOUND, FOUND_CHARS = 6, 6000
SAFE_NAME = re.compile(r"[\[\]\r\n#]+")


def title_of(text: str) -> str:
    """A title goes into marks, so it holds none of the characters that a mark is made of."""
    return " ".join(SAFE_NAME.sub(" ", clean(text)).split())[:120]


# ------------------------------------------------------------------ reading a file


async def extract(name: str, data: bytes, within_s: float = 45) -> dict[str, Any]:
    """In a process of its own that knows no keys (see extract.py)."""
    p = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(Path(__file__).with_name("extract.py")), name,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env={},
    )  # fmt: skip
    try:
        out, _ = await asyncio.wait_for(p.communicate(data), within_s)
        return json.loads(out)
    except TimeoutError:
        return {"problem": "it took too long to read this file"}
    except ValueError:  # it was killed: too much memory, or too long
        return {"problem": "this file needs too much memory or time to read"}
    finally:
        with contextlib.suppress(ProcessLookupError):
            p.kill()
        await p.wait()


def _split(text: str, most: int) -> list[str]:
    """Along lines, then sentences, then words, whichever keeps a part short enough."""
    if len(text) <= most:
        return [text]
    for sep in (r"(?<=\n)", r"(?<=[.!?;]) ", r" "):
        parts, now = [], ""
        for x in re.split(sep, text):
            if now and len(now) + len(x) + 1 > most:
                parts.append(now.strip())
                now = ""
            now += x if sep.startswith("(?<=\\n)") else f" {x}" if now else x
        parts.append(now.strip())
        if len(parts) > 1 and all(len(p) <= most for p in parts):
            return [p for p in parts if p]
    return [text[i : i + most] for i in range(0, len(text), most)]


def pieces(pages: list[list[list[str]]]) -> list[dict[str, Any]]:
    """What is looked up: text under one heading on one page, never more than a few paragraphs."""
    out: list[dict[str, Any]] = []
    heading = ""
    for n, page in enumerate(pages, 1):
        now = ""

        def keep(under: str, n: int = n) -> None:
            nonlocal now
            if now.strip():
                out.append({"page": n, "seq": len(out), "heading": under[:200], "content": now.strip()})
            now = ""

        for i, (kind, text) in enumerate(page):
            if kind == "h":
                keep(heading)
                heading = text
                if all(k == "h" for k, _ in page[i:]):  # nothing follows it here: it is text itself
                    now = text
                continue
            for part in _split(text, PIECE):
                if now and len(now) + len(part) > PIECE:
                    keep(heading)
                now += ("\n" if kind == "row" else "\n\n") * bool(now) + part
        keep(heading)
    return out


async def read_new(db: Db) -> int:
    """Read one file that was uploaded. True when there may be more."""
    async with db.system() as tx:
        f = await tx.one(
            "UPDATE document_files SET taken_at = now(), attempts = attempts + 1 WHERE document_id = (SELECT document_id FROM document_files "
            "WHERE taken_at IS NULL OR taken_at < now() - interval '2 minutes' ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED) "
            "RETURNING document_id, tenant_id, bytes, attempts, created_at"
        )
        if not f:
            return 0
        d = await tx.one("SELECT title, file_name FROM documents WHERE id = :d", d=f["document_id"])
    assert d
    got = (
        await extract(d["file_name"], bytes(f["bytes"]))
        if f["attempts"] <= 3
        else {"problem": "reading this file failed three times"}
    )
    rows = pieces(clean(got["pages"])) if got.get("pages") else []
    async with db.tenant(f["tenant_id"]) as tx:
        doc = await tx.one("SELECT * FROM documents WHERE id = :d FOR UPDATE", d=f["document_id"])
        gone = await tx.run(  # not when a newer file arrived meanwhile: that one is read next
            "DELETE FROM document_files WHERE document_id = :d AND created_at = :c",
            d=f["document_id"],
            c=f["created_at"],
        )
        if not doc or not gone:
            return 1
        if not rows:
            old = await tx.value("SELECT count(*) FROM document_pieces WHERE document_id = :d", d=doc["id"])
            problem = got.get("problem") or "there is no text in this file"
            await tx.run(
                "UPDATE documents SET state = 'failed', problem = :p WHERE id = :d",
                p=problem[:300],
                d=doc["id"],
            )
            if doc["uploaded_by"]:
                kept = " Agents still answer from the version before." if old else ""
                await notify(
                    tx,
                    f["tenant_id"],
                    doc["uploaded_by"],
                    "update",
                    f'"{doc["title"]}" was not read: {problem}.{kept}',
                )
            return 1
        await tx.run("DELETE FROM document_pieces WHERE document_id = :d", d=doc["id"])
        await tx.many(
            "INSERT INTO document_pieces (tenant_id, document_id, page, seq, heading, content, search) VALUES (:t, :d, :page, :seq, :heading, "
            ":content, setweight(to_tsvector('english', :about), 'A') || to_tsvector('english', :content))",
            [r | {"t": f["tenant_id"], "d": doc["id"], "about": f"{doc['title']} {r['heading']}"} for r in rows],
        )
        await tx.run(
            "UPDATE documents SET state = 'ready', problem = NULL, pages = :n WHERE id = :d",
            n=len(got["pages"]),
            d=doc["id"],
        )
    log.info("document read", extra={"document_id": str(f["document_id"]), "pieces": len(rows)})
    return 1


async def embed_new(db: Db, models: Models, most: int = 64) -> int:
    async with db.system() as tx:
        rows = await tx.all(
            "SELECT p.id, d.title, p.heading, p.content FROM document_pieces p JOIN documents d ON d.id = p.document_id "
            "WHERE p.embedding IS NULL LIMIT :n",
            n=most,
        )
    if not rows:
        return 0
    try:
        got = await models.embed_many([f"{r['title']}. {r['heading']}\n{r['content']}" for r in rows])
    except Exception as e:  # noqa: BLE001 - words are compared until it works
        log.warning("no vectors", extra={"error": type(e).__name__})
        return 0
    if not got or len(got[0]) != len(rows) or any(len(v) != 1536 for v in got[0]):
        return 0
    async with db.system() as tx:
        await tx.many(
            "UPDATE document_pieces SET embedding = CAST(:v AS vector), embedded_by = :b WHERE id = :i",
            [{"v": vector(v), "b": got[1], "i": r["id"]} for r, v in zip(rows, got[0], strict=True)],
        )
    return len(rows)


# ------------------------------------------------------------------ finding


async def find(tx: Tx, question: str, vec: tuple[str, str] | None = None, most: int = 40) -> list[Row]:
    """The pieces that fit, the best first. Two lists, by words and by meaning, are joined by rank and not by score,
    because the two scores have nothing to do with each other."""
    asked = sorted(
        words(question) | {w for w in re.findall(r"\w+", question.lower()) if len(w) > 1 and w.isalnum()}
    )[:40]
    cols = "SELECT p.id, p.document_id, d.title, d.kind, d.updated_at, p.page, p.seq, p.heading, p.content"
    by_word = await tx.all(
        f"{cols}, ts_rank(p.search, q.q, 1) AS score FROM document_pieces p JOIN documents d ON d.id = p.document_id, "
        "(SELECT to_tsquery('english', :q) AS q) q WHERE p.search @@ q.q ORDER BY score DESC, p.document_id, p.seq LIMIT :n",
        q=" | ".join(f"'{w}'" for w in asked),
        n=most,
    )
    by_meaning = (
        await tx.all(
            f"{cols}, (1 - (p.embedding <=> CAST(:v AS vector)))::float AS score FROM document_pieces p JOIN documents d ON d.id = p.document_id "
            "WHERE p.embedded_by = :b ORDER BY p.embedding <=> CAST(:v AS vector) LIMIT :n",
            v=vec[0],
            b=vec[1],
            n=most,
        )
        if vec
        else []
    )
    score: dict[Any, float] = {}
    rows = {r["id"]: r for r in [*by_word, *by_meaning]}
    for found in (by_word, [r for r in by_meaning if r["score"] > 0.25]):
        for i, r in enumerate(found):
            score[r["id"]] = score.get(r["id"], 0) + 1 / (20 + i)
    return [rows[i] for i in sorted(score, key=lambda i: -score[i])]


def mark(r: Row) -> str:
    return f"[{r['title']}, page {r['page']}]"


def _shown(r: Row) -> str:
    # No line of the text itself may look like one of our own headings, or a document could name another as its source.
    text = re.sub(r"(?m)^#+", "", r["content"])
    return f"### {mark(r)}{' ' + SAFE_NAME.sub(' ', r['heading']) if r['heading'] else ''}\n{text}"


async def passages(tx: Tx, text: str, most: int = 6, chars: int = 4500) -> str:
    """What the documents say about the things in a text, for the one who checks it. By words only: nobody waits for an embedding."""
    return "\n\n".join(_shown(r) for r in (await find(tx, text[:1500]))[:most])[:chars]


_MARK = re.compile(
    r"[^\S\n]*[\[\u3010\uff3b][^\[\]\u3010\u3011\uff3b\uff3d\n]{1,160},[^\S\n]*page[^\S\n]+\d{1,4}[\]\u3011\uff3d]"
)


def without_marks(text: str) -> str:
    """For somebody outside, who does not know our documents: [Price list 2027, page 1] would only puzzle them."""
    return _MARK.sub("", text)


async def for_agent(tx: Tx, question: str, vec: tuple[str, str] | None) -> str:
    rows, out, chars = await find(tx, question, vec), [], 0
    for r in rows[:FOUND]:
        text = _shown(r)
        if out and chars + len(text) > FOUND_CHARS:
            break
        out.append(text)
        chars += len(text)
    titles = await tx.all(
        "SELECT title, kind, pages, updated_at FROM documents WHERE pages > 0 ORDER BY title LIMIT 40"
    )
    if not titles:
        return "The company has no documents yet. An admin can upload some on the page Documents."
    if not out:
        names = "; ".join(t["title"] for t in titles)
        return f"Nothing in the documents fits these words. Try others, or say that nothing is written about it. There are: {names}."
    # The advice stands outside the fence: inside it, it would be somebody else's text.
    dates = {r["title"]: f"{r['updated_at']:%d %b %Y}" for r in rows[: len(out)]}
    return (
        wrap_untrusted("company documents", "\n\n".join(out))
        + "\nCopy the mark in square brackets behind each thing you say from it, exactly. Uploaded: "
        + ", ".join(f"{t} on {d}" for t, d in dates.items())
        + "."
    )


async def page_for_agent(tx: Tx, title: str, page: int) -> tuple[str, bool]:
    d = await tx.one(
        "SELECT id, title, pages FROM documents WHERE lower(title) = lower(:t) AND pages > 0", t=title_of(title)
    )
    if not d:
        names = "; ".join(
            r["title"] for r in await tx.all("SELECT title FROM documents WHERE pages > 0 ORDER BY title LIMIT 40")
        )
        return f"There is no document of that name. There are: {names or 'none'}.", True
    rows = await tx.all(
        "SELECT page, heading, content FROM document_pieces WHERE document_id = :d AND page = :p ORDER BY seq",
        d=d["id"],
        p=page,
    )
    if not rows:
        return f"{d['title']} has {d['pages']} pages, and there is no text on page {page}.", True
    text = "\n\n".join(
        (f"{r['heading']}\n" if i == 0 or r["heading"] != rows[i - 1]["heading"] else "") + r["content"]
        for i, r in enumerate(rows)
    )
    whole = {"title": d["title"], "page": page, "heading": f"of {d['pages']}", "content": text}
    return wrap_untrusted("company documents", _shown(whole)), False


# ------------------------------------------------------------------ where an answer comes from
_GIVEN = re.compile(r"(?m)^### \[([^\[\]\n]+), page (\d+)\]")
_NAMED = re.compile(r"\[([^\[\]\n]{1,130}?), *(?:page|p\.) *(\d{1,4})\]", re.IGNORECASE)


def _same(text: str) -> str:
    """For comparing a title and a page number with what an answer says: without stress marks and look-alike characters."""
    return re.sub(r"[*_`]", "", usual(text)).lower()


async def sources(tx: Tx, chain_id: UUID, text: str) -> dict[str, Any] | None:
    """The pages that an answer names. `named` were really read in this work, or by an agent that was asked for it;
    `unread` were not, so the page warns about them. None when documents had no part in it."""
    results = await tx.all(
        "SELECT e.payload->>'content' AS c FROM events e JOIN sessions s ON s.id = e.session_id WHERE s.chain_id = :c AND e.type = 'tool_result' "
        "AND e.payload->>'name' IN ('search_documents', 'read_document') ORDER BY e.created_at DESC LIMIT 60",
        c=chain_id,
    )
    given = {(_same(t), int(p)): t for r in results for t, p in _GIVEN.findall(r["c"] or "")}
    said = _same(text)
    named = {
        k: t for k, t in given.items() if re.search(re.escape(k[0]) + rf",? *(?:page|p\.) *{k[1]}(?!\d)", said)
    }
    unread = {(_same(t), int(p)): t for t, p in _NAMED.findall(usual(text)) if (_same(t), int(p)) not in given}
    if not given and not unread:
        return None
    ids = {
        r["title"].lower(): str(r["id"])
        for r in await tx.all(
            "SELECT id, title FROM documents WHERE lower(title) = ANY(:t)", t=[t.lower() for t in named.values()]
        )
    }
    return {
        "named": [{"title": t, "page": k[1], "id": ids.get(t.lower())} for k, t in sorted(named.items())],
        "unread": [{"title": t, "page": k[1]} for k, t in sorted(unread.items())],
    }


__all__ = ["extract", "find", "for_agent", "page_for_agent", "pieces", "read_new", "sources"]
