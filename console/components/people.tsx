"use client";
import { useState } from "react";
import { api, useAction, when, type Row } from "@/lib/api";
import { ask } from "@/lib/ask";
import { useConfig } from "@/lib/config";
import { Btn, Card, Err, Form, Table } from "./ui";

const ROLES: [string, string][] = [["member", "Member"], ["viewer", "Viewer (looks only)"], ["admin", "Admin"], ["owner", "Owner"]];
type Lists = { people: Row[] | null; teams: Row[] | null; reload: () => Promise<unknown> };

/** Everyone in the workspace: what they may do, whose team they are in, and how much AI they may use. */
export function People({ people, teams, reload }: Lists) {
  const { busy, error, run } = useAction();
  const [link, setLink] = useState<string | null>(null);
  const { choosePassword: ownPasswords } = useConfig();
  const change = (id: string, b: Row) => run(async () => { await api("PATCH", `/guard/members/${id}`, b); await reload(); });
  return (
    <Card title={`People${people ? ` (${people.length})` : ""}`}>
      <Table
        cols={["Name", "Role", "Team", "AI a day, $", "Approves payments", "Joined", ""]}
        rows={people?.map((m) => [
          <span key="n">{m.display_name}{m.away_until && new Date(m.away_until) > new Date() && <small className="muted"> away until {when(m.away_until)}</small>}</span>,
          <select key="r" aria-label={`Role of ${m.display_name}`} value={m.role} disabled={busy} onChange={(e) => change(m.id, { role: e.target.value })}>{ROLES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>,
          <select key="t" aria-label={`Team of ${m.display_name}`} value={m.team_id ?? ""} disabled={busy} onChange={(e) => change(m.id, { team_id: e.target.value || null })}>
            <option value="">No team</option>{teams?.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
          </select>,
          <input key={`u${m.ai_usd_a_day}`} type="number" min="0.01" step="0.01" style={{ width: 90 }} aria-label={`AI a day for ${m.display_name}, US dollars`} placeholder="as usual" defaultValue={m.ai_usd_a_day ?? ""} disabled={busy}
            onBlur={(e) => { const v = e.target.value ? Number(e.target.value) : null; if (v !== (m.ai_usd_a_day ?? null)) void change(m.id, { ai_usd_a_day: v }); }} />,
          <input key="a" type="checkbox" aria-label={`${m.display_name} approves payments`} checked={m.approver} disabled={busy} onChange={(e) => change(m.id, { approver: e.target.checked })} />,
          m.joined ? <span key="j">Yes{ownPasswords && <> <button className="quiet" disabled={busy} onClick={async () => (await ask({ title: `Reset the password of ${m.display_name}?`, text: "You get a link to send them. Whoever opens it can set their password, so send it to them alone. They are told, and the history keeps it.", yes: "Make the link" })) && run(async () => setLink((await api("POST", `/guard/members/${m.id}/password-link`)).link))}>Reset password</button></>}</span> : <Btn key="i" disabled={busy} onClick={() => run(async () => setLink((await api("POST", `/guard/members/${m.id}/invite`)).join_link))}>New link</Btn>,
          <Btn key="d" tone="danger" disabled={busy} onClick={async () => (await ask({ title: `Remove ${m.display_name}?`, text: "They can no longer sign in to this workspace.", yes: "Remove", danger: true })) && run(async () => { await api("DELETE", `/guard/members/${m.id}`); await reload(); })}>Remove</Btn>,
        ])}
      />
      <Err error={error} />
      {link && <p className="notice">Send them this link. It works once, for 7 days, and is not shown again.<br /><code>{link}</code></p>}
      <Form
        submit="Invite"
        busy={busy}
        onSave={(v) => run(async () => { setLink((await api("POST", "/guard/members", v)).join_link); await reload(); })}
        fields={[{ name: "display_name", label: "Name" }, { name: "role", label: "Role", options: ROLES }, { name: "approver", label: "May approve payments", type: "checkbox" }]}
      />
    </Card>
  );
}

/** A cell that starts with one of these is a formula for a spreadsheet, and a name can be anything. */
const cell = (v: string) => `"${(/^[=+\-@\t\r]/.test(v) ? "'" : "") + v.replaceAll('"', '""')}"`;

/** A whole list at once, pasted from a spreadsheet. */
export function AddMany({ reload }: { reload: () => Promise<unknown> }) {
  const [text, setText] = useState("");
  const [got, setGot] = useState<Row | null>(null);
  const [copied, setCopied] = useState(false);
  const { busy, error, run } = useAction();
  const send = (only_check: boolean) =>
    run(async () => {
      const said = await api("POST", "/guard/members/list", { text, only_check });
      setCopied(false);
      setGot(said);
      if (said.added) { setText(""); await reload(); }
    });
  const links: Row[] = got?.people.filter((p: Row) => p.join_link) ?? [];
  const fresh = got?.people.filter((p: Row) => !p.here).length ?? 0;
  const save = () => {
    const file = new Blob([["Name,Mail,Link", ...links.map((p) => [p.name, p.email, p.join_link].map(cell).join(","))].join("\r\n")], { type: "text/csv" });
    const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(file), download: "invitations.csv" });
    a.click();
    URL.revokeObjectURL(a.href);
  };
  return (
    <Card title="Invite many people">
      <label className="field">
        <span>One person on each line: name, mail, team, role</span>
        <textarea rows={6} value={text} placeholder={"Meera Nair, meera@example.com, Sales\nMax Weber, max@example.com, Sales, viewer"} onChange={(e) => { setText(e.target.value); setGot(null); }} />
        <small className="muted">Only the name is needed. Columns copied from a spreadsheet work too, up to 200 people. New teams are made. Nobody is mailed: you get a link for each person.</small>
      </label>
      <div className="row">
        <Btn disabled={busy || !text.trim()} onClick={() => send(true)}>Check the list</Btn>
        {got && !links.length && !got.wrong && fresh > 0 && <Btn tone="primary" disabled={busy} onClick={() => send(false)}>{`Invite ${fresh} ${fresh === 1 ? "person" : "people"}`}</Btn>}
      </div>
      <Err error={error ?? (got?.wrong ? `${got.wrong} ${got.wrong === 1 ? "line needs" : "lines need"} a change. Nobody was invited yet.` : null)} />
      {links.length > 0 && (
        <div className="notice" role="status">
          <p>{links.length} {links.length === 1 ? "invitation is" : "invitations are"} ready. Each link works once, for 7 days, and is not shown again.</p>
          <div className="row">
            <Btn tone="primary" onClick={() => run(async () => { await navigator.clipboard.writeText(links.map((p) => [p.name, p.email, p.join_link].join("\t")).join("\n")); setCopied(true); })}>{copied ? "Copied" : "Copy all"}</Btn>
            <Btn onClick={save}>Save as a file</Btn>
          </div>
        </div>
      )}
      {got && (
        <Table
          cols={["Name", "Mail", "Team", "Role", links.length ? "Link" : ""]}
          rows={got.people.map((p: Row) => [p.name, p.email, p.team, p.role, p.problem ? <span key="p" className="error">{p.problem}</span> : p.here ? <span key="h" className="muted">is here already</span> : p.join_link ? <code key="l">{p.join_link}</code> : "new"])}
        />
      )}
    </Card>
  );
}

