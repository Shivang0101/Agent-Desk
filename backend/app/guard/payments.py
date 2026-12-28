"""Money, in both directions. Everything here runs in the guard, with the guard's database role.

Going out (pay_vendor): an agent can only ask. A person on the approvers list has to approve each
payment, once, after a fresh sign-in. Then, in this order:
  1. write down the payout, with its limits checked under a lock, and commit;
  2. send it to RazorpayX with the payout's own id as the idempotency key;
  3. write down the answer.
If the process dies or the connection drops between 1 and 3, the payout is `unknown`, not `failed`: it
keeps counting against the limits, and it is only ever sent again with the same key and body, which
RazorpayX treats as the same payout.

Coming in (request_payment): a request has one amount, set here and never taken from the browser. The
customer pays on a public page through Razorpay Checkout. It counts as paid only when Razorpay's
signature or webhook has been verified, the amount matches, and the payment is captured. Hearing about
it twice changes nothing.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import httpx

from app.db import Db, J, Row, Tx, audit, notify
from app.guard.context import Ctx
from app.guard.money import PaymentProblem, currency_of, fmt, to_minor
from app.guard.razorpay import NoAnswer, NotSent, Razorpay, checkout_signature_ok, webhook_signature_ok
from app.guard.refunds import Refunds
from app.guard.vault import Vault
from app.settings import Settings

log = logging.getLogger(__name__)

# Everything that has moved money, or may have.
COUNTED = "('sending', 'unknown', 'processing', 'processed')"
RESEND_FOR_MINUTES = 60  # after this, a person has to look; we do not know how long keys are remembered


_PIECE = re.compile(
    r"\b(part|parts|instal+ment|instal+ments|half|rest|remaining|balance|first|second|third|last|of|\d)\b"
)


def same_bill(one: str, other: str) -> bool:
    """The same number, such as INV-204, or the same words once "part 1 of 2" is taken away."""
    a, b = one.lower(), other.lower()
    numbers = [set(re.findall(r"\d{2,}", x)) for x in (a, b)]
    if all(numbers):
        return bool(numbers[0] & numbers[1])
    plain = [" ".join(re.findall(r"[^\W_]+", _PIECE.sub(" ", x))) for x in (a, b)]
    return plain[0] == plain[1]


def payout_status(remote: str) -> str:
    return {
        "queued": "processing",
        "pending": "processing",
        "processing": "processing",
        "processed": "processed",
        "reversed": "reversed",
        "rejected": "failed",
        "cancelled": "failed",
        "failed": "failed",
    }.get(remote, "processing")


# How a payout's status may change. Anything else is an old message arriving late.
NEXT = {
    "sending": {"unknown", "processing", "processed", "failed", "reversed"},
    "unknown": {"processing", "processed", "failed", "reversed"},
    "processing": {"processed", "failed", "reversed"},
    "processed": {"reversed"},  # the bank can still send the money back
    "failed": {"processed", "reversed"},  # marked as unpaid by a person, but Razorpay knows better
    "reversed": set(),
}


class Payments:
    def __init__(self, st: Settings, db: Db, vault: Vault, http: httpx.AsyncClient) -> None:
        self.st, self.db, self.vault, self.http = st, db, vault, http
        self.refunds = Refunds(self)

    async def razorpay(self, tx: Tx, account: Row) -> Razorpay:
        secret = await self.vault.get(tx, account["tenant_id"], "payment_account", account["id"], "key_secret")
        if not secret:
            raise PaymentProblem("this payment account has no key")
        return Razorpay(self.http, account["key_id"] or "", secret)

    async def account(self, tx: Tx, *kinds: str) -> Row | None:
        return await tx.one(
            "SELECT * FROM payment_accounts WHERE kind = ANY(:k) AND status = 'active' ORDER BY kind = 'simulated', created_at LIMIT 1",  # the practice one only when there is no other
            k=list(kinds),
        )

    # ------------------------------------------------------------------ limits
    async def over_limit(self, tx: Tx, agent_id: UUID, amount: int, currency: str) -> str | None:
        """Why this payment is not allowed, or None. Two limits apply: the workspace's, counted across
        all agents together, and optionally a tighter one for this agent."""
        rows = await tx.all(
            "SELECT * FROM payment_limits WHERE currency = :c AND (agent_id IS NULL OR agent_id = :a)",
            c=currency,
            a=agent_id,
        )
        if not any(r["agent_id"] is None for r in rows):
            return f"no workspace payment limit is set for {currency}, so nothing can be paid in it"
        for lim in rows:
            whose = "the workspace's" if lim["agent_id"] is None else "this agent's"
            spent = await tx.one(
                "SELECT coalesce(sum(amount_minor) FILTER (WHERE created_at >= period_start('day', tenant_id)), 0) AS day, "
                f"coalesce(sum(amount_minor), 0) AS month FROM payouts WHERE currency = :c AND status IN {COUNTED} "
                "AND created_at >= period_start('month', tenant_id) AND (CAST(:a AS uuid) IS NULL OR agent_id = :a)",
                c=currency,
                a=lim["agent_id"],
            )
            assert spent
            if amount > lim["per_payment_minor"]:
                return f"{fmt(amount, currency)} is over {whose} limit of {fmt(lim['per_payment_minor'], currency)} per payment"
            if spent["day"] + amount > lim["daily_minor"]:
                return f"it would go over {whose} daily limit of {fmt(lim['daily_minor'], currency)}"
            if spent["month"] + amount > lim["monthly_minor"]:
                return f"it would go over {whose} monthly limit of {fmt(lim['monthly_minor'], currency)}"
        return None

    async def payee(self, tx: Tx, name: str) -> Row | None:
        return await tx.one(
            "SELECT p.*, a.status AS account_status, a.kind AS account_kind FROM payees p JOIN payment_accounts a ON a.id = p.account_id "
            "WHERE lower(p.name) = lower(:n) AND p.removed_at IS NULL",
            n=name.strip(),
        )

    async def overview(self, tx: Tx, ctx: Ctx) -> str:
        payees = await tx.all(
            "SELECT p.name, p.mode FROM payees p JOIN payment_accounts a ON a.id = p.account_id "
            "WHERE a.status = 'active' AND p.removed_at IS NULL ORDER BY p.name"
        )
        limits = await tx.all(
            "SELECT * FROM payment_limits WHERE agent_id IS NULL OR agent_id = :a", a=ctx.agent_id
        )
        lines = (
            ["You may ask to pay:", *(f"- {p['name']} ({p['mode']})" for p in payees)]
            if payees
            else ["No payees are saved yet."]
        )
        for lim in limits:
            lines.append(
                f"{'Workspace' if lim['agent_id'] is None else 'Your own'} limits: "
                f"{fmt(lim['per_payment_minor'], lim['currency'])} per payment, "
                f"{fmt(lim['daily_minor'], lim['currency'])} a day, {fmt(lim['monthly_minor'], lim['currency'])} a month."
            )
        return "\n".join(lines)

    # ------------------------------------------------------------------ going out
    async def check_request(self, tx: Tx, ctx: Ctx, args: dict[str, Any]) -> tuple[str, str | None, int, str]:
        """Check a pay_vendor call before anyone is asked. Returns (summary, warning, amount, currency)."""
        amount, currency = to_minor(args.get("amount")), currency_of(args)
        payee = await self.payee(tx, str(args.get("payee", "")))
        if not payee or payee["account_status"] != "active":
            raise PaymentProblem(f"'{args.get('payee')}' is not a saved payee")
        if payee["account_kind"] == "razorpayx" and currency != "INR":
            raise PaymentProblem("RazorpayX pays in rupees only")
        if why := await self.over_limit(tx, ctx.agent_id, amount, currency):
            raise PaymentProblem(why)
        together = await self.not_split(tx, ctx, payee["name"], amount, currency, str(args.get("purpose") or ""))
        warning = await self.paid_before(tx, payee["name"], amount, currency)
        if not warning and await tx.value(
            "SELECT 1 FROM approvals WHERE status = 'waiting' AND destination = :d AND amount_minor = :a "
            "AND currency = :c AND expires_at > now() AND NOT call_closed(session_id, call_id) LIMIT 1",
            d=f"payee:{payee['name'].lower()}",
            a=amount,
            c=currency,
        ):
            warning = f"Another request to pay {payee['name']} exactly {fmt(amount, currency)} is waiting too. Is it the same bill?"
        return (
            f"Pay {fmt(amount, currency)} to {payee['name']} for {args.get('purpose')}",
            warning or together,
            amount,
            currency,
        )

    async def not_split(
        self, tx: Tx, ctx: Ctx, payee: str, amount: int, currency: str, purpose: str
    ) -> str | None:
        """A bill over the limit for one payment must not be paid in pieces. Counted are the last 24 hours: what
        was paid to this payee and what still waits for an answer. Refused when it is the same bill. Different
        bills may add up to more, but the approver is told."""
        most = await tx.value(
            "SELECT min(per_payment_minor) FROM payment_limits WHERE currency = :c AND (agent_id IS NULL OR agent_id = :a)",
            c=currency,
            a=ctx.agent_id,
        )
        others = await tx.all(
            "SELECT o.amount_minor, o.purpose FROM payouts o JOIN payees p ON p.id = o.payee_id WHERE lower(p.name) = lower(:p) "
            f"AND o.currency = :c AND o.status IN {COUNTED} AND o.created_at > now() - interval '24 hours' "
            "UNION ALL SELECT amount_minor, args->>'purpose' FROM approvals WHERE kind = 'payment' AND status = 'waiting' "
            "AND destination = 'payee:' || lower(:p) AND currency = :c AND expires_at > now() AND NOT call_closed(session_id, call_id)",
            p=payee,
            c=currency,
        )
        same = amount + sum(o["amount_minor"] for o in others if same_bill(o["purpose"] or "", purpose))
        if same > most:
            raise PaymentProblem(
                f"with what was already paid or asked for on the same bill, this comes to {fmt(same, currency)}. That is over the limit of "
                f"{fmt(most, currency)} for one payment, and a bill may not be split to stay under it"
            )
        total = amount + sum(o["amount_minor"] for o in others)
        if total > most:
            return (
                f"With this one, {payee} gets {fmt(total, currency)} within a day, in {len(others) + 1} payments. "
                f"One payment may be {fmt(most, currency)} at most. Is it one bill in pieces?"
            )
        return None

    async def paid_before(
        self, tx: Tx, payee: str, amount: int, currency: str, since: datetime | None = None
    ) -> str | None:
        """A warning when the same amount already went to the same payee in the last 30 days."""
        twin = await tx.one(
            f"SELECT o.created_at, p.name FROM payouts o JOIN payees p ON p.id = o.payee_id WHERE lower(p.name) = lower(:p) "
            f"AND o.amount_minor = :a AND o.currency = :c AND o.status IN {COUNTED} "
            "AND o.created_at > coalesce(CAST(:s AS timestamptz), now() - interval '30 days') "
            "ORDER BY o.created_at DESC LIMIT 1",
            p=payee,
            a=amount,
            c=currency,
            s=since,
        )
        if not twin:
            return None
        return (
            f"You already paid {twin['name']} exactly {fmt(amount, currency)} on {twin['created_at']:%d %b}. "
            "Check that this is not the same bill."
        )

    async def pay(self, ctx: Ctx, call_id: str, args: dict[str, Any], approval_id: UUID) -> tuple[str, bool]:
        """Make an approved payment. Safe to call again for the same tool call."""
        first = False
        async with self.db.tenant(ctx.tenant_id) as tx:
            # One payment at a time per workspace, so two cannot both fit under the same limit.
            await tx.run("SELECT pg_advisory_xact_lock(hashtext('payouts'), hashtext(:t))", t=str(ctx.tenant_id))
            row = await tx.one(
                "SELECT * FROM payouts WHERE session_id = :s AND call_id = :c", s=ctx.session_id, c=call_id
            )
            if row is None:
                amount, currency = to_minor(args["amount"]), currency_of(args)
                ok = await tx.one(
                    "SELECT 1 FROM approvals a JOIN approvers p ON p.member_id = a.decided_by "
                    "WHERE a.id = :id AND a.kind = 'payment' AND a.status = 'allowed' AND a.session_id = :s "
                    "AND a.call_id = :c AND a.amount_minor = :am AND a.currency = :cu",
                    id=approval_id,
                    s=ctx.session_id,
                    c=call_id,
                    am=amount,
                    cu=currency,
                )
                payee = await self.payee(tx, str(args["payee"]))
                if not ok or not payee or payee["account_status"] != "active":
                    return "Not paid: there is no matching approval from a current approver.", True
                if why := await self.over_limit(tx, ctx.agent_id, amount, currency):
                    return f"Not paid: {why}.", True
                account = await tx.one("SELECT * FROM payment_accounts WHERE id = :a", a=payee["account_id"])
                assert account
                pid = uuid4()
                body = {
                    "account_number": account["account_number"],
                    "fund_account_id": payee["fund_account_id"],
                    "amount": amount,
                    "currency": currency,
                    "mode": payee["mode"],
                    "purpose": "vendor bill",
                    "queue_if_low_balance": True,
                    "reference_id": pid.hex,
                    "narration": re.sub(r"[^A-Za-z0-9 ]", "", str(args["purpose"]))[:30].strip() or "Payment",
                }
                row = await tx.one(
                    "INSERT INTO payouts (id, tenant_id, agent_id, session_id, call_id, approval_id, account_id, payee_id, amount_minor, "
                    "currency, purpose, request) VALUES (:id, :t, :a, :s, :c, :ap, :ac, :p, :am, :cu, :pu, :r) RETURNING *",
                    id=pid,
                    t=ctx.tenant_id,
                    a=ctx.agent_id,
                    s=ctx.session_id,
                    c=call_id,
                    ap=approval_id,
                    ac=account["id"],
                    p=payee["id"],
                    am=amount,
                    cu=currency,
                    pu=str(args["purpose"])[:200],
                    r=J(body),
                )
                first = True
        assert row
        if row["status"] in ("sending", "unknown"):
            row = await self._send(row, first)
        amount_text = fmt(row["amount_minor"], row["currency"])
        return {
            "processed": (f"Paid {amount_text} for {row['purpose']}. Reference {row['external_id']}.", False),
            "processing": (
                f"{amount_text} is on its way for {row['purpose']}. Reference {row['external_id']}.",
                False,
            ),
            "unknown": (
                f"RazorpayX did not confirm the {amount_text} payment. It may have gone through. It is being checked "
                "automatically; do NOT ask to pay it again. Your human will be told the result.",
                True,
            ),
        }.get(
            row["status"],
            (f"The payment of {amount_text} did not go through: {row['error'] or row['status']}.", True),
        )

    async def _send(self, payout: Row, first: bool = False) -> Row:
        """Send, or send again, with the stored body and the payout's id as the key. Only a refusal of the
        very first try means that nothing was paid: a later one may be about a changed key, while the first
        try went through and only its answer was lost."""
        async with self.db.tenant(payout["tenant_id"]) as tx:
            account = await tx.one("SELECT * FROM payment_accounts WHERE id = :a", a=payout["account_id"])
            assert account
            client = None if account["kind"] == "simulated" else await self.razorpay(tx, account)
        status, external, error = "processed", f"simulated_{payout['id'].hex[:12]}", None
        if client is not None:
            try:
                res = await client.create_payout(payout["request"], str(payout["id"]))
                status, external = payout_status(res.get("status", "")), res.get("id")
            except NotSent as e:
                status, external, error = "failed" if first else "unknown", None, str(e)
            except NoAnswer as e:
                status, external, error = "unknown", None, str(e)
        async with self.db.tenant(payout["tenant_id"]) as tx:
            return await self._update_payout(tx, payout["id"], status, external, error)

    async def _update_payout(
        self, tx: Tx, payout_id: UUID, status: str, external_id: str | None = None, error: str | None = None
    ) -> Row:
        old = await tx.one("SELECT * FROM payouts WHERE id = :id FOR UPDATE", id=payout_id)
        assert old
        if status != old["status"] and status not in NEXT[old["status"]]:
            return old
        row = await tx.one(
            "UPDATE payouts SET status = :s, external_id = coalesce(:x, external_id), error = :e, updated_at = now() "
            "WHERE id = :id RETURNING *",
            s=status,
            x=external_id,
            e=error,
            id=payout_id,
        )
        assert row
        if old["status"] != status:
            await audit(
                tx,
                row["tenant_id"],
                None,
                f"payout.{status}",
                payout_id,
                amount_minor=row["amount_minor"],
                currency=row["currency"],
            )
            if old["status"] != "sending":  # the agent has already reported; tell the people
                words = {
                    "processed": "went through",
                    "failed": "did not go through",
                    "reversed": "came back to your account",
                    "processing": "is on its way",
                }.get(status)
                if words:
                    await self._tell(
                        tx,
                        row,
                        f"The {fmt(row['amount_minor'], row['currency'])} payment for {row['purpose']} {words}.",
                    )
        return row

    async def _tell(self, tx: Tx, payout: Row, text: str) -> None:
        people = await tx.all(
            "SELECT requested_by AS m FROM approvals WHERE id = :a UNION SELECT decided_by FROM approvals "
            "WHERE id = :a AND decided_by IS NOT NULL",
            a=payout["approval_id"],
        )
        for p in people:
            await notify(tx, payout["tenant_id"], p["m"], "payment", text, ref_id=payout["id"])

    async def settle(self) -> int:
        """Find out what happened to payments that are still open. Runs every minute."""
        async with self.db.system() as tx:
            open_payouts = await tx.all(
                "SELECT p.*, a.kind FROM payouts p JOIN payment_accounts a ON a.id = p.account_id WHERE p.updated_at < now() - interval '45 seconds' "
                "AND (p.status = 'processing' OR (p.status IN ('sending', 'unknown') AND p.created_at > now() - make_interval(mins => :m))) "
                "ORDER BY p.updated_at LIMIT 50",
                m=RESEND_FOR_MINUTES,
            )
            stuck = await tx.all(
                "SELECT * FROM payouts WHERE status IN ('sending', 'unknown') AND created_at <= now() - make_interval(mins => :m) "
                "AND error IS DISTINCT FROM 'needs a person'",
                m=RESEND_FOR_MINUTES,
            )
            requests = await tx.all(
                "SELECT r.*, a.kind FROM payment_requests r JOIN payment_accounts a ON a.id = r.account_id "
                "WHERE r.status IN ('open', 'verifying', 'cancelled') AND r.order_id IS NOT NULL AND a.kind = 'razorpay' "
                "AND r.updated_at < now() - interval '2 minutes' AND r.created_at > now() - interval '7 days' "
                "ORDER BY r.updated_at LIMIT 50"
            )
        for p in open_payouts:
            try:
                if p["status"] in ("sending", "unknown"):
                    await self._send(p)
                else:
                    async with self.db.tenant(p["tenant_id"]) as tx:
                        account = await tx.one("SELECT * FROM payment_accounts WHERE id = :a", a=p["account_id"])
                        assert account
                        res = await (await self.razorpay(tx, account)).payout(p["external_id"])
                        await self._update_payout(
                            tx, p["id"], payout_status(res.get("status", "")), error=res.get("failure_reason")
                        )
                        await tx.run("UPDATE payouts SET updated_at = now() WHERE id = :id", id=p["id"])
            except Exception:  # noqa: BLE001 - one bad payment must not stop the others
                log.exception("could not settle payout", extra={"payout_id": str(p["id"])})
        for p in stuck:
            async with self.db.tenant(p["tenant_id"]) as tx:
                await tx.run(
                    "UPDATE payouts SET status = 'unknown', error = 'needs a person', updated_at = now() WHERE id = :id",
                    id=p["id"],
                )
                await self._tell(
                    tx,
                    p,
                    f"RazorpayX never confirmed the {fmt(p['amount_minor'], p['currency'])} payment for {p['purpose']}. "
                    "Look for it in the RazorpayX dashboard, then record what happened on the Payments page.",
                )
        for r in requests:
            try:
                await self._check_order(r)
            except Exception:  # noqa: BLE001
                log.exception("could not check payment request", extra={"request_id": str(r["id"])})
        return len(open_payouts) + len(stuck) + len(requests) + await self.refunds.settle()

    async def record_outcome(self, tx: Tx, payout_id: UUID, paid: bool, by: UUID) -> Row:
        """An approver looked in the dashboard and says what happened to a payment we lost track of."""
        row = await tx.one("SELECT * FROM payouts WHERE id = :id", id=payout_id)
        if not row or row["status"] != "unknown":
            raise PaymentProblem("only a payment with an unknown result can be settled by hand")
        await audit(tx, row["tenant_id"], by, "payout.settled_by_hand", payout_id, paid=paid)
        return await self._update_payout(
            tx, payout_id, "processed" if paid else "failed", error=None if paid else "marked as not paid"
        )

    # ------------------------------------------------------------------ coming in
    def pay_link(self, token: str) -> str:
        return f"{self.st.console_url.rstrip('/')}/pay/{token}"

    async def create_request(
        self,
        tx: Tx,
        tenant_id: UUID,
        by: UUID,
        args: dict[str, Any],
        *,
        session_id: UUID | None = None,
        call_id: str | None = None,
    ) -> Row:
        account = await self.account(tx, "razorpay", "simulated")
        if not account:
            raise PaymentProblem("no checkout account is set up")
        amount, currency = to_minor(args.get("amount")), currency_of(args)
        customer, description = (
            str(args.get("customer", "")).strip()[:120],
            str(args.get("description", "")).strip()[:250],
        )
        if not customer or not description:
            raise PaymentProblem("a customer name and a description are needed", 422)
        if amount < 100:
            raise PaymentProblem(f"the amount must be at least {fmt(100, currency)}", 422)
        await tx.run(
            "INSERT INTO payment_requests (tenant_id, account_id, session_id, call_id, created_by, token, customer_name, description, "
            "amount_minor, currency) VALUES (:t, :a, :s, :c, :by, :tok, :cn, :d, :am, :cu) ON CONFLICT (session_id, call_id) DO NOTHING",
            t=tenant_id,
            a=account["id"],
            s=session_id,
            c=call_id,
            by=by,
            tok=(token := secrets.token_urlsafe(24)),
            cn=customer,
            d=description,
            am=amount,
            cu=currency,
        )
        row = await tx.one(
            "SELECT * FROM payment_requests WHERE token = :tok OR (session_id = :s AND call_id = :c)",
            tok=token,
            s=session_id,
            c=call_id,
        )
        assert row
        return row

    async def _by_token(self, tx: Tx, token: str, lock: bool = False) -> Row:
        row = await tx.one(
            "SELECT r.*, a.kind AS account_kind, a.key_id FROM payment_requests r JOIN payment_accounts a ON a.id = r.account_id "
            f"WHERE r.token = :t{' FOR UPDATE OF r' if lock else ''}",
            t=token,
        )
        if not row:
            raise PaymentProblem("this payment page does not exist", 404)
        return row

    async def public_view(self, token: str) -> dict[str, Any]:
        """What a customer who has the link may see. No workspace internals."""
        async with self.db.system() as tx:
            r = await self._by_token(tx, token)
            seller = await tx.value("SELECT name FROM tenants WHERE id = :t", t=r["tenant_id"])
        return {
            "seller": seller,
            "customer": r["customer_name"],
            "description": r["description"],
            "amount_minor": r["amount_minor"],
            "currency": r["currency"],
            "amount": fmt(r["amount_minor"], r["currency"]),
            "status": r["status"],
            "simulated": r["account_kind"] == "simulated",
            "test_mode": True,
        }

    async def start_checkout(self, token: str) -> dict[str, Any]:
        """Create the Razorpay order the first time, and hand the browser what Checkout needs."""
        async with self.db.system() as tx:
            r = await self._by_token(tx, token, lock=True)  # two clicks must not create two orders
            if r["status"] != "open":
                raise PaymentProblem(
                    {"paid": "this has already been paid", "cancelled": "this request was cancelled"}.get(
                        r["status"], "this payment is being confirmed"
                    )
                )
            if not r["order_id"]:
                if r["account_kind"] == "simulated":
                    r["order_id"] = f"order_simulated_{r['id'].hex[:12]}"
                else:
                    account = await tx.one("SELECT * FROM payment_accounts WHERE id = :a", a=r["account_id"])
                    assert account
                    try:
                        order = await (await self.razorpay(tx, account)).create_order(
                            r["amount_minor"], r["currency"], r["id"].hex
                        )
                    except NoAnswer as e:
                        log.warning("could not create order", extra={"error": str(e)})
                        raise PaymentProblem(
                            "the payment service is not answering; please try again in a minute", 503
                        ) from e
                    except (
                        NotSent
                    ) as e:  # a wrong key, or an amount they do not accept: trying again will not help
                        log.error("Razorpay refused the order", extra={"error": str(e)})
                        raise PaymentProblem(
                            "this cannot be paid online right now; please contact whoever sent you the link"
                        ) from e
                    r["order_id"] = order["id"]
                await tx.run(
                    "UPDATE payment_requests SET order_id = :o, updated_at = now() WHERE id = :id",
                    o=r["order_id"],
                    id=r["id"],
                )
        return {
            "order_id": r["order_id"],
            "key_id": r["key_id"],
            "amount_minor": r["amount_minor"],
            "currency": r["currency"],
            "simulated": r["account_kind"] == "simulated",
        }

    async def confirm(self, token: str, payment_id: str, signature: str) -> str:
        """Called by the pay page after Checkout closes. The browser is not believed; the signature is."""
        async with self.db.system() as tx:
            r = await self._by_token(tx, token, lock=True)
            if r["status"] == "paid":
                return "paid"
            if r["account_kind"] != "razorpay" or not r["order_id"]:
                raise PaymentProblem("no payment was started for this request")
            secret = await self.vault.get(tx, r["tenant_id"], "payment_account", r["account_id"], "key_secret")
            if not secret or not checkout_signature_ok(secret, r["order_id"], payment_id, signature):
                raise PaymentProblem("the payment could not be verified", 400)
            await tx.run(
                "UPDATE payment_requests SET status = 'verifying', payment_id = :p, updated_at = now() WHERE id = :id",
                p=payment_id,
                id=r["id"],
            )
        try:
            return await self._collect(r, payment_id, "signature")
        except (
            NoAnswer,
            NotSent,
        ) as e:  # genuine, but we could not see it captured yet; settle() or the webhook will
            log.warning("payment verified but not confirmed yet", extra={"error": str(e)})
            return "verifying"

    async def _collect(self, r: Row, payment_id: str, via: str) -> str:
        """Ask Razorpay for the payment itself; capture it if it is only authorised; then count it."""
        async with self.db.tenant(r["tenant_id"]) as tx:
            account = await tx.one("SELECT * FROM payment_accounts WHERE id = :a", a=r["account_id"])
            assert account
            client = await self.razorpay(tx, account)
        p = await client.payment(payment_id)
        if p.get("order_id") == r["order_id"] and p.get("status") == "authorized":
            p = await client.capture(payment_id, r["amount_minor"], r["currency"])
        async with self.db.tenant(r["tenant_id"]) as tx:
            return "paid" if await self._mark_paid(tx, r["account_id"], p, via) else "verifying"

    async def _mark_paid(self, tx: Tx, account_id: UUID, payment: dict[str, Any], via: str) -> bool:
        """The only place a request becomes paid. `payment` must come from Razorpay itself: fetched with
        our key, or from a webhook whose signature was checked."""
        r = await tx.one(
            "SELECT * FROM payment_requests WHERE account_id = :a AND order_id = :o FOR UPDATE",
            a=account_id,
            o=payment.get("order_id"),
        )
        if not r or payment.get("status") not in ("captured", "refunded"):  # refunded: paid, then given back
            return False
        if payment.get("amount") != r["amount_minor"] or payment.get("currency") != r["currency"]:
            await tx.run(  # once: the same payment is looked at again every few minutes
                "INSERT INTO alerts (tenant_id, kind, detail) SELECT :t, 'payment_mismatch', :d "
                "WHERE NOT EXISTS (SELECT 1 FROM alerts WHERE tenant_id = :t AND detail = :d)",
                t=r["tenant_id"],
                d=f"Payment {payment.get('id')} does not match the amount requested from {r['customer_name']}. It was not counted.",
            )
            return False
        if r["status"] == "paid":
            return True
        await tx.run(
            "UPDATE payment_requests SET status = 'paid', payment_id = :p, paid_via = :v, paid_at = now(), updated_at = now() "
            "WHERE id = :id",
            p=payment["id"],
            v=via,
            id=r["id"],
        )
        await audit(
            tx,
            r["tenant_id"],
            None,
            "payment_request.paid",
            r["id"],
            amount_minor=r["amount_minor"],
            currency=r["currency"],
            via=via,
        )
        if r["created_by"]:
            await notify(
                tx,
                r["tenant_id"],
                r["created_by"],
                "payment",
                f"{r['customer_name']} paid {fmt(r['amount_minor'], r['currency'])} for {r['description']}"
                + (
                    ", after the request was cancelled. Refund it if it was not due."
                    if r["status"] == "cancelled"
                    else "."
                ),
                ref_id=r["id"],
            )
        return True

    async def _check_order(self, r: Row) -> None:
        """For customers who paid and closed the tab before their browser told us, if no webhook arrived."""
        async with self.db.tenant(r["tenant_id"]) as tx:
            account = await tx.one("SELECT * FROM payment_accounts WHERE id = :a", a=r["account_id"])
            assert account
            client = await self.razorpay(tx, account)
            await tx.run("UPDATE payment_requests SET updated_at = now() WHERE id = :id", id=r["id"])
        # A customer may have tried several times. The one that was captured counts; only one can be.
        tries = {p.get("status"): p["id"] for p in await client.order_payments(r["order_id"])}
        if best := tries.get("captured") or tries.get("refunded") or tries.get("authorized"):
            await self._collect(r, best, "check")
        elif r["status"] == "verifying":  # it was authorised, but the money never came: let them try again
            async with self.db.tenant(r["tenant_id"]) as tx:
                await tx.run(
                    "UPDATE payment_requests SET status = 'open', payment_id = NULL WHERE id = :i AND status = 'verifying'",
                    i=r["id"],
                )

    async def simulate(self, token: str) -> str:
        """Stand-in for a customer paying, for demos on a laptop. Only for a `simulated` account."""
        if self.st.is_prod:
            raise PaymentProblem("not available here", 404)
        async with self.db.system() as tx:
            r = await self._by_token(tx, token)
            if r["account_kind"] != "simulated" or not r["order_id"]:
                raise PaymentProblem("not available here", 404)
            ok = await self._mark_paid(
                tx,
                r["account_id"],
                {
                    "id": f"pay_simulated_{r['id'].hex[:12]}",
                    "order_id": r["order_id"],
                    "status": "captured",
                    "amount": r["amount_minor"],
                    "currency": r["currency"],
                },
                "signature",
            )
        return "paid" if ok else r["status"]

    # ------------------------------------------------------------------ webhooks
    async def webhook(self, account_id: UUID, raw: bytes, signature: str, event_id: str) -> str:
        """Razorpay may send the same event many times, and out of order. The event id is saved in the
        same transaction as its effect, so a repeat does nothing and a failure is retried."""
        async with self.db.system() as tx:
            account = await tx.one("SELECT * FROM payment_accounts WHERE id = :a", a=account_id)
            secret = (
                await self.vault.get(tx, account["tenant_id"], "payment_account", account_id, "webhook_secret")
                if account
                else None
            )
            if not account or not secret or not webhook_signature_ok(secret, raw, signature):
                raise PaymentProblem("the signature does not match", 400)
            if not event_id:
                raise PaymentProblem("the event has no id", 400)
            if not await tx.run(
                "INSERT INTO webhook_events (source, event_id) VALUES (:s, :e) ON CONFLICT DO NOTHING",
                s=f"razorpay:{account_id}",
                e=event_id,
            ):
                return "already handled"
            event = json.loads(raw)
            kind, payload = event.get("event", ""), event.get("payload") or {}
            if kind in ("payment.captured", "order.paid"):
                await self._mark_paid(
                    tx, account_id, (payload.get("payment") or {}).get("entity") or {}, "webhook"
                )
            elif kind.startswith("refund."):
                await self.refunds.heard(tx, account_id, (payload.get("refund") or {}).get("entity") or {})
            elif kind.startswith("payout."):
                p = (payload.get("payout") or {}).get("entity") or {}
                row = await tx.one(
                    "SELECT id FROM payouts WHERE account_id = :a AND (external_id = :x OR replace(id::text, '-', '') = :ref)",
                    a=account_id,
                    x=p.get("id"),
                    ref=p.get("reference_id"),
                )
                if row:
                    await self._update_payout(
                        tx,
                        row["id"],
                        payout_status(p.get("status", "")),
                        p.get("id"),
                        (p.get("status_details") or {}).get("description"),
                    )
        return "ok"
