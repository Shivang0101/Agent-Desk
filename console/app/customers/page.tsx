"use client";
import Link from "@/components/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { customerFields, customerValues, STAGE } from "@/components/customer";
import { Badge, Btn, Card, Err, Form, Page, Table } from "@/components/ui";
import { api, useAction, useGet, when, type Row } from "@/lib/api";
import { useKept } from "@/lib/draft";

export default function Customers() {
  const router = useRouter();
  const [words, setWords] = useState("");
  const [stage, setStage] = useState("");
  const rows = useGet<Row[]>(`/v1/customers?q=${encodeURIComponent(words)}${stage && `&stage=${stage}`}`, 20_000);
  const people = useGet<Row[]>("/v1/members");
  const me = useGet<Row>("/v1/me");
  const [adding, setAdding] = useKept("adding", false);
  const { busy, error, run } = useAction();
  const writes = me.data && me.data.member.role !== "viewer";
  return (
    <Page title="Customers" sub="Everyone here sees the same customers and leads, and so do the agents that need them." actions={writes ? <Btn tone="primary" onClick={() => setAdding(!adding)}>New customer</Btn> : undefined}>
      <Err error={rows.error ?? error} />
      {adding && (
        <Card title="New customer" right={<Btn onClick={() => setAdding(false)}>Close</Btn>}>
          <Form submit="Save the customer" busy={busy} fields={customerFields(null, people.data ?? [])}
            onSave={(v) => run(async () => { const c = await api("POST", "/v1/customers", customerValues(v)); setAdding(false); router.push(`/customers/${c.id}`); })} />
        </Card>
      )}
      <div className="row" style={{ marginBottom: 14 }}>
        <input aria-label="Find a customer" placeholder="Name, company, mail, phone or notes" value={words} maxLength={200} style={{ flex: "1 1 260px", width: "auto" }} onChange={(e) => setWords(e.target.value)} />
        {[["", "All"], ...Object.entries(STAGE)].map(([v, l]) => <Btn key={v} tone={stage === v ? "primary" : undefined} aria-pressed={stage === v} onClick={() => setStage(v)}>{l}</Btn>)}
      </div>
      <Card>
        <Table
          cols={["Name", "Company", "Mail", "Where we stand", "Open tickets", "Looked after by", "Changed"]}
          empty={words || stage ? "Nobody fits." : "No customers yet."}
          rows={rows.data?.map((c) => [<Link key="n" href={`/customers/${c.id}`}>{c.name}</Link>, c.company, c.email, <Badge key="s" tone={c.stage === "lead" ? "info" : ""}>{STAGE[c.stage]}</Badge>, c.open_tickets || "", c.owner ?? "", when(c.updated_at)])}
        />
      </Card>
    </Page>
  );
}
