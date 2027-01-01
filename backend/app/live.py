"""Answers while they are being written.

The worker says what is new, the api passes it on to the pages that are open, and Valkey carries it from one to the other.
Two kinds of news:

  look   something changed here: ask again
  text   what an agent has written so far, about three times a second. The whole text every time, so that a page which
         missed a piece, or opened in the middle, is right again with the next one

Nothing depends on it. What counts is in the database, and a page that hears nothing looks by itself every few seconds. So
trouble here is written down once and otherwise ignored.

Who may listen is asked in the database, by the api, before the first word, every half minute, and again whenever the people
of a room change (`again`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import UUID

log = logging.getLogger(__name__)
EVERY_S = 0.35  # between two pieces of the same answer
MOST_CHARS = 20_000
_here: dict[str, set[asyncio.Queue[str]]] = defaultdict(set)  # without Valkey: only inside this one process


def connect(url: str) -> Any:
    """A connection of its own: listening keeps one open for hours, which the short timeouts of the rate limits forbid."""
    if not url:
        return None
    from redis.asyncio import Redis

    return Redis.from_url(url, socket_timeout=None, socket_connect_timeout=1, health_check_interval=30)


def _name(place: UUID | str) -> str:
    return f"live:{place}"


def _put(queues: set[asyncio.Queue[str]], message: str) -> None:
    for q in list(queues):
        if q.full():  # a page on a slow line: it gets the newest instead of everything
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
        q.put_nowait(message)


class Speaker:
    """Used by whoever has news. Never raises and never waits long."""

    def __init__(self, redis: Any = None) -> None:
        self.redis, self.quiet_until = redis, 0.0

    async def say(self, place: UUID | str | None, event: dict[str, Any]) -> None:
        if place is None:
            return
        message = json.dumps(event, ensure_ascii=False)
        if self.redis is None:
            _put(_here[_name(place)], message)
            return
        if time.monotonic() < self.quiet_until:
            return
        try:
            async with asyncio.timeout(0.5):
                await self.redis.publish(_name(place), message)
        except Exception as e:  # noqa: BLE001
            self.quiet_until = time.monotonic() + 5
            log.warning("no live answers for a moment", extra={"error": type(e).__name__})

    async def look(self, place: UUID | str | None) -> None:
        await self.say(place, {"t": "look"})

    async def close(self) -> None:
        if self.redis is not None:
            with contextlib.suppress(Exception):
                await self.redis.aclose()


class Writing:
    """One answer on its way out: takes the text so far as often as the AI sends it, and passes on some of it."""

    def __init__(self, speaker: Speaker, place: UUID, about: dict[str, Any], hold_back: str) -> None:
        self.speaker, self.place, self.about, self.hold_back = speaker, place, about, hold_back
        self.last, self.shown = 0.0, False

    async def __call__(self, text: str) -> None:
        text = text.strip()
        if not text:  # another AI starts from the beginning, or a tool comes instead of an answer
            if self.shown:
                self.shown = False
                await self.speaker.say(self.place, {"t": "text", **self.about, "x": ""})
            return
        if self.hold_back.startswith(text[: len(self.hold_back)]):
            return  # it may be about to say that there is nothing to say
        if time.monotonic() - self.last < EVERY_S:
            return
        self.last, self.shown = time.monotonic(), True
        await self.speaker.say(self.place, {"t": "text", **self.about, "x": text[:MOST_CHARS]})


class Listeners:
    """All open pages of one api, over one connection to Valkey."""

    def __init__(self, redis: Any = None, most: int = 300, each: int = 8) -> None:
        self.redis, self.most, self.each = redis, most, each
        self.open: dict[UUID, int] = defaultdict(int)  # by person
        self.places: dict[str, set[asyncio.Queue[str]]] = _here if redis is None else defaultdict(set)
        self.pubsub: Any = None
        self.changing = asyncio.Lock()  # one change to the connection at a time
        self.task: asyncio.Task[None] | None = None

    def room_for(self, person: UUID) -> bool:
        return sum(self.open.values()) < self.most and self.open.get(person, 0) < self.each

    async def _run(self) -> None:
        """Read what arrives, for as long as the api runs. After a break everybody is told to look."""
        while True:
            try:
                async with self.changing:
                    self.pubsub = self.redis.pubsub(ignore_subscribe_messages=True)
                    await self.pubsub.subscribe(_name("everybody"), *[p for p, q in self.places.items() if q])
                for queues in list(self.places.values()):
                    _put(queues, '{"t": "look"}')
                async for m in self.pubsub.listen():
                    name = m["channel"].decode() if isinstance(m["channel"], bytes) else m["channel"]
                    data = m["data"].decode() if isinstance(m["data"], bytes) else m["data"]
                    _put(self.places.get(name, set()), data)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("live answers: connection lost", extra={"error": type(e).__name__})
            finally:
                pubsub, self.pubsub = self.pubsub, None
                if pubsub is not None:
                    with contextlib.suppress(Exception):
                        await pubsub.aclose()
            await asyncio.sleep(2)

    async def _subscribe(self, name: str, on: bool) -> None:
        if self.redis is None:
            return
        if self.task is None:
            self.task = asyncio.create_task(self._run())
        async with self.changing:
            # Without a connection there is nothing to do: `_run` makes one, and asks for all places that are open then.
            if self.pubsub is not None and on == bool(self.places.get(name)):
                with contextlib.suppress(Exception):
                    await (self.pubsub.subscribe(name) if on else self.pubsub.unsubscribe(name))

    async def stream(
        self,
        place: UUID,
        person: UUID,
        allowed: Callable[[], Awaitable[bool]],
        *,
        beat_s: float = 15,
        longest_s: float = 600,
    ) -> AsyncIterator[bytes]:
        """What the page is sent, until it goes away, may not listen any more, or ten minutes are over: then it asks again,
        with a sign-in that is still good."""
        name, q = _name(place), asyncio.Queue[str](maxsize=20)
        self.open[person] += 1
        new = not self.places[name]
        self.places[name].add(q)
        try:
            if new:
                await self._subscribe(name, True)
            yield b'data: {"t": "look"}\n\n'  # what happened between the first look and now
            end = time.monotonic() + longest_s
            asked = time.monotonic()
            while time.monotonic() < end:
                try:
                    message = await asyncio.wait_for(q.get(), beat_s)
                except TimeoutError:
                    message = ""
                if message.startswith('{"t": "again"') or time.monotonic() - asked > 2 * beat_s:
                    asked = time.monotonic()
                    if not await allowed():
                        yield b'data: {"t": "gone"}\n\n'
                        return
                yield f"data: {message}\n\n".encode() if message else b": still here\n\n"
        finally:
            self.places[name].discard(q)
            self.open[person] -= 1
            if not self.open[person]:
                del self.open[person]
            if not self.places[name]:
                self.places.pop(name, None)
                await self._subscribe(name, False)

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
        if self.redis is not None:
            with contextlib.suppress(Exception):
                await self.redis.aclose()
