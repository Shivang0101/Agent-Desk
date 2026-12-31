"use client";
import Link from "@/components/link";
import { useState } from "react";
import { Badge, Card, Btn, Err, Page, Table } from "@/components/ui";
import { useGet, when, type Row } from "@/lib/api";

const VIEWS: [string, string][] = [["", "Not solved"], ["status=open", "Waiting for us"], ["status=waiting", "Waiting for the customer"], ["mine=true", "Mine"], ["status=solved", "Solved"]];

export default function Tickets() {
  const [words, setWords] = useState("");
  const [view, setView] = useState("");
  const rows = useGet<Row[]>(`/v1/tickets?q=${encodeURIComponent(words)}${view && `&${view}`}`, 15_000);
  return (
    <Page title="Tickets" sub="What customers asked or complained about. What waits for us longest is on top." actions={<Link className="btn" href="/customers">Open one from a customer</Link>}>
      <Err error={rows.error} />
      <div className="row" style={{ marginBottom: 14 }}>
        <input aria-label="Find a ticket" placeholder="Number, customer or words from it" value={words} maxLength={200} style={{ flex: "1 1 240px", width: "auto" }} onChange={(e) => setWords(e.target.value)} />
        {VIEWS.map(([v, l]) => <Btn key={v} tone={view === v ? "primary" : undefined} aria-pressed={view === v} onClick={() => setView(v)}>{l}</Btn>)}
      </div>
      <Card>
        <Table
          cols={["Number", "About", "Customer", "Status", "Priority", "Who has it", "Last word", "Changed"]}
          empty={words ? "No ticket fits." : "Nothing here."}
          rows={rows.data?.map((t) => [t.number, <Link key="t" href={`/tickets/${t.number}`}>{t.subject}</Link>, <Link key="c" href={`/customers/${t.customer_id}`}>{t.customer}</Link>, <Badge key="s" tone={t.status === "open" ? "warn" : t.status === "solved" ? "ok" : "info"}>{t.status}</Badge>,
            t.priority === "high" ? <Badge key="p" tone="bad">high</Badge> : t.priority, t.assignee ?? "nobody", t.last_kind === "customer" ? "theirs" : t.last_kind === "reply" ? "ours" : "", when(t.updated_at)])}
        />
      </Card>
    </Page>
  );
}
