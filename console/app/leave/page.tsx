"use client";
import { Badge, Btn, Card, Empty, Err, Form, Loading, Page, Table } from "@/components/ui";
import { LeaveToDecide } from "@/components/leave";
import { ask } from "@/lib/ask";
import { api, useAction, useGet, type Row } from "@/lib/api";

const TONE: Record<string, string> = { approved: "ok", waiting: "warn", refused: "bad", cancelled: "" };

export default function Leave() {
  const page = useGet<Row>("/v1/leave", 15_000);
  const { busy, error, run } = useAction();
  const p = page.data;
  const back = async (l: Row) => (l.state === "waiting" || (await ask({ title: "Take this leave back?", text: "It is approved already. Your manager is told.", yes: "Take it back" }))) && run(async () => { await api("POST", `/v1/leave/${l.id}/cancel`); await page.reload(); });
  return (
    <Page title="Leave" sub="Your manager decides, or the stand-in while they are away. Colleagues see the days and never the reason.">
      <Err error={page.error ?? error} />
      {!p && !page.error && <Loading />}
      <LeaveToDecide onDone={page.reload} />
      {p && (
        <div className="grid wide">
          <Card title={`Your days in ${p.balance.year}`}>
            <p className="kpi">{p.balance.left} left</p>
            <p className="muted">of {p.balance.days}. {p.balance.taken} approved, {p.balance.waiting} waiting. Monday to Friday count; public holidays are not taken off by themselves.</p>
          </Card>
          <Card title="Ask for leave">
            <Form key={p.mine.length} submit="Ask" busy={busy}
              onSave={(v) => run(async () => { await api("POST", "/v1/leave", { ...v, last_day: v.last_day ?? v.first_day }); await page.reload(); })}
              fields={[
                { name: "kind", label: "What for", value: "holiday", options: [["holiday", "Holiday"], ["sick", "I am ill"], ["other", "Something else"]] },
                { name: "first_day", label: "First day", type: "date" },
                { name: "last_day", label: "Last day", type: "date", optional: true, hint: "Empty for one day." },
                { name: "reason", label: "Reason", optional: true, max: 500, hint: "Only who decides reads this. You do not have to say what illness it is." },
              ]} />
          </Card>
        </div>
      )}
      <Card title="Your leave">
        <Table cols={["From", "Until", "Days", "What for", "State", "Note", ""]} empty="You have not asked for any yet."
          rows={p?.mine.map((l: Row) => [l.first_day, l.last_day, l.days, l.kind, <Badge key="s" tone={TONE[l.state]}>{l.state}</Badge>, `${l.note ?? ""}${l.decided_by ? ` (${l.decided_by})` : ""}`,
            ["waiting", "approved"].includes(l.state) && l.last_day >= p.today ? <Btn key="b" disabled={busy} onClick={() => back(l)}>Take back</Btn> : ""])} />
      </Card>
      <Card title="Who is away in the next 60 days">
        {p?.away.length === 0 ? <Empty>Nobody.</Empty> : <Table cols={["Who", "Team", "From", "Until"]} rows={p?.away.map((a: Row) => [a.name, a.team ?? "", a.first_day, a.last_day])} />}
      </Card>
    </Page>
  );
}
