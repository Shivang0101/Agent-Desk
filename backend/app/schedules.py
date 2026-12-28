"""Work that starts by the clock."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from croniter import croniter
from croniter.croniter import CroniterError

from app.db import Db, Row, Tx, notify
from app.sessions import start_task
from app.text import timezone as current_name

log = logging.getLogger(__name__)
MIN_GAP = timedelta(minutes=15)


def _times(cron: str, start: datetime) -> Iterator[datetime]:
    """The times on the wall clock, without a time zone."""
    it = croniter(cron, start)
    while True:
        yield it.get_next(datetime)


def next_run(cron: str, timezone: str, after: datetime | None = None) -> datetime:
    """Worked out on the person's own clock, so 9 am stays 9 am when the clocks change. In the night they
    go forward, a time that does not exist runs an hour later; in the night they go back, a time that
    comes twice runs the first time only."""
    zone, after = ZoneInfo(current_name(timezone)), after or datetime.now(UTC)
    for wall in _times(cron, after.astimezone(zone).replace(tzinfo=None)):
        if (at := wall.replace(tzinfo=zone).astimezone(UTC)) > after:
            return at
    raise AssertionError("unreachable")


def check(cron: str, timezone: str) -> str | None:
    """What is wrong with a schedule, or None."""
    try:
        current_name(timezone)
    except ValueError as e:
        return str(e)
    if len(cron.split()) != 5 or not croniter.is_valid(cron):
        return "the schedule must be five cron fields, such as '0 9 * * 1-5'"
    before = start = datetime(2027, 1, 1)  # any day will do; the answer must not depend on when it is asked
    try:
        for n, at in enumerate(_times(cron, start)):
            if n and at - before < MIN_GAP:
                return "schedules can run at most every 15 minutes"
            before = at
            if n >= 100 or at - start > timedelta(days=370):
                return None
    except CroniterError:
        return "that date never comes"
    return None


async def start(tx: Tx, s: Row) -> Row:
    return await start_task(
        tx,
        s["tenant_id"],
        s["agent_id"],
        s["member_id"],
        s["name"],
        s["prompt"],
        kind="scheduled",
        schedule_id=s["id"],
    )


async def fire_due(db: Db) -> int:
    """Start everything that is due. The next time is saved in the same transaction as the new session,
    so a schedule cannot fire twice for one slot, even with several workers. Missed slots are not made up."""
    async with db.system() as tx:
        rows = await tx.all(
            "SELECT s.* FROM schedules s JOIN agents a ON a.id = s.agent_id JOIN tenants t ON t.id = s.tenant_id "
            "JOIN members m ON m.id = s.member_id WHERE s.enabled AND s.next_run_at <= now() AND a.status = 'active' "
            "AND t.status = 'active' AND m.status = 'active' ORDER BY s.next_run_at LIMIT 50 FOR UPDATE OF s SKIP LOCKED"
        )
        for s in rows:
            try:
                following = next_run(s["cron"], s["timezone"])
            except (CroniterError, ValueError) as e:  # one bad schedule must not hold up the others
                log.error("schedule switched off", extra={"schedule_id": str(s["id"]), "error": str(e)[:200]})
                await tx.run("UPDATE schedules SET enabled = false WHERE id = :id", id=s["id"])
                text = f"The schedule '{s['name']}' was switched off: its next time could not be worked out."
                await notify(tx, s["tenant_id"], s["member_id"], "alert", text, agent_id=s["agent_id"])
                continue
            await tx.run(
                "UPDATE schedules SET next_run_at = :n, last_run_at = now() WHERE id = :id",
                n=following,
                id=s["id"],
            )
            await start(tx, s)
    return len(rows)
