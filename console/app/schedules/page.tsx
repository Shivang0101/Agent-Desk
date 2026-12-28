"use client";
import { useState } from "react";
import Link from "@/components/link";
import { Btn, Card, Err, Page, Table } from "@/components/ui";
import { api, useAction, useGet, when, type Row } from "@/lib/api";
import { ask } from "@/lib/ask";
import { DAYS, fromCron, inWords, NEW, toCron } from "@/lib/cron";
import { useKept } from "@/lib/draft";

const here = () => Intl.DateTimeFormat().resolvedOptions().timeZone;
const zones = (now: string) => [...new Set([now, here(), "UTC", ...Intl.supportedValuesOf("timeZone")])];

export default function Schedules() {
  const list = useGet<Row[]>("/v1/schedules", 15_000);
  const agents = useGet<Row[]>("/v1/agents");
  const { busy, error, run } = useAction();
  const [open, setOpen] = useKept<string | null>("open", null); // an id, or "new"
  const [started, setStarted] = useState<Row | null>(null);
  const then = (work: Promise<unknown>) => run(async () => { await work; setOpen(null); await list.reload(); });
  const now = (s: Row) => run(async () => {
    setStarted({ ...(await api("POST", `/v1/schedules/${s.id}/run`, {}, crypto.randomUUID())), name: s.name });
    await list.reload();
  });
  const remove = async (s: Row) =>
    (await ask({ title: `Delete "${s.name}"?`, text: "It will not run again. What it did before stays under Work.", yes: "Delete", danger: true })) && then(api("DELETE", `/v1/schedules/${s.id}`));
  const editing = open !== "new" && list.data?.find((s) => s.id === open);
  return (
    <Page title="Schedules" sub="Work that starts by itself. The report arrives in your inbox." actions={<Btn tone="primary" onClick={() => setOpen(open === "new" ? null : "new")}>New schedule</Btn>}>
      <Err error={list.error ?? error} />
      {started && <p className="notice" role="status">&quot;{started.name}&quot; is running now. <Link href={`/work/${started.id}`}>Watch it work</Link></p>}
      {agents.data && (open === "new" || editing) && (
        <Card title={editing ? `Change "${editing.name}"` : "New schedule"}>
          <Edit key={open} s={editing || null} agents={agents.data} busy={busy} onClose={() => setOpen(null)}
            onSave={(v) => then(editing ? api("PUT", `/v1/schedules/${editing.id}`, { ...v, enabled: editing.enabled }) : api("POST", "/v1/schedules", v))} />
        </Card>
      )}
      <Card>
        <Table
          cols={["Name", "Agent", "When", "Next", ""]}
          rows={list.data?.map((s) => [
            s.name, s.agent, <span key="c">{inWords(s.cron) || <code>{s.cron}</code>} <small className="muted">{s.timezone}</small></span>, s.enabled ? when(s.next_run_at) : "off",
            <span key="b" className="row">
              <Btn disabled={busy} onClick={() => now(s)}>Run now</Btn>
              <Btn disabled={busy} onClick={() => then(api("POST", `/v1/schedules/${s.id}/${s.enabled ? "off" : "on"}`))}>{s.enabled ? "Turn off" : "Turn on"}</Btn>
              <Btn onClick={() => setOpen(open === s.id ? null : s.id)}>Change</Btn>
              <Btn tone="danger" disabled={busy} onClick={() => remove(s)}>Delete</Btn>
            </span>,
          ])}
        />
      </Card>
    </Page>
  );
}

function Edit({ s, agents, busy, onSave, onClose }: { s: Row | null; agents: Row[]; busy: boolean; onSave: (v: Row) => void; onClose: () => void }) {
  const [v, setV] = useKept<Row>("form", s
    ? { agent_id: s.agent_id, name: s.name, prompt: s.prompt, timezone: s.timezone, ...fromCron(s.cron) }
    : { agent_id: agents[0]?.id ?? "", name: "", prompt: "", timezone: here(), ...NEW });
  const on = (name: string) => ({ value: v[name], onChange: (e: { target: { value: string } }) => setV({ ...v, [name]: e.target.value }) });
  const save = (e: React.FormEvent) => {
    e.preventDefault();
    onSave({ agent_id: v.agent_id, name: v.name, prompt: v.prompt, timezone: v.timezone, cron: toCron({ ...NEW, ...v } as typeof NEW) });
  };
  return (
    <form onSubmit={save}>
      <div className="two">
        <label className="field"><span>Name</span><input required maxLength={100} {...on("name")} /></label>
        <label className="field"><span>Agent</span><select required {...on("agent_id")}>{agents.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select></label>
        <label className="field"><span>How often</span>
          <select {...on("every")}>
            <option value="day">Every day</option><option value="weekday">Monday to Friday</option><option value="week">Once a week</option><option value="month">Once a month</option><option value="own">Something else</option>
          </select>
        </label>
        {v.every === "own"
          ? <label className="field"><span>As a cron line</span><input required placeholder="0 */3 * * *" {...on("own")} /><small className="muted">Minute, hour, day of the month, month, day of the week. This example is every three hours.</small></label>
          : <label className="field"><span>At</span><input required type="time" {...on("time")} /></label>}
        {v.every === "week" && <label className="field"><span>On</span><select {...on("day")}>{DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}</select></label>}
        {v.every === "month" && <label className="field"><span>On day</span><input required type="number" min={1} max={31} {...on("date")} />{Number(v.date) > 28 && <small className="muted">Months without this day are left out.</small>}</label>}
        <label className="field"><span>Time zone</span><select {...on("timezone")}>{zones(v.timezone).map((z) => <option key={z}>{z}</option>)}</select></label>
      </div>
      <label className="field"><span>What to do</span><textarea required rows={5} {...on("prompt")} /></label>
      <div className="row"><Btn type="submit" tone="primary" disabled={busy}>{s ? "Save" : "Add"}</Btn><Btn onClick={onClose}>Close</Btn></div>
    </form>
  );
}
