"use client";
import { Fragment, useEffect, useState } from "react";
import Link from "@/components/link";
import { Architecture } from "@/components/architecture";
import { Card, Loading, Page } from "@/components/ui";
import { token } from "@/lib/auth";
import { useConfig } from "@/lib/config";
import { touring } from "@/lib/tour";

type Entry = { title: string; text: string[] };
type Part = { title: string; text: string[]; entries: Entry[] };

/** Why it is built this way, and what broke. The words are those of docs/decisions.md in the repository. */
export default function Decisions() {
  const { repoUrl } = useConfig();
  const [parts, setParts] = useState<Part[] | null>(null);
  const [visitor, setVisitor] = useState(false);
  useEffect(() => {
    void import("@/lib/decisions.json").then((d) => setParts(d.default.parts));
    setVisitor(!token("everyday") && !touring());
  }, []);
  return (
    <Page
      title="Decisions"
      sub="Each main choice: the reason, what else was possible, and what it costs."
      actions={
        <>
          {visitor && <Link className="btn" href="/">Back</Link>}
          {repoUrl.startsWith("https://") && <a className="btn" href={repoUrl}>Read the code</a>}
        </>
      }
    >
      <Card title="The parts"><Architecture /></Card>
      {!parts && <Loading />}
      {parts?.map((part, i) => (
        <Card key={part.title} title={part.title}>
          {part.text.map((p) => <p key={p}><Words of={p} /></p>)}
          {part.entries.map((e) => i === 0 ? (
            <Fragment key={e.title}>
              <h3>{e.title}</h3>
              {e.text.map((p) => <p key={p}><Words of={p} /></p>)}
            </Fragment>
          ) : (
            <details key={e.title} className="choice">
              <summary>{e.title}</summary>
              {e.text.map((p) => <p key={p}><Words of={p} /></p>)}
            </details>
          ))}
        </Card>
      ))}
    </Page>
  );
}

/** `code` and *stress*, as they are written in the file. */
function Words({ of }: { of: string }) {
  return (
    <>
      {of.split(/(`[^`]+`|\*[^*]+\*)/).map((s, i) =>
        s.startsWith("`") ? <code key={i}>{s.slice(1, -1)}</code> : s.startsWith("*") && s.length > 2 ? <em key={i}>{s.slice(1, -1)}</em> : <Fragment key={i}>{s}</Fragment>,
      )}
    </>
  );
}
