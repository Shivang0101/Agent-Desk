"use client";
import { Fragment, use } from "react";
import { Text } from "@/components/text";
import { Badge, Btn, Card, Err, Page } from "@/components/ui";
import { api, clock, usd, useAction, useGet, when, type Row } from "@/lib/api";

/** The full record of one piece of work: what was asked, decided, done and answered. */
export default function WorkDetail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const work = useGet<Row>(`/v1/sessions/${id}`, 4000);
  const { busy, error, run } = useAction();
  const w = work.data;
  if (!w) return <Page title="Work"><Err error={work.error} /></Page>;
  const act = (call: Promise<unknown>) => run(async () => { await call; await work.reload(); });
  const took = w.run_started_at ? length(+new Date(w.last_event_at) - +new Date(w.run_started_at)) : "";
  return (
    <Page
      title={w.title ?? `Conversation with ${w.agent}`}
      sub={`${w.agent}. Last run: ${w.steps} steps${took && `, ${took}`}. In all: ${usd(w.cost_usd)}, ${w.tokens.toLocaleString()} tokens${w.read_private_data ? ". Has read private data" : ""}.`}
      actions={
        <>
          <Badge>{w.status}</Badge>
          {w.can_retry && <Btn tone="primary" disabled={busy} onClick={() => act(api("POST", `/v1/sessions/${id}/retry`))}>Try again</Btn>}
          {["running", "waiting"].includes(w.status) && <Btn tone="danger" disabled={busy} onClick={() => act(api("POST", `/v1/sessions/${id}/cancel`))}>Stop this work</Btn>}
        </>
      }
    >
      <Err error={error} />
      {w.stopped && ["running", "waiting"].includes(w.status) && <p className="notice">{w.stopped === "all" ? "All agents are stopped, so this waits until an admin starts them again." : `${w.agent} is paused, so this waits until someone resumes it.`}</p>}
      <Time events={w.events} />
      <Card title="What happened">
        {w.left_out > 0 && <p className="muted">The first {w.left_out} events are not shown.</p>}
        {w.events.map((e: Row, i: number) => <Event key={e.seq} e={e} memories={w.memories ?? {}} took={i ? +new Date(e.at) - +new Date(w.events[i - 1].at) : 0} />)}
        {w.doing && <p className="muted" role="status">{w.doing}, since {clock(w.doing_since)}...</p>}
      </Card>
    </Page>
  );
}

/** 75000 becomes "1 min 15 s". Waiting for a person counts too. */
function length(ms: number): string {
  if (ms < 10_000) return `${(ms / 1000).toFixed(1)} s`;
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  return s < 3600 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
}

/** What the time before an event was spent on. */
const SPENT: Record<string, string> = { model_response: "AI", tool_result: "Tools", approval_resolved: "A person" };
const TONE: Record<string, string> = { AI: "info", Tools: "ok", "A person": "warn", "Between steps": "" };

/** Where the time went, as one bar. The pause before a person writes again is nobody's work, so it is not in it. */
function Time({ events }: { events: Row[] }) {
  const sum: Record<string, number> = { AI: 0, Tools: 0, "A person": 0, "Between steps": 0 };
  events.forEach((e, i) => {
    if (i && e.type !== "user_message") sum[SPENT[e.type] ?? "Between steps"] += +new Date(e.at) - +new Date(events[i - 1].at);
  });
  const all = Object.values(sum).reduce((a, b) => a + b, 0);
  if (all < 100) return null;
  const parts = Object.entries(sum).filter(([, ms]) => ms >= 50);
  return (
    <Card title="Where the time went" right={<span className="muted">{length(all)}</span>}>
      <div className="spent" aria-hidden="true">{parts.map(([name, ms]) => <i key={name} className={TONE[name]} style={{ flexGrow: ms }} />)}</div>
      <p className="row">{parts.map(([name, ms]) => <span key={name}><i className={`dot ${TONE[name]}`} /> {name} {length(ms)}</span>)}</p>
    </Card>
  );
}

const ASKED: Record<string, string> = { allow: "Allowed", ask: "Asked a person", deny: "Refused" };

/** What the AI was given for one answer, and what was left out to save room. */
function Given({ g, memories }: { g: Row; memories: Record<string, string> }) {
  const n = (x: number) => x.toLocaleString();
  const parts: [string, number][] = [["Its instructions", g.instructions], ["What it knows about you", g.memory], ["Its tools", g.tools], ["A summary of what came before", g.summary], ["The conversation", g.messages]];
  const known = (g.memories ?? []) as string[];
  return (
    <details>
      <summary><small className="muted">What the AI was given: about {n(parts.reduce((a, [, x]) => a + x, 0))} tokens of {n(g.room)}{g.left_out ? `, ${g.left_out} earlier messages left out` : ""}{g.shortened ? `, ${g.shortened} long texts shortened` : ""}</small></summary>
      <dl className="facts wide">{parts.filter(([, x]) => x > 0).map(([name, x]) => <Fragment key={name}><dt>{name}</dt><dd>{n(x)}</dd></Fragment>)}</dl>
      {known.length > 0 && <ul>{known.map((i) => <li key={i}>{memories[i] ?? <span className="muted">something you made it forget since</span>}</li>)}</ul>}
    </details>
  );
}

function Event({ e, took, memories }: { e: Row; took: number; memories: Record<string, string> }) {
  const box = (text: React.ReactNode, tone = "") => (
    <div className={`ev ${tone}`}>
      <small className="muted">{clock(e.at)}{took >= 100 && e.type !== "user_message" && `, after ${length(took)}`}</small>
      <div style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{text}</div>
    </div>
  );
  switch (e.type) {
    case "user_message": return box(<><b>{e.author ?? "You"}:</b> {e.text}</>);
    case "agent_message": return box(<><b>{e.from_agent}:</b> {e.text}</>);
    case "note": return box(<><b>Goal:</b> {e.text}</>);
    case "model_response": return box(<>
      {e.text && <Text>{e.text}</Text>}<small className="muted">({e.served_by}, {usd(e.usage?.cost_usd ?? 0)})</small>
      {e.failovers?.length > 0 && <small className="muted" style={{ display: "block" }}>Asked before it: {e.failovers.map((f: string) => f.slice(0, 160)).join("; ")}</small>}
      {e.given && <Given g={e.given} memories={memories} />}
    </>);
    case "tool_call": return box(<><b>{e.name}</b> <code>{JSON.stringify(e.args).slice(0, 400)}</code></>);
    case "decision": return box(`${ASKED[e.effect]}: ${e.reason}`, e.effect);
    case "approval_resolved": return box(e.decision === "allow" ? "A person said yes" : e.decision === "expired" ? "Nobody answered in time" : "A person said no", e.decision === "allow" ? "allow" : "deny");
    case "tool_result": return box(<small>{String(e.content).slice(0, 600)}</small>, e.is_error ? "deny" : "");
    case "helpers_started": return box(`Started ${e.children.length} helpers`);
    case "stopped": return box(`Stopped: ${e.reason}`, "deny");
    case "compaction": return box("Earlier work was summarised to keep going");
    default: return null;
  }
}
