"""What one agent may do at most: its tools, its web sites, its AI money and its steps.

These come on top of everything else. The guard refuses a tool or a site that is not on the agent's list before
any rule or earlier consent is looked at, so nobody can say yes to it by mistake; the worker hides such tools from
the AI and stops at the AI budget and the steps. Money for vendors has its own table, payment_limits, because it
is counted in currencies and checked again while paying.

Only an admin who just signed in can change them (guard/app.py). The api can give a new agent its first limits.
"""

from __future__ import annotations

import fnmatch
from typing import Any
from uuid import UUID

from app.db import Row, Tx
from app.tools import BY_INVITATION

NONE: dict[str, Any] = {"tools": None, "sites": None, "ai_usd_a_day": None, "steps": None, "asks": None}
# Reading our own notes, knowing the person, and asking their manager: harmless, and agents work badly without.
ALWAYS = ("load_skill", "check_connections", "remember", "search_memory", "search_chats", "ask_manager")


async def of(tx: Tx, agent_id: UUID) -> Row:
    return await tx.one(
        "SELECT tools, sites, ai_usd_a_day, steps, asks FROM agent_limits WHERE agent_id = :a", a=agent_id
    ) or dict(NONE)


def may_use(limits: Row, tool: str) -> bool:
    allowed = limits["tools"]
    if tool == "web_search":  # one permission for the web: who may read pages may look for them
        tool = "web_fetch"
    if allowed is None:
        return tool not in BY_INVITATION
    if tool in BY_INVITATION:  # "*" was written before these existed, and does not open them either
        return tool in allowed
    return tool in ALWAYS or any(fnmatch.fnmatchcase(tool, p) for p in allowed)


def asks_first(limits: Row, tool: str) -> bool:
    """A person says yes every time: no rule, earlier yes or second opinion does it for them."""
    return any(fnmatch.fnmatchcase(tool, p) for p in limits["asks"] or ())


def may_open(limits: Row, host: str) -> bool:
    """docs.python.org is on the list when python.org is; notpython.org is not."""
    allowed = limits["sites"]
    return allowed is None or any(host == s or host.endswith(f".{s}") for s in allowed)


async def ai_spent_today(tx: Tx, tenant: UUID, agent_id: UUID) -> float:
    return float(
        await tx.value(
            "SELECT coalesce(sum(cost_usd), 0) FROM usage_events WHERE agent_id = :a AND created_at >= (SELECT period_start('day', :t))",
            a=agent_id,
            t=tenant,
        )
    )
