"use client";
import { useEffect, useState, type ButtonHTMLAttributes, type FormEvent, type ReactNode } from "react";
import { takeDraft } from "@/lib/draft";

export function Page({ title, sub, actions, children }: { title: string; sub?: string; actions?: ReactNode; children: ReactNode }) {
  return (
    <main className="page">
      <header className="page-head">
        <div>
          <h1>{title}</h1>
          {sub && <p className="muted">{sub}</p>}
        </div>
        <div className="row">{actions}</div>
      </header>
      {children}
    </main>
  );
}

export function Card({ title, right, children }: { title?: ReactNode; right?: ReactNode; children: ReactNode }) {
  return (
    <section className="card">
      {(title || right) && (
        <div className="card-head">
          <h2>{title}</h2>
          {right}
        </div>
      )}
      {children}
    </section>
  );
}

const TONES: Record<string, string> = {
  active: "ok", passed: "ok", held: "bad", stopped: "warn", checking: "info", answering: "info", judging: "info", paid: "ok", processed: "ok", done: "ok", allowed: "ok", allow: "ok",
  running: "info", waiting: "warn", ask: "warn", paused: "warn", pending: "warn", processing: "info", sending: "info", queued: "info",
  verifying: "info", unknown: "bad", failed: "bad", rejected: "bad", reversed: "bad", cancelled: "bad", denied: "bad", deny: "bad", disabled: "bad",
};

export function Badge({ children, tone }: { children: string; tone?: string }) {
  return <span className={`badge ${tone ?? TONES[children] ?? ""}`}>{children}</span>;
}

export const Empty = ({ children }: { children: ReactNode }) => <p className="empty">{children}</p>;
export const Err = ({ error }: { error: string | null }) => (error ? <p className="error" role="alert">{error}</p> : null);

export function Btn({ tone, className, ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { tone?: "primary" | "danger" | "ghost" }) {
  return <button type="button" {...rest} className={`btn ${tone ?? ""} ${className ?? ""}`} />;
}

export const Loading = () => <p className="empty" role="status"><span className="coming" /> Loading</p>;

/** `rows` is undefined while they are on their way. */
export function Table({ cols, rows, empty = "Nothing here yet." }: { cols: string[]; rows?: ReactNode[][]; empty?: string }) {
  if (!rows) return <Loading />;
  if (!rows.length) return <Empty>{empty}</Empty>;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>{cols.map((c, i) => <th key={i}>{c}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}
        </tbody>
      </table>
    </div>
  );
}

type FieldDef = {
  name: string;
  label: string;
  hint?: string;
  type?: "text" | "number" | "password" | "textarea" | "checkbox" | "date";
  options?: [string, string][];
  value?: string | number | boolean;
  optional?: boolean;
  step?: string;
  max?: number;
};

/** A small form from a list of fields. `onSave` gets the values, with numbers and check boxes converted. */
export function Form({ fields, submit, busy, onSave }: { fields: FieldDef[]; submit: string; busy?: boolean; onSave: (v: Record<string, any>) => Promise<unknown> }) {
  const [draft, setDraft] = useState<Record<string, string>>({});
  useEffect(() => setDraft(takeDraft(submit)), []);
  const save = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const raw = new FormData(e.currentTarget);
    const out: Record<string, any> = {};
    for (const f of fields) {
      const v = raw.get(f.name);
      if (f.type === "checkbox") out[f.name] = v === "on";
      else if (f.type === "number") out[f.name] = v === "" ? null : Number(v);
      else if (v !== "" || !f.optional) out[f.name] = v;
    }
    await onSave(out);
  };
  return (
    <form onSubmit={save} data-draft={submit}>
      {fields.map((f) => {
        const common = { name: f.name, required: !f.optional && !f.options?.some(([v]) => v === ""), defaultValue: draft[f.name] ?? (f.value as string), "data-start": f.value as string, id: `f-${f.name}` };
        if (f.type === "checkbox")
          return (
            <label key={f.name} className="check">
              <input type="checkbox" name={f.name} defaultChecked={Boolean(f.value)} />
              <span>{f.label}{f.hint && <small className="muted"> {f.hint}</small>}</span>
            </label>
          );
        return (
          <label key={f.name} className="field">
            <span>{f.label}</span>
            {f.options ? (
              <select key={`${draft[f.name]} ${f.options.map(([v]) => v)}`} {...common}>{f.options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
            ) : f.type === "textarea" ? (
              <textarea key={draft[f.name]} {...common} maxLength={f.max} rows={6} />
            ) : (
              <input key={draft[f.name]} {...common} type={f.type ?? "text"} step={f.step} {...(f.type === "number" ? { max: f.max } : { maxLength: f.max })} autoComplete="off" />
            )}
            {f.hint && <small className="muted">{f.hint}</small>}
          </label>
        );
      })}
      <Btn type="submit" tone="primary" disabled={busy}>{submit}</Btn>
    </form>
  );
}
