"""Send Slack messages. The bot token is in the vault, so sending happens here in the guard."""

from __future__ import annotations

from uuid import UUID

import httpx

from app.db import Db
from app.guard.vault import Vault


class SlackError(Exception):
    pass


async def send(db: Db, vault: Vault, http: httpx.AsyncClient, tenant_id: UUID, to: str, text: str) -> None:
    """`to` is a channel, a channel and thread ("C123:171.22"), or a user id for a direct message."""
    async with db.tenant(tenant_id) as tx:
        link = await tx.one("SELECT id FROM slack_links LIMIT 1")
        token = await vault.get(tx, tenant_id, "slack", link["id"], "bot_token") if link else None
    if not token:
        raise SlackError("Slack is not connected")
    channel, _, thread = to.partition(":")
    # Written the way Slack asks for. It also keeps an agent from calling everyone with <!channel>.
    text = text[:30_000].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    body = {"channel": channel, "text": text} | ({"thread_ts": thread} if thread else {})
    r = await http.post(
        "https://slack.com/api/chat.postMessage",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
        timeout=20,
    )
    data = r.json() if r.status_code == 200 else {}
    if not data.get("ok"):
        raise SlackError(f"Slack refused the message: {data.get('error') or r.status_code}")
