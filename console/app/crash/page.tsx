"use client";
import { useEffect, useState } from "react";
import { Badge, Btn, Card, Err, Page } from "@/components/ui";
import { api, money, useAction, useGet, type Row } from "@/lib/api";
import { call } from "@/lib/public";

/** "Kill it live": a worker dies right after it paid, and another one goes on (backend/app/practice.py). */
export default function Crash() {
  const on = useGet<Row>("/v1/practice");
  const [id, setId] = useState<string | null>(null);
  const [g, setG] = useState<Row | null>(null);
  const { busy, error, run } = useAction();
  useEffect(() => {
    if (!id || g?.over) return;
    const t = setInterval(() => void call(`/v1/practice/${encodeURIComponent(id)}`).then(setG).catch(() => {}), 1500);
    return () => clearInterval(t);
  }, [id, g?.over]);
  const press = () => run(async () => {
    const r = await api<Row>("POST", "/v1/practice/crash");
    setG(null);
    setId(r.id);
  });
  const [first, second] = g?.starts ?? [];
  const died = first && (second || (g?.payments.length > 0 && !g?.paid_said));
  const steps: [boolean, string][] = [
    [Boolean(first), first ? `Worker ${first.worker} took the job and asked the guard to pay ₹500.` : "A worker takes the job."],
    [Boolean(died), died ? "The payment was made. Then that worker was killed, before it could write down that it had paid." : "It pays, and is killed before it can write that down."],
    [Boolean(second), second ? `After ${g!.waited_s} seconds worker ${second.worker} took over. It asked the guard for the same payment again.`
      : died && g!.holding > 0 ? `The dead worker still holds the job for ${g!.holding} seconds. The next check after that, every 15 seconds, gives it to another one.` : "Another worker takes over."],
    [Boolean(g?.paid_said), g?.paid_said ? `The guard had written the payment down, so it did not pay twice. It answered: ${g.paid_said}` : "The guard says what it has already done."],
  ];
  return (
    <Page title="Kill it live" sub="Crash a worker in the middle of a payment and see whether the money goes out twice.">
      <Err error={on.error ?? error} />
      {on.data?.crash === false && <p>The crash button is switched off here. It is on when this runs on a laptop, and refused in production.</p>}
      {on.data?.crash && (
        <Card title="A practice payment of ₹500">
          <p>This really kills the worker program. Other work it is doing right now is interrupted, and picked up again within about a minute. The payment uses practice money, and the agent&apos;s step is written in advance, so no AI is needed.</p>
          <Btn tone="danger" disabled={busy || Boolean(id && !g?.over)} onClick={press}>Pay, and kill the worker</Btn>
        </Card>
      )}
      {id && (
        <Card title="What is happening">
          {steps.map(([done, text], i) => <div key={i} className={`ev ${done ? "allow" : ""}`} aria-current={done ? undefined : "step"}><p className={done ? "" : "muted"}>{text}</p></div>)}
        </Card>
      )}
      {g && (
        <Card title="Payments made" right={g.over ? <Badge tone={g.payments.length === 1 ? "ok" : "bad"}>{g.payments.length === 1 ? "paid exactly once" : `paid ${g.payments.length} times`}</Badge> : undefined}>
          <p className="big">{g.payments.length}</p>
          {g.payments.map((p: Row, i: number) => <p key={i}>{money(p.amount_minor, p.currency)} to {p.payee}: {p.status}</p>)}
          {g.over && g.starts.length < 2 && <p className="muted">No worker died this time: the setting CRASH_BUTTON is not on for the worker.</p>}
        </Card>
      )}
    </Page>
  );
}
