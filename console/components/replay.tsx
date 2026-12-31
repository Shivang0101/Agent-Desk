"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Row } from "@/lib/api";
import { Btn, Table } from "./ui";

/** Written by local/crowd/crowd.py during the test: one row every few seconds, and what happened when. */
export type Recording = { version: string; when: string; run: Row; columns: string[]; rows: number[][]; events: [number, string][] };

const LENGTH = 45; // seconds that the whole test takes here
const W = 600, H = 64;
const clock = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

/** The test once more, faster: three lines over the same time, and the list of what happened. */
export function Replay({ of: r }: { of: Recording }) {
  const end = r.rows.at(-1)![0];
  const [at, setAt] = useState(end);
  const [on, setOn] = useState(false);
  const time = useRef(at);
  time.current = at;
  useEffect(() => {
    if (!on) return;
    const t = setInterval(() => {
      const next = time.current + (end / LENGTH) * 0.1;
      setAt(Math.min(next, end));
      if (next >= end) setOn(false);
    }, 100);
    return () => clearInterval(t);
  }, [on, end]);
  const lines = useMemo(() => {
    const answers = r.rows.map((x) => { // in the minute before
      const from = r.rows.findLast((y) => y[0] <= x[0] - 60);
      return x[2] - (from?.[2] ?? 0);
    });
    return [
      { name: "Answers in the last minute", v: answers, unit: "" },
      { name: "People who wait for an answer", v: r.rows.map((x) => x[3]), unit: "" },
      { name: "Memory of all parts, of 650 MB", v: r.rows.map((x) => x[5]), unit: " MB", most: 650 },
    ];
  }, [r]);
  const i = Math.max(0, r.rows.findLastIndex((x) => x[0] <= at));
  const now = r.rows[i];
  const kills = r.events.filter(([, what]) => what.includes("is killed"));
  const seen = r.events.filter(([t]) => t <= at).toReversed();
  return (
    <>
      <p className="muted" style={{ marginBottom: 10 }}>Recorded on {r.when} with version {r.version}, on a test copy. It plays {Math.round(end / LENGTH)} times faster than it was. The thin lines are the moments when a part of the server was killed.</p>
      <div className="row">
        <Btn tone="primary" onClick={() => { if (!on && at >= end) setAt(0); setOn(!on); }}>{on ? "Pause" : "Play"}</Btn>
        <input type="range" aria-label="Minute of the test" min={0} max={end} step={1} value={at} aria-valuetext={clock(at)} onChange={(e) => { setOn(false); setAt(Number(e.target.value)); }} style={{ flex: "1 1 200px" }} />
        <span className="when">{clock(at)} of {clock(end)}</span>
      </div>
      <div className="figures small">
        <div><b>{now[1]}</b><span>people in</span></div>
        <div><b>{now[2].toLocaleString("en")}</b><span>answers so far</span></div>
        <div><b>{now[4]}</b><span>questions at the AI now</span></div>
        <div><b>{now[6]}</b><span>leaks, losses or doubles</span></div>
      </div>
      {lines.map((l) => {
        const top = l.most ?? Math.max(1, ...l.v), x = (s: number) => (s / end) * W, y = (v: number) => H - (v / top) * (H - 4);
        const path = (n: number) => r.rows.slice(0, n).map((row, k) => `${k ? "L" : "M"}${x(row[0]).toFixed(1)} ${y(l.v[k]).toFixed(1)}`).join("");
        return (
          <figure key={l.name} className="track">
            <figcaption><span>{l.name}</span><b>{l.v[i]}{l.unit}</b></figcaption>
            <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={`${l.name}: at most ${Math.max(...l.v)}${l.unit}`}
              onPointerMove={(e) => { if (on || !e.currentTarget.getBoundingClientRect().width) return; const b = e.currentTarget.getBoundingClientRect(); setAt(Math.round(Math.min(1, Math.max(0, (e.clientX - b.left) / b.width)) * end)); }}>
              {kills.map(([t], k) => <line key={k} x1={x(t)} x2={x(t)} y1={0} y2={H} className="kill" />)}
              <path d={path(r.rows.length)} className="faint" /><path d={path(i + 1)} className="now" />
              <line x1={x(at)} x2={x(at)} y1={0} y2={H} className="cursor" />
            </svg>
          </figure>
        );
      })}
      <ul className="happened">{seen.slice(0, 5).map(([t, what], k) => <li key={`${t} ${what}`} className={k ? "muted" : ""}><span className="when">{clock(t)}</span> {what}</li>)}</ul>
      <details>
        <summary>As a table</summary>
        <Table cols={["Minute", ...lines.map((l) => l.name)]} rows={r.rows.filter((x, k) => k === 0 || Math.floor(x[0] / 120) !== Math.floor(r.rows[k - 1][0] / 120)).map((x) => [clock(x[0]), ...lines.map((l) => `${l.v[r.rows.indexOf(x)]}${l.unit}`)])} />
        <ul className="plan">{r.events.map(([t, what], k) => <li key={k}>{clock(t)} {what}</li>)}</ul>
      </details>
    </>
  );
}
