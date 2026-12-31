"use client";
import Link from "@/components/link";
import { useRouter } from "next/navigation";
import { Plan, StepForm } from "@/components/steps";
import { Badge, Btn, Card, Err, Page, Table } from "@/components/ui";
import { api, useAction, useGet, when, type Row } from "@/lib/api";
import { useKept } from "@/lib/draft";

export default function Jobs() {
  const jobs = useGet<Row>("/v1/jobs", 10_000);
  const me = useGet<Row>("/v1/me");
  const [adding, setAdding] = useKept("adding", false);
  const role = me.data?.member.role;
  return (
    <Page title="Jobs" sub="Work with several steps that can take days. Each step is done by a person or an agent and begins by itself when its time comes. You see the jobs that you started, have a step in, or share a room with." actions={role && role !== "viewer" ? <Btn tone="primary" onClick={() => setAdding(!adding)}>New job</Btn> : undefined}>
      <Err error={jobs.error} />
      {adding && <NewJob close={() => setAdding(false)} />}
      <Card>
        <Table
          cols={["Job", "How far", "Now with", "Owner", "Last change"]}
          empty="No jobs yet. Ask Front Desk for something that takes several steps, such as an onboarding, or plan one yourself."
          rows={jobs.data?.jobs.map((j: Row) => [
            <span key="t"><Link href={`/jobs/${j.id}`}>{j.title}</Link>{j.room && <small className="muted"> in {j.room}</small>}</span>,
            <span key="s"><Badge>{j.state}</Badge> {j.over} of {j.steps} {j.failed > 0 && j.state !== "done" && <Badge tone="bad">needs you</Badge>}</span>,
            j.state === "running" ? j.now_with ?? "waits for its day" : "",
            j.owner_id === me.data?.member.id ? "me" : j.owner,
            when(j.updated_at),
          ])}
        />
      </Card>
    </Page>
  );
}

/** Plan one by hand: the steps are put together here, and the job begins when all of them are there. */
function NewJob({ close }: { close: () => void }) {
  const [title, setTitle] = useKept("job.title", "");
  const [goal, setGoal] = useKept("job.goal", "");
  const [steps, setSteps] = useKept<Row[]>("job.steps", []);
  const { busy, error, run } = useAction();
  const router = useRouter();
  return (
    <Card title="New job" right={<Btn onClick={close}>Close</Btn>}>
      <label className="field"><span>Title</span><input name="job-title" value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} /></label>
      <label className="field"><span>What is true when it is done</span><textarea name="job-goal" value={goal} maxLength={4000} onChange={(e) => setGoal(e.target.value)} /></label>
      {steps.length > 0 && <Plan steps={steps} />}
      {steps.length > 0 && (
        <div className="row" style={{ marginBottom: 14 }}>
          <Btn tone="primary" disabled={busy || !title.trim()} onClick={() => run(async () => { const j = await api("POST", "/v1/jobs", { title, goal, steps }); close(); router.push(`/jobs/${j.id}`); })}>Start the job</Btn>
          <Btn disabled={busy} onClick={() => setSteps(steps.slice(0, -1))}>Take the last step away</Btn>
        </div>
      )}
      <Err error={error} />
      <h3>Step {steps.length + 1}</h3>
      <StepForm key={steps.length} before={steps.length} submit="Add this step" busy={busy} onSave={async (s) => setSteps([...steps, s])} />
    </Card>
  );
}
