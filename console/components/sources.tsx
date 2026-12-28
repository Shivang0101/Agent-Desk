import { when, type Row } from "@/lib/api";
import { Badge } from "./ui";

const LEVELS: Record<string, [string, string]> = {
  ok: ["from us", "ok"], outside: ["outside text only", "warn"], unknown: ["not traced", "warn"], danger: ["check this first", "bad"],
};

/** Where each detail of a payment was read. The guard works this out from its records; the AI is not asked. */
export function Sources({ of }: { of?: Row[] | null }) {
  if (!of?.length) return null;
  return (
    <div className="sources">
      <h3>Where did this come from?</h3>
      {of.map((s) => (
        <div key={s.name} className="source">
          <span className="muted">{s.name}</span>
          <div>
            <b>{s.value}</b> <Badge tone={LEVELS[s.level][1]}>{LEVELS[s.level][0]}</Badge>
            {s.note && <p className={s.level === "danger" ? "error" : "muted"}>{s.note}</p>}
            {s.found.map((f: Row, i: number) => <small key={i} className="muted place">{f.kind === "outside" ? "outside: " : ""}{f.name}, {when(f.at)}</small>)}
          </div>
        </div>
      ))}
      <small className="muted">These are places where the same words or number were read. They do not prove why the AI chose them.</small>
    </div>
  );
}
