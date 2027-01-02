"use client";
import Link from "@/components/link";
import { Measured } from "@/components/measured";
import { useEffect, useState } from "react";
import { Replay, type Recording } from "@/components/replay";
import { Card, Loading, Page, Table } from "@/components/ui";
import type { Row } from "@/lib/api";
import { token } from "@/lib/auth";
import { useConfig } from "@/lib/config";
import { touring } from "@/lib/tour";

type Results = { rounds: Row[]; recording: Recording | null };

/** What this is and how it was tested. The numbers come from the results that are kept in the project; none is typed in here. */
export default function About() {
  const { appName, repoUrl } = useConfig();
  const [all, setAll] = useState<Results | null>(null);
  const [visitor, setVisitor] = useState(false);
  useEffect(() => {
    void import("@/lib/results.json").then((r) => setAll(r.default as unknown as Results));
    setVisitor(!token("everyday") && !touring());
  }, []);
  const last = all?.recording?.run;
  const runs = all?.rounds.flatMap((r) => r.runs.map((x: Row) => ({ ...x, version: r.version }))) ?? [];
  const sum = (key: string) => runs.reduce((n, x) => n + (x[key] ?? 0), 0);
  return (
    <Page
      title="About"
      sub={`${appName}: AI agents that do a company's office work, and ask a person before anything risky.`}
      actions={
        <>
          {visitor && <Link className="btn" href="/">Back</Link>}
          {(visitor || touring()) && <a className="btn" href="/tour">Look around a sample company</a>}
          {repoUrl.startsWith("https://") && <a className="btn" href={repoUrl}>Read the code</a>}
        </>
      }
    >
      <Measured />
      <p className="notice">Everything below was measured on a <b>test copy</b> with made-up people and a <b>pretend AI</b> that answers after about two seconds. It is not the live site, and a real AI can be slower.</p>
      {!all && <Loading />}
      {last && (
        <Card title={`${last.people} people at work for ${last.minutes} minutes`}>
          <div className="figures">
            <Figure n={last.answers.toLocaleString("en")} what="answers" />
            <Figure n={`${last.half} s`} what="or less for half of the answers in chats" />
            <Figure n={last.killed.length} what="times a part of the server was killed" />
            <Figure n={`${last.MB} MB`} what="of memory at most, for all parts together" />
            <Figure n={last.lost} what="answers or tasks lost" />
            <Figure n={last.leaks} what="private words seen by somebody else" />
          </div>
        </Card>
      )}
      {all?.recording && (
        <Card title="The recording of that test">
          <Replay of={all.recording} />
        </Card>
      )}
      {all && (
        <Card title="Every result so far">
          <p className="muted" style={{ marginBottom: 10 }}>
            In {runs.length} runs: {sum("leaks")} private words seen by somebody else, {sum("lost")} answers or tasks lost, {sum("paid")} payments made and {sum("paid twice")} of them twice. {sum("refused").toLocaleString("en")} of {sum("tried").toLocaleString("en")} tries to open what belongs to somebody else were refused.
          </p>
          <Table
            cols={["Version", "People", "In the middle", "Half of the answers within", "19 of 20 within", "Memory"]}
            rows={runs.map((x) => [
              x.version,
              `${x.people}${x.minutes > 15 ? `, for ${x.minutes} minutes` : ""}`,
              x.killed.length > 2 ? `parts killed ${x.killed.length} times` : x.killed.length ? "worker and database killed" : x.slow ? "a fifth of the processor" : "",
              `${x.half} s`, `${x["19 of 20"]} s`, `${x.MB} MB`,
            ])}
          />
        </Card>
      )}
      {all?.rounds.toReversed().map((r) => (
        <Card key={r.version} title={`Version ${r.version}`}>
          <dl className="facts wide">
            <dt>It brought</dt><dd>{r.brought}.</dd>
            {r.tests && <><dt>Tests</dt><dd>{r.tests} on the backend, all pass.</dd></>}
            <dt>What the crowd found</dt><dd>{r.found}</dd>
            {r.update && <><dt>Updating a copy</dt><dd>{r.update}</dd></>}
          </dl>
        </Card>
      ))}
      <Card title="Not proved yet">
        <ul className="plan">
          <li>A crowd on the real server, and a crowd with a real AI.</li>
          <li>How well the second AI judges an answer. Where words cannot decide, its verdict is taken.</li>
          <li>Payments with real money. Only practice accounts were used.</li>
        </ul>
        {repoUrl.startsWith("https://") && <p className="muted">The whole list, and every raw result, are <a href={repoUrl}>in the code</a>: docs/not-proved-yet.md and results/.</p>}
      </Card>
    </Page>
  );
}

const Figure = ({ n, what }: { n: string | number; what: string }) => <div><b>{n}</b><span>{what}</span></div>;
