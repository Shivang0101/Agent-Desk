"use client";
import { useState } from "react";
import { Badge, Btn, Card, Err, Form, Page, Table } from "@/components/ui";
import { api, money, useAction, useGet, when, type Row } from "@/lib/api";

const KIND: Record<string, string> = { razorpayx: "RazorpayX (paying vendors)", razorpay: "Razorpay Checkout (getting paid)", simulated: "Practice account" };

export default function Payments() {
  const p = useGet<Row>("/guard/payments", 10_000);
  const me = useGet<Row>("/guard/me");
  const agents = useGet<Row[]>("/v1/agents");
  const { busy, error, run } = useAction();
  const [open, setOpen] = useState<string | null>(null);
  const [refund, setRefund] = useState<Row | null>(null); // which request, and an id so that pressing twice refunds once
  const d = p.data;
  const can = me.data?.approver;
  const save = (path: string, method = "POST") => (v: Row) => run(async () => {
    const r = await api(method, path, v);
    setOpen(null);
    if (r.webhook_url) alert(`Add this address as a webhook in Razorpay's test dashboard, with the same webhook secret:\n\n${r.webhook_url}`);
    await p.reload();
  });
  const adder = (name: string, label: string) => can && <Btn onClick={() => setOpen(open === name ? null : name)}>{label}</Btn>;
  return (
    <Page title="Payments" sub="Test mode only: keys for real money are refused. Every payment out needs a person's approval.">
      <Err error={p.error ?? error} />
      <Card title="Paid to vendors">
        <Table
          cols={["When", "Payee", "Amount", "For", "Status", "Approved by", ""]}
          rows={(d?.payouts ?? []).map((x: Row) => [
            when(x.created_at), x.payee, money(x.amount_minor, x.currency), x.purpose, <span key="s"><Badge>{x.status}</Badge> <small className="muted">{x.error}</small></span>, x.approved_by,
            x.status === "unknown" && can && (
              <span key="o" className="row">
                <Btn disabled={busy} onClick={() => save(`/guard/payments/payouts/${x.id}/outcome`)({ paid: true })}>It was paid</Btn>
                <Btn disabled={busy} onClick={() => save(`/guard/payments/payouts/${x.id}/outcome`)({ paid: false })}>It was not</Btn>
              </span>
            ),
          ])}
        />
      </Card>
      <Card title="Asked from customers" right={<Btn onClick={() => setOpen(open === "request" ? null : "request")}>New payment page</Btn>}>
        {open === "request" && (
          <Form submit="Create" busy={busy} onSave={save("/guard/payments/requests")} fields={[
            { name: "customer", label: "Customer" }, { name: "amount", label: "Amount in rupees", type: "number", step: "0.01" }, { name: "description", label: "For" },
          ]} />
        )}
        <Table
          cols={["When", "Customer", "Amount", "For", "Status", ""]}
          rows={(d?.requests ?? []).map((x: Row) => [
            when(x.created_at), x.customer_name, money(x.amount_minor, x.currency), x.description,
            <span key="s"><Badge>{x.status}</Badge>{x.refunds.map((r: Row, i: number) => <small key={i} className="muted"> {money(r.amount_minor, x.currency)} back: {r.status}{r.error && ` (${r.error})`}.</small>)}</span>,
            x.status === "open" && (
              <span key="b" className="row">
                <a href={x.pay_link} target="_blank" rel="noreferrer">Payment page</a>
                <Btn disabled={busy} onClick={() => save(`/guard/payments/requests/${x.id}/cancel`)({})}>Cancel</Btn>
              </span>
            ) || (x.status === "paid" && can && <Btn key="r" onClick={() => setRefund({ ...x, refund_id: crypto.randomUUID() })}>Refund</Btn>),
          ])}
        />
        {refund && (
          <Form key={refund.refund_id} submit={`Give money back to ${refund.customer_name}`} busy={busy}
            onSave={(v) => run(async () => { // after an error the form stays, with the same id
              await api("POST", `/guard/payments/requests/${refund.id}/refund`, { ...v, refund_id: refund.refund_id });
              setRefund(null);
              await p.reload();
            })}
            fields={[
              { name: "amount", label: `Amount of the ${money(refund.amount_minor, refund.currency)}`, type: "number", step: "0.01", optional: true, hint: "Empty means all that is left." },
              { name: "reason", label: "Reason" },
            ]} />
        )}
      </Card>
      <Card title="Limits" right={adder("limit", "Set a limit")}>
        {open === "limit" && (
          <Form submit="Save" busy={busy} onSave={save("/guard/payments/limits", "PUT")} fields={[
            { name: "agent_id", label: "For", optional: true, options: [["", "The whole workspace"], ...(agents.data ?? []).map((a) => [a.id, a.name] as [string, string])] },
            { name: "per_payment", label: "One payment", type: "number" }, { name: "daily", label: "A day", type: "number" }, { name: "monthly", label: "A month", type: "number" },
          ]} />
        )}
        <Table
          cols={["For", "One payment", "A day", "A month"]}
          empty="No limit is set, so nothing can be paid."
          rows={(d?.limits ?? []).map((l: Row) => [l.agent ?? "The whole workspace", ...["per_payment_minor", "daily_minor", "monthly_minor"].map((k) => money(l[k], l.currency))])}
        />
      </Card>
      <Card title="Payees" right={adder("payee", "Add a payee")}>
        {open === "payee" && (
          <Form submit="Add" busy={busy} onSave={save("/guard/payments/payees")} fields={[
            { name: "account_id", label: "Paid from", options: (d?.accounts ?? []).filter((a: Row) => a.kind !== "razorpay" && a.status === "active").map((a: Row) => [a.id, a.label]) },
            { name: "name", label: "Name", hint: "Agents use exactly this name." },
            { name: "fund_account_id", label: "Fund account", hint: "From RazorpayX, starting with fa_. Any code works for a practice account." },
            { name: "mode", label: "Sent by", options: [["IMPS", "IMPS"], ["UPI", "UPI"], ["NEFT", "NEFT"], ["RTGS", "RTGS"]] },
          ]} />
        )}
        <Table cols={["Name", "Fund account", "Sent by"]} rows={(d?.payees ?? []).map((x: Row) => [x.name, <code key="f">{x.fund_account_id}</code>, x.mode])} />
      </Card>
      <Card title="Accounts" right={adder("account", "Add an account")}>
        {open === "account" && (
          <Form submit="Add" busy={busy} onSave={save("/guard/payments/accounts")} fields={[
            { name: "kind", label: "Kind", options: Object.entries(KIND) },
            { name: "label", label: "Label" },
            { name: "key_id", label: "Test key id", optional: true, hint: "Starts with rzp_test_. Leave the rest empty for a practice account." },
            { name: "key_secret", label: "Test key secret", type: "password", optional: true },
            { name: "webhook_secret", label: "Webhook secret", type: "password", optional: true, hint: "Any long random text; enter the same one in Razorpay." },
            { name: "account_number", label: "Account number", optional: true, hint: "RazorpayX only: the test account payouts are made from." },
          ]} />
        )}
        <Table
          cols={["Label", "Kind", "Key", "Status", ""]}
          rows={(d?.accounts ?? []).map((a: Row) => [a.label, KIND[a.kind], <code key="k">{a.key_id}</code>, <Badge key="s">{a.status}</Badge>,
            can && a.status === "active" && <Btn key="d" tone="danger" disabled={busy} onClick={() => save(`/guard/payments/accounts/${a.id}/disable`)({})}>Turn off</Btn>])}
        />
      </Card>
    </Page>
  );
}
