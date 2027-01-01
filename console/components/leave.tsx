"use client";
import { useState } from "react";
import { api, useAction, useGet, when, type Row } from "@/lib/api";
import { Badge, Btn, Err } from "./ui";

/** Requests of others that this person decides about today. Nothing is drawn when there are none. */
export function LeaveToDecide({ onDone }: { onDone?: () => Promise<unknown> }) {
  const waiting = useGet<Row[]>("/guard/leave", 15_000);
  return <>{waiting.data?.map((l) => <One key={l.id} l={l} onDone={async () => void (await Promise.all([waiting.reload(), onDone?.()]))} />)}</>;
}

function One({ l, onDone }: { l: Row; onDone: () => Promise<void> }) {
  const { busy, error, run } = useAction();
  const [note, setNote] = useState("");
  const answer = (decision: string) => run(async () => { await api("POST", `/guard/leave/${l.id}`, { decision, note: note || null }); await onDone(); });
  return (
    <section className="card approval">
      <div className="card-head"><h2>{l.name} asks for leave: {l.first_day === l.last_day ? l.first_day : `${l.first_day} to ${l.last_day}`}</h2><Badge tone="warn">leave</Badge></div>
      <dl className="facts wide">
        <dt>Days</dt><dd>{l.days}, {l.kind}{l.kind === "holiday" && `. With them, ${l.balance.left} of ${l.balance.days} are left in ${l.balance.year}`}</dd>
        {l.reason && <><dt>Reason</dt><dd>{l.reason}</dd></>}
        <dt>Away too</dt><dd>{l.away_too.length ? `${l.away_too.join(", ")} of the same team` : "nobody of the same team"}</dd>
        <dt>Asked</dt><dd>{when(l.created_at)}{l.agent && `, with the agent ${l.agent}`}</dd>
      </dl>
      <input aria-label="Note" placeholder={`Note for ${l.name} (optional)`} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />
      <div className="row" style={{ marginTop: 10 }}>
        <Btn tone="primary" disabled={busy} onClick={() => answer("approve")}>Approve</Btn>
        <Btn tone="danger" disabled={busy} onClick={() => answer("refuse")}>Refuse</Btn>
      </div>
      <Err error={error} />
    </section>
  );
}
