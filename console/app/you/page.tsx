"use client";
import { useEffect, useState } from "react";
import { Btn, Card, Err, Form, Page, Table } from "@/components/ui";
import { api, useAction, useGet, when, type Row } from "@/lib/api";

export default function You() {
  const me = useGet<Row>("/v1/me");
  const keys = useGet<Row[]>("/v1/api-keys");
  const memories = useGet<Row[]>("/v1/memories");
  const { busy, error, run } = useAction();
  const [shown, setShown] = useState<string | null>(null);
  const [here, setHere] = useState("");
  useEffect(() => setHere(location.origin), []); // the server does not know the address people use
  const m = me.data?.member;
  return (
    <Page title="You">
      <Err error={me.error ?? error} />
      {shown && <p className="notice"><code>{shown}</code></p>}
      <Card title="Profile">
        {m && <Form key={m.display_name + m.timezone} submit="Save" busy={busy} onSave={(v) => run(async () => { await api("PATCH", "/v1/me", v); await me.reload(); })}
          fields={[{ name: "display_name", label: "Name", value: m.display_name }, { name: "timezone", label: "Time zone", value: m.timezone }]} />}
      </Card>
      <Card title="What agents remember about you">
        <Table cols={["Agent", "What", "Since", ""]} rows={(memories.data ?? []).map((x) => [x.agent, x.content, when(x.created_at),
          <Btn key="d" disabled={busy} onClick={() => run(async () => { await api("DELETE", `/v1/memories/${x.id}`); await memories.reload(); })}>Forget</Btn>])} />
      </Card>
      <Card title="API keys">
        <p className="muted">For scripts, and for other AI tools that speak MCP (address: {here}/mcp). A key can do what you can do here, but it cannot approve anything.</p>
        <Table cols={["Name", "Starts with", "Last used", ""]} rows={(keys.data ?? []).map((k) => [k.name, <code key="p">ak_{k.prefix}</code>, when(k.last_used_at) || "never",
          <Btn key="d" tone="danger" disabled={busy} onClick={() => run(async () => { await api("DELETE", `/v1/api-keys/${k.id}`); await keys.reload(); })}>Revoke</Btn>])} />
        <Form submit="Create a key" busy={busy} fields={[{ name: "name", label: "Name" }]}
          onSave={(v) => run(async () => { setShown(`Copy this key now, it is not shown again: ${(await api("POST", "/v1/api-keys", v)).key}`); await keys.reload(); })} />
      </Card>
      <Card title="Slack">
        <p className="muted">Link your Slack account to talk to the agent there.</p>
        <Btn disabled={busy} onClick={() => run(async () => setShown(`Send this to the bot in Slack within 15 minutes: ${(await api("POST", "/v1/slack-code")).send_this_to_the_bot}`))}>Link Slack</Btn>
      </Card>
    </Page>
  );
}
