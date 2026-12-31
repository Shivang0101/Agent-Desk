"""The queue client over real HTTP, and the path from the database to a worker."""

import asyncio
import json
import threading
from pathlib import Path

import pytest
from conftest import World, settings
from fake_sqs import serve
from fakes import says

from app.db import enqueue
from app.queue.outbox import relay
from app.queue.sqs import SqsQueue
from app.worker import Worker


@pytest.fixture
def sqs(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    server, store = serve()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    yield SqsQueue(settings("worker", queue_url=f"{base}/000000000000/jobs", queue_endpoint_url=base)), store
    server.shutdown()


async def test_send_receive_hide_delete(sqs):
    q, store = sqs
    assert await q.send([("one", 0)]) == [None]
    [m] = await q.receive(5, 0)
    assert (m.body, m.attempts) == ("one", 1) and await q.receive(5, 0) == []  # hidden while someone has it
    await q.hide(m, 0)
    [again] = await q.receive(5, 0)
    assert again.attempts == 2
    await q.delete(again)
    assert store.messages == []


async def test_from_a_message_to_an_answer_through_the_queue(world: World, sqs):
    """The real loops: relay, consume, stop."""
    q, store = sqs
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.models.script = [says("hello from the worker")]
    thread = (
        await world.api.post("/v1/threads", json={"agent_id": agent["id"]}, headers=owner.everyday())
    ).json()["id"]
    await world.api.post(f"/v1/threads/{thread}/messages", json={"text": "hi"}, headers=owner.everyday())
    stop = asyncio.Event()
    worker = asyncio.create_task(
        Worker(world.worker.st, world.worker_db, q, world.models, world.worker.guard).run(stop)
    )
    for _ in range(100):
        if await world.replies(owner, thread):
            break
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(worker, 15)
    assert await world.replies(owner, thread) == ["hello from the worker"] and store.messages == []


async def test_work_is_not_lost_when_the_queue_is_down(world: World):
    owner = await world.workspace()
    async with world.api_db.member(owner.tenant_id, owner.id) as tx:
        await enqueue(tx, owner.tenant_id, "notification", {"notification_id": "x"})

    class Down:
        async def send(self, *a):
            raise ConnectionError

    for _ in range(30):
        await relay(world.worker_db, Down())  # type: ignore[arg-type]
    [row] = await world.rows("SELECT attempts, published_at FROM outbox WHERE tenant_id = :t", t=owner.tenant_id)
    assert (
        row["attempts"] == 1 and row["published_at"] is None
    )  # waits longer between tries instead of using them up
    await world.run_sql("UPDATE outbox SET next_try_at = now() WHERE tenant_id = :t", t=owner.tenant_id)
    assert await relay(world.worker_db, world.queue) == 1


async def test_one_that_is_refused_does_not_hold_back_the_others(world: World):
    owner = await world.workspace()
    async with world.api_db.member(owner.tenant_id, owner.id) as tx:
        for i in range(3):
            await enqueue(tx, owner.tenant_id, "test", {"i": i})

    class Picky:
        async def send(self, messages):
            return ["too long" if json.loads(b)["payload"].get("i") == 1 else None for b, _ in messages]

    await relay(world.worker_db, Picky())  # type: ignore[arg-type]
    rows = await world.rows(
        "SELECT published_at IS NOT NULL AS sent, last_error FROM outbox WHERE tenant_id = :t AND topic = 'test' ORDER BY id",
        t=owner.tenant_id,
    )
    assert [(r["sent"], r["last_error"]) for r in rows] == [(True, None), (False, "too long"), (True, None)]


async def test_two_relays_send_each_row_once(world: World):
    owner = await world.workspace()
    async with world.api_db.member(owner.tenant_id, owner.id) as tx:
        for i in range(50):
            await enqueue(tx, owner.tenant_id, "test", {"i": i})
    await asyncio.gather(*(relay(world.worker_db, world.queue) for _ in range(8)))
    sent = [json.loads(m.body)["payload"].get("i") for _ in range(10) for m in await world.queue.receive(10, 0)]
    assert sorted(i for i in sent if i is not None) == list(range(50))


async def test_unreadable_messages_are_left_for_the_dead_letter_queue(world: World):
    await world.queue.send([("not json", 0)])
    [m] = await world.queue.receive(1, 0)
    assert not await world.worker.handle(m) and len(world.queue) == 1


async def test_what_a_restarted_queue_has_lost_is_sent_again(world: World):
    """The small server's queue keeps everything in memory. 28 people waited ten minutes for an answer when it was killed."""
    owner = await world.workspace()
    agent = await world.agent(owner)
    assert await world.worker.new_queue() == 0  # nothing was waiting when the worker started
    r = await world.api.post("/v1/threads", json={"agent_id": agent["id"]}, headers=owner.everyday())
    thread = r.json()["id"]
    await world.api.post(f"/v1/threads/{thread}/messages", json={"text": "hello"}, headers=owner.everyday())
    assert await relay(world.worker_db, world.queue)
    world.queue.restart()
    assert await relay(world.worker_db, world.queue) == 0 and not len(
        world.queue
    )  # as far as the outbox knows, it was sent
    assert await world.worker.new_queue() == 1
    assert await world.worker.new_queue() == 0  # once is enough
    world.models.script = [says("Here I am.")]
    await world.work()
    assert await world.replies(owner, thread) == ["Here I am."]


def test_a_day_begins_once_and_not_for_every_row():
    """`created_at >= period_start(...)` in a filter is worked out for every row, and the cost of the day is added up at every step."""
    app = Path(__file__).parents[1] / "app"
    bare = [f"{f.name}: {line.strip()[:90]}" for f in app.rglob("*.py") for line in f.read_text("utf-8").splitlines()
            if ">= period_start(" in line and "AS today" not in line]  # fmt: skip
    assert not bare, "write >= (SELECT period_start(...))"
