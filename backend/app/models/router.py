"""Pick a model for a job, fall back to the next one when it fails, and work out what it cost.

There are three jobs: `main` (the agent's own thinking), `fast` (summaries) and `review` (the guard's
second opinion). Each has a chain such as "anthropic:claude-sonnet-5-6, openai:gpt-6.2-sol"; an agent
can override its own.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from app.config import load
from app.domain import Msg
from app.models import anthropic, openai_compat
from app.models.types import ChatRequest, ChatResponse, ProviderError, TaskClass, Usage
from app.settings import Settings
from app.web.telemetry import span

log = logging.getLogger(__name__)
ROUNDS = 3  # how often a provider that is only busy is asked again
pause = asyncio.sleep


class AllModelsFailed(Exception):
    """`advice` is written for the person who is waiting for an answer."""

    def __init__(self, failures: list[str], advice: str) -> None:
        super().__init__("; ".join(failures) or "no model is configured")
        self.advice = advice


def parse_chain(chain: str) -> list[tuple[str, str]]:
    out = []
    for item in filter(None, (x.strip() for x in chain.split(","))):
        provider, _, model = item.partition(":")
        if provider not in load("models.yaml")["providers"] or not model:
            raise ValueError(f"'{item}' is not provider:model with a known provider")
        out.append((provider, model))
    return out


def price(provider: str, model: str, u: Usage) -> tuple[float, bool]:
    """(cost in dollars, whether we actually know this model's price)."""
    cat = load("models.yaml")
    if cat["providers"].get(provider, {}).get("free"):
        return 0.0, True
    p: dict[str, Any] | None = cat["models"].get(f"{provider}:{model}")
    known = p is not None
    if p is None:  # never $0: charge the dearest model we know, so the spending caps still bite
        p = max(cat["models"].values(), key=lambda m: m["output"])
    if (long := p.get("long")) and u.tokens_in > long["above"]:
        p = long
    fresh = max(u.tokens_in - u.tokens_cached - u.tokens_cache_write, 0)
    total = (
        fresh * p["input"]
        + u.tokens_cached * p.get("cached", p["input"])
        + u.tokens_cache_write * p.get("write", p["input"])
        + u.tokens_out * p["output"]
    )
    return total / 1_000_000, known


def _advice(failures: list[str]) -> str:
    why = " ".join(failures)
    if "HTTP 401" in why or "HTTP 403" in why:
        return "The AI provider refused the key. Please check it, then ask me again."
    if "HTTP 402" in why or "HTTP 429" in why:
        return "The AI provider says the account is out of credit or over its limit. Please check it, then ask me again."
    return "No AI model gave me a usable answer. Please ask me again in a few minutes."


class ModelRouter:
    def __init__(self, st: Settings, http: httpx.AsyncClient | None = None) -> None:
        self.st, self.http = st, http or httpx.AsyncClient()

    def _key(self, provider: str) -> str:
        secret = getattr(self.st, f"{provider}_api_key", None)
        return secret.get_secret_value() if secret else ""

    def _conf(self, provider: str) -> dict[str, Any]:
        conf = load("models.yaml")["providers"][provider]
        return {**conf, "base_url": self.st.local_model_url} if provider == "local" else conf

    def _chain(self, task: TaskClass, overrides: dict[str, str] | None) -> list[tuple[str, str]]:
        st, main = self.st, (overrides or {}).get("main") or self.st.model_main
        first = {"main": main, "fast": st.model_fast, "review": st.model_review}[task]
        return list(dict.fromkeys(parse_chain(first) + parse_chain(main)))

    async def complete(
        self, task: TaskClass, req: ChatRequest, overrides: dict[str, str] | None = None
    ) -> ChatResponse:
        """The first usable answer in the chain. When the ones that failed were only busy, wait and ask
        those again; a wrong key or a refused request is not asked twice."""
        wanted = self._chain(task, overrides)
        chain = [(p, m) for p, m in wanted if self._key(p) or self._conf(p).get("free")]
        if not chain:
            names = ", ".join(dict.fromkeys(p for p, _ in wanted))
            raise AllModelsFailed([f"no key for {names}"], self._no_key(names))
        failures: list[str] = []
        until = time.monotonic() + self.st.model_timeout_s
        for attempt in range(1, ROUNDS + 1):
            busy: list[tuple[str, str]] = []
            wait = 0.0
            for provider, model in chain:
                try:
                    resp = await self._ask(task, provider, model, req)
                except ProviderError as e:
                    log.warning("model call failed", extra={"model": f"{provider}:{model}", "error": str(e)[:300]})
                    failures.append(f"{provider}:{model}: {e}")
                    if e.temporary:
                        busy.append((provider, model))
                        wait = max(wait, e.wait_s if e.wait_s is not None else 2.0 * 4 ** (attempt - 1))
                    continue
                resp.failovers = failures
                return resp
            # The guard's reviewer does not wait: without it, a person is simply asked.
            if not busy or attempt == ROUNDS or task == "review" or time.monotonic() + wait > until:
                break
            chain = busy
            await pause(min(wait, 60))
        raise AllModelsFailed(failures, _advice(failures))

    async def check(self) -> list[tuple[str, str]]:
        """(model, what is wrong with it or "") for every model in the settings that has a key."""
        tasks: tuple[TaskClass, ...] = ("main", "fast", "review")
        wanted = list(dict.fromkeys(pair for t in tasks for pair in self._chain(t, None)))
        chain = [(p, m) for p, m in wanted if self._key(p) or self._conf(p).get("free")]
        if not chain:
            return [("no model", self._no_key(", ".join(dict.fromkeys(p for p, _ in wanted))))]
        out = []
        for provider, model in chain:
            question = ChatRequest(system="Answer with one word.", messages=[Msg(role="user", content="Say ok.")])
            try:
                await self._ask("fast", provider, model, question)
                out.append((f"{provider}:{model}", ""))
            except ProviderError as e:
                out.append((f"{provider}:{model}", str(e)[:300]))
        return out

    async def _ask(self, task: TaskClass, provider: str, model: str, req: ChatRequest) -> ChatResponse:
        name, conf, key = f"{provider}:{model}", self._conf(provider), self._key(provider)
        extra, timeout = load("models.yaml")["models"].get(name, {}).get("extra", {}), self.st.model_timeout_s
        with span("model", model=name, task=task):
            if conf["kind"] == "anthropic":
                resp = await anthropic.complete(self.http, conf, key, model, req, timeout, extra)
            else:
                resp = await openai_compat.complete(self.http, provider, conf, key, model, req, timeout, extra)
        resp.usage.cost_usd, resp.usage.price_known = price(provider, model, resp.usage)
        if not resp.usage.price_known:
            log.warning("no price for this model; charging the highest known price", extra={"model": name})
        resp.served_by = name
        return resp

    def _no_key(self, names: str) -> str:
        unused = [p for p, c in load("models.yaml")["providers"].items() if self._key(p) and not c.get("free")]
        if unused:
            return (
                f"There is a key for {unused[0]}, but the models to use are all from {names}. "
                f"Name one of {unused[0]}'s models in MODEL_MAIN, as {unused[0]}:model, and start me again."
            )
        return f"I have no key for any AI model yet. Put one in .env ({names}) and start me again."

    async def embed(self, text: str) -> list[float] | None:
        if not self.st.embedding_model:
            return None
        provider, model = parse_chain(self.st.embedding_model)[0]
        return await openai_compat.embed(self.http, self._conf(provider), self._key(provider), model, text)
