"use client";
import { useState } from "react";
import { Btn, Card, Empty, Err, Form, Page } from "@/components/ui";
import { api, useAction, useGet, type Row } from "@/lib/api";

export default function Skills() {
  const list = useGet<Row[]>("/v1/skills");
  const [editing, setEditing] = useState<Row | null>(null);
  const { busy, error, run } = useAction();
  return (
    <Page title="Skills" sub="Written procedures that every agent here can follow." actions={<Btn tone="primary" onClick={() => setEditing({})}>New skill</Btn>}>
      <Err error={list.error ?? error} />
      {editing && (
        <Card title={editing.name ?? "New skill"}>
          <Form
            key={editing.id ?? "new"}
            submit="Save"
            busy={busy}
            onSave={({ name, ...v }) => run(async () => { await api("PUT", `/v1/skills/${encodeURIComponent(editing.name ?? name)}`, v); setEditing(null); await list.reload(); })}
            fields={[
              ...(editing.name ? [] : [{ name: "name", label: "Name", hint: "Small letters and dashes, like vendor-payment." }]),
              { name: "description", label: "When to use it", value: editing.description },
              { name: "body", label: "Steps", type: "textarea" as const, value: editing.body },
            ]}
          />
        </Card>
      )}
      {list.data?.length === 0 && <Empty>No skills yet.</Empty>}
      {list.data?.map((s) => (
        <Card
          key={s.id}
          title={s.name}
          right={
            <span className="row">
              <Btn onClick={() => setEditing(s)}>Edit</Btn>
              <Btn tone="danger" disabled={busy} onClick={() => run(async () => { await api("DELETE", `/v1/skills/${s.name}`); await list.reload(); })}>Delete</Btn>
            </span>
          }
        >
          <p className="muted">{s.description} (version {s.version})</p>
          <pre>{s.body}</pre>
        </Card>
      ))}
    </Page>
  );
}
