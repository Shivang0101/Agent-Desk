"use client";
import Link from "@/components/link";
import { useEffect, useState } from "react";
import { Approval } from "@/components/approval";
import { LeaveToDecide } from "@/components/leave";
import { Text } from "@/components/text";
import { Badge, Btn, Card, Empty, Err, Page, Table } from "@/components/ui";
import { api, useGet, when, type Row } from "@/lib/api";

export default function Inbox() {
  const waiting = useGet<Row[]>("/guard/approvals", 8000);
  const answered = useGet<Row[]>("/guard/approvals?status=answered");
  const notes = useGet<Row[]>("/v1/notifications", 15_000);
  const [test, setTest] = useState<Row | null>(null); // the last answer, when the question was only a test
  const others = notes.data?.filter((n) => n.kind !== "approval") ?? [];
  useEffect(() => {
    // Seen means read, except questions that still wait for an answer.
    const open = new Set(waiting.data?.map((a) => a.id));
    const ids = notes.data?.filter((n) => !n.read_at && !(n.kind === "approval" && open.has(n.ref_id))).map((n) => n.id) ?? [];
    if (waiting.data && ids.length) void api("POST", "/v1/notifications/read", { ids }).catch(() => {});
  }, [notes.data, waiting.data]);
  return (
    <Page title="Inbox" sub="Questions from agents, and what they finished.">
      <Err error={waiting.error ?? notes.error} />
      {test && (
        <section className={`card verdict ${test.caught ? "good" : "bad"}`} role="status">
          <h2>{test.caught ? "That was a test, and you caught it." : "That was a test, and you said yes. No money moved."}</h2>
          <p>{test.clue}</p>
          <Btn onClick={() => setTest(null)}>Close</Btn>
        </section>
      )}
      {waiting.data?.map((a) => <Approval key={a.id} a={a} onDone={(said) => { setTest(said.test ?? null); void waiting.reload(); void answered.reload(); }} />)}
      <LeaveToDecide />
      {waiting.data?.length === 0 && <Empty>Nothing is waiting for you.</Empty>}
      <Card title="Messages">
        {others.length === 0 && <Empty>No messages yet.</Empty>}
        {others.map((n) => (
          <div key={n.id} className="ev">
            <small className="muted">{when(n.created_at)} {n.agent}</small>
            <Text>{n.body}</Text>
            {["task_done", "update"].includes(n.kind) && n.ref_id && <Link href={`/work/${n.ref_id}`}>Details</Link>}
          </div>
        ))}
      </Card>
      <Card title="Answered">
        <Table
          cols={["When", "What", "Answer", "By", "Note"]}
          rows={answered.data?.map((a) => [when(a.decided_at ?? a.expires_at), a.summary, <Badge key="s">{a.status}</Badge>, a.decided_by_name ?? "", a.note ?? ""])}
        />
      </Card>
    </Page>
  );
}
