"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Btn, Card, Empty, Err, Form, Page } from "@/components/ui";
import { api, useAction, useGet, type Row } from "@/lib/api";

export default function Agents() {
  const agents = useGet<Row[]>("/v1/agents");
  const [adding, setAdding] = useState(false);
  const { busy, error, run } = useAction();
  return (
    <Page title="Agents" sub="Each one has its own instructions, connections and limits." actions={
      <span className="row">
        <Link className="btn" href="/agents/gallery">Ready agents</Link>
        <Btn tone="primary" onClick={() => setAdding(!adding)}>New agent</Btn>
      </span>
    }>
      <Err error={agents.error ?? error} />
      {adding && (
        <Card title="New agent">
          <Form
            submit="Create"
            busy={busy}
            onSave={(v) => run(async () => { await api("POST", "/v1/agents", v); setAdding(false); await agents.reload(); })}
            fields={[
              { name: "name", label: "Name" },
              { name: "instructions", label: "Instructions", type: "textarea", hint: "What it is for, how it should work, what it must not do." },
              { name: "visibility", label: "Who can use it", options: [["private", "Only me and people I choose"], ["workspace", "Everyone in the workspace"]] },
            ]}
          />
        </Card>
      )}
      {agents.data?.length === 0 && <Empty>No agents yet. <Link href="/agents/gallery">Add a ready one</Link>, or make your own.</Empty>}
      <div className="grid">
        {agents.data?.map((a) => (
          <Card key={a.id} title={a.name} right={<Badge>{a.status}</Badge>}>
            <p className="muted" style={{ minHeight: 42 }}>{a.paused_reason ?? (a.instructions.slice(0, 120) || "No instructions yet.")}</p>
            <div className="row" style={{ marginTop: 10 }}>
              <Link className="btn primary" href={`/chat/${a.id}`}>Chat</Link>
              <Link className="btn" href={`/agents/${a.id}`}>Settings</Link>
            </div>
          </Card>
        ))}
      </div>
    </Page>
  );
}
