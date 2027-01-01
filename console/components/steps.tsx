"use client";
import type { Row } from "@/lib/api";
import { useGet } from "@/lib/api";
import { Form } from "./ui";

/** "1, 2" -> [1, 2] */
export const numbers = (text?: string | null) => (text ?? "").split(/[^\d]+/).filter(Boolean).map(Number);

/** The fields of one step of a job. */
export function StepForm({ start, submit, busy, onSave, before }: { start?: Row; submit: string; busy: boolean; before: number; onSave: (step: Row) => Promise<unknown> }) {
  const people = useGet<Row[]>("/v1/members");
  const agents = useGet<Row[]>("/v1/agents");
  if (!people.data || !agents.data) return null;
  const who: [string, string][] = [
    ["me", "Me"],
    ...people.data.map((m): [string, string] => [m.display_name, m.display_name]),
    ...agents.data.filter((a) => a.visibility === "workspace").map((a): [string, string] => [a.name, `${a.name} (agent)`]),
  ];
  const now = start?.agent ?? start?.person;
  return (
    <Form submit={submit} busy={busy}
      onSave={(v) => onSave({ title: v.title, who: v.who, details: v.details ?? "", after: numbers(v.after), not_before: v.not_before || null, due: v.due || null })}
      fields={[
        { name: "title", label: "What", max: 200, value: start?.title },
        { name: "who", label: "Who", options: who, value: now ?? "me" },
        { name: "details", label: "More about it", type: "textarea", optional: true, max: 4000, value: start?.details, hint: "An agent gets this, the goal of the job and what the steps before brought." },
        ...(before > 0 ? [{ name: "after", label: "Begins after the steps", optional: true, value: start ? start.after.join(", ") : String(before), hint: "Numbers, such as 1, 2. Empty: it does not wait for any." }] : []),
        { name: "not_before", label: "Not before", type: "date", optional: true, value: start?.not_before?.slice(0, 10), hint: "It begins at nine in the morning of that day." },
        { name: "due", label: "Ready by", type: "date", optional: true, value: start?.due ?? undefined },
      ]} />
  );
}

/** A plan that is not running yet. */
export const Plan = ({ goal, steps }: { goal?: string; steps: Row[] }) => (
  <>
    {goal && <p style={{ whiteSpace: "pre-wrap" }}>{goal}</p>}
    <ol className="plan">
      {steps.map((s, i) => (
        <li key={i}>
          {s.title}: <b>{s.who === "me" ? "you" : s.who}</b>
          <small className="muted">{(s.after ?? []).length > 0 && ` after ${s.after.join(", ")}`}{s.not_before && ` from ${s.not_before}`}{s.due && ` until ${s.due}`}</small>
          {s.details && <small className="muted" style={{ display: "block", whiteSpace: "pre-wrap" }}>{s.details}</small>}
        </li>
      ))}
    </ol>
  </>
);
