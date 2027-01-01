"use client";
import Link from "@/components/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Text } from "@/components/text";
import { Badge, Btn, Card, Err, Loading, Page } from "@/components/ui";
import { api, useAction, useGet, type Row } from "@/lib/api";
import { leaveDraft } from "@/lib/draft";
import { cannot, reach, sentence } from "@/lib/tools";

const KEYS = ["tools", "sites", "ai_usd_a_day", "steps", "asks"];

/** Agents that are ready to work, each with the smallest set of permissions that its job needs. */
export default function Gallery() {
  const router = useRouter();
  const ready = useGet<Row[]>("/v1/agents/gallery");
  const me = useGet<Row>("/v1/me");
  const { busy, error, run } = useAction();
  const [team, setTeam] = useState("All");
  const [open, setOpen] = useState<string | null>(null);
  const admin = ["admin", "owner"].includes(me.data?.member.role);
  const missing = ready.data?.filter((a) => a.company && !a.here) ?? [];
  const teams = ["All", ...new Set<string>(ready.data?.map((a) => a.team))];
  const tryIt = (id: string, ask: string) => {
    leaveDraft(`/chat/${id}`, "message", { message: ask });
    router.push(`/chat/${id}?thread=new`);
  };
  return (
    <Page title="Ready agents" sub="Add one with a press. Each comes with only the permissions its job needs. You can change everything afterwards.">
      <Err error={ready.error ?? error} />
      {missing.length > 0 && (
        <Card title="The company team">
          <p>Eight agents that work together: Front Desk takes any request and gives the parts to Knowledge, Support, Sales, Finance, People, Engineering and Operations. People still say yes to every answer to a customer, discount, payment and refund.</p>
          <Btn tone="primary" disabled={busy || !admin} title={admin ? undefined : "Only an admin can add agents for everyone"} onClick={() => run(async () => { await api("POST", "/v1/agents/company-team"); await ready.reload(); })}>{missing.length === 8 ? "Add all eight" : `Add the missing ${missing.length}`}</Btn>
        </Card>
      )}
      <div className="row" style={{ marginBottom: 14 }}>
        {teams.map((t) => <Btn key={t} tone={t === team ? "primary" : undefined} aria-pressed={t === team} onClick={() => setTeam(t)}>{t}</Btn>)}
      </div>
      {!ready.data && !ready.error && <Loading />}
      <div className="grid wide">
        {ready.data?.filter((a) => team === "All" || a.team === team).map((a) => {
          const now: Row = a.limits_now ?? a.limits;
          const can = (t: string) => now.tools === null || now.tools.some((x: string) => x === t || x === "*");
          const no = cannot(can);
          const same = !a.here || KEYS.every((k) => String([...(now[k] === null ? ["any"] : [now[k]].flat())].sort()) === String([...(a.limits[k] == null ? ["any"] : [a.limits[k]].flat())].sort()));
          return (
            <Card key={a.name} title={a.name} right={<Badge>{a.team}</Badge>}>
              <p>{a.does}</p>
              <dl className="facts">
                <dt>Can</dt><dd>{now.tools === null ? "use every tool, except the company's documents and records" : sentence(now.tools)}</dd>
                {no && <><dt>Cannot</dt><dd>{no}</dd></>}
                {now.asks?.includes("mcp_*") && <><dt>Asks</dt><dd>before it changes anything in a connected app</dd></>}
                {can("web_fetch") && <><dt>Web</dt><dd>{reach(now.sites)}</dd></>}
                <dt>AI money</dt><dd>{now.ai_usd_a_day == null ? "shared with the others" : `up to $${now.ai_usd_a_day.toFixed(2)} a day`}{now.steps && `, ${now.steps} steps a run`}</dd>
                {a.runs && <><dt>Schedule</dt><dd>{a.runs}, switched off until you turn it on</dd></>}
              </dl>
              {!same && (
                <div className="notice">
                  <p>{now.tools === null ? `Your ${a.name} has no list of tools, so it may do more than this text says. The ready one can only ${sentence(a.limits.tools)}.` : `Your ${a.name} has other limits than the ready one.`}</p>
                  {admin && <Btn disabled={busy} onClick={() => run(async () => { await api("PUT", `/guard/agents/${a.here}/limits`, a.limits); await ready.reload(); })}>Use the ready limits</Btn>}
                </div>
              )}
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
