"use client";
import Link from "@/components/link";
import { useRouter } from "next/navigation";
import { use } from "react";
import { customerFields, customerValues, STAGE } from "@/components/customer";
import { Badge, Btn, Card, Err, Form, Loading, Page, Table } from "@/components/ui";
import { ask } from "@/lib/ask";
import { api, useAction, useGet, when, type Row } from "@/lib/api";
import { useKept } from "@/lib/draft";

export default function Customer({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const one = useGet<Row>(`/v1/customers/${id}`, 20_000);
  const people = useGet<Row[]>("/v1/members");
  const me = useGet<Row>("/v1/me");
  const [open, setOpen] = useKept<string | null>("open", null);
  const { busy, error, run } = useAction();
  const c = one.data, role = me.data?.member.role;
  if (!c) return <Page title="Customer"><Err error={one.error} />{!one.error && <Loading />}</Page>;
  const remove = async () => (await ask({ title: `Delete ${c.name}?`, text: `Their ${c.tickets.length} tickets and everything written in them go too. This cannot be undone.`, yes: "Delete for good", danger: true })) && run(async () => { await api("DELETE", `/v1/customers/${id}`); router.push("/customers"); });
  return (
    <Page title={c.name} sub={[c.company, c.email, c.phone].filter(Boolean).join(", ") || "No mail or phone yet"} actions={
      <>
        <Badge tone={c.stage === "lead" ? "info" : ""}>{STAGE[c.stage]}</Badge>
        {role && role !== "viewer" && <Btn tone="primary" onClick={() => setOpen(open === "ticket" ? null : "ticket")}>New ticket</Btn>}
        {role && role !== "viewer" && <Btn onClick={() => setOpen(open === "edit" ? null : "edit")}>Change</Btn>}
        {["admin", "owner"].includes(role) && <Btn tone="danger" disabled={busy} onClick={remove}>Delete</Btn>}
      </>
    }>
      <Err error={error} />
      {open === "ticket" && (
        <Card title="New ticket" right={<Btn onClick={() => setOpen(null)}>Close</Btn>}>
          <Form submit="Open the ticket" busy={busy}
            onSave={(v) => run(async () => { const t = await api("POST", "/v1/tickets", { ...v, customer_id: id }); setOpen(null); router.push(`/tickets/${t.number}`); })}
            fields={[
              { name: "subject", label: "What it is about", max: 200 },
              { name: "text", label: "What the customer wrote", type: "textarea", max: 10_000, hint: "In their own words, copied from their mail." },
              { name: "priority", label: "Priority", value: "normal", options: [["low", "low"], ["normal", "normal"], ["high", "high"]] },
            ]} />
        </Card>
      )}
      {open === "edit" && (
        <Card title="Change" right={<Btn onClick={() => setOpen(null)}>Close</Btn>}>
          <Form submit="Save the change" busy={busy} fields={customerFields(c, people.data ?? [])}
            onSave={(v) => run(async () => { await api("PATCH", `/v1/customers/${id}`, customerValues(v)); setOpen(null); await one.reload(); })} />
        </Card>
      )}
      {c.notes && <Card title="Notes"><p style={{ whiteSpace: "pre-wrap" }}>{c.notes}</p></Card>}
      <Card title="Tickets">
        <Table cols={["Number", "About", "Status", "Changed"]} empty="None yet." rows={c.tickets.map((t: Row) => [t.number, <Link key="t" href={`/tickets/${t.number}`}>{t.subject}</Link>, <Badge key="s">{t.status}</Badge>, when(t.updated_at)])} />
      </Card>
      <Card title="Approved discounts">
        <Table cols={["How much", "For what", "Why", "Until", "Approved by"]} empty="None. Ask the agent Sales for one; your manager decides." rows={c.discounts.map((d: Row) => [`${d.percent}%`, d.what, d.why, d.until, d.decided_by ?? ""])} />
      </Card>
    </Page>
  );
}
