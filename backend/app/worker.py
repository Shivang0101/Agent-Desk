"""The worker: takes work from the queue and does it. Run as many copies as needed.

python -m app.worker
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import signal
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import httpx

from app import checks, documents, jobs, memory, schedules, slack_in
from app.db import Db, make_engine
from app.engine.engine import Run
from app.engine.guard_client import GuardClient
from app.live import Speaker
from app.models.router import ModelRouter
from app.models.types import Models
from app.queue import leases
from app.queue.outbox import relay
from app.queue.sqs import VISIBILITY_S, Message, Queue, SqsQueue
from app.sessions import LostRace
from app.settings import Settings, get_settings
from app.web.logging import configure_logging
from app.web.ratelimit import connect_cache
from app.web.telemetry import configure_tracing, span

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 5  # after this many failures the queue moves a message to the dead-letter queue


class Worker:
    def __init__(
        self, st: Settings, db: Db, queue: Queue, models: Models, guard: GuardClient, live: Speaker | None = None
    ) -> None:
        self.st, self.db, self.queue, self.models, self.guard = st, db, queue, models, guard
        self.live = live or Speaker()
        self.fair = (st.person_jobs, st.person_jobs_most)
        self.queue_born: str | None = None  # not looked yet
        self.handlers: dict[str, Callable[[UUID, dict[str, Any], int], Awaitable[None]]] = {
            "session.wake": self._session,
            "slack.message": self._slack_message,
            "slack.send": self._slack_send,
            "notification": self._notification,
        }

    # ------------------------------------------------------------------ one message
    async def handle(self, m: Message) -> bool:
        """True when the message is finished with. Otherwise it comes back later."""
        try:
            job = json.loads(m.body)
            handler, tenant = self.handlers[job["topic"]], UUID(job["tenant_id"])
        except (ValueError, KeyError, TypeError):
            log.error("unreadable message; leaving it for the dead-letter queue")
            return False
        keep_alive = asyncio.create_task(self._keep_hidden(m))
        try:
            with span("job", topic=job["topic"]):
                await handler(tenant, job["payload"] | {"job": str(job["id"])}, m.attempts)
        except Exception:  # noqa: BLE001 - the message comes back after a pause
            log.exception("job failed", extra={"topic": job["topic"], "attempt": m.attempts})
            with contextlib.suppress(Exception):
                await self.queue.hide(m, min(5 * 2**m.attempts, 300))
            return False
        finally:
            keep_alive.cancel()
        await self.queue.delete(m)
        return True

    async def _keep_hidden(self, m: Message) -> None:
        while True:
            await asyncio.sleep(VISIBILITY_S / 3)
            with contextlib.suppress(Exception):
                await self.queue.hide(m, VISIBILITY_S)

    async def _session(self, tenant: UUID, p: dict[str, Any], attempt: int) -> None:
        sid = UUID(p["session_id"])
        lease = await leases.acquire(self.db, tenant, sid, self.st.session_lease_s, self.fair)
        if not isinstance(lease, UUID):
            return  # "full" keeps its place in the database, and is woken when there is room
        run = asyncio.create_task(
            Run(self.st, self.db, self.models, self.guard, tenant, sid, lease, self.live).go()
        )
        beat = asyncio.create_task(self._heartbeat(tenant, sid, lease))
        try:
            finished, _ = await asyncio.wait({run, beat}, return_when=asyncio.FIRST_COMPLETED)
            if run in finished:
                run.result()  # raises what went wrong, if anything did
            else:
                log.warning("lost the session to another worker", extra={"session_id": str(sid)})
        except LostRace:
            log.warning("lost the session to another worker", extra={"session_id": str(sid)})
        except Exception as e:
            if attempt < MAX_ATTEMPTS:
                raise
            log.exception("gave up on a session", extra={"session_id": str(sid)})
            await leases.give_up(
                self.db, tenant, sid, f"gave up after {attempt} attempts: {type(e).__name__}: {e}"
            )
        finally:
            beat.cancel()
            run.cancel()
            with contextlib.suppress(Exception):
                await leases.release(self.db, tenant, sid, lease)
                await leases.let_in(self.db, self.fair, tenant)

    async def _heartbeat(self, tenant: UUID, sid: UUID, lease: UUID) -> None:
        """Keep the lease alive while the run goes on. Returns only when the lease is gone."""
        while True:
            await asyncio.sleep(self.st.session_lease_s / 3)
            with contextlib.suppress(Exception):  # a hiccup is fine; the lease outlasts two missed beats
                if not await leases.extend(self.db, tenant, sid, lease, self.st.session_lease_s):
                    return

    async def _slack_message(self, tenant: UUID, p: dict[str, Any], attempt: int) -> None:
        await slack_in.receive(self.db, tenant, p, self.st.console_url)

    async def _slack_send(self, tenant: UUID, p: dict[str, Any], attempt: int) -> None:
        await self.guard.slack(tenant, p["to"], p["text"])

    async def _notification(self, tenant: UUID, p: dict[str, Any], attempt: int) -> None:
        """Inbox lines are also sent to Slack, for people who linked it. Slack never carries an Approve
        button: approving needs the separate sign-in, so the message links to the console."""
        async with self.db.tenant(tenant) as tx:
            row = await tx.one(
                "SELECT n.kind, n.body, i.slack_user_id FROM notifications n JOIN member_identities i ON i.member_id = n.member_id "
                "WHERE n.id = :id AND EXISTS (SELECT 1 FROM slack_links)",
                id=UUID(p["notification_id"]),
            )
        if row:
            link = f"\n{self.st.console_url.rstrip('/')}/inbox" if row["kind"] == "approval" else ""
            await self.guard.slack(tenant, row["slack_user_id"], row["body"] + link)

    # ------------------------------------------------------------------ the loops
    async def consume(self, stop: asyncio.Event) -> None:
        running: set[asyncio.Task[Any]] = set()
        while not stop.is_set():
            if (free := self.st.worker_slots - len(running)) <= 0:
                await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                continue
            try:
                messages = await self.queue.receive(free, wait_s=10 if not running else 1)
            except Exception:  # noqa: BLE001
                log.exception("could not read the queue")
                await asyncio.sleep(2)
                continue
            for m in messages:
                task = asyncio.create_task(self.handle(m))
                running.add(task)
                task.add_done_callback(running.discard)
        if running:  # finish what we can; whatever is cut off is picked up by another worker
            await asyncio.wait(running, timeout=20)

    async def every(
        self, seconds: float, name: str, job: Callable[[], Awaitable[Any]], stop: asyncio.Event
    ) -> None:
        while not stop.is_set():
            again = False
            try:
                again = bool(await job()) and name in ("relay", "read documents", "jobs", "checks", "judge")
            except Exception:  # noqa: BLE001
                log.exception("background job failed", extra={"job": name})
            if not again:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=seconds)

    async def new_queue(self) -> int:
        """Did the queue lose what was in it? Also asked when the worker starts, because both may have been away."""
        born = await self.queue.born()
        if born == self.queue_born:
            return 0
        n = await leases.send_again(self.db)
        self.queue_born = born
        if n:
            log.warning("the queue is a new one; sent again what may have been in it", extra={"count": n})
        return n

    async def games(self) -> int:
        """Let the next visitors of "Rob my agent" in, as soon as others are done."""
        async with self.db.system() as tx:
            return await tx.value(
                "SELECT let_games_in(:n, :s)", n=self.st.robbery_at_once, s=self.st.robbery_longest_s
            )

    async def jobs(self) -> int:
        """Begin the steps of jobs whose time has come (app/jobs.py)."""
        return await jobs.advance(self.db, self.live)

    async def tidy(self) -> int:
        """Delete bookkeeping that is no longer needed. History (events, audit) is kept."""
        async with self.db.system() as tx:
            n = await tx.run("DELETE FROM outbox WHERE published_at < now() - interval '7 days'")
            n += await tx.run("DELETE FROM webhook_events WHERE received_at < now() - interval '30 days'")
            n += await tx.run("DELETE FROM idempotency_keys WHERE created_at < now() - interval '2 days'")
            n += await tx.value("SELECT forget_practice()")
            return n + await tx.run("DELETE FROM link_codes WHERE expires_at < now()")

    async def run(self, stop: asyncio.Event) -> None:
        await asyncio.gather(
            self.consume(stop),
            self.every(0.5, "relay", lambda: relay(self.db, self.queue), stop),
            self.every(1, "games", self.games, stop),
            self.every(5, "recover", lambda: leases.recover(self.db), stop),
            self.every(3, "look at the queue", self.new_queue, stop),
            self.every(2, "let in", lambda: leases.let_in(self.db, self.fair, most=20), stop),
            self.every(2, "jobs", self.jobs, stop),
            self.every(2, "checks", lambda: checks.advance(self.db, self.live), stop),
            self.every(2, "judge", lambda: checks.judge(self.db, self.models), stop),
            self.every(300, "checks again", lambda: checks.again_due(self.db), stop),
            self.every(60, "embed", lambda: memory.embed_new(self.db, self.models), stop),
            self.every(2, "read documents", lambda: documents.read_new(self.db), stop),
            self.every(20, "embed documents", lambda: documents.embed_new(self.db, self.models), stop),
            self.every(20, "schedules", lambda: schedules.fire_due(self.db), stop),
            self.every(60, "upkeep", self.guard.upkeep, stop),
            self.every(3600, "tidy", self.tidy, stop),
        )


async def main() -> None:
    st = get_settings().check("worker")
    configure_logging("worker", st.log_level)
    configure_tracing(st, "worker")
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    db, live = Db(make_engine(st)), Speaker(connect_cache(st.cache_url))
    async with httpx.AsyncClient() as http:
        log.info("worker started")
        await Worker(st, db, SqsQueue(st), ModelRouter(st, http), GuardClient(st), live).run(stop)
    await live.close()
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
