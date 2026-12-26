"""Giving a customer their money back, in full or in part.

The same care as for a payout: write it down, send it with our own id as the key, write down the answer.
When the answer is lost we do not guess. Razorpay keeps our id with the refund, so we ask for the list of
refunds of that payment and look for it there.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.db import Row, Tx, audit, notify
from app.guard.money import PaymentProblem, fmt, to_minor
from app.guard.razorpay import NoAnswer, NotSent

if TYPE_CHECKING:
    from app.guard.payments import Payments

log = logging.getLogger(__name__)
NEXT = {
    "sending": {"unknown", "pending", "processed", "failed"},
    "unknown": {"pending", "processed", "failed"},
    "pending": {"processed", "failed"},
    "failed": {"processed"},
    "processed": set(),
}


class Refunds:
    def __init__(self, payments: Payments) -> None:
        self.pay = payments

    async def check(self, tx: Tx, request_id: str, amount: Any) -> tuple[Row, int]:
        """The paid request and how much of it to give back. Holds the request until the transaction ends, so
        two refunds cannot both fit into what is left."""
        r = await tx.one("SELECT * FROM payment_requests WHERE id::text = :i FOR UPDATE", i=request_id)
        if not r:
            raise PaymentProblem("there is no payment request with that id", 404)
        if r["status"] != "paid":
            raise PaymentProblem("only a request that was paid can be refunded")
        left = r["amount_minor"] - await tx.value(
            "SELECT coalesce(sum(amount_minor), 0)::bigint FROM refunds WHERE request_id = :r AND status <> 'failed'",
            r=r["id"],
        )
        if left <= 0:
            raise PaymentProblem("all of it was already refunded")
        minor = left if amount is None else to_minor(amount)
        if minor > left:
            raise PaymentProblem(f"only {fmt(left, r['currency'])} of it is left to refund")
        return r, minor

    async def make(
        self,
        tenant_id: UUID,
        refund_id: UUID,
        request_id: str,
        amount: Any,
        reason: str,
        by: UUID,
        approval_id: UUID | None = None,
    ) -> Row:
        """Refund, once per `refund_id`, however often this is called."""
        first = False
        async with self.pay.db.tenant(tenant_id) as tx:
            # The request's lock comes first, so a second press of the button waits here and then finds the refund.
            await tx.run("SELECT 1 FROM payment_requests WHERE id::text = :r FOR UPDATE", r=request_id)
            row = await tx.one("SELECT * FROM refunds WHERE id = :i", i=refund_id)
            if not row:
                r, minor = await self.check(tx, request_id, amount)
                row = await tx.one(
                    "INSERT INTO refunds (id, tenant_id, request_id, amount_minor, reason, approval_id, decided_by) "
                    "VALUES (:i, :t, :r, :a, :w, :ap, :by) RETURNING *",
                    i=refund_id,
                    t=tenant_id,
                    r=r["id"],
                    a=minor,
                    w=reason[:250],
                    ap=approval_id,
                    by=by,
                )
                await audit(tx, tenant_id, by, "refund.made", r["id"], amount_minor=minor, currency=r["currency"])
                first = True
        assert row
        return await self._send(row, first) if row["status"] in ("sending", "unknown") else row

    async def _send(self, refund: Row, first: bool = False) -> Row:
        async with self.pay.db.tenant(refund["tenant_id"]) as tx:
            r, client = await self._client(tx, refund["request_id"])
        status, external, error = "processed", f"simulated_{refund['id'].hex[:12]}", None
        if client:
            try:
                res = await client.refund(
                    r["payment_id"], refund["amount_minor"], refund["id"].hex, refund["reason"]
                )
                status, external = self._status(res), res.get("id")
            except NotSent as e:
                status, external, error = "failed" if first else "unknown", None, str(e)
            except NoAnswer as e:
                status, external, error = "unknown", None, str(e)
        async with self.pay.db.tenant(refund["tenant_id"]) as tx:
            return await self._update(tx, refund["id"], status, external, error)

    async def _client(self, tx: Tx, request_id: UUID) -> tuple[Row, Any]:
        r = await tx.one("SELECT * FROM payment_requests WHERE id = :r", r=request_id)
        assert r
        account = await tx.one("SELECT * FROM payment_accounts WHERE id = :a", a=r["account_id"])
        assert account
        return r, None if account["kind"] == "simulated" else await self.pay.razorpay(tx, account)

    @staticmethod
    def _status(entity: dict[str, Any]) -> str:
        return entity["status"] if entity.get("status") in ("processed", "failed") else "pending"

    async def _update(self, tx: Tx, refund_id: UUID, status: str, external: str | None, error: str | None) -> Row:
        old = await tx.one("SELECT * FROM refunds WHERE id = :i FOR UPDATE", i=refund_id)
        assert old
        if status != old["status"] and status not in NEXT[old["status"]]:
            return old
        row = await tx.one(
            "UPDATE refunds SET status = :s, external_id = coalesce(:x, external_id), error = :e, updated_at = now() "
            "WHERE id = :i RETURNING *",
            s=status,
            x=external,
            e=error,
            i=refund_id,
        )
        assert row
        words = {"processed": "went through", "failed": "did not go through"}.get(status)
        if words and old["status"] in ("unknown", "pending") and row["decided_by"]:  # they were told "on its way"
            r = await tx.one("SELECT * FROM payment_requests WHERE id = :r", r=row["request_id"])
            assert r
            await notify(
                tx,
                row["tenant_id"],
                row["decided_by"],
                "payment",
                f"The refund of {fmt(row['amount_minor'], r['currency'])} to {r['customer_name']} {words}.",
                ref_id=r["id"],
            )
        return row

    async def heard(self, tx: Tx, account_id: UUID, entity: dict[str, Any]) -> None:
        """A refund as Razorpay describes it, from a webhook or a list. It may be one that somebody made in
        Razorpay's own dashboard; that is written down too, so our numbers stay right."""
        r = await tx.one(
            "SELECT * FROM payment_requests WHERE account_id = :a AND payment_id = :p FOR UPDATE",
            a=account_id,
            p=entity.get("payment_id"),
        )
        if not r or not entity.get("id") or not isinstance(entity.get("amount"), int):
            return
        known = await tx.one(
            "SELECT id FROM refunds WHERE request_id = :r AND (external_id = :x OR replace(id::text, '-', '') = :ref)",
            r=r["id"],
            x=entity["id"],
            ref=entity.get("receipt"),
        )
        if not known:
            known = await tx.one(
                "INSERT INTO refunds (id, tenant_id, request_id, amount_minor, reason, external_id) "
                "VALUES (:i, :t, :r, :a, 'Made in Razorpay''s own dashboard', :x) RETURNING id",
                i=uuid4(),
                t=r["tenant_id"],
                r=r["id"],
                a=entity["amount"],
                x=entity["id"],
            )
        assert known
        await self._update(tx, known["id"], self._status(entity), entity["id"], None)

    async def settle(self) -> int:
        """Find out about refunds that are still open. Runs every minute."""
        async with self.pay.db.system() as tx:
            rows = await tx.all(
                "SELECT *, created_at < now() - interval '1 hour' AS old FROM refunds WHERE status IN ('sending', 'unknown', 'pending') "
                "AND updated_at < now() - interval '45 seconds' ORDER BY updated_at LIMIT 50"
            )
        for f in rows:
            try:
                async with self.pay.db.tenant(f["tenant_id"]) as tx:
                    await tx.run("UPDATE refunds SET updated_at = now() WHERE id = :i", i=f["id"])
                    r, client = await self._client(tx, f["request_id"])
                listed = await client.refunds(r["payment_id"]) if client else []
                theirs = next(
                    (x for x in listed if f["id"].hex == x.get("receipt") or f["external_id"] == x["id"]), None
                )
                if theirs:
                    async with self.pay.db.tenant(f["tenant_id"]) as tx:
                        await self.heard(tx, r["account_id"], theirs)
                elif f["status"] != "pending" and not f["old"]:
                    await self._send(f)
                elif f["status"] != "pending":
                    async with self.pay.db.tenant(f["tenant_id"]) as tx:
                        await self._update(tx, f["id"], "failed", None, "Razorpay has no such refund")
            except Exception:  # noqa: BLE001 - one bad refund must not stop the others
                log.exception("could not settle refund", extra={"refund_id": str(f["id"])})
        return len(rows)
