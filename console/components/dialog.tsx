"use client";
import { useEffect, useRef, useState } from "react";
import type { Asked } from "@/lib/ask";
import { Btn } from "./ui";

/** Shows what lib/ask.ts asks. Closing it in any way is a no. */
export function Dialog() {
  const [q, setQ] = useState<Asked | null>(null);
  const box = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const show = (e: Event) => setQ((open) => { open?.answer(false); return (e as CustomEvent<Asked>).detail; });
    addEventListener("ask", show);
    return () => removeEventListener("ask", show);
  }, []);
  useEffect(() => { if (q && !box.current?.open) box.current?.showModal(); }, [q]);
  if (!q) return null;
  const say = (yes: boolean) => { q.answer(yes); setQ(null); };
  return (
    <dialog ref={box} className="card" aria-labelledby="question" onCancel={(e) => { e.preventDefault(); say(false); }}>
      <h2 id="question">{q.title}</h2>
      {q.text && <p>{q.text}</p>}
      <div className="row">
        <Btn tone={q.danger ? "danger" : "primary"} onClick={() => say(true)}>{q.yes}</Btn>
        <Btn onClick={() => say(false)}>{q.no ?? "Not now"}</Btn>
      </div>
    </dialog>
  );
}
