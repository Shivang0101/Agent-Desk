"use client";
import { Btn, Card, Err, Form, Page, Table } from "@/components/ui";
import { api, useAction, useGet, when, type Row } from "@/lib/api";

export default function Schedules() {
  const list = useGet<Row[]>("/v1/schedules");
  const agents = useGet<Row[]>("/v1/agents");
  const { busy, error, run } = useAction();
  const then = (work: Promise<unknown>) => work.then(list.reload);
  return (
    <Page title="Schedules" sub="Work that starts by itself. The report arrives in your inbox.">
      <Err error={list.error ?? error} />
      <Card>
        <Table
          cols={["Name", "Agent", "When", "Next", ""]}
          rows={(list.data ?? []).map((s) => [
            s.name, s.agent, <span key="c"><code>{s.cron}</code> {s.timezone}</span>, s.enabled ? when(s.next_run_at) : "off",
            <span key="b" className="row">
              <Btn disabled={busy} onClick={() => run(() => then(api("POST", `/v1/schedules/${s.id}/${s.enabled ? "off" : "on"}`)))}>{s.enabled ? "Turn off" : "Turn on"}</Btn>
              <Btn tone="danger" disabled={busy} onClick={() => run(() => then(api("DELETE", `/v1/schedules/${s.id}`)))}>Delete</Btn>
            </span>,
          ])}
        />
      </Card>
      <Card title="New schedule">
        <Form
          submit="Add"
          busy={busy}
          onSave={(v) => run(() => then(api("POST", "/v1/schedules", v)))}
          fields={[
            { name: "agent_id", label: "Agent", options: (agents.data ?? []).map((a) => [a.id, a.name]) },
            { name: "name", label: "Name" },
            { name: "cron", label: "When", value: "0 9 * * 1-5", hint: "Minute, hour, day of month, month, day of week. This example is 9 am on weekdays." },
            { name: "timezone", label: "Time zone", value: Intl.DateTimeFormat().resolvedOptions().timeZone },
            { name: "prompt", label: "What to do", type: "textarea" },
          ]}
        />
      </Card>
    </Page>
  );
}
