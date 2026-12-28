"""Rate limits, shared by every copy of a service through Valkey (the open-source Redis).

The method is GCRA. It works like a token bucket but stores one number per caller: the time at which
their allowance will be full again. Each request pushes that time forward; a request that would push
it too far ahead is refused. The check and the update are one script inside Valkey, so two servers
handling the same person at the same moment cannot both let the last request through.

If Valkey cannot be reached, each copy keeps its own count for a few seconds and tries again. The
limit gets looser during an outage; the product does not go down with the cache.
"""

from __future__ import annotations

import logging
import math
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from app.web import context

log = logging.getLogger(__name__)

_LUA = """
local t, tau = tonumber(ARGV[1]), tonumber(ARGV[2])
local clock = redis.call('TIME')
local now = tonumber(clock[1]) * 1000000 + tonumber(clock[2])
local full_at = math.max(tonumber(redis.call('GET', KEYS[1]) or '0'), now)
local new = full_at + t
if new - tau > now then return {0, 0, new - tau - now} end
redis.call('SET', KEYS[1], string.format('%.0f', new), 'PX', math.max(1, math.ceil((new - now) / 1000)))
return {1, math.floor((tau - (new - now)) / t), 0}
"""


@dataclass(frozen=True)
class Policy:
    """`per_minute` requests a minute on average, with short bursts of ten seconds' worth, or `at_once` of them."""

    name: str
    per_minute: int
    at_once: int = 0

    @property
    def interval_us(self) -> int:
        return math.ceil(60_000_000 / self.per_minute)

    @property
    def burst(self) -> int:
        return self.at_once or max(1, round(self.per_minute / 6))


class Limiter:
    def __init__(self, redis: Any = None, cooldown_s: float = 5.0, max_keys: int = 50_000) -> None:
        self._script = redis.register_script(_LUA) if redis is not None else None
        self._cooldown, self._skip_until = cooldown_s, 0.0
        self._local: OrderedDict[str, int] = OrderedDict()
        self._max_keys = max_keys

    async def take(self, policy: Policy, who: str) -> tuple[bool, int, float]:
        """(allowed, requests left in this burst, seconds to wait)."""
        key, tau = f"rl:{policy.name}:{who}", policy.interval_us * policy.burst
        if self._script is not None and time.monotonic() >= self._skip_until:
            try:
                ok, left, wait = await self._script(keys=[key], args=[policy.interval_us, tau])
                return bool(ok), int(left), int(wait) / 1e6
            except Exception as e:  # noqa: BLE001 - any cache trouble means: count here instead
                self._skip_until = time.monotonic() + self._cooldown
                log.warning(
                    "rate limit cache unreachable; counting in this process", extra={"error": type(e).__name__}
                )
        now = time.monotonic_ns() // 1000
        new = max(self._local.get(key, 0), now) + policy.interval_us
        if new - tau > now:
            return False, 0, (new - tau - now) / 1e6
        self._local[key] = new
        self._local.move_to_end(key)
        while len(self._local) > self._max_keys:
            self._local.popitem(last=False)
        return True, (tau - (new - now)) // policy.interval_us, 0.0

    async def check(self, policy: Policy, who: str) -> None:
        ok, left, wait = await self.take(policy, who)
        if (headers := context.extra_headers.get()) is not None:
            headers.append((b"ratelimit-policy", f'"{policy.name}";q={policy.per_minute};w=60'.encode()))
            headers.append((b"ratelimit", f'"{policy.name}";a={left}'.encode()))
        if not ok:
            raise HTTPException(
                429, "too many requests; please slow down", {"Retry-After": str(max(1, math.ceil(wait)))}
            )


def connect_cache(url: str) -> Any:
    if not url:
        return None
    from redis.asyncio import Redis
    from redis.asyncio.retry import Retry
    from redis.backoff import NoBackoff

    # Short timeouts on purpose: this sits in front of every request.
    return Redis.from_url(
        url,
        socket_timeout=0.25,
        socket_connect_timeout=0.25,
        retry=Retry(NoBackoff(), 1),
        health_check_interval=30,
    )
