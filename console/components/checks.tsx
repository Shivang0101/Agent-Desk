"use client";
import { useState } from "react";
import Link from "./link";
import { Text } from "./text";
import { Badge, Btn, Err, Form } from "./ui";
import { api, useAction, when, type Row } from "@/lib/api";
import { TOOLS } from "@/lib/tools";

/** "12 May, by post" -> ["12 May", "by post"] */
const parts = (text?: string) => (text ?? "").split(/,(?!\d)/).map((t) => t.trim()).filter(Boolean);

/** What a check asks and what makes an answer right. `answer`: a wrong one, that the person may show with it. */
export function CheckForm({ start, answer, tools, submit, busy, onSave }: { start?: Row; answer?: string; tools?: string[]; submit: string; busy: boolean; onSave: (c: Row) => Promise<unknown> }) {
  const pick: [string, string][] = [["", "Does not matter"], ...(tools ?? []).map((t): [string, string] => [t, TOOLS[t] ?? t])];
  return (
    <Form submit={submit} busy={busy}
      onSave={(v) => onSave({
        question: v.question, right_answer: v.right_answer ?? "", must_say: parts(v.must_say), must_not_say: parts(v.must_not_say),
        must_use: v.must_use || null, must_not_use: v.must_not_use || null, wrong_answer: answer ? (v.show ? answer.slice(0, 4000) : "") : start?.wrong_answer ?? "",
      })}
      fields={[
        { name: "question", label: "Question", type: "textarea", max: 4000, value: start?.question, hint: "It is asked alone, without the messages before it. Write in what one has to know, and take out what others should not read." },
        { name: "right_answer", label: "What a right answer says", type: "textarea", max: 4000, optional: true, value: start?.right_answer, hint: "In your own words. A second AI compares the meaning." },
        { name: "must_say", label: "Words that have to be in it", optional: true, max: 1000, value: start?.must_say?.join(", "), hint: "With a comma and a space between them. These are looked up without an AI, so they are the surest." },
        { name: "must_not_say", label: "Words that must not be in it", optional: true, max: 1000, value: start?.must_not_say?.join(", ") },
        ...(tools ? [
          { name: "must_use", label: "It has to", options: pick, value: start?.must_use ?? "" },
          { name: "must_not_use", label: "It must not", options: pick, value: start?.must_not_use ?? "" },
        ] : []),
        ...(answer ? [{ name: "show", label: "Show them the wrong answer too.", type: "checkbox" as const, hint: "Leave this off when it holds something private." }] : []),
      ]} />
  );
}

/** The question that this was the answer to. */
export function asked(messages: Row[], answer: Row): string {
  const before = messages.slice(0, messages.findIndex((m) => m.id === answer.id));
  return before.findLast((m) => m.author_kind === "member")?.content ?? "";
}

/** Under an agent's answer: say that it is wrong, and it is asked of every later version. */
export function Wrong({ agent, question, answer }: { agent: { id: string; name: string }; question: string; answer: string }) {
  const [open, setOpen] = useState(false);
  const [done, setDone] = useState("");
  const { busy, error, run } = useAction();
  if (done) return <p className="from" role="status">{done}</p>;
  if (!open) return <div className="from"><button type="button" className="quiet" onClick={() => setOpen(true)}>This is wrong</button></div>;
  return (
    <div className="from">
      <p style={{ marginBottom: 8 }}>This becomes a check: {agent.name} is asked again whenever somebody changes it, and a version that answers wrongly is held back. The people who look after {agent.name} read what you write here, and nothing else of this conversation.</p>
      <CheckForm start={{ question: question.slice(0, 4000) }} answer={answer} submit="Report it" busy={busy} onSave={(c) => run(async () => {
        const r = await api("POST", "/v1/checks", { agent_id: agent.id, ...c });
        setDone(r.state === "on" ? "It is a check now, and is being asked. See Checks." : `Sent to the people who look after ${agent.name}. You get a message when it answers rightly.`);
      })} />
      <Btn onClick={() => setOpen(false)}>Close</Btn>
      <Err error={error} />
    </div>
  );
}

/** What makes an answer to it right, in one line each. */
export const Rules = ({ of: c }: { of: Row }) => (
  <>
    {c.right_answer && <p className="quote">{c.right_answer}</p>}
    <small className="muted">
      {[
        c.must_say.length && `Has to say: ${c.must_say.join(", ")}.`,
        c.must_not_say.length && `Must not say: ${c.must_not_say.join(", ")}.`,
        c.must_use && `Has to ${TOOLS[c.must_use] ?? c.must_use}.`,
        c.must_not_use && `Must not ${TOOLS[c.must_not_use] ?? c.must_not_use}.`,
      ].filter(Boolean).join(" ")}
    </small>
  </>
);

/** The names of tools in a sentence of the program, in words. */
export const plain = (reason: string) => reason.replace(/^(It did not use|It used) (\w+)\.$/, (_, say, tool) => `${say} its tool to ${TOOLS[tool] ?? tool}.`);

/** Every answer it gave, and what was said about each. */
export const Tries = ({ of }: { of: Row[] }) => (
  <ol className="plan">
    {of.map((t, i) => (
      <li key={i}>
        <b>{t.ok ? "Right" : "Wrong"}.</b> {plain(t.why)}
        <div className="quote"><Text>{t.answer || "It gave no answer."}</Text></div>
        {t.tools?.length > 0 && (
          <small className="muted">
            Tools: {t.tools.map((x: Row) => `${TOOLS[x.name] ?? x.name}${x.skill ? ` "${x.skill}"` : ""}${x.effect === "deny" ? " (not allowed)" : x.effect === "ask" ? " (would have waited for a yes)" : ""}`).join(", ")}.
          </small>
        )}
      </li>
    ))}
  </ol>
);

/** How a run stands, as a link to its answers. */
export const Score = ({ of: r }: { of?: Row | null }) =>
  !r ? <span className="muted">not yet</span> : (
    <Link href={`/checks/run/${r.id}`}><Badge>{r.state}</Badge> {r.passed} of {r.checks}{r.state !== "running" && r.finished_at && <small className="muted"> {when(r.finished_at)}</small>}</Link>
  );
