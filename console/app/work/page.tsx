"use client";
import Link from "@/components/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Badge, Btn, Card, Err, Form, Page, Table } from "@/components/ui";
import { api, usd, useAction, useGet, when, type Row } from "@/lib/api";

const KINDS: Record<string, string> = { chat: "Conversation", task: "Task", scheduled: "Schedule" };

export default function Work() {
  const router = useRouter();
  const [failed, setFailed] = useState(false);
  const work = useGet<Row[]>(`/v1/sessions?${failed ? "status=failed" : ""}`, 8000);
  const agents = useGet<Row[]>("/v1/agents");
  const [adding, setAdding] = useState(false);
  const { busy, error, run } = useAction();
  return (
    <Page title="Work" sub="Everything agents did or are doing for you." actions={<Btn tone="primary" onClick={() => setAdding(!adding)}>New task</Btn>}>
      <Err error={work.error ?? error} />
      {adding && (
        <Card title="A task to do in the background">
          <Form
            submit="Start"
            busy={busy}
            onSave={(v) => run(async () => router.push(`/work/${(await api("POST", "/v1/tasks", v, crypto.randomUUID())).id}`))}
            fields={[
              { name: "agent_id", label: "Agent", options: (agents.data ?? []).map((a) => [a.id, a.name]) },
              { name: "title", label: "Title" },
              { name: "goal", label: "What should come out of it", type: "textarea" },
            ]}
          />
        </Card>
      )}
      <Card right={<label className="check"><input type="checkbox" checked={failed} onChange={(e) => setFailed(e.target.checked)} /> Only what failed</label>}>
        <Table
          cols={["What", "Agent", "Kind", "Status", "AI cost", "Updated"]}
          rows={work.data?.map((s) => [
            <Link key="l" href={`/work/${s.id}`}>{s.title ?? KINDS[s.kind]}</Link>, s.agent, KINDS[s.kind] ?? s.kind, <Badge key="b">{s.status}</Badge>, usd(s.cost_usd), when(s.updated_at),
          ])}
        />
      </Card>
    </Page>
  );
}
