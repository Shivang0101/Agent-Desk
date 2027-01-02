"use client";
import { useEffect, useRef, useState } from "react";
import { Badge, Btn, Card, Err, Form, Page, Table } from "@/components/ui";
import { api, useAction, useGet, type Row } from "@/lib/api";

export default function Connectors() {
  const c = useGet<Row>("/guard/connectors");
  const { busy, error, run } = useAction();
  const [picked, setPicked] = useState<Row | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const once = useRef(false);

  useEffect(() => {
    // Back from an app's own sign-in page. We hand its code to the guard together with our own sign-in.
    const q = new URLSearchParams(location.search);
    if (once.current || !q.has("state")) return;
    once.current = true;
    void run(async () => {
      if (!q.get("code")) throw new Error("The app did not give access.");
      // The code stays in the address until it is used: we may have to sign in here first, and come back.
      try {
        await api("POST", "/guard/connectors/finish", { state: q.get("state"), code: q.get("code") });
      } finally {
        history.replaceState(null, "", "/connectors");
      }
      setNotice("Connected. Now add it to an agent, in the agent's settings.");
      await c.reload();
    });
  });

  const signIn = (url?: string | null) => url && location.assign(url);
  return (
    <Page title="Connections" sub="Apps your agents can use. Access keys are locked away where agents and this website cannot read them.">
      <Err error={c.error ?? error} />
      {notice && <p className="notice">{notice}</p>}
      <Card title="Connected">
        <Table
          cols={["Name", "App", "Account", "Status", ""]}
          rows={c.data?.installs.map((i: Row) => [
            i.label, i.connector_key, i.kind === "workspace" ? "The workspace's" : "Yours", <Badge key="s">{i.status}</Badge>,
            <span key="b" className="row">
              {i.auth_kind === "oauth" && <Btn disabled={busy} onClick={() => run(async () => signIn((await api("POST", `/guard/connectors/${i.id}/sign-in`)).sign_in_url))}>Sign in again</Btn>}
              <Btn tone="danger" disabled={busy} onClick={() => run(async () => { await api("DELETE", `/guard/connectors/${i.id}`); await c.reload(); })}>Disconnect</Btn>
            </span>,
          ])}
        />
      </Card>
      <Card title="Connect an app">
        <div className="row" style={{ marginBottom: 12 }}>
          {[...(c.data?.catalog ?? []), { key: "", name: "Another MCP server", mcp_url: "", auth: "token" }].map((x: Row) => (
            <Btn key={x.name} tone={picked?.name === x.name ? "primary" : undefined} onClick={() => setPicked(x)}>{x.name}</Btn>
          ))}
        </div>
        {picked?.note && picked.auth === "oauth" && <p className="muted" style={{ marginBottom: 8 }}>{picked.note}</p>}
        {picked?.ready === false && <p className="warning">Not set up on this site yet: it needs an app of its own in the Google Cloud console. The steps are in docs/google.md.</p>}
        {picked && (
          <Form
            key={picked.name}
            submit={picked.auth === "oauth" ? "Continue to sign in" : "Connect"}
            busy={busy}
            onSave={(v) => run(async () => { signIn((await api("POST", "/guard/connectors", v)).sign_in_url); setPicked(null); await c.reload(); })}
            fields={[
              { name: "connector_key", label: "Short name", value: picked.key, hint: "Small letters, like github." },
              { name: "label", label: "Label", value: picked.key ? picked.name : "" },
              { name: "mcp_url", label: "Address", value: picked.mcp_url },
              { name: "kind", label: "Whose account", options: [["personal", "Mine, used only in my own work"], ["workspace", "The workspace's (admins only)"]] },
              { name: "auth_kind", label: "How it signs in", value: picked.auth, options: [["oauth", "On the app's own page"], ["token", "With an access token"], ["none", "It does not need to"]] },
              { name: "token", label: "Access token", type: "password", optional: true, hint: picked.note || "Only if it signs in with a token." },
            ]}
          />
        )}
      </Card>
    </Page>
  );
}
