"use client";
import type { ReactNode } from "react";
import Link from "@/components/link";
import type { Row } from "@/lib/api";
import type { Writing } from "@/lib/live";
import { Text } from "./text";
import { Btn } from "./ui";

/** Where one writes. Enter sends. */
export function Composer({ text, onText, busy, send, placeholder, disabled }: { text: string; onText: (t: string) => void; busy: boolean; send: () => unknown; placeholder?: string; disabled?: boolean }) {
  return (
    <div className="composer" data-draft="message">
      <textarea
        name="message"
        aria-label="Message"
        value={text}
        rows={2}
        disabled={disabled}
        style={{ minHeight: 44 }}
        placeholder={placeholder ?? "Message (Enter to send, Shift+Enter for a new line)"}
        onChange={(e) => onText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            if (!busy) void send();
          }
        }}
      />
      <Btn tone="primary" disabled={busy || disabled} onClick={send}>Send</Btn>
    </div>
  );
}

/** Answers that are being written now. Each is replaced by the real one when it is complete. */
export const BeingWritten = ({ of, who }: { of: Writing[]; who?: (w: Writing) => ReactNode }) => (
  <>
    {of.map((w) => (
      <div key={w.s} className="msg writing" aria-busy="true">
        <div className="who">{w.agent}{who?.(w)} · writing<span className="coming" /></div>
        <Text>{w.x}</Text>
      </div>
    ))}
  </>
);

/** The agents that were given a part of this and are still at it. */
export const team = (w: Row) => (w.helpers?.length ? ` (${w.helpers.map((h: Row) => `${h.agent} ${h.status === "waiting" ? "waits" : "works"}`).join(", ")})` : "");

/** The pages that an answer names. The program looked up that the agent read them; the AI is not asked. */
export function From({ of }: { of?: Row | null }) {
  if (!of) return null;
  const named: Row[] = of.named ?? [], unread: Row[] = of.unread ?? [];
  return (
    <div className="from">
      {of.unopened && <p className="warning">It did not open {of.unopened.join(" and ")}. Nothing here was read from there.</p>}
      {named.length > 0 && <p>From {named.map((s: Row, i: number) => <span key={i}>{i > 0 && ", "}{s.id ? <Link href={`/documents/${s.id}?page=${s.page}`}>{s.title}, page {s.page}</Link> : `${s.title}, page ${s.page}`}</span>)}</p>}
      {unread.length > 0 && <p className="warning">It also names {unread.map((s: Row) => `${s.title}, page ${s.page}`).join(" and ")}, which it did not read. Do not rely on that part.</p>}
      {of.named && !named.length && !unread.length && <p className="muted">It looked in the documents and names no page. Ask it where this is written.</p>}
    </div>
  );
}
