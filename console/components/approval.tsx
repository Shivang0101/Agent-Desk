"use client";
import { useEffect, useRef } from "react";
import { api, useAction, when, type Row } from "@/lib/api";
import { useKept } from "@/lib/draft";
import { useNotice } from "@/lib/notice";
import { Sources } from "./sources";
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
export function Approval({ a, onDone }: { a: Row; onDone: (answer: Row) => void }) {
  const { busy, error, run } = useAction();
  const [note, setNote] = useKept(`note.${a.id}`, "");
  const notice = useNotice();
  const back = notice?.card === a.id; // the person pressed here, had to sign in, and may think that this was the yes
  const card = useRef<HTMLElement>(null);
  useEffect(() => { if (back) card.current?.scrollIntoView({ block: "center" }); }, [back]);
  const draft = a.tool_name === "draft_message"; // nothing runs: a yes only keeps the message for you to send
  const asked = a.tool_name === "ask_manager"; // nothing runs here either: the answer goes back to the person
  const answer = (decision: "allow" | "deny", scope = "once") =>
    run(async () => {
      const said = await api<Row>("POST", `/guard/approvals/${a.id}`, { decision, scope, digest: a.digest, hours: scope === "hours" ? 8 : undefined, note: note || undefined }, undefined, {
        card: a.id,
        text: decision === "deny" ? "Your password worked, but nothing is refused yet. Press Refuse once more." : `Your password worked, but ${a.amount ? "nothing is paid" : "nothing is approved"} yet. Read it again and press ${draft || asked || a.amount ? "Approve" : "Allow"} once more.`,
      });
      onDone(said);
    });
  return (
    <section ref={card} className={`card approval ${back ? "back" : ""}`}>
      <div className="card-head">
        <h2>{a.summary}</h2>
        <Badge tone={a.kind === "payment" ? "bad" : "warn"}>{draft ? "draft" : a.kind === "payment" ? "payment" : a.for_manager ? "for the manager" : a.risk}</Badge>
      </div>
      {a.amount && <p className="big">{a.amount}</p>}
      {a.warning && <p className="warning">{a.warning}</p>}
      <p className="muted">Asked by {a.agent} for {a.requested_by_name}, {when(a.created_at)}. {a.reason.charAt(0).toUpperCase() + a.reason.slice(1)}.</p>
      {a.for_manager && a.you_can_allow && <p className="muted">You see this question because you decide for {a.requested_by_name}. The conversation behind it stays private.</p>}
      {a.reviewer && <p className="muted">Automatic review: {a.reviewer.verdict}. {a.reviewer.reason}</p>}
      {asked ? <p style={{ whiteSpace: "pre-wrap" }}>{a.args.why}</p> : <pre>{Object.entries(a.args).map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`).join("\n")}</pre>}
      <Sources of={a.sources} />
      {draft && /^https?:\/\//.test(a.args.about) && <p><a href={a.args.about} target="_blank" rel="noreferrer nofollow">Open the page it answers</a></p>}
      {a.you_can_allow ? (
        <>
          <input aria-label="Note" placeholder={draft ? "What to change, then press Refuse" : "Note for the agent (optional)"} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />
          {back && <p className="warning">One more press: {notice?.text}</p>}
          <div className="row" style={{ marginTop: 10 }}>
            {a.scopes_offered.map((s: string) => (
              <Btn key={s} tone={s === "once" ? "primary" : undefined} disabled={busy} onClick={() => answer("allow", s)}>
                {draft || asked ? "Approve" : a.amount && s === "once" ? `Approve ${a.amount}` : SCOPES[s] ?? s}
              </Btn>
            ))}
            <Btn tone="danger" disabled={busy} onClick={() => answer("deny")}>Refuse</Btn>
          </div>
        </>
      ) : (
        <p className="muted">{a.kind === "payment" ? "A payment approver has to answer this." : a.for_manager ? `${a.waits_for ?? "A manager"} has to answer this. Nothing else of your conversation is shown to them.` : `${a.requested_by_name} has to answer this.`}</p>
      )}
      <Err error={error} />
    </section>
  );
}
