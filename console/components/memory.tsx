"use client";
import { useState } from "react";
import { api, useAction, useGet, when, type Row } from "@/lib/api";
import { Btn, Card, Empty, Err, Form, Loading } from "./ui";

/** What every agent knows about this person. Theirs to read, correct, delete and switch off. */
export function Memory({ on, reload }: { on: boolean; reload: () => Promise<unknown> }) {
  const all = useGet<Row[]>("/v1/memories");
  const asked = useGet<Row[]>("/v1/memories/proposed");
  const { busy, error, run } = useAction();
  const [changing, setChanging] = useState<string | null>(null);
  const then = (work: Promise<unknown>) => run(async () => { await work; setChanging(null); await Promise.all([all.reload(), asked.reload()]); });
  const answer = (x: Row, said: "yes" | "no") => api("POST", `/v1/memories/proposed/${x.id}/${said}`);
  const from = (x: Row) => `${x.agent ? `${x.agent} noted this` : "You wrote this"}, ${when(x.updated_at ?? x.created_at)}`;
  return (
    <Card
      title="What agents know about you"
      right={<label className="check" style={{ margin: 0 }}><input type="checkbox" checked={on} disabled={busy} onChange={(e) => run(async () => { await api("PUT", "/v1/memories/switch", { on: e.target.checked }); await reload(); })} /> Use it</label>}
    >
      <p className="muted">{on ? "Every agent here knows this when it works for you, and only for you. No colleague, manager or admin can read it here." : "Switched off: agents are told nothing about you, and note nothing. What is below stays until you delete it."}</p>
      <Err error={error ?? all.error} />
      {asked.data?.map((x) => (
        <div key={x.id} className="ev ask">
          <small className="muted">{x.agent ?? "An agent"} read something from outside, and wants to remember this from now on:</small>
          <p>{x.content}</p>
          <div className="row">
            <Btn tone="primary" disabled={busy} onClick={() => then(answer(x, "yes"))}>Remember it</Btn>
            <Btn disabled={busy} onClick={() => then(answer(x, "no"))}>No</Btn>
          </div>
        </div>
      ))}
      {!all.data ? <Loading /> : !all.data.length && <Empty>Nothing yet. Tell an agent how you like things, or write it here.</Empty>}
      {all.data?.map((x) =>
        changing === x.id ? (
          <form key={x.id} className="ev" onSubmit={(e) => { e.preventDefault(); void then(api("PUT", `/v1/memories/${x.id}`, { content: new FormData(e.currentTarget).get("content") })); }}>
            <textarea name="content" aria-label="What to remember" rows={2} maxLength={500} required defaultValue={x.content} autoFocus />
            <div className="row"><Btn type="submit" tone="primary" disabled={busy}>Save</Btn><Btn onClick={() => setChanging(null)}>Close</Btn></div>
          </form>
        ) : (
          <div key={x.id} className="ev">
            <p>{x.content}</p>
            <div className="row">
              <small className="muted">{from(x)}</small>
              <Btn tone="ghost" disabled={busy} onClick={() => setChanging(x.id)}>Change</Btn>
              <Btn tone="ghost" disabled={busy} onClick={() => then(api("DELETE", `/v1/memories/${x.id}`))}>Forget</Btn>
            </div>
          </div>
        ),
      )}
      <Form key={all.data?.length} submit="Remember this" busy={busy} fields={[{ name: "content", label: "Something every agent should know", max: 500, hint: "For example: write to me in short sentences. Never a password." }]}
        onSave={(v) => then(api("POST", "/v1/memories", v))} />
    </Card>
  );
}
