"use client";
import Link from "@/components/link";
import { use } from "react";
import { plain, Rules, Tries } from "@/components/checks";
import { Badge, Btn, Card, Err, Loading, Page } from "@/components/ui";
import { api, useAction, useGet, when, type Row } from "@/lib/api";
import { ask } from "@/lib/ask";

export default function CheckRun({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const one = useGet<Row>(`/v1/checks/runs/${id}`, 4000);
  const { busy, error, run } = useAction();
  const r = one.data;
  const act = (path: string) => run(async () => { await api("POST", path); await one.reload(); });
  if (!r) return <Page title="Answers"><Err error={one.error} />{!one.error && <Loading />}</Page>;
  return (
    <Page
      title={`${r.agent}: ${r.passed} of ${r.checks} right`}
      sub={`${r.draft_id ? `A change of version ${r.agent_version}` : `Version ${r.agent_version}`}, ${when(r.created_at)}. A wrong answer is asked again, and then more than half of the answers have to be right.`}
      actions={
        <>
          <Badge>{r.state}</Badge>
          <Link className="btn" href={`/checks/${r.agent_id}`}>All its checks</Link>
          {r.state === "running" && <Btn disabled={busy} onClick={() => act(`/v1/checks/runs/${id}/stop`)}>Stop</Btn>}
        </>
      }
    >
      <Err error={error ?? one.error} />
      {r.results.map((x: Row) => (
        <Card key={x.id} title={x.question} right={<Badge>{x.state}</Badge>}>
          <Rules of={x} />
          {x.reason && x.state !== "passed" && <p className={x.state === "failed" ? "error" : "muted"}>{plain(x.reason)}</p>}
          {x.judged_by && <p className="muted">{x.judged_by} read it and said that it is right.</p>}
          <Tries of={x.tries} />
          {x.state === "failed" && x.tries.length > 0 && (
            <Btn disabled={busy} onClick={async () => (await ask({ title: "Is the last answer right after all?", text: "The AI that compares can be wrong. With your yes this check counts as passed this time, and your name stands beside it.", yes: "It is right" })) && act(`/v1/checks/results/${x.id}/right`)}>This answer is right</Btn>
          )}
        </Card>
      ))}
    </Page>
  );
}
