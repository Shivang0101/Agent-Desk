"use client";
import { use } from "react";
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
      <Card title="What happened">
        {w.left_out > 0 && <p className="muted">The first {w.left_out} events are not shown.</p>}
        {w.events.map((e: Row) => <Event key={e.seq} e={e} />)}
        {w.doing && <p className="muted" role="status">{w.doing}, since {clock(w.doing_since)}...</p>}
      </Card>
    </Page>
  );
}

/** 75000 becomes "1 min 15 s". Waiting for a person counts too. */
function length(ms: number): string {
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  return s < 3600 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
}

const ASKED: Record<string, string> = { allow: "Allowed", ask: "Asked a person", deny: "Refused" };

function Event({ e }: { e: Row }) {
  const box = (text: React.ReactNode, tone = "") => (
    <div className={`ev ${tone}`}>
      <small className="muted">{when(e.at)}</small>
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
