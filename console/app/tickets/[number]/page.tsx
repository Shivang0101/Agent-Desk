"use client";
import Link from "@/components/link";
import { useRouter } from "next/navigation";
import { use, useState } from "react";
import { Badge, Btn, Card, Err, Loading, Page } from "@/components/ui";
import { api, useAction, useGet, when, type Row } from "@/lib/api";
import { leaveDraft } from "@/lib/draft";

const WHO: Record<string, string> = { reply: "Our answer", note: "Note for colleagues" };

export default function Ticket({ params }: { params: Promise<{ number: string }> }) {
  const { number } = use(params);
  const router = useRouter();
  const one = useGet<Row>(`/v1/tickets/${number}`, 8000);
  const people = useGet<Row[]>("/v1/members");
  const agents = useGet<Row[]>("/v1/agents");
  const me = useGet<Row>("/v1/me");
  const [kind, setKind] = useState("reply");
  const [text, setText] = useState("");
  const { busy, error, run } = useAction();
  const t = one.data;
  if (!t) return <Page title="Ticket"><Err error={one.error} />{!one.error && <Loading />}</Page>;
  const writes = me.data && me.data.member.role !== "viewer";
  const change = (v: Row) => run(async () => { await api("PATCH", `/v1/tickets/${number}`, v); await one.reload(); });
  const support = agents.data?.find((a) => a.name === "Support" && a.status === "active");
  const hand = () => { leaveDraft(`/chat/${support!.id}`, "message", { message: `Read ticket ${number} and write the answer.` }); router.push(`/chat/${support!.id}?thread=new`); };
  return (
    <Page title={`${t.number}: ${t.subject}`} sub={`Opened ${when(t.created_at)}`} actions={
      <>
        <Badge tone={t.status === "open" ? "warn" : t.status === "solved" ? "ok" : "info"}>{t.status}</Badge>
        {support && writes && <Btn tone="primary" onClick={hand}>Let Support answer</Btn>}
        {writes && <Btn disabled={busy} onClick={() => change({ status: t.status === "solved" ? "open" : "solved" })}>{t.status === "solved" ? "Open again" : "Solved"}</Btn>}
      </>
    }>
      <Err error={error} />
      <Card>
        <dl className="facts wide">
          <dt>Customer</dt><dd><Link href={`/customers/${t.customer_id}`}>{t.customer}</Link>{t.customer_email && `, ${t.customer_email}`}</dd>
          <dt>Who has it</dt><dd>{writes ? <select aria-label="Who has it" value={t.assignee_id ?? ""} disabled={busy} onChange={(e) => change({ assignee_id: e.target.value || null })}><option value="">Nobody yet</option>{people.data?.map((m) => <option key={m.id} value={m.id}>{m.display_name}</option>)}</select> : t.assignee ?? "nobody"}</dd>
          <dt>Priority</dt><dd>{writes ? <select aria-label="Priority" value={t.priority} disabled={busy} onChange={(e) => change({ priority: e.target.value })}>{["low", "normal", "high"].map((p) => <option key={p}>{p}</option>)}</select> : t.priority}</dd>
          {t.request_id && <><dt>Payment</dt><dd><Link href="/payments">tied to this ticket</Link></dd></>}
          {t.discounts.length > 0 && <><dt>Discount</dt><dd>{t.discounts.map((d: Row) => `${d.percent}% for ${d.what}, until ${d.until}`).join("; ")}</dd></>}
        </dl>
      </Card>
      <Card title="What was said">
        {t.messages.map((m: Row) => m.kind === "change" ? (
          <p key={m.id} className="muted">{when(m.created_at)}: {m.by_agent ? `${m.by_agent} for ${m.person ?? "somebody who left"}` : m.person ?? "Somebody who left"} {m.text}</p>
        ) : (
          <div key={m.id} className={`msg ${m.kind === "reply" ? "me" : ""} ${m.kind === "note" ? "aside" : ""}`} style={{ marginBottom: 10 }}>
            <div className="who">{WHO[m.kind] ?? t.customer}, {when(m.created_at)}{m.kind !== "customer" && (m.by_agent ? `. Written by ${m.by_agent}${m.approved ? `, approved by ${m.person ?? "somebody who left"}` : ` for ${m.person ?? "somebody who left"}`}` : m.person ? `. ${m.person}` : "")}</div>
            {m.text}
            {m.kind === "reply" && (
              <div className="row" style={{ marginTop: 8 }}>
                {m.sent_at ? <small>Sent {when(m.sent_at)}</small> : writes && <>
                  {t.customer_email && <a className="btn" href={`mailto:${encodeURIComponent(t.customer_email)}?subject=${encodeURIComponent(`Re: ${t.subject}`)}&body=${encodeURIComponent(m.text)}`}>Open in my mail</a>}
                  <Btn onClick={() => void navigator.clipboard.writeText(m.text)}>Copy</Btn>
                  <Btn disabled={busy} onClick={() => run(async () => { await api("POST", `/v1/tickets/${number}/messages/${m.id}/sent`); await one.reload(); })}>I sent it</Btn>
                </>}
              </div>
            )}
          </div>
        ))}
        {writes && (
          <>
            <div className="tabs" style={{ marginTop: 14 }}>
              {[["reply", "Our answer"], ["customer", "The customer wrote again"], ["note", "Note for colleagues"]].map(([v, l]) => <button key={v} className={`tab ${kind === v ? "on" : ""}`} onClick={() => setKind(v)}>{l}</button>)}
            </div>
            <textarea aria-label="Text" value={text} maxLength={10_000} onChange={(e) => setText(e.target.value)} />
            <div className="row" style={{ marginTop: 8 }}>
              <Btn tone="primary" disabled={busy || !text.trim()} onClick={() => run(async () => { await api("POST", `/v1/tickets/${number}/messages`, { kind, text }); setText(""); await one.reload(); })}>Save</Btn>
              {kind === "reply" && <small className="muted">Agent Desk has no mailbox. It keeps the answer; you send it from your own mail.</small>}
            </div>
          </>
        )}
      </Card>
    </Page>
  );
}
