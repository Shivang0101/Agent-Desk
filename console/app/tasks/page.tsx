"use client";
import { useState } from "react";
import Link from "@/components/link";
import { Badge, Btn, Card, Err, Form, Page, Table } from "@/components/ui";
import { api, useAction, useGet, type Row } from "@/lib/api";
import { useKept } from "@/lib/draft";

const VIEWS: [string, string][] = [["whose=mine", "Mine"], ["whose=given", "Given by me"], ["whose=all", "The whole company"], ["whose=mine&done=true", "Done"]];

export default function Tasks() {
  const [view, setView] = useState(VIEWS[0][0]);
  const rows = useGet<Row[]>(`/v1/todos?${view}`, 15_000);
  const jobs = useGet<Row>("/v1/jobs", 30_000);
  const people = useGet<Row[]>("/v1/members");
  const me = useGet<Row>("/v1/me");
  const [adding, setAdding] = useKept("adding", false);
  const { busy, error, run } = useAction();
  const mine = me.data?.member.id, role = me.data?.member.role;
  const may = (d: Row) => role !== "viewer" && (!d.assignee_id || [d.assignee_id, d.given_by].includes(mine) || ["admin", "owner"].includes(role));
  const change = (d: Row, v: Row) => run(async () => { await api("PATCH", `/v1/todos/${d.id}`, v); await rows.reload(); });
  return (
    <Page title="Tasks" sub="Who does what until when. A task that you give yourself is seen by you alone; one for a colleague by the whole company." actions={role && role !== "viewer" ? <Btn tone="primary" onClick={() => setAdding(!adding)}>New task</Btn> : undefined}>
      <Err error={rows.error ?? error} />
      {adding && me.data && (
        <Card title="New task" right={<Btn onClick={() => setAdding(false)}>Close</Btn>}>
          <Form submit="Save the task" busy={busy}
            onSave={(v) => run(async () => { await api("POST", "/v1/todos", { ...v, assignee_id: v.assignee_id || null }); setAdding(false); await rows.reload(); })}
            fields={[
              { name: "title", label: "What", max: 200 },
              { name: "assignee_id", label: "Who", optional: true, value: mine, options: [[mine, "Me"], ...(people.data ?? []).filter((m) => m.id !== mine).map((m): [string, string] => [m.id, m.display_name]), ["", "Nobody yet"]] },
              { name: "due", label: "Until when", type: "date", optional: true },
              { name: "notes", label: "More about it", type: "textarea", optional: true, max: 4000 },
            ]} />
        </Card>
      )}
      {jobs.data?.my_steps.length > 0 && (
        <Card title="Your turn in a job">
          {jobs.data!.my_steps.map((s: Row) => (
            <Link key={`${s.job_id}${s.number}`} className="line" href={`/jobs/${s.job_id}`}>
              <span><b>{s.title}</b><small className="muted" style={{ display: "block" }}>{s.job}, from {s.owner}</small></span>
              <span>{s.due && `until ${s.due}`} {s.late && <Badge tone="bad">late</Badge>}</span>
            </Link>
          ))}
        </Card>
      )}
      <div className="row" style={{ marginBottom: 14 }}>{VIEWS.map(([v, l]) => <Btn key={v} tone={view === v ? "primary" : undefined} aria-pressed={view === v} onClick={() => setView(v)}>{l}</Btn>)}</div>
      <Card>
        <Table
          cols={["What", "Who", "Until", "State", "Given by", ""]}
          empty={view === VIEWS[0][0] ? "Nothing to do. Paste meeting notes into Operations, and it makes the tasks." : "Nothing here."}
          rows={rows.data?.map((d) => [
            <span key="t">{d.title}{d.notes && <small className="muted" style={{ display: "block", whiteSpace: "pre-wrap" }}>{d.notes}</small>}</span>,
            d.assignee_id === mine ? "me" : d.assignee ?? "nobody yet",
            d.due ? <span key="d">{d.due} {d.late && <Badge tone="bad">late</Badge>}</span> : "",
            may(d) ? <select key="s" aria-label={`State of ${d.title}`} value={d.state} disabled={busy} onChange={(e) => change(d, { state: e.target.value })}>{[["open", "open"], ["doing", "being done"], ["done", "done"]].map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select> : d.state,
            `${d.given_by === mine ? "me" : d.given_by_name ?? ""}${d.agent ? ` with ${d.agent}` : ""}`,
            d.just_me ? <small key="x" className="muted">only you see this</small> : !d.assignee_id && role !== "viewer" ? <Btn key="x" disabled={busy} onClick={() => change(d, { assignee_id: mine })}>I do it</Btn> : "",
          ])}
        />
      </Card>
    </Page>
  );
}
