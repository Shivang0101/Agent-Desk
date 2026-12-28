"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Text } from "@/components/text";
import { Badge, Btn, Card, Err, Page } from "@/components/ui";
import { api, useAction, useGet, type Row } from "@/lib/api";
import { leaveDraft } from "@/lib/draft";
import { reach, sentence, TOOLS } from "@/lib/tools";

/** Agents that are ready to work, each with the smallest set of permissions that its job needs. */
export default function Gallery() {
  const router = useRouter();
  const ready = useGet<Row[]>("/v1/agents/gallery");
  const me = useGet<Row>("/v1/me");
  const { busy, error, run } = useAction();
  const [team, setTeam] = useState("All");
  const [open, setOpen] = useState<string | null>(null);
  const admin = ["admin", "owner"].includes(me.data?.member.role);
  const teams = ["All", ...new Set<string>(ready.data?.map((a) => a.team))];
  const tryIt = (id: string, ask: string) => {
    leaveDraft(`/chat/${id}`, "message", { message: ask });
    router.push(`/chat/${id}?thread=new`);
  };
  return (
    <Page title="Ready agents" sub="Add one with a press. Each comes with only the permissions its job needs. You can change everything afterwards.">
      <Err error={ready.error ?? error} />
      <div className="row" style={{ marginBottom: 14 }}>
        {teams.map((t) => <Btn key={t} tone={t === team ? "primary" : undefined} aria-pressed={t === team} onClick={() => setTeam(t)}>{t}</Btn>)}
      </div>
      <div className="grid wide">
        {ready.data?.filter((a) => team === "All" || a.team === team).map((a) => {
          const no = Object.keys(TOOLS).filter((t) => ["web_fetch", "pay_vendor", "draft_message"].includes(t) && !a.limits.tools.includes(t));
          return (
            <Card key={a.name} title={a.name} right={<Badge>{a.team}</Badge>}>
              <p>{a.does}</p>
              <dl className="facts">
                <dt>Can</dt><dd>{sentence(a.limits.tools)}</dd>
                {no.length > 0 && <><dt>Cannot</dt><dd>{sentence(no)}</dd></>}
                <dt>Web</dt><dd>{a.limits.tools.includes("web_fetch") ? reach(a.limits.sites) : "none"}</dd>
                <dt>AI money</dt><dd>up to ${a.limits.ai_usd_a_day.toFixed(2)} a day{a.limits.steps && `, ${a.limits.steps} steps a run`}</dd>
                {a.runs && <><dt>Schedule</dt><dd>{a.runs}, switched off until you turn it on</dd></>}
              </dl>
              {open === a.name && <Text>{a.instructions}</Text>}
              <div className="row" style={{ marginTop: 10 }}>
                {a.here
                  ? <Btn tone="primary" onClick={() => tryIt(a.here, a.ask)}>Try it</Btn>
                  : <Btn tone="primary" disabled={busy || !admin} title={admin ? undefined : "Only an admin can add agents for everyone"} onClick={() => run(async () => { await api("POST", `/v1/agents/gallery/${a.name}`); await ready.reload(); })}>Add</Btn>}
                <Btn aria-expanded={open === a.name} onClick={() => setOpen(open === a.name ? null : a.name)}>{open === a.name ? "Hide the instructions" : "Read its instructions"}</Btn>
                {a.here && <Link className="btn" href="/limits">Limits</Link>}
              </div>
            </Card>
          );
        })}
      </div>
    </Page>
  );
}
