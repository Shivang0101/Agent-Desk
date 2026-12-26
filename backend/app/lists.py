"""Lists: rows an agent collects for one person, such as leads, with each thing kept once.

A finder that runs every morning needs to know what it already found. That is the job of `key`: a second
save with the same key updates the row, and the answer says which rows were really new.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID, uuid5

from app.db import J, Row, Tx
from app.safety.injection import wrap_untrusted

MAX_ROWS = 5000  # in one list


class ListProblem(Exception):
    """Said to the agent, so it can fix it."""


def _name(value: str) -> str:
    if not (name := " ".join(value.split()).lower()).strip(".") or len(name) > 60:
        raise ListProblem("the list needs a name of at most 60 letters")
    return name


def _key(value: str) -> str:
    """'https://Example.com/ ' and 'https://example.com' are the same thing. After the host, capitals count:
    /p/AbC and /p/abc can be two pages."""
    value = " ".join(value.split())
    if "utm_" in value and "?" in value:  # says where a visitor came from; the page is the same one
        address, _, query = value.partition("?")
        kept = "&".join(p for p in query.split("&") if not p.startswith("utm_"))
        value = f"{address}?{kept}" if kept else address
    value = value.rstrip("/")[:1000]
    if m := re.match(r"(https?://[^/?#]+)(.*)", value, re.IGNORECASE):
        return m[1].lower() + m[2]
    return value.lower()


def _cell(v: Any) -> str:
    """Plain text only."""
    if isinstance(v, list):
        return ", ".join(_cell(x) for x in v)[:2000]
    return ("" if v is None else str(v))[:2000]


def _cells(data: dict[str, Any]) -> dict[str, str]:
    return {str(k)[:60]: _cell(v) for k, v in list(data.items())[:20]}


async def save(tx: Tx, sess: Row, agent_id: UUID, call_id: str, name: str, rows: list[dict[str, Any]]) -> str:
    name, found = _name(name), {k: _cells(r["data"]) for r in rows if (k := _key(r["key"]))}
    if not found or len(rows) > 200:
        raise ListProblem("save between 1 and 200 rows at a time, each with a key")
    after = len(found) + await tx.value(
        "SELECT count(*) FROM list_rows WHERE member_id = :m AND list = :l AND key <> ALL(:k)",
        m=sess["requested_by"],
        l=name,
        k=list(found),
    )
    if after > MAX_ROWS:
        raise ListProblem(
            f"'{name}' is full: it can hold {MAX_ROWS} rows. Your human can delete old rows on the Lists page"
        )
    new = []
    for key, data in sorted(found.items()):  # sorted, so two saves at once lock the rows in the same order
        # The id comes from the call: if a crash makes this run twice, the rows still count as new.
        mine = uuid5(sess["id"], f"{call_id}:{key}")
        got = await tx.value(
            "INSERT INTO list_rows (id, tenant_id, member_id, list, key, data, agent_id) VALUES (:i, :t, :m, :l, :k, :d, :a) "
            "ON CONFLICT (member_id, list, key) DO UPDATE SET data = list_rows.data || EXCLUDED.data, updated_at = now() RETURNING id",
            i=mine,
            t=sess["tenant_id"],
            m=sess["requested_by"],
            l=name,
            k=key,
            d=J(data),
            a=agent_id,
        )
        if got == mine:
            new.append(key)
    known = len(found) - len(new)
    return f"Saved to '{name}'. New: {', '.join(new) or 'nothing'}. Already there, details updated: {known}."


async def known(tx: Tx, member_id: UUID, name: str, keys: list[str]) -> str:
    """Which of these are on the list already. Short however long the list is, unlike reading it."""
    if len(keys) > 200:
        raise ListProblem("ask about at most 200 at a time")
    mine = {_key(k) for k in keys}
    rows = await tx.all(
        "SELECT key FROM list_rows WHERE member_id = :m AND list = :l AND key = ANY(:k) ORDER BY key",
        m=member_id,
        l=_name(name),
        k=list(mine),
    )
    there = [r["key"] for r in rows]
    new = sorted(mine - set(there))
    return wrap_untrusted(
        f"list:{name}", f"Already there: {', '.join(there) or 'none'}\nNew: {', '.join(new) or 'none'}"
    )


async def read(tx: Tx, member_id: UUID, name: str, limit: int = 100) -> str:
    rows = await tx.all(
        "SELECT key, data FROM list_rows WHERE member_id = :m AND list = :l ORDER BY created_at DESC, id LIMIT :n",
        m=member_id,
        l=_name(name),
        n=max(1, min(limit, 200)),
    )
    lines = [f"- {r['key']}: " + "; ".join(f"{k}: {v}" for k, v in r["data"].items() if v) for r in rows]
    # Much of it was once read on a web page, so it is outside text again when it comes back.
    return wrap_untrusted(f"list:{name}", "\n".join(lines)) if lines else "Nothing is on that list yet."
