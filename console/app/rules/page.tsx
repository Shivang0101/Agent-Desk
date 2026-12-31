"use client";
import { Badge, Btn, Card, Err, Form, Page, Table } from "@/components/ui";
import { api, useAction, useGet, when, type Row } from "@/lib/api";

export default function Rules() {
  const me = useGet<Row>("/v1/me");
  const rules = useGet<Row[]>("/guard/rules");
  const grants = useGet<Row[]>("/guard/grants");
  const agents = useGet<Row[]>("/v1/agents");
  const { busy, error, run } = useAction();
  const admin = ["admin", "owner"].includes(me.data?.member.role);
  return (
    <Page title="Permissions" sub="Reading is allowed and acting on the outside world asks, unless a rule says otherwise. Payments always ask.">
      <Err error={rules.error ?? error} />
      <Card title="Rules">
        <Table
          cols={["For", "Agent", "Tools", "Kind of action", "Then", "Note", ""]}
          rows={rules.data?.map((r) => [
            r.scope === "admin" ? (r.locked ? "Everyone, locked" : "Everyone") : "You", r.agent ?? "Any", <code key="t">{r.tool_pattern}</code>, r.risk ?? "Any", <Badge key="e" tone={r.by_manager ? "warn" : undefined}>{r.by_manager ? "ask the manager" : r.effect}</Badge>, r.note ?? "",
            (r.scope === "member" || admin) && <Btn key="d" disabled={busy} onClick={() => run(async () => { await api("DELETE", `/guard/rules/${r.id}`); await rules.reload(); })}>Delete</Btn>,
          ])}
        />
      </Card>
      <Card title="Add a rule">
        <Form
          submit="Add"
          busy={busy}
          onSave={(v) => run(async () => { 
            const { effect, ...rest } = v;
            const then: Row = effect === "manager" ? { effect: "ask", by_manager: true, scope: "admin", locked: true } : { effect };
            await api("POST", "/guard/rules", { locked: false, scope: "member", ...rest, ...then });
            await rules.reload();
          })}
          fields={[
            { name: "tool_pattern", label: "Tools", value: "*", hint: "A name, with * for anything: mcp_github_*" },
            { name: "risk", label: "Kind of action", optional: true, options: [["", "Any"], ["read", "Reading"], ["write", "Its own notes and tasks"], ["external", "Acting on the outside world"], ["config", "Changing how agents work"], ["destructive", "Deleting"]] },
            { name: "agent_id", label: "Agent", optional: true, options: [["", "Any"], ...(agents.data ?? []).map((a) => [a.id, a.name] as [string, string])] },
            { name: "effect", label: "Then", options: [["ask", admin ? "Ask the person" : "Ask me"], ...(admin ? [["manager", "Ask their manager (for everyone, locked)"] as [string, string]] : []), ["allow", "Allow"], ["deny", "Refuse"]] },
            ...(admin ? [
              { name: "scope", label: "For", options: [["member", "Only me"], ["admin", "Everyone"]] as [string, string][] },
              { name: "locked", label: "Locked", type: "checkbox" as const, hint: "People can be stricter than this rule, but not looser." },
            ] : []),
            { name: "note", label: "Note", optional: true },
          ]}
        />
      </Card>
      <Card title="What you allowed earlier">
        <Table
          cols={["Agent", "Tool", "Where", "How far", "Until", ""]}
          rows={grants.data?.map((g) => [
            g.agent, g.tool_name, g.destination === "*" ? "" : g.destination, g.scope, when(g.expires_at),
            <Btn key="r" disabled={busy} onClick={() => run(async () => { await api("DELETE", `/guard/grants/${g.id}`); await grants.reload(); })}>Take back</Btn>,
          ])}
        />
      </Card>
      {admin && (
        <Card title="Sites agents may open after reading private data">
          <Form
            key={me.data?.workspace.trusted_hosts.join()}
            submit="Save"
            busy={busy}
            onSave={(v) => run(async () => { await api("PUT", "/guard/trusted-hosts", { hosts: (v.hosts ?? "").split(/[\s,]+/).filter(Boolean) }); await me.reload(); })}
            fields={[{ name: "hosts", label: "Sites", type: "textarea", optional: true, value: me.data?.workspace.trusted_hosts.join("\n"), hint: "One per line, like docs.python.org. Any other site needs an approval first, because an address can carry data out." }]}
          />
        </Card>
      )}
    </Page>
  );
}
