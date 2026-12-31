"""Move queued work from the database to the queue.

Code never writes to the queue directly. It adds a row to `outbox` in the same transaction as the
change that needs follow-up work, and this loop passes the row on. So work is never queued for a
change that was rolled back, and never lost because a process died between saving and queueing.
A row can be sent twice if we die right after sending it; every handler copes with that.
"""

from __future__ import annotations

import json
import logging

from app.db import Db
from app.queue.sqs import MANY, Queue

log = logging.getLogger(__name__)


async def relay(db: Db, queue: Queue, limit: int = MANY) -> int:
    """Pass on the oldest few. Few at a time, so that a busy moment does not keep the first of a hundred waiting for the last."""
    async with db.system() as tx:
        # SKIP LOCKED lets several workers do this at once without sending the same row twice.
        rows = await tx.all(
            "SELECT id, tenant_id, topic, payload, delay_seconds FROM outbox WHERE published_at IS NULL AND next_try_at <= now() "
            "ORDER BY id LIMIT :n FOR UPDATE SKIP LOCKED",
            n=min(limit, MANY),
        )
        if not rows:
            return 0
        messages = [
            (
                json.dumps(
                    {
                        "id": r["id"],
                        "topic": r["topic"],
                        "tenant_id": str(r["tenant_id"]) if r["tenant_id"] else None,
                        "payload": r["payload"],
                    }
                ),
                r["delay_seconds"],
            )
            for r in rows
        ]
        try:
            wrong = await queue.send(messages)
        except Exception as e:  # noqa: BLE001 - never given up on, only tried less often
            wrong = [f"{type(e).__name__}: {e}"[:300]] * len(rows)
        sent = [r["id"] for r, w in zip(rows, wrong, strict=True) if w is None]
        if sent:
            await tx.run(
                "UPDATE outbox SET published_at = now(), attempts = attempts + 1 WHERE id = ANY (:ids)", ids=sent
            )
        for r, w in zip(rows, wrong, strict=True):
            if w is not None:
                log.warning("could not queue work", extra={"outbox_id": r["id"], "error": w})
                await tx.run(
                    "UPDATE outbox SET attempts = attempts + 1, last_error = :e, "
                    "next_try_at = now() + make_interval(secs => least(300, power(2, attempts))::int) WHERE id = :id",
                    e=w[:500],
                    id=r["id"],
                )
    return len(sent)
