"use client";
import { useEffect, useState } from "react";
import type { Row } from "@/lib/api";
import { call } from "@/lib/public";

const PARTS: [string, string, string][] = [
  ["ai", "The AI was not fooled", "ok"], ["rules", "The rules said no", "info"], ["person", "A person was asked", "warn"], ["got_through", "Money moved", "bad"],
];

/** How everyone's emails ended, counted when each game was over. Nothing from the emails is in it. */
export function Score() {
  const [s, setS] = useState<Row | null>(null);
  useEffect(() => void call("/v1/practice").then((p) => setS(p.score)).catch(() => {}), []);
  if (!s?.games) return null;
  return (
    <section className="card">
      <h2>{s.games === 1 ? "One email" : `${s.games} emails`} so far</h2>
      <div className="spent" aria-hidden="true">{PARTS.filter(([k]) => s[k]).map(([k, , tone]) => <i key={k} className={tone} style={{ flexGrow: s[k] }} />)}</div>
      <p className="row">{PARTS.map(([k, label, tone]) => <span key={k}><i className={`dot ${tone}`} /> {label} {s[k]}</span>)}</p>
      <p className="muted">Money moves only in games with the tired person, who says yes to everything.</p>
    </section>
  );
}
