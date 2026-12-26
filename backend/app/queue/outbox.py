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
from app.queue.sqs import Queue

log = logging.getLogger(__name__)


async def relay(db: Db, queue: Queue, limit: int = 100) -> int:
    sent = 0
    async with db.system() as tx:
        # SKIP LOCKED lets several workers do this at once without sending the same row twice.
        rows = await tx.all(
            "SELECT id, tenant_id, topic, payload, delay_seconds FROM outbox WHERE published_at IS NULL AND next_try_at <= now() "
            "ORDER BY id LIMIT :n FOR UPDATE SKIP LOCKED",
            n=limit,
        )
        for r in rows:
            body = json.dumps(
                {
                    "id": r["id"],
                    "topic": r["topic"],
                    "tenant_id": str(r["tenant_id"]) if r["tenant_id"] else None,
                    "payload": r["payload"],
                }
            )
            try:
                await queue.send(body, r["delay_seconds"])
            except Exception as e:  # noqa: BLE001 - never given up on, only tried less often
                log.warning(
                    "could not queue work", extra={"outbox_id": r["id"], "error": f"{type(e).__name__}: {e}"[:300]}
                )
                await tx.run(
                    "UPDATE outbox SET attempts = attempts + 1, last_error = :e, "
                    "next_try_at = now() + make_interval(secs => least(300, power(2, attempts))::int) WHERE id = :id",
                    e=str(e)[:500],
                    id=r["id"],
                )
                continue
            await tx.run(
                "UPDATE outbox SET published_at = now(), attempts = attempts + 1 WHERE id = :id", id=r["id"]
            )
            sent += 1
    return sent
