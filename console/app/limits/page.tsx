"use client";
import Link from "@/components/link";
import { useState } from "react";
import { useKept } from "@/lib/draft";
import { Badge, Btn, Card, Empty, Err, Loading, Page } from "@/components/ui";
import { api, money, useAction, useGet, type Row } from "@/lib/api";
import { cannot, reach, sentence, words } from "@/lib/tools";

/** Customers and other records are opened to an agent by name, and never by "every tool" or a *. */
const covers = (list: string[] | null, tool: string, records = false) =>
  records ? Boolean(list?.includes(tool)) : list === null || list.some((p) => (p.includes("*") ? new RegExp(`^${p.split("*").map((x) => x.replace(/[^\w-]/g, "")).join(".*")}$`).test(tool) : p === tool));

/** What each agent may do at most. The guard keeps these; the AI is not asked. */
export default function Limits() {
  const page = useGet<Row>("/guard/limits", 15_000);
  const [edit, setEdit] = useKept<string | null>("edit", null);
  const p = page.data;
  const all = p?.money?.filter((m: Row) => !m.agent_id) ?? [];
  return (
    <Page title="Limits" sub="What each agent may do at most. A separate program checks every request against this, so the AI cannot talk its way past it.">
      <Err error={page.error} />
      {!p && !page.error && <Loading />}
      {p && (
        <Card title="For all agents together">
          <dl className="facts">
            <dt>Money out</dt>
            <dd>{p.money === null ? "Only approvers and admins can see this." : all.length ? `${all.map(amounts).join(". ")}.` : "No limit is set, so nothing can be paid."} A person approves every single payment.</dd>
            <dt>AI money</dt><dd>${p.workspace.ai_usd_a_day.toFixed(2)} a day, then all agents stop until tomorrow</dd>
            <dt>Steps</dt><dd>{p.workspace.steps} in one run</dd>
            <dt>Never</dt><dd>change a password, trade, send crypto, move money between your own accounts, delete an account. Nobody can allow these.</dd>
          </dl>
        </Card>
      )}
      {p?.agents.length === 0 && <Empty>No agents yet. <Link href="/agents/gallery">Add a ready one.</Link></Empty>}
      <div className="grid wide">
        {p?.agents.map((a: Row) => edit === a.id
          ? <Edit key={a.id} a={a} p={p} onDone={() => { setEdit(null); void page.reload(); }} />
          : <Agent key={a.id} a={a} p={p} onEdit={() => setEdit(a.id)} />)}
      </div>
    </Page>
  );
}

const amounts = (m: Row) => `${money(m.per_payment_minor, m.currency)} a payment, ${money(m.daily_minor, m.currency)} a day, ${money(m.monthly_minor, m.currency)} a month`;

function Agent({ a, p, onEdit }: { a: Row; p: Row; onEdit: () => void }) {
  const can = p.tools.filter((t: Row) => covers(a.tools, t.name, t.records)).map((t: Row) => t.name), no = cannot((t) => covers(a.tools, t));
  const own = p.money?.filter((m: Row) => m.agent_id === a.id) ?? [];
  const cap = a.ai_usd_a_day ?? p.workspace.ai_usd_a_day;
  return (
    <Card title={a.name} right={<Badge>{a.status}</Badge>}>
      <dl className="facts">
        <dt>Can</dt><dd>{a.tools === null ? "use every tool, except the company's documents and records" : sentence(can) || "answer from your written procedures, and nothing else"}</dd>
        {no && <><dt>Cannot</dt><dd>{no}</dd></>}
        {a.asks && <><dt>Asks</dt><dd>every time before it uses {a.asks.map((t: string) => (t.startsWith("mcp_") ? "a connected app to change something" : words(t))).filter((t: string, i: number, all: string[]) => all.indexOf(t) === i).join(", ")}</dd></>}
        {covers(a.tools, "web_fetch") && <><dt>Web</dt><dd>{reach(a.sites)}</dd></>}
        {covers(a.tools, "pay_vendor") && <><dt>Money out</dt>
        <dd>{p.money === null ? "with a person's yes" : own.length ? `${own.map(amounts).join(". ")}, with a person's yes` : "the limit for all agents, with a person's yes"}</dd></>}
        <dt>AI money</dt>
        <dd>
          ${a.ai_usd_today.toFixed(2)} of ${cap.toFixed(2)} today{a.ai_usd_a_day === null && ", shared with the others"}
          <span className="bar" role="presentation"><i style={{ width: `${Math.min(100, (100 * a.ai_usd_today) / cap)}%` }} /></span>
        </dd>
        <dt>Steps</dt><dd>{Math.min(a.steps ?? 1e9, p.workspace.steps)} in one run</dd>
        {a.apps.length > 0 && <><dt>Apps</dt><dd>{a.apps.join(", ")}</dd></>}
        {a.rules > 0 && <><dt>Rules</dt><dd><Link href="/rules">{a.rules} more under Permissions</Link></dd></>}
      </dl>
      <div className="row">
        {p.you_can_change && <Btn onClick={onEdit}>Change</Btn>}
        {a.set_by && <small className="muted">Set by {a.set_by}</small>}
      </div>
    </Card>
  );
}

