"use client";
import { useState } from "react";
import { api, useAction, when, type Row } from "@/lib/api";
import { Badge, Btn, Err } from "./ui";

const SCOPES: Record<string, string> = {
  once: "Allow once",
  session: "Allow in this conversation",
  task: "Allow for this task",
  schedule: "Allow for this schedule",
  hours: "Allow for 8 hours",
  always: "Always allow",
};

/** One question from an agent. The digest goes back with the answer, so what is approved is what was shown. */
export function Approval({ a, onDone }: { a: Row; onDone: () => void }) {
  const { busy, error, run } = useAction();
  const [note, setNote] = useState("");
  const answer = (decision: "allow" | "deny", scope = "once") =>
    run(async () => {
      await api("POST", `/guard/approvals/${a.id}`, { decision, scope, digest: a.digest, hours: scope === "hours" ? 8 : undefined, note: note || undefined });
      onDone();
    });
  return (
    <section className="card approval">
      <div className="card-head">
        <h2>{a.summary}</h2>
        <Badge tone={a.kind === "payment" ? "bad" : "warn"}>{a.kind === "payment" ? "payment" : a.risk}</Badge>
      </div>
      {a.amount && <p className="big">{a.amount}</p>}
      {a.warning && <p className="warning">{a.warning}</p>}
      <p className="muted">Asked by {a.agent} for {a.requested_by_name}, {when(a.created_at)}. {a.reason}.</p>
      {a.reviewer && <p className="muted">Automatic review: {a.reviewer.verdict}. {a.reviewer.reason}</p>}
      <pre>{Object.entries(a.args).map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`).join("\n")}</pre>
      {a.you_can_allow ? (
        <>
          <input aria-label="Note" placeholder="Note for the agent (optional)" value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />
          <div className="row" style={{ marginTop: 10 }}>
            {a.scopes_offered.map((s: string) => (
              <Btn key={s} tone={s === "once" ? "primary" : undefined} disabled={busy} onClick={() => answer("allow", s)}>
                {a.amount && s === "once" ? `Approve ${a.amount}` : SCOPES[s] ?? s}
              </Btn>
            ))}
            <Btn tone="danger" disabled={busy} onClick={() => answer("deny")}>Refuse</Btn>
          </div>
        </>
      ) : (
        <p className="muted">{a.kind === "payment" ? "A payment approver has to answer this." : `${a.requested_by_name} has to answer this.`}</p>
      )}
      <Err error={error} />
    </section>
  );
}
