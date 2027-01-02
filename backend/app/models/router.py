"""Pick a model for a job, move to the next one when it fails, and work out what it cost.

There are three jobs: `main` (the agent's own thinking), `fast` (summaries) and `review` (the guard's
second opinion). Each has a chain such as "anthropic:claude-sonnet-5-6, openai:gpt-6.2-sol"; an agent
can override its own.

A model that just failed rests for a while: it goes to the end of the line, so the next question does not
wait for it again. It is never left out, because a resting model is better than no answer. What rests is
remembered in memory only; after a restart everything is tried again.

Free models are often slow or silent instead of busy. Each provider has a time after which the next one is
asked (`timeout_s` in models.yaml). When a slow one is asked again it gets more time, so that a long answer
still gets through when there is nobody else, and so does one that has begun to write.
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
REST_S, SILENT_REST_S, LONGEST_REST_S = 30, 120, 900  # doubles each time the same model fails again
pause = asyncio.sleep


class Silent(ProviderError):
    """It did not say that it is busy. It said nothing."""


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


def _advice(last: dict[str, ProviderError]) -> str:
    """What a person can do about it, given the newest problem of each model."""

    def those(*status: int) -> str:
        return " and ".join(dict.fromkeys(name.split(":")[0] for name, e in last.items() if e.status in status))

    said = []
    if any(e.temporary for e in last.values()):
        said.append("The AI models are busy or over their limit right now. Please ask me again in a few minutes.")
    if names := those(401, 403):
        said.append(f"The AI provider refused the key ({names}). Please check it.")
    if names := those(402):
        said.append(f"The account at the AI provider is out of credit ({names}).")
    return " ".join(said) or "No AI model gave me a usable answer. Please ask me again in a few minutes."


class ModelRouter:
    def __init__(self, st: Settings, http: httpx.AsyncClient | None = None) -> None:
        self.st, self.http = st, http or httpx.AsyncClient()
        self.whole: set[str] = set()  # models that refused to send an answer piece by piece
        self.rests: dict[str, tuple[float, int]] = {}  # model: (until when, how often it failed in a row)

    def _key(self, provider: str) -> str:
        secret = getattr(self.st, f"{provider}_api_key", None)
        return secret.get_secret_value() if secret else ""

    def _usable(self, provider: str) -> bool:
        return bool(self._key(provider) or self._conf(provider).get("no_key"))

    def _conf(self, provider: str) -> dict[str, Any]:
        conf = load("models.yaml")["providers"][provider]
        return {**conf, "base_url": self.st.local_model_url} if provider == "local" else conf

    def _chain(self, task: TaskClass, overrides: dict[str, str] | None) -> list[tuple[str, str]]:
        st, main = self.st, (overrides or {}).get("main") or self.st.model_main
        first = {"main": main, "fast": st.model_fast, "review": st.model_review}[task]
        return list(dict.fromkeys(parse_chain(first) + parse_chain(main)))

    def _rest(self, name: str, e: ProviderError) -> None:
        if e.status in (401, 402, 403, 404, 410):  # the key, the account, or a model that is gone
            self.rests[name] = (time.monotonic() + LONGEST_REST_S, 0)
        elif e.temporary:
            times = self.rests.get(name, (0.0, 0))[1]
            first = (
                SILENT_REST_S if isinstance(e, Silent) else REST_S
            )  # finding out again costs the most time there
            rest = max(e.wait_s or 0, min(first * 2**times, LONGEST_REST_S))
            self.rests[name] = (time.monotonic() + rest, times + 1)
        # Anything else was about this one question, for example too long for this model.

    def _resting(self, pair: tuple[str, str]) -> float:
        return max(self.rests.get(":".join(pair), (0.0, 0))[0] - time.monotonic(), 0.0)

    async def complete(
        self, task: TaskClass, req: ChatRequest, overrides: dict[str, str] | None = None
    ) -> ChatResponse:
        """The first usable answer in the chain, resting models last. When the ones that failed were only
        busy, wait and ask those again; a wrong key or a refused request is not asked twice."""
        wanted = self._chain(task, overrides)
        chain = [(p, m) for p, m in wanted if self._usable(p)]
        if not chain:
            names = ", ".join(dict.fromkeys(p for p, _ in wanted))
            raise AllModelsFailed([f"no key for {names}"], self._no_key(names))
        failures: list[str] = []
        last: dict[str, ProviderError] = {}
        until = time.monotonic() + min(self.st.model_timeout_s, req.within_s or self.st.model_timeout_s)
        failed: str | None = None
        cut: dict[int | None, bool] = {}  # by room: whether something has to be left out

        def tight(pair: tuple[str, str]) -> bool:
            room = self._conf(pair[0]).get("room")
            if req.fit and room not in cut:
                cut[room] = bool(req.fit(req, room)[1]["left_out"])
            return cut.get(room, False)

        for attempt in range(1, ROUNDS + 1):
            busy: list[tuple[str, str]] = []
            waits: list[float] = []
            # Keeps the order among the rested, except that a model that can take the whole conversation goes before one that cannot.
            line = sorted(chain, key=lambda pair: (self._resting(pair), tight(pair)))
            for i, (provider, model) in enumerate(line):
                name = f"{provider}:{model}"
                if (left := until - time.monotonic()) <= 0:
                    break
                if req.within_s and i < len(line) - 1:
                    left /= 2  # or a silent one uses up all the time, and nobody asks the next
                if req.on_try:
                    await req.on_try(name, failed)
                try:
                    resp = await self._ask(task, provider, model, req, attempt, left)
                except ProviderError as e:
                    log.warning("model call failed", extra={"model": name, "error": str(e)[:300]})
                    if req.on_text:
                        await req.on_text("")  # the next one starts from the beginning
                    failures.append(f"{name}: {e}")
                    last[name], failed = e, name
                    self._rest(name, e)
                    if e.temporary:
                        busy.append((provider, model))
                        waits.append(e.wait_s if e.wait_s is not None else 2.0 * 4 ** (attempt - 1))
                    continue
                self.rests.pop(name, None)
                resp.failovers = failures
                return resp
            # The guard's reviewer does not wait: without it, a person is simply asked.
            wait = min(waits, default=0.0)  # until the first of them may be back
            if not busy or attempt == ROUNDS or task == "review" or time.monotonic() + wait > until:
                break
            chain = busy
            await pause(min(wait, 60))
        raise AllModelsFailed(failures, _advice(last))

    async def check(self) -> list[tuple[str, str, str]]:
        """(model, "works", "busy", "no answer" or "FAILS", what it said) for every model in the settings that has a key,
        in the order they are used. Agents work through tools, so each one is asked to use one."""
        tasks: tuple[TaskClass, ...] = ("main", "fast", "review")
        wanted = list(dict.fromkeys(pair for t in tasks for pair in self._chain(t, None)))
        chain = [(p, m) for p, m in wanted if self._usable(p)]
        if not chain:
            return [("no model", "FAILS", self._no_key(", ".join(dict.fromkeys(p for p, _ in wanted))))]
        tool = {"name": "report", "description": "Report that you are ready.", "input_schema": {"type": "object"}}
        ask = "Call the tool named report now, without arguments."
        question = ChatRequest(system="Use tools.", messages=[Msg(role="user", content=ask)], tools=[tool])

        async def one(provider: str, model: str) -> tuple[str, str, str]:
            name = f"{provider}:{model}"
            try:
                r = await self._ask("fast", provider, model, question)
            except ProviderError as e:
                return name, "FAILS" if not e.temporary else "busy" if e.status else "no answer", str(e)
            return (
                name,
                "works",
                "" if r.tool_calls else "it answers, but did not use the tool it was asked to use",
            )

        return await asyncio.gather(*(one(p, m) for p, m in chain))

    async def _ask(
        self,
        task: TaskClass,
        provider: str,
        model: str,
        req: ChatRequest,
        attempt: int = 1,
        left: float | None = None,
    ) -> ChatResponse:
        name, conf, key = f"{provider}:{model}", self._conf(provider), self._key(provider)
        given = None
        if req.fit:  # what fits this model; see engine/context.py
            req, given = req.fit(req, conf.get("room"))
        extra = load("models.yaml")["models"].get(name, {}).get("extra", {})
        most = left if left is not None else float(self.st.model_timeout_s)
        timeout = min(most, conf.get("timeout_s", most) * attempt)

        async def once(req: ChatRequest) -> ChatResponse:
            with span("model", model=name, task=task):
                if conf["kind"] == "anthropic":
                    return await anthropic.complete(self.http, conf, key, model, req, timeout, extra)
                return await openai_compat.complete(self.http, provider, conf, key, model, req, timeout, extra)

        in_one = req.model_copy(update={"on_text": None})
        try:
            # The whole answer in this time: httpx alone would start counting again with every byte.
            async with asyncio.timeout(timeout) as clock:
                now = asyncio.get_running_loop().time
                latest = now() + most

                async def heard(text: str) -> None:
                    """An answer that is being written may take longer than one that has not begun."""
                    if text:
                        clock.reschedule(max(clock.when() or 0, min(now() + timeout, latest)))
                    await req.on_text(text)  # type: ignore[misc]

                try:
                    piecewise = req.model_copy(update={"on_text": heard}) if req.on_text else req
                    resp = await once(in_one if name in self.whole else piecewise)
                except ProviderError as e:
                    if e.status not in (400, 422) or not req.on_text or name in self.whole:
                        raise
                    resp = await once(in_one)  # it may not know how to send pieces. If this works, that was it
                    self.whole.add(name)
        except TimeoutError:
            raise Silent(f"no answer within {timeout:.0f} seconds", temporary=True) from None
        if req.on_text and not (
            resp.usage.tokens_in or resp.usage.tokens_out
        ):  # never $0 because a number was missing
            asked = (
                len(req.system)
                + sum(len(m.content) + len(str(m.tool_calls)) for m in req.messages)
                + len(str(req.tools))
            )
            resp.usage = Usage(tokens_in=asked // 3 + 1, tokens_out=len(resp.text + str(resp.tool_calls)) // 3 + 1)
        resp.usage.cost_usd, resp.usage.price_known = price(provider, model, resp.usage)
        if not resp.usage.price_known:
            log.warning("no price for this model; charging the highest known price", extra={"model": name})
        resp.served_by, resp.given = name, given
        return resp

    def _no_key(self, names: str) -> str:
        unused = [p for p, c in load("models.yaml")["providers"].items() if self._key(p) and not c.get("no_key")]
        if unused:
            return (
                f"There is a key for {unused[0]}, but the models to use are all from {names}. "
                f"Name one of {unused[0]}'s models in MODEL_MAIN, as {unused[0]}:model, and start me again."
            )
        return f"I have no key for any AI model yet. Put one in .env ({names}) and start me again."

    async def embed_many(self, texts: list[str]) -> tuple[list[list[float]], str] | None:
        """(the vectors, which model made them), from the first model in the list that has a key. Always the same one, not
        the next when it fails: vectors of two models cannot be compared."""
        if self.st.embedding_model.strip().lower() in ("", "none"):
            return None
        for provider, model in parse_chain(self.st.embedding_model):
            if self._usable(provider):
                v = await openai_compat.embed(self.http, self._conf(provider), self._key(provider), model, texts)
                return v, f"{provider}:{model}"
        return None

    async def embed(self, text: str) -> tuple[list[float], str] | None:
        got = await self.embed_many([text])
        return (got[0][0], got[1]) if got else None
