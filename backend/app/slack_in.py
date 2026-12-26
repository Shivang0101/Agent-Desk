"""Messages coming from Slack.

The api checks Slack's signature, writes the event down once (Slack repeats itself when an answer is
slow) and answers at once. A worker then does the rest, here.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from typing import Any
from uuid import UUID

from app.db import Db, Tx, audit, enqueue
from app.domain import Person
from app.sessions import say


def signature_ok(secret: str, body: bytes, timestamp: str, signature: str) -> bool:
    """Slack signs the time together with the body; old messages are refused so they cannot be replayed."""
    if not timestamp.isdecimal() or abs(time.time() - int(timestamp)) > 300:
        return False
    expected = (
        "v0=" + hmac.new(secret.encode(), b"v0:" + timestamp.encode() + b":" + body, hashlib.sha256).hexdigest()
    )
    return hmac.compare_digest(expected.encode(), signature.encode())


def plain(text: str) -> str:
    """Slack writes <https://a.example|a>, <#C1|sales> and &amp;. Agents should see what the person saw."""
    text = re.sub(r"<@[A-Z0-9]+(\|[^>]*)?>", "", text)
    text = re.sub(r"<#[A-Z0-9]+\|([^>]*)>", r"#\1", text)
    text = re.sub(r"<((?:https?|mailto):[^|>]+)(\|[^>]*)?>", r"\1", text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").strip()


def useful(event: dict[str, Any]) -> dict[str, str] | None:
    """The few fields we need from a message meant for us; None for everything else, including our own."""
    if event.get("bot_id") or event.get("subtype") not in (None, "file_share") or not event.get("user"):
        return None
    direct = event.get("type") == "message" and event.get("channel_type") == "im"
    if not direct and event.get("type") != "app_mention":
        return None
    return {
        "channel": event["channel"],
        "user": event["user"],
        "text": plain(event.get("text") or "")[:20_000]
        + (
            " (There was a file with this message. You cannot open files from Slack.)"
            if event.get("files")
            else ""
        ),
        "direct": "yes" if direct else "",
        "thread": event.get("thread_ts") or ("" if direct else event["ts"]),
    }


async def receive(db: Db, tenant_id: UUID, p: dict[str, Any], console_url: str) -> None:
    """Start or continue a conversation. A line to send back right away is queued in the same transaction, so
    it is not lost when Slack is slow just then."""
    async with db.tenant(tenant_id) as tx:
        if answer := await _receive(tx, tenant_id, p, console_url):
            to = p["channel"] + (f":{p['thread']}" if p["thread"] else "")
            await enqueue(tx, tenant_id, "slack.send", {"to": to, "text": answer})


async def _receive(tx: Tx, tenant_id: UUID, p: dict[str, Any], console_url: str) -> str | None:
    text = p["text"].strip()
    # The queue may hand over the same job twice; the note about it is saved together with its effect.
    if not await tx.run(
        "INSERT INTO webhook_events (source, event_id) VALUES ('job', :j) ON CONFLICT DO NOTHING", j=p["job"]
    ):
        return None
    if p["direct"] and (m := re.fullmatch(r"link\s+(\S{8,})", text, re.IGNORECASE)):
        return await _link(tx, tenant_id, p["user"], m[1])
    who = await tx.one(
        "SELECT m.id, m.role, m.display_name FROM member_identities i JOIN members m ON m.id = i.member_id "
        "WHERE i.slack_user_id = :u AND m.status = 'active'",
        u=p["user"],
    )
    if not who or who["role"] == "viewer":
        return f'I do not know who you are yet. Open {console_url.rstrip("/")}/you, press "Link Slack", and send me the code it shows.'
    agent = await tx.one(
        "SELECT a.* FROM slack_links l JOIN agents a ON a.id = l.default_agent_id WHERE a.status = 'active'"
    )
    if not agent:
        return "No agent is answering here right now."
    if not text:
        return "Yes? Write what you need in the same message."
    ref = p["channel"] + (f":{p['thread']}" if p["thread"] else "")
    await tx.run(
        "INSERT INTO threads (tenant_id, agent_id, created_by, surface, channel, external_ref) VALUES (:t, :a, :m, :s, 'slack', :r) "
        "ON CONFLICT (tenant_id, channel, external_ref) DO NOTHING",
        t=tenant_id,
        a=agent["id"],
        m=who["id"],
        s="private" if p["direct"] else "shared",
        r=ref,
    )
    thread = await tx.one("SELECT * FROM threads WHERE channel = 'slack' AND external_ref = :r", r=ref)
    assert thread
    await say(
        tx,
        Person(tenant_id=tenant_id, member_id=who["id"], role=who["role"]),
        agent,
        text,
        thread,
        who["display_name"],
    )
    return None


async def _link(tx: Tx, tenant_id: UUID, slack_user: str, code: str) -> str:
    member = await tx.value(
        "DELETE FROM link_codes WHERE code_hash = :h AND expires_at > now() RETURNING member_id",
        h=hashlib.sha256(code.encode()).hexdigest(),
    )
    if not member:
        return "That code is not valid any more. Please make a new one."
    await tx.run(
        "INSERT INTO member_identities (tenant_id, slack_user_id, member_id) VALUES (:t, :u, :m) ON CONFLICT (tenant_id, slack_user_id) "
        "DO UPDATE SET member_id = EXCLUDED.member_id",
        t=tenant_id,
        u=slack_user,
        m=member,
    )
    await audit(tx, tenant_id, member, "slack.linked", slack_user)
    return "Linked. You can talk to me here now."
