"""Stand-ins for the outside world. Everything else in the tests is the real thing: a real Postgres
with the real roles, the real services over HTTP, real tokens and real signatures."""

from __future__ import annotations

import asyncio
import hashlib
import heapq
import hmac
import itertools
import json
import time
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import httpx

from app.domain import ToolCall
from app.models.types import ChatRequest, ChatResponse, Usage
from app.queue.sqs import VISIBILITY_S, Message


def says(text: str = "", *calls: tuple[str, dict[str, Any]], cost: float = 0.001) -> ChatResponse:
    return ChatResponse(
        text=text,
        tool_calls=[ToolCall(id=f"call_{uuid4().hex[:10]}", name=n, args=a) for n, a in calls],
        served_by="script:model",
        usage=Usage(tokens_in=100, tokens_out=20, cost_usd=cost),
    )


class ScriptedModels:
    """Answers from a list, or from a function of the request. The reviewer's verdict is fixed."""

    def __init__(
        self, *script: ChatResponse | Callable[[ChatRequest], ChatResponse] | Exception, verdict: str = "allow"
    ) -> None:
        self.script: list[Any] = list(script)
        self.verdict = verdict
        self.remark = ""  # what the checker says, when a test wants to see it
        self.judge: Any = "right"  # what the AI says that compares the answer to a quality check
        self.seen: list[tuple[str, ChatRequest]] = []

    def then(self, *more: Any) -> None:
        self.script += more

    async def complete(self, task: str, req: ChatRequest, overrides: Any = None) -> ChatResponse:
        self.seen.append((task, req))
        if task == "review" and self.remark and "You check work of an AI agent" in req.system:
            return says(json.dumps({"verdict": "fine", "reason": self.remark}))
        if task == "review" and "You compare an answer" in req.system:
            said = self.judge(json.loads(req.messages[0].content)) if callable(self.judge) else self.judge
            if isinstance(said, Exception):
                raise said
            return says(said if said.startswith("raw:") else json.dumps({"verdict": said, "reason": "scripted"}))
        if task == "review":
            return says(json.dumps({"verdict": self.verdict, "reason": "scripted"}))
        if task == "fast":
            return says("summary of earlier work")
        step = (
            self.script[0]
            if len(self.script) == 1 and callable(self.script[0])
            else (self.script.pop(0) if self.script else says("done"))
        )
        if isinstance(step, Exception):
            raise step
        out = step(req) if callable(step) else step
        if req.on_text and out.text:  # as a real one does: half of it, and then all of it
            await req.on_text(out.text[: len(out.text) // 2])
            await req.on_text(out.text)
        return out

    async def embed(self, text: str) -> None:
        return None

    async def embed_many(self, texts: list[str]) -> None:
        return None

    def asked(self, task: str = "main") -> list[ChatRequest]:
        return [r for t, r in self.seen if t == task]


class FakeRazorpay:
    """Behaves like the documented API: remembers payouts by idempotency key, refuses the same key with a
    different body, signs payments and webhooks. `trouble` makes the next calls fail in a chosen way."""

    KEY, SECRET, HOOK = "rzp_test_abcdefgh123456", "test-key-secret", "test-hook-secret"

    def __init__(self) -> None:
        self.payouts: dict[str, dict[str, Any]] = {}
        self.bodies: dict[str, Any] = {}
        self.orders: dict[str, dict[str, Any]] = {}
        self.payments: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []
        self.trouble: list[str] = []
        self.pages: dict[str, str] = {}  # the rest of the web, by address
        self.hosts: set[str] = set()
        self.payout_status = "processed"
        self.refuse_capture = False
        self.refunds: dict[str, dict[str, Any]] = {}
        self.refund_status = "processed"

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path.removeprefix("/v1")
        self.calls.append((req.method, path))
        if req.url.host != "api.razorpay.com":
            self.hosts.add(req.url.host)
            page = self.pages.get(str(req.url))
            return httpx.Response(
                200 if page else 404, text=page or "not found", headers={"content-type": "text/html"}
            )
        if req.headers["authorization"] != httpx.BasicAuth(self.KEY, self.SECRET)._auth_header:
            return httpx.Response(401, json={"error": {"description": "Authentication failed"}})
        trouble = self.trouble.pop(0) if self.trouble else ""
        if trouble == "refuse":
            return httpx.Response(400, json={"error": {"description": "The fund account is not valid"}})
        if trouble == "down":
            return httpx.Response(502, text="bad gateway")
        body = json.loads(req.content) if req.content else {}
        out = self._route(req, path, body)
        if trouble == "lost answer":  # it happened, but the reply never arrives
            raise httpx.ReadTimeout("timed out", request=req)
        return out

    def _route(self, req: httpx.Request, path: str, body: dict[str, Any]) -> httpx.Response:
        if path == "/payouts":
            key = req.headers["x-payout-idempotency"]
            assert 4 <= len(key) <= 36
            if key in self.payouts:
                if self.bodies[key] != body:
                    return httpx.Response(
                        400,
                        json={
                            "error": {"description": "Different request body sent for the same Idempotency Header"}
                        },
                    )
                return httpx.Response(200, json=self.payouts[key])
            self.bodies[key] = body
            self.payouts[key] = {
                "id": f"pout_{uuid4().hex[:14]}",
                "entity": "payout",
                "status": self.payout_status,
                "amount": body["amount"],
                "currency": body["currency"],
                "reference_id": body["reference_id"],
            }
            return httpx.Response(200, json=self.payouts[key])
        if path.startswith("/payouts/"):
            return httpx.Response(
                200, json=next(p for p in self.payouts.values() if p["id"] == path.split("/")[2])
            )
        if path == "/orders":
            order = {"id": f"order_{uuid4().hex[:14]}", "entity": "order", "status": "created", **body}
            self.orders[order["id"]] = order
            return httpx.Response(200, json=order)
        if path.startswith("/orders/"):
            return httpx.Response(
                200, json={"items": [p for p in self.payments.values() if p["order_id"] == path.split("/")[2]]}
            )
        if path.endswith("/capture"):
            if self.refuse_capture:
                return httpx.Response(400, json={"error": {"description": "This order is already paid"}})
            p = self.payments[path.split("/")[2]]
            assert (body["amount"], body["currency"]) == (p["amount"], p["currency"])
            p["status"] = "captured"
            return httpx.Response(200, json=p)
        if path.endswith("/refund"):
            key, pid = req.headers["x-refund-idempotency"], path.split("/")[2]
            assert len(key) >= 10
            if key not in self.refunds:
                before = sum(f["amount"] for f in self.refunds.values() if f["payment_id"] == pid)
                if before + body["amount"] > self.payments[pid]["amount"]:
                    return httpx.Response(400, json={"error": {"description": "greater than amount captured"}})
                self.refunds[key] = {
                    "id": f"rfnd_{uuid4().hex[:14]}",
                    "entity": "refund",
                    "payment_id": pid,
                    "status": self.refund_status,
                    "amount": body["amount"],
                    "receipt": body["receipt"],
                }
            return httpx.Response(200, json=self.refunds[key])
        if path.endswith("/refunds"):
            return httpx.Response(
                200, json={"items": [f for f in self.refunds.values() if f["payment_id"] == path.split("/")[2]]}
            )
        if path.startswith("/payments/"):
            p = self.payments.get(path.split("/")[2])
            return (
                httpx.Response(200, json=p)
                if p
                else httpx.Response(400, json={"error": {"description": "The id provided does not exist"}})
            )
        return httpx.Response(404, json={"error": {"description": "not found"}})

    # ---- what a customer and Razorpay's servers do
    def customer_pays(self, order_id: str, status: str = "captured", amount: int | None = None) -> tuple[str, str]:
        """The customer completes Checkout. Returns the payment id and Razorpay's signature."""
        o = self.orders[order_id]
        pid = f"pay_{uuid4().hex[:14]}"
        self.payments[pid] = {
            "id": pid,
            "entity": "payment",
            "order_id": order_id,
            "status": status,
            "amount": amount or o["amount"],
            "currency": o["currency"],
        }
        return pid, hmac.new(self.SECRET.encode(), f"{order_id}|{pid}".encode(), hashlib.sha256).hexdigest()

    def event(
        self, name: str, entity: dict[str, Any], event_id: str | None = None, secret: str | None = None
    ) -> tuple[bytes, dict[str, str]]:
        """A webhook delivery: the raw body and its headers."""
        kind = {"order": "payment"}.get(name.split(".")[0], name.split(".")[0])
        raw = json.dumps({"entity": "event", "event": name, "payload": {kind: {"entity": entity}}}).encode()
        sig = hmac.new((secret or self.HOOK).encode(), raw, hashlib.sha256).hexdigest()
        return raw, {
            "x-razorpay-signature": sig,
            "x-razorpay-event-id": event_id or f"evt_{uuid4().hex[:14]}",
            "content-type": "application/json",
        }


class MemoryQueue:
    """The same behaviour in memory, for tests. `now` can be moved forward by hand."""

    def __init__(self) -> None:
        self._heap: list[tuple[float, int, str, int]] = []
        self._out: dict[str, tuple[float, str, int]] = {}
        self._ids = itertools.count()
        self.shift = 0.0
        self.made = 1

    async def born(self) -> str:
        return str(self.made)

    def restart(self) -> None:
        """Everything in it is gone."""
        self._heap, self._out, self.made = [], {}, self.made + 1

    def now(self) -> float:
        return time.monotonic() + self.shift

    async def send(self, messages: list[tuple[str, int]]) -> list[str | None]:
        for body, delay_s in messages:
            heapq.heappush(self._heap, (self.now() + delay_s, next(self._ids), body, 0))
        return [None] * len(messages)

    async def receive(self, limit: int, wait_s: int) -> list[Message]:
        for receipt, (until, body, n) in list(self._out.items()):
            if until <= self.now():
                del self._out[receipt]
                heapq.heappush(self._heap, (until, next(self._ids), body, n))
        out = []
        while self._heap and len(out) < limit and self._heap[0][0] <= self.now():
            _, i, body, n = heapq.heappop(self._heap)
            self._out[str(i)] = (self.now() + VISIBILITY_S, body, n + 1)
            out.append(Message(body, str(i), n + 1))
        if not out and wait_s:
            await asyncio.sleep(0.02)
        return out

    async def delete(self, m: Message) -> None:
        self._out.pop(m.receipt, None)

    async def hide(self, m: Message, seconds: int) -> None:
        if m.receipt in self._out:
            _, body, n = self._out[m.receipt]
            self._out[m.receipt] = (self.now() + seconds, body, n)

    def __len__(self) -> int:
        return len(self._heap) + len(self._out)
