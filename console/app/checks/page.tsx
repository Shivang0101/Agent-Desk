"use client";
import Link from "@/components/link";
import { Score } from "@/components/checks";
import { Badge, Card, Err, Page, Table } from "@/components/ui";
import { api, useAction, useGet, when, type Row } from "@/lib/api";

const AGAIN: [string, string][] = [
  ["never", "Only when somebody changes the agent, or presses the button"],
  ["update", "Also after every update of the program"],
  ["day", "Also every night"],
];

export default function Checks() {
  const all = useGet<Row>("/v1/checks", 10_000);
  const { busy, error, run } = useAction();
  const d = all.data;
  return (
    <Page title="Checks" sub={'Questions that an agent has to answer rightly before a changed version of it goes into use. The easiest way to make one: press "This is wrong" under a wrong answer. In a check nothing is really paid, sent or saved.'}>
      <Err error={all.error ?? error} />
      {(!d || d.agents.length > 0) && (
        <Card title="Agents you look after">
          <Table
            cols={["Agent", "In use", "Checks", "Last time", "Changed version"]}
            rows={d?.agents.map((a: Row) => [
              <Link key="a" href={`/checks/${a.id}`}>{a.name}</Link>,
              `Version ${a.version}`,
              <span key="n">{a.on || "none"}{a.proposed > 0 && <> <Badge tone="warn">{`${a.proposed} to decide`}</Badge></>}</span>,
              <Score key="s" of={a.last} />,
              a.draft ? <Badge key="d">{a.draft}</Badge> : "",
            ])}
          />
        </Card>
      )}
      <Card title="What you reported">
        <Table
          cols={["Question", "Agent", "Now", "When"]}
          empty={'Nothing yet. "This is wrong" stands under every answer in your chats and rooms.'}
          rows={d?.reported.map((c: Row) => [
            <span key="q">{c.question.slice(0, 160)}</span>, c.agent,
            c.fixed_at ? <Badge key="s" tone="ok">answered rightly</Badge> : c.state === "on" ? <Badge key="s" tone="info">is a check</Badge> : c.state === "off" ? "not used" : <Badge key="s" tone="warn">waits for a decision</Badge>,
            when(c.created_at),
          ])}
        />
      </Card>
      {d?.you_can_choose && (
        <Card title="When the checks run">
          <label className="field">
            <span>For the whole workspace</span>
            <select value={d.again} disabled={busy} onChange={(e) => run(async () => { await api("PUT", "/v1/checks/again", { again: e.target.value }); await all.reload(); })}>
              {AGAIN.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
            <small className="muted">Every check asks the agent and then a second AI, and that costs. Changing a skill or a limit that the checks depend on runs them too.</small>
          </label>
        </Card>
      )}
    </Page>
  );
}
