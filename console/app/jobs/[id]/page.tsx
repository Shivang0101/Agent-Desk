"use client";
import Link from "@/components/link";
import { use, useRef, useState } from "react";
import { StepForm } from "@/components/steps";
import { Text } from "@/components/text";
import { Badge, Btn, Card, Err, Loading, Page } from "@/components/ui";
import { api, useAction, useGet, when, type Row } from "@/lib/api";
import { ask } from "@/lib/ask";
import { useLive } from "@/lib/live";

const LOG: Record<string, string> = {
  planned: "The plan was made", started: "began, with", done: "is done", failed: "is not done:", skipped: "was skipped", again: "goes again", changed: "was changed:",
  added: "was added:", reminded: "is late; a reminder went to", paused: "Paused", resumed: "Goes on", cancelled: "Cancelled", finished: "Everything is done", moved: "Has another owner now:",
};

export default function Job({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const look = useRef<() => Promise<unknown>>(async () => null);
  const live = useLive(`/v1/jobs/${id}/live`, () => look.current());
  const view = useGet<Row>(`/v1/jobs/${id}`, live.on ? 30_000 : 5000);
  look.current = view.reload;
  const { busy, error, run } = useAction();
  const [adding, setAdding] = useState(false);
  const j = view.data;
  if (!j) return <main className="page"><Err error={view.error} />{!view.error && <Loading />}</main>;
  const going = ["running", "paused"].includes(j.state);
  const act = (method: string, path: string, body?: unknown) => run(async () => { await api(method, `/v1/jobs/${id}${path}`, body); await view.reload(); });
  const stop = async () => (await ask({ title: `Cancel "${j.title}"?`, text: "What is done stays done. Agents that are at work on it stop, and nothing else begins.", yes: "Cancel the job", no: "Keep it", danger: true })) && act("POST", "/cancel");
  return (
    <Page title={j.title} sub={`${j.over} of ${j.steps} steps are over. Everybody with a step sees this page${j.room ? `, and so does the room ${j.room}` : ""}.`}
      actions={<><Badge>{j.state}</Badge>
        {j.you_own_it && j.state === "running" && <Btn disabled={busy} onClick={() => act("POST", "/pause")}>Pause</Btn>}
        {j.you_own_it && j.state === "paused" && <Btn tone="primary" disabled={busy} onClick={() => act("POST", "/resume")}>Go on</Btn>}
        {j.you_own_it && going && <Btn tone="danger" disabled={busy} onClick={stop}>Cancel</Btn>}</>}>
      <Err error={view.error ?? error} />
      {j.note && <p className="warning">{j.note}, so it is paused until you press Go on.</p>}
      {j.waiting.map((w: Row) => <p key={w.id} className="warning">Step {w.number} waits for you: {w.summary}. <Link href="/inbox">Open the inbox</Link></p>)}
      <p className="muted" style={{ marginBottom: 12 }}>Owner: {j.you_own_it ? "you" : j.owner}{j.agent && `, planned by ${j.agent}`}, {when(j.created_at)}{j.room && <> · <Link href={`/rooms/${j.room_id}`}>{j.room}</Link></>}</p>
      {j.goal && <Card title="What for"><p style={{ whiteSpace: "pre-wrap", margin: 0 }}>{j.goal}</p></Card>}
      {j.plan.map((s: Row) => <Step key={s.number} s={s} owner={j.you_own_it} going={going} busy={busy} act={act} />)}
      {j.you_own_it && going && (adding
        ? <Card title={`Step ${j.plan.length + 1}`} right={<Btn onClick={() => setAdding(false)}>Close</Btn>}><StepForm before={j.plan.length} submit="Add this step" busy={busy} onSave={async (s) => { await act("POST", "/steps/new", s); setAdding(false); }} /></Card>
        : <Btn onClick={() => setAdding(true)}>Add a step</Btn>)}
      <details style={{ marginTop: 16 }}>
        <summary>What happened ({j.log.length})</summary>
        <ul>{j.log.map((l: Row, i: number) => <li key={i}><small className="muted">{when(l.created_at)}</small> {l.step ? `Step ${l.step} ` : ""}{LOG[l.what] ?? l.what} {l.detail}{l.by && <small className="muted"> ({l.by})</small>}</li>)}</ul>
      </details>
    </Page>
  );
}

function Step({ s, owner, going, busy, act }: { s: Row; owner: boolean; going: boolean; busy: boolean; act: (method: string, path: string, body?: unknown) => Promise<unknown> }) {
  const [words, setWords] = useState("");
  const [open, setOpen] = useState<"" | "again" | "change">("");
  const late = s.due && s.state === "doing" && s.due < new Date().toISOString().slice(0, 10);
  const say = async (what: string) => { await act("POST", `/steps/${s.number}`, { do: what, words }); setWords(""); setOpen(""); };
  const mayDo = going && s.state === "doing" && !s.agent && (s.mine || owner);
  const may = { again: owner && going && ["done", "failed"].includes(s.state), change: owner && going && (["waiting", "failed"].includes(s.state) || (s.state === "doing" && !s.agent)), skip: owner && going && ["waiting", "doing", "failed"].includes(s.state) };
  return (
    <Card title={<>{s.number}. {s.title}</>} right={<Badge tone={{ doing: "info", waiting: "", skipped: "" }[s.state as string]}>{s.state === "doing" ? (s.agent ? "at work" : "its turn") : s.state}</Badge>}>
      <p className="muted" style={{ marginTop: 0 }}>
        {s.agent ? `${s.agent}, an agent` : s.mine ? "You" : s.person ?? "Nobody"}
        {s.state === "waiting" && s.after.length > 0 && ` · after step ${s.after.join(", ")}`}{s.state === "waiting" && s.not_before && ` · from ${when(s.not_before)}`}
        {s.due && ` · until ${s.due}`} {late && <Badge tone="bad">late</Badge>}{s.finished_at && ` · ${when(s.finished_at)}`}
        {s.session_id && <> · <Link href={`/work/${s.session_id}`}>how it does it</Link></>}
      </p>
      {s.details && <p style={{ whiteSpace: "pre-wrap" }}>{s.details}</p>}
      {s.problem && <p className="warning">Not done: {s.problem}</p>}
      {s.result && <div className="quote" style={{ whiteSpace: "normal" }}><Text>{s.result}</Text></div>}
      {mayDo && (
        <label className="field" style={{ marginTop: 8 }}>
          <span>What came out of it</span>
          <textarea name={`result-${s.number}`} value={words} maxLength={4000} style={{ minHeight: 60 }} placeholder="The steps after this one get it (optional)" onChange={(e) => setWords(e.target.value)} />
        </label>
      )}
      {open === "again" && <label className="field"><span>What should be different</span><textarea name={`again-${s.number}`} value={words} maxLength={2000} style={{ minHeight: 60 }} onChange={(e) => setWords(e.target.value)} /></label>}
      {open === "change" && <StepForm start={s} before={s.number === 1 && !s.after.length ? 0 : s.number - 1 || 1} submit="Save the step" busy={busy} onSave={async (v) => { await act("PATCH", `/steps/${s.number}`, v); setOpen(""); }} />}
      <div className="row">
        {mayDo && <Btn tone="primary" disabled={busy} onClick={() => say("done")}>It is done</Btn>}
        {may.again && (open === "again" ? <Btn tone="primary" disabled={busy} onClick={() => say("again")}>Do it again</Btn> : <Btn disabled={busy} onClick={() => setOpen("again")}>Again</Btn>)}
        {may.change && <Btn disabled={busy} onClick={() => setOpen(open === "change" ? "" : "change")}>{open === "change" ? "Close" : "Change"}</Btn>}
        {may.skip && <Btn disabled={busy} onClick={() => say("skip")}>Skip</Btn>}
      </div>
    </Card>
  );
}
