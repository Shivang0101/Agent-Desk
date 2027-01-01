"use client";
import Link from "@/components/link";
import { useRouter } from "next/navigation";
import { use, useState } from "react";
import { Badge, Btn, Card, Err, Form, Page, Table } from "@/components/ui";
import { ask } from "@/lib/ask";
import { api, useAction, useGet, when, type Row } from "@/lib/api";

export default function Agent({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const agent = useGet<Row>(`/v1/agents/${id}`);
  const people = useGet<Row[]>("/v1/members");
  const { busy, error, run } = useAction();
  const [saved, setSaved] = useState(false);
  const a = agent.data;
  if (!a) return <Page title="Agent"><Err error={agent.error} /></Page>;
  const mine = a.my_role !== "collaborator";
  const status = (s: string) => run(async () => { await api("PUT", `/guard/agents/${id}/status`, { status: s }); s === "archived" ? router.push("/") : await agent.reload(); });
  return (
    <Page
      title={a.name}
      sub={`Version ${a.version}`}
      actions={
        <>
          <Badge>{a.status}</Badge>
          <Link className="btn" href={`/chat/${id}`}>Chat</Link>
          <Link className="btn" href="/limits">Limits</Link>
          {mine && <Link className="btn" href={`/checks/${id}`}>Checks</Link>}
          {mine && <Btn disabled={busy} onClick={() => status(a.status === "active" ? "paused" : "active")}>{a.status === "active" ? "Pause" : "Resume"}</Btn>}
          {mine && <Btn tone="danger" disabled={busy} onClick={async () => (await ask({ title: `Archive ${a.name}?`, text: "It stops working and leaves the list. Its conversations stay in the records.", yes: "Archive", danger: true })) && status("archived")}>Archive</Btn>}
        </>
      }
    >
      {a.paused_reason && <p className="notice">{a.paused_reason}</p>}
      <Err error={error} />
      {saved && <p className="notice">Saved.{a.waits && ` The new instructions wait until ${a.checks === 1 ? "its check has" : `its ${a.checks} checks have`} passed. Everything else counts already.`}</p>}
      {!saved && a.waits && <p className="notice">{a.waits.state === "checking" ? "A changed version is being checked. The earlier one answers until it has passed." : "A changed version did not pass its checks. The earlier one goes on answering."} What you see in the form is the changed version. <Link href={`/checks/${id}`}>See its checks</Link></p>}
      {mine && (
        <Card title="Settings">
          <Form
            key={`${a.version} ${a.waits?.id}`}
            submit="Save"
            busy={busy}
            onSave={({ main, ...v }) => run(async () => {
              setSaved(false);
              await api("PUT", `/v1/agents/${id}`, { about: "", ...v, model_overrides: main ? { main } : {} });
              await agent.reload();
              setSaved(true);
            })}
            fields={[
              { name: "name", label: "Name", value: a.name },
              { name: "about", label: "In one line", value: a.about, optional: true, max: 300, hint: "What it is good for. Agents that hand out work, such as Front Desk, choose by this." },
              { name: "instructions", label: "Instructions", type: "textarea", value: a.waits?.instructions ?? a.instructions, optional: true, hint: a.checks ? `A change here or of the models first has to pass ${a.checks === 1 ? "its check" : `its ${a.checks} checks`}.` : undefined },
              { name: "visibility", label: "Who can use it", value: a.visibility, options: [["private", "Only me and people I choose"], ["workspace", "Everyone in the workspace"]] },
              { name: "main", label: "Models", value: (a.waits ?? a).model_overrides.main ?? "", optional: true, hint: "Leave empty for the usual ones. Example: anthropic:claude-sonnet-5-6, openai:gpt-6.2-sol. The next is used when one fails." },
              { name: "max_concurrency", label: "How many jobs at once", type: "number", value: a.max_concurrency, max: 50 },
              { name: "auto_review", label: "Let a second model check risky actions", type: "checkbox", value: a.auto_review, hint: "It may allow clearly wanted ones without asking. Payments always ask." },
            ]}
          />
        </Card>
      )}
      <Connections id={id} />
      {mine && a.visibility === "private" && (
        <Card title="People who can use it">
          <Table
            cols={["Person", "Role", ""]}
            empty="Only you."
            rows={a.access.map((x: Row) => [x.display_name, x.role, <Btn key="r" onClick={() => run(async () => { await api("DELETE", `/v1/agents/${id}/access/${x.member_id}`); await agent.reload(); })}>Remove</Btn>])}
          />
          <Form
            submit="Add"
            busy={busy}
            onSave={(v) => run(async () => { await api("PUT", `/v1/agents/${id}/access`, v); await agent.reload(); })}
            fields={[
              { name: "member_id", label: "Person", options: (people.data ?? []).map((m) => [m.id, m.display_name]) },
              { name: "role", label: "They can", options: [["collaborator", "Use it"], ["manager", "Use and change it"]] },
            ]}
          />
        </Card>
      )}
      <Card title="Earlier versions">
        <Table cols={["Version", "When", "Instructions"]} rows={a.versions.map((v: Row) => [v.version, when(v.created_at), <small key="i">{v.instructions.slice(0, 200)}</small>])} />
      </Card>
    </Page>
  );
}

/** Which connected apps this agent may use, and with whose account. */
function Connections({ id }: { id: string }) {
  const c = useGet<Row>("/guard/connectors");
  const { busy, error, run } = useAction();
  const links = (c.data?.agent_connectors ?? []).filter((l: Row) => l.agent_id === id);
  const keys = [...new Set<string>((c.data?.installs ?? []).map((i: Row) => i.connector_key))];
  return (
    <Card title="Connected apps">
      <Table
        cols={["App", "Account", "Tools it may use", ""]}
        empty="None. Connect an app under Connections first, then add it here."
        rows={links.map((l: Row) => [
          l.connector_key,
          l.mode === "workspace" ? "The workspace's" : "Each person's own",
          l.tool_allowlist.join(", ") || "All of them",
          <Btn key="r" disabled={busy} onClick={() => run(async () => { await api("DELETE", `/guard/agents/${id}/connectors/${l.connector_key}`); await c.reload(); })}>Remove</Btn>,
        ])}
      />
      {keys.length > 0 && (
        <Form
          submit="Add app"
          busy={busy}
          onSave={({ key, mode, tools }) => run(async () => {
            const shared = c.data?.installs.find((i: Row) => i.connector_key === key && i.kind === "workspace");
            await api("PUT", `/guard/agents/${id}/connectors/${key}`, {
              mode, install_id: mode === "workspace" ? shared?.id : null, tool_allowlist: (tools ?? "").split(",").map((t: string) => t.trim()).filter(Boolean),
            });
            await c.reload();
          })}
          fields={[
            { name: "key", label: "App", options: keys.map((k) => [k, k]) },
            { name: "mode", label: "Account", options: [["personal", "Each person's own"], ["workspace", "The workspace's (admins only)"]] },
            { name: "tools", label: "Only these tools", optional: true, hint: "Tool names with commas. Empty means all. Fewer is safer." },
          ]}
        />
      )}
      <Err error={error ?? c.error} />
    </Card>
  );
}
