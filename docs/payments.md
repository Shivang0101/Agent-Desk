# Payments

Test keys only: anything that is not `rzp_test_...` is refused (`app/guard/razorpay.py`).

## Paying a vendor (RazorpayX)

An approver first saves the payee and sets limits. An agent can only name a saved payee.

1. The agent calls `pay_vendor`. The guard checks payee, amount and limits, and creates an approval. A payment with the
   same payee and amount in the last 30 days adds a warning.
2. An approver says yes (see [security](security.md)).
3. In one transaction, holding a lock for the workspace, the guard checks approval and limits *again* and saves the
   payout as `sending`. Two payments that each fit but not together cannot both pass.
4. Only then does it call Razorpay, with the payout's own id as the idempotency key.

| What Razorpay answers | What we record | What happens next |
|---|---|---|
| yes | its status | webhooks move it on: `processing`, `processed`, `reversed` |
| a clear no | `failed` | the amount no longer counts towards the limit |
| nothing, or an error of theirs | `unknown` | it still counts. We ask again with the same key, which cannot pay twice. After an hour we stop, and an approver records what the bank statement says |

`processed` is not always the end: a bank can send the money back days later, and then the payout becomes `reversed`.

Limits count a day and a month in the workspace's time zone, for the whole workspace, and for one agent if you set that
too. If the same bill was paid by another route while a question waited, the approver has to look again: the old yes
would be a yes to something they were not shown.

A bill cannot be split to stay under the limit for one payment. Requests to one payee within 24 hours that are about the same bill count as
one: they share a number of two digits or more, such as "42" in "Invoice 42", or say the same words apart from "part 1 of 2". When different
bills to one payee add up to more than one payment may be, the approver is told. A thief who invents a new number for each piece gets past
the first rule and not past the second, the daily limit or the person.

Taking a payee off the list stops payments that still wait for a yes as well. The database refuses them too.

An agent looks up past payments with `list_payments` (`app/guard/past.py`): what went out and how it ended, what waits for a yes, and what
customers paid. Approvers and admins get everything, as on the Payments page; for others it holds only what they asked for, and says that there
may be more. After reading it, the agent needs a yes before it opens a new web page, because it now knows something private. In a channel where
others read along, it is not offered.

## Getting paid (Checkout)

1. A person or an agent creates a payment request. The amount is saved on our side.
2. The customer opens the page. Pressing **Pay** creates a Razorpay order for the saved amount, once. The browser never
   says how much.
3. Razorpay's own window takes the payment.
4. A request becomes paid in one place only (`_mark_paid`), and only when Razorpay says that this order is captured, for
   exactly this amount and currency. There are three ways to get there:
   - the browser returns with a signature, which we check and then ask Razorpay about that payment;
   - a webhook arrives with a valid signature;
   - if neither happens, we ask Razorpay about the order ourselves a few minutes later.
5. Any of them may come twice, in any order. A webhook's id is saved together with its effect, so a repeat does nothing.

If a customer pays a request that was cancelled in the meantime, it is recorded as paid and admins are told, because the money
is there.

## Giving money back

An approver can refund all or part of a paid request on the Payments page. An agent can ask for one with `refund_payment`,
and then an approver has to say yes, as for any payment. The refund is saved before Razorpay is called, and its id is
the idempotency key, so pressing twice or losing the answer refunds once. What is refunded can never add up to more than
was paid. A refund made in Razorpay's own dashboard is noticed too.

## Trying it with your own test keys

1. Make a Razorpay account and switch the dashboard to **test mode**.
2. Checkout: create a test API key. In the console, Payments, add an account of the kind *Razorpay Checkout* with that
   key and a webhook secret you make up.
3. In Razorpay, add the webhook address you are shown, with the same secret and the events `payment.captured`,
   `order.paid` and the ones starting with `refund.`. Razorpay must be able to reach that address, so this step needs a public address; without it, the other
   two ways still work.
4. Vendor payments: in RazorpayX test mode, create a contact and a fund account. Save its `fa_...` id as a payee. The
   webhook events are the ones starting with `payout.`. In test mode you move a payout along by hand in the dashboard.
