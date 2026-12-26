"""The few Razorpay calls we use, and the two signature checks.

Test mode only: a key that does not start with rzp_test_ is refused, here and when it is saved. Going
live is a deliberate change to this file, not a setting someone can flip by accident.

Docs followed (December 2026): Orders API and Standard Checkout integration steps; "Validate and test
webhooks"; RazorpayX payouts and payout idempotency.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

import httpx

BASE_URL = "https://api.razorpay.com/v1"
TEST_KEY_PREFIX = "rzp_test_"


class NotSent(Exception):
    """Razorpay clearly refused. Nothing happened."""


class NoAnswer(Exception):
    """We cannot tell whether it happened: a timeout, a dropped connection, or a server error."""


def require_test_key(key_id: str) -> None:
    if not key_id.startswith(TEST_KEY_PREFIX):
        raise ValueError(f"only Razorpay test keys ({TEST_KEY_PREFIX}...) are accepted")


def checkout_signature_ok(secret: str, order_id: str, payment_id: str, signature: str) -> bool:
    """Checkout signs "<our order id>|<payment id>" with the key secret. The order id is the one we
    stored, not the one the browser sends back."""
    expected = hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())  # as bytes: a header can hold any character


def webhook_signature_ok(secret: str, raw_body: bytes, signature: str) -> bool:
    """Webhooks are signed over the exact bytes sent, so this must run before the body is parsed."""
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


class Razorpay:
    def __init__(self, http: httpx.AsyncClient, key_id: str, key_secret: str) -> None:
        require_test_key(key_id)
        self.http, self.auth = http, (key_id, key_secret)

    async def _call(
        self, method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        try:
            r = await self.http.request(
                method, f"{BASE_URL}{path}", json=body, auth=self.auth, headers=headers, timeout=20
            )
        except httpx.HTTPError as e:
            raise NoAnswer(f"{type(e).__name__} calling Razorpay") from e
        if r.status_code >= 500 or r.status_code in (408, 409, 425, 429):
            raise NoAnswer(f"Razorpay answered {r.status_code}")
        try:
            data = r.json()
        except ValueError:
            raise NoAnswer("Razorpay sent an unreadable answer") from None
        if r.status_code >= 300:
            raise NotSent(
                str((data.get("error") or {}).get("description") or f"Razorpay answered {r.status_code}")[:300]
            )
        return data

    # ---- money coming in
    async def create_order(self, amount_minor: int, currency: str, receipt: str) -> dict[str, Any]:
        return await self._call(
            "POST", "/orders", {"amount": amount_minor, "currency": currency, "receipt": receipt[:40]}
        )

    async def payment(self, payment_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/payments/{payment_id}")

    async def capture(self, payment_id: str, amount_minor: int, currency: str) -> dict[str, Any]:
        return await self._call(
            "POST", f"/payments/{payment_id}/capture", {"amount": amount_minor, "currency": currency}
        )

    async def order_payments(self, order_id: str) -> list[dict[str, Any]]:
        return (await self._call("GET", f"/orders/{order_id}/payments")).get("items", [])

    async def refund(self, payment_id: str, amount_minor: int, refund_id: str, reason: str) -> dict[str, Any]:
        """Our own id goes along twice: as the key that makes a retry safe, and as the receipt, by which we
        can find the refund again."""
        return await self._call(
            "POST",
            f"/payments/{payment_id}/refund",
            {"amount": amount_minor, "speed": "normal", "receipt": refund_id, "notes": {"reason": reason[:200]}},
            {"X-Refund-Idempotency": refund_id},
        )

    async def refunds(self, payment_id: str) -> list[dict[str, Any]]:
        return (await self._call("GET", f"/payments/{payment_id}/refunds")).get("items", [])

    # ---- money going out (RazorpayX)
    async def create_payout(self, body: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """The key makes a retry safe: the same key with the same body returns the first payout."""
        return await self._call("POST", "/payouts", body, {"X-Payout-Idempotency": idempotency_key})

    async def payout(self, payout_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/payouts/{payout_id}")