/** Who decides for whom. A request goes to the manager; when they are away, to the stand-in; then to an admin. */
export function Teams({ people, teams, reload }: Lists) {
  const { busy, error, run } = useAction();
  const save = (t: Row, b: Row) => run(async () => { await api("PUT", `/guard/teams/${t.id}`, { name: t.name, manager_id: t.manager_id, stand_in_id: t.stand_in_id, ...b }); await reload(); });
  const pick = (t: Row, field: "manager_id" | "stand_in_id", label: string) => (
    <select key={field} aria-label={`${label} of ${t.name}`} value={t[field] ?? ""} disabled={busy} onChange={(e) => save(t, { [field]: e.target.value || null })}>
      <option value="">Nobody</option>{people?.map((m) => <option key={m.id} value={m.id}>{m.display_name}</option>)}
    </select>
  );
  return (
    <Card title="Teams">
      <p className="muted">What a rule sends to the manager goes there, to the stand-in while the manager is away, and to an admin when there is neither. A manager sees the question, never the conversation behind it.</p>
      <Table
        cols={["Team", "People", "Manager", "Stand-in", ""]}
        empty="No teams yet. Until there are some, an admin answers what goes to a manager."
        rows={teams?.map((t) => [t.name, t.people, <span key="m">{pick(t, "manager_id", "Manager")}{t.manager_away && <small className="muted"> away now</small>}</span>, pick(t, "stand_in_id", "Stand-in"),
          <Btn key="d" tone="danger" disabled={busy} onClick={async () => (await ask({ title: `Delete the team ${t.name}?`, text: "Its people stay. An admin answers for them until they are in another team.", yes: "Delete", danger: true })) && run(async () => { await api("DELETE", `/guard/teams/${t.id}`); await reload(); })}>Delete</Btn>])}
      />
      <Err error={error} />
      <Form submit="Add a team" busy={busy} fields={[{ name: "name", label: "Name", max: 60 }]} onSave={(v) => run(async () => { await api("POST", "/guard/teams", v); await reload(); })} />
    </Card>
  );
}

/** How much of the workspace's AI money one person may use in a day. */
export function Allowance({ w, reload }: { w: Row; reload: () => Promise<unknown> }) {
  const { busy, error, run } = useAction();
  const usual = Number(w.daily_cost_limit_usd ?? w.usual_daily_limit_usd) * w.usual_person_share;
  return (
    <Card title="A fair share for everyone">
      <p className="muted">One person can use this much AI in a day, so that nobody uses up everyone&apos;s. You can give one person another amount in the list of people.</p>
      <Form
        key={w.person_ai_usd_a_day}
        submit="Save the amount"
        busy={busy}
        onSave={(v) => run(async () => { await api("PUT", "/guard/allowance", v); await reload(); })}
        fields={[{ name: "ai_usd_a_day", label: "For each person, US dollars a day", type: "number", step: "0.01", optional: true, value: w.person_ai_usd_a_day ?? "", hint: `Empty means ${Math.round(w.usual_person_share * 100)} percent of the day's money for all, now $${usual.toFixed(2)}.` }]}
      />
      <Err error={error} />
    </Card>
  );
}
