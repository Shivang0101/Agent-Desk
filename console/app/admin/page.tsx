"use client";
import { useState } from "react";
import { Btn, Card, Err, Form, Page, Table } from "@/components/ui";
import { ask } from "@/lib/ask";
import { api, usd, useAction, useGet, when, type Row } from "@/lib/api";

const ROLES: [string, string][] = [["member", "Member"], ["viewer", "Viewer (looks only)"], ["admin", "Admin"], ["owner", "Owner"]];

export default function Admin() {
  const me = useGet<Row>("/v1/me");
  const people = useGet<Row[]>("/v1/members");
  const usage = useGet<Row>("/v1/usage");
  const alerts = useGet<Row[]>("/v1/alerts");
  const audit = useGet<Row[]>("/v1/audit");
  const agents = useGet<Row[]>("/v1/agents");
  const slack = useGet<Row | null>("/guard/slack");
  const { busy, error, run } = useAction();
  const [link, setLink] = useState<string | null>(null);
  const w = me.data?.workspace;
  const stopped = w?.status === "stopped";
  const person = (id: string, change: Row) => run(async () => { await api("PATCH", `/guard/members/${id}`, change); await people.reload(); });
  return (
    <Page
      title="Admin"
      actions={
        <Btn tone={stopped ? "primary" : "danger"} disabled={busy} onClick={async () => (stopped || (await ask({ title: "Stop every agent now?", text: "Work that is under way waits where it is, and goes on when you start them again.", yes: "Stop all agents", danger: true }))) && run(async () => { await api("PUT", "/guard/workspace/status", { status: stopped ? "active" : "stopped" }); await me.reload(); })}>
          {stopped ? "Start all agents again" : "Stop all agents"}
        </Btn>
      }
    >
      <Err error={error ?? people.error} />
      {(alerts.data?.length ?? 0) > 0 && (
        <Card title="Alerts">
          <Table cols={["When", "Agent", "What", ""]} rows={alerts.data!.map((a) => [when(a.created_at), a.agent ?? "", a.detail,
            <Btn key="o" onClick={() => run(async () => { await api("POST", `/v1/alerts/${a.id}/ok`); await alerts.reload(); })}>Seen</Btn>])} />
        </Card>
      )}
      <div className="grid">
        <Card title="AI cost today"><p className="kpi">{usd(usage.data?.today_usd ?? 0)}</p><p className="muted">{w && `of $${Number(w.daily_cost_limit_usd ?? w.usual_daily_limit_usd).toFixed(2)}`}{w?.daily_cost_limit_usd === null && ", the usual limit. Change it below."}</p></Card>
        <Card title="Last 30 days"><p className="kpi">{usd((usage.data?.by_day ?? []).reduce((n: number, x: Row) => n + x.cost_usd, 0))}</p></Card>
      </div>
      <Card title="People">
        <Table
          cols={["Name", "Role", "Approves payments", "Joined", ""]}
          rows={people.data?.map((m) => [
            m.display_name,
            <select key="r" aria-label="Role" value={m.role} disabled={busy} onChange={(e) => person(m.id, { role: e.target.value })}>{ROLES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>,
            <input key="a" type="checkbox" aria-label="Approves payments" checked={m.approver} disabled={busy} onChange={(e) => person(m.id, { approver: e.target.checked })} />,
            m.joined ? "Yes" : <Btn key="i" disabled={busy} onClick={() => run(async () => setLink((await api("POST", `/guard/members/${m.id}/invite`)).join_link))}>New link</Btn>,
            <Btn key="d" tone="danger" disabled={busy} onClick={async () => (await ask({ title: `Remove ${m.display_name}?`, text: "They can no longer sign in to this workspace.", yes: "Remove", danger: true })) && run(async () => { await api("DELETE", `/guard/members/${m.id}`); await people.reload(); })}>Remove</Btn>,
          ])}
        />
        {link && <p className="notice">Send them this link. It works once, for 7 days, and is not shown again.<br /><code>{link}</code></p>}
        <Form
          submit="Invite"
          busy={busy}
          onSave={(v) => run(async () => { setLink((await api("POST", "/guard/members", v)).join_link); await people.reload(); })}
          fields={[{ name: "display_name", label: "Name" }, { name: "role", label: "Role", options: ROLES }, { name: "approver", label: "May approve payments", type: "checkbox" }]}
        />
      </Card>
      <Card title="Workspace">
        {w && <Form key={w.name + w.daily_cost_limit_usd + w.timezone} submit="Save" busy={busy} onSave={(v) => run(async () => { await api("PATCH", "/v1/workspace", v); await me.reload(); })}
          fields={[{ name: "name", label: "Name", value: w.name }, { name: "daily_cost_limit_usd", label: "Most to spend on AI in a day (US dollars)", type: "number", step: "0.01", optional: true, value: w.daily_cost_limit_usd ?? "", hint: "Empty means the usual limit. You are told at 80 percent; agents stop when it is reached." },
            { name: "timezone", label: "Time zone", value: w.timezone, hint: "Daily and monthly limits start at midnight here." }]} />}
      </Card>
      <Card title="Slack">
        <p className="muted">{slack.data ? `Connected to ${slack.data.team_id}.` : "Not connected."}</p>
        <Form
          submit={slack.data ? "Change" : "Connect"}
          busy={busy}
          onSave={(v) => run(async () => { await api("PUT", "/guard/slack", v); await slack.reload(); })}
          fields={[
            { name: "team_id", label: "Slack workspace id", hint: "Starts with T.", value: slack.data?.team_id },
            { name: "bot_token", label: "Bot token", type: "password", hint: "Starts with xoxb-." },
            { name: "default_agent_id", label: "Agent that answers", options: (agents.data ?? []).filter((a) => a.visibility === "workspace").map((a) => [a.id, a.name]) },
          ]}
        />
      </Card>
      <Card title="Cost by model, 30 days">
        <Table cols={["Model", "Tokens in", "Tokens out", "Cost"]} rows={usage.data?.by_model.map((m: Row) => [m.model, m.tokens_in, m.tokens_out, `${usd(m.cost_usd)}${m.price_known ? "" : " (price not known, highest used)"}`])} />
      </Card>
      <Card title="Cost by agent, 30 days">
        <Table cols={["Agent", "Calls", "Cost"]} rows={usage.data?.by_agent.map((m: Row) => [m.agent, m.calls, usd(m.cost_usd)])} />
      </Card>
      <Card title="History">
        <Table cols={["When", "Who", "What", "Details"]} rows={audit.data?.map((l) => [when(l.created_at), l.who ?? "System", l.action, <small key="d">{JSON.stringify(l.detail)}</small>])} />
      </Card>
    </Page>
  );
}