function Edit({ a, p, onDone }: { a: Row; p: Row; onDone: () => void }) {
  const names: string[] = p.tools.map((t: Row) => t.name);
  const [every, setEvery] = useKept("every", a.tools === null);
  const [picked, setPicked] = useKept("tools", p.tools.filter((t: Row) => covers(a.tools, t.name, t.records)).map((t: Row) => t.name as string));
  const tools = new Set(picked);
  const more: string[] = (a.tools ?? []).filter((t: string) => !names.includes(t)); // tools of connected apps, by name or with *
  const [apps, setApps] = useKept("apps", more.join(", "));
  const [web, setWeb] = useKept("web", a.sites === null ? "any" : "some");
  const [sites, setSites] = useKept("sites", (a.sites ?? []).join("\n"));
  const [ai, setAi] = useKept("ai", a.ai_usd_a_day?.toString() ?? "");
  const [steps, setSteps] = useKept("steps", a.steps?.toString() ?? "");
  const [asks, setAsks] = useKept("asks", (a.asks ?? []).join(", "));
  const { busy, error, run } = useAction();
  const split = (s: string) => s.split(/[\s,]+/).filter(Boolean);
  const save = () => run(async () => {
    await api("PUT", `/guard/agents/${a.id}/limits`, {
      tools: every ? null : [...names.filter((t) => tools.has(t)), ...split(apps)],
      sites: web === "any" ? null : split(sites),
      ai_usd_a_day: ai === "" ? null : Number(ai),
      steps: steps === "" ? null : Number(steps),
      asks: split(asks).length ? split(asks) : null,
    });
    onDone();
  });
  return (
    <Card title={a.name} right={<Btn onClick={onDone}>Close</Btn>}>
      <label className="check"><input type="checkbox" checked={every} onChange={(e) => setEvery(e.target.checked)} /><span>It may use every tool, except the company&apos;s documents and records</span></label>
      {!every && (
        <fieldset className="tools">
          <legend>It may</legend>
          {p.tools.map((t: Row) => (
            <label key={t.name} className="check">
              <input type="checkbox" checked={tools.has(t.name)} onChange={(e) => { const next = new Set(tools); if (e.target.checked) next.add(t.name); else next.delete(t.name); setPicked([...next]); }} />
              <span>{words(t.name)}</span>
            </label>
          ))}
          {(a.apps.length > 0 || more.length > 0) && (
            <label className="field"><span>Tools of its connected apps</span><input value={apps} onChange={(e) => setApps(e.target.value)} />
              <small className="muted">Names with commas. * stands for anything: mcp_{a.apps[0] ?? "github"}_*</small></label>
          )}
        </fieldset>
      )}
      {(every || tools.has("web_fetch")) && <label className="field"><span>Web sites</span>
        <select value={web} onChange={(e) => setWeb(e.target.value)}>
          <option value="any">Any public site</option>
          <option value="some">Only these, or none when the list is empty</option>
        </select>
      </label>}
      {(every || tools.has("web_fetch")) && web === "some" && <label className="field"><span>Sites</span><textarea rows={3} value={sites} placeholder="example.com" onChange={(e) => setSites(e.target.value)} /><small className="muted">One per line. Everything under a site counts too, like docs.example.com.</small></label>}
      <div className="two">
        <label className="field"><span>AI money a day, in US dollars</span><input type="number" min="0.01" step="0.01" value={ai} placeholder="shared with the others" onChange={(e) => setAi(e.target.value)} /></label>
        <label className="field"><span>Steps in one run</span><input type="number" min="1" max={p.workspace.steps} value={steps} placeholder={String(p.workspace.steps)} onChange={(e) => setSteps(e.target.value)} /></label>
      </div>
      <label className="field"><span>Asks a person every time</span><input value={asks} placeholder="mcp_*" onChange={(e) => setAsks(e.target.value)} />
        <small className="muted">Names of tools with commas. No rule and no earlier yes skips it. mcp_* stands for everything that changes something in a connected app. Payments, answers to customers and drafts always ask, also without this.</small></label>
      <p className="muted">How much it may pay is set under <Link href="/payments">Payments</Link>. Changes count from its next step.</p>
      <Err error={error} />
      <div className="row" style={{ marginTop: 10 }}><Btn tone="primary" disabled={busy} onClick={save}>Save</Btn></div>
    </Card>
  );
}
