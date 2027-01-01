"use client";
import Link from "@/components/link";
import { use, useEffect, useState } from "react";
import { CheckForm, plain, Rules, Score } from "@/components/checks";
import { Text } from "@/components/text";
import { Badge, Btn, Card, Empty, Err, Form, Loading, Page, Table } from "@/components/ui";
import { api, useAction, useGet, when, type Row } from "@/lib/api";
import { ask } from "@/lib/ask";
import { useKept } from "@/lib/draft";
import { useLive } from "@/lib/live";

const WHY: Record<string, string> = { change: "Somebody changed the agent", "by hand": "By hand", "new check": "A new check", skill: "A skill was changed", limits: "Its limits were changed", update: "The program was updated", day: "Every night" };

export default function ChecksOfAgent({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [far, setFar] = useState(false);
  const live = useLive(`/v1/checks/${id}/live`, () => all.reload());
  const all = useGet<Row>(`/v1/checks/agents/${id}`, live.on ? 30_000 : far ? 3000 : 10_000);
  const [adding, setAdding] = useKept("adding", false);
  const [changing, setChanging] = useKept<string | null>("changing", null);
  const { busy, error, run } = useAction();
  const act = (method: string, path: string, body?: unknown) => run(async () => { await api(method, path, body); await all.reload(); });
  const d = all.data;
  const running = Boolean(d?.runs.some((r: Row) => r.state === "running"));
  useEffect(() => setFar(running), [running]);
  if (!d) return <Page title="Checks"><Err error={all.error} />{!all.error && <Loading />}</Page>;
  const on = d.checks.filter((c: Row) => c.state === "on");
  return (
    <Page
      title={`Checks of ${d.agent.name}`}
      sub={`Version ${d.agent.version} is in use. ${on.length} of at most ${d.most} checks.`}
      actions={
        <>
          <Link className="btn" href={`/agents/${id}`}>Settings</Link>
          <Btn disabled={busy || !on.length || d.runs.some((r: Row) => r.state === "running" && r.why !== "new check")} onClick={() => act("POST", `/v1/checks/agents/${id}/run`)}>Run them now</Btn>
          <Btn tone="primary" onClick={() => setAdding(!adding)}>New check</Btn>
        </>
      }
    >
      <Err error={error ?? all.error} />
      {d.draft && <Waits of={d.draft} now={d.agent} busy={busy} act={act} />}
      {adding && (
        <Card title="New check" right={<Btn onClick={() => setAdding(false)}>Close</Btn>}>
          <CheckForm tools={d.tools} submit="Add the check" busy={busy} onSave={(c) => run(async () => { await api("POST", "/v1/checks", { agent_id: id, ...c }); setAdding(false); await all.reload(); })} />
        </Card>
      )}
      <Card title="Checks">
        {!d.checks.length && <Empty>None yet. Without a check, every change counts at once.</Empty>}
        {d.checks.map((c: Row) => (
          <div key={c.id} className="check-row">
            {changing === c.id ? (
              <>
                <CheckForm start={c} tools={d.tools} submit="Save the check" busy={busy} onSave={(v) => run(async () => { await api("PUT", `/v1/checks/${c.id}`, v); setChanging(null); await all.reload(); })} />
                <Btn onClick={() => setChanging(null)}>Close</Btn>
              </>
            ) : (
              <>
                <p style={{ whiteSpace: "pre-wrap" }}><b>{c.question}</b> {c.state === "proposed" ? <Badge tone="warn">to decide</Badge> : c.state === "off" ? <Badge>off</Badge> : c.last_state ? <Badge>{c.last_state}</Badge> : null}</p>
                <Rules of={c} />
                {c.wrong_answer && <details><summary>The wrong answer</summary><div className="quote"><Text>{c.wrong_answer}</Text></div></details>}
                {c.state === "on" && c.last_id && (
                  <p className="muted">
                    <Link href={`/checks/run/${c.last_run}`}>Last time</Link>: {c.last_state === "passed" ? (c.by_a_person ? "a person said that the answer was right" : c.last_tries > 1 ? `right, but only after ${c.last_tries} tries` : "right") : c.last_reason ? plain(c.last_reason) : c.last_state}
                  </p>
                )}
                <div className="row">
                  <small className="muted" style={{ flex: 1 }}>{c.by ? `From ${c.by}` : "From somebody who left"}, {when(c.created_at)}</small>
                  {c.state === "proposed" && <Btn tone="primary" disabled={busy} onClick={() => act("POST", `/v1/checks/${c.id}/on`)}>Make it a check</Btn>}
                  {c.state === "proposed" && <Btn disabled={busy} onClick={() => act("POST", `/v1/checks/${c.id}/off`)}>No</Btn>}
                  {c.state === "on" && <Btn disabled={busy} onClick={() => act("POST", `/v1/checks/${c.id}/try`)}>Ask it now</Btn>}
                  {c.state === "on" && <Btn disabled={busy} onClick={() => act("POST", `/v1/checks/${c.id}/off`)}>Turn off</Btn>}
                  {c.state === "off" && <Btn disabled={busy} onClick={() => act("POST", `/v1/checks/${c.id}/on`)}>Turn on</Btn>}
                  <Btn disabled={busy} onClick={() => setChanging(c.id)}>Change</Btn>
                  <Btn disabled={busy} onClick={async () => (await ask({ title: "Delete this check?", text: "Later versions are not asked this any more, and its earlier results go too.", yes: "Delete", danger: true })) && act("DELETE", `/v1/checks/${c.id}`)}>Delete</Btn>
                </div>
              </>
            )}
          </div>
        ))}
      </Card>
      <Card title="Earlier times">
        <Table
          cols={["When", "Why", "Version", "Result", "Asked by"]}
          rows={d.runs.map((r: Row) => [when(r.created_at), WHY[r.why] ?? r.why, r.draft_id ? `a change of version ${r.agent_version}` : `${r.agent_version}`, <Score key="s" of={r} />, r.started_by ?? ""])}
        />
      </Card>
    </Page>
  );
}

/** A changed version that is not in use, and what one can do about it. */
function Waits({ of: v, now, busy, act }: { of: Row; now: Row; busy: boolean; act: (method: string, path: string, body?: unknown) => Promise<unknown> }) {
  const [using, setUsing] = useKept("using", false);
  const held = v.state === "held";
  const main = v.model_overrides?.main;
  return (
    <Card title={held ? "A changed version is held back" : "A changed version is being checked"} right={<Badge>{v.state}</Badge>}>
      <p>{held ? `It did not pass, so version ${now.version} goes on answering.` : `Version ${now.version} answers until this one has passed all checks.`} {v.by && `Changed by ${v.by}, ${when(v.created_at)}.`}</p>
      <details>
        <summary>What it would be told</summary>
        <p className="quote">{v.instructions === now.instructions ? "The same instructions as now." : v.instructions || "No instructions."}</p>
        {main && <p className="muted">Models: {main}</p>}
      </details>
      <div className="row" style={{ marginTop: 12 }}>
        {v.run_id && <Link className="btn primary" href={`/checks/run/${v.run_id}`}>See the answers</Link>}
        <Link className="btn" href={`/agents/${now.id}`}>Change it further</Link>
        {held && <Btn disabled={busy} onClick={() => act("POST", `/v1/checks/drafts/${v.id}`, { do: "again" })}>Check it again</Btn>}
        <Btn disabled={busy} onClick={async () => (await ask({ title: "Give this version up?", text: `Version ${now.version} stays as it is. The changed instructions are not kept.`, yes: "Give it up", danger: true })) && act("POST", `/v1/checks/drafts/${v.id}`, { do: "drop" })}>Give it up</Btn>
        <Btn disabled={busy} onClick={() => setUsing(!using)}>Use it anyway</Btn>
      </div>
      {using && (
        <Form submit="Use it without passing" busy={busy} onSave={(f) => act("POST", `/v1/checks/drafts/${v.id}`, { do: "use", why: f.why })}
          fields={[{ name: "why", label: "Why it goes into use without passing", max: 300, hint: "This stays in the history that nobody can edit." }]} />
      )}
    </Card>
  );
}
