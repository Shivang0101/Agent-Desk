"use client";
import { useEffect, useRef, useState } from "react";
import { workspace } from "./api";
import { token } from "./auth";
import { touring } from "./tour";

/** An answer that is being written: whose work it is, by which agent, for whom, and the text so far. */
export type Writing = { s: string; agent: string; for: string; x: string };

/** Listen at an address for what is new. `look` is called when something changed there. `on` says whether the line is open: a
 * page that is not connected looks by itself, so nothing depends on this. A hidden page closes its line. */
export function useLive(path: string | null, look: () => Promise<unknown> | void): { on: boolean; writing: Writing[] } {
  const [on, setOn] = useState(false);
  const [writing, setWriting] = useState<Writing[]>([]);
  const again = useRef(look);
  again.current = look;
  useEffect(() => {
    if (!path || touring()) return;
    let over = false, line: AbortController | null = null, timer = 0, waits = 2000, pending = false;
    const ended = new Set<string>();
    const soon = (said?: string) => { // many things at once are one look
      if (said) ended.add(said);
      if (pending) return;
      pending = true;
      setTimeout(async () => {
        pending = false;
        if (over) return;
        const done = [...ended];
        ended.clear();
        await again.current();
        if (done.length) setWriting((all) => all.filter((w) => !done.includes(w.s))); // the whole answer is on the page now
      }, 200);
    };
    const heard = (e: Record<string, string>) => {
      if (e.t !== "text") return soon(e.said);
      setWriting((all) => {
        const rest = all.filter((w) => w.s !== e.s);
        return e.x ? [...rest, e as unknown as Writing] : rest;
      });
    };
    const listen = async () => {
      const t = token("everyday");
      if (over || line || !t || document.visibilityState === "hidden") return;
      const mine = (line = new AbortController());
      let wait = waits;
      try {
        const headers: Record<string, string> = { authorization: `Bearer ${t}`, accept: "text/event-stream" };
        if (workspace.get()) headers["x-workspace"] = workspace.get();
        const res = await fetch(path, { headers, signal: mine.signal });
        if (!res.ok || !res.body) {
          wait = 30_000; // full, not allowed, or an older server
        } else {
          setOn(true);
          waits = wait = 2000;
          const reader = res.body.getReader(), words = new TextDecoder();
          let text = "";
          for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            text += words.decode(value, { stream: true });
            const parts = text.split("\n\n");
            text = parts.pop()!;
            for (const p of parts) if (p.startsWith("data: ")) heard(JSON.parse(p.slice(6)));
          }
          wait = 300; // it ends every few minutes on purpose
        }
      } catch {
        waits = Math.min(waits * 2, 30_000);
      }
      if (line === mine) line = null;
      if (over) return;
      setOn(false);
      setWriting([]);
      clearTimeout(timer);
      timer = window.setTimeout(listen, wait);
    };
    const seen = () => {
      if (document.visibilityState === "hidden") line?.abort();
      else { clearTimeout(timer); void listen(); }
    };
    void listen();
    document.addEventListener("visibilitychange", seen);
    return () => {
      over = true;
      clearTimeout(timer);
      line?.abort();
      document.removeEventListener("visibilitychange", seen);
      setOn(false);
      setWriting([]);
    };
  }, [path]);
  return { on, writing };
}
