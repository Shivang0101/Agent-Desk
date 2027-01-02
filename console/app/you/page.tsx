"use client";
import { useEffect, useState } from "react";
import { Btn, Card, Err, Form, Page, Table } from "@/components/ui";
import { Memory } from "@/components/memory";
import { api, usd, useAction, useGet, when, type Row } from "@/lib/api";
import { useConfig } from "@/lib/config";
import { touring } from "@/lib/tour";

export default function You() {
  const me = useGet<Row>("/v1/me");
  const keys = useGet<Row[]>("/v1/api-keys");
  const { busy, error, run } = useAction();
  const { choosePassword, loginUrl } = useConfig();
  const [shown, setShown] = useState<string | null>(null);
  const [here, setHere] = useState("");
  const [tour, setTour] = useState(false);
  useEffect(() => { setHere(location.origin); setTour(touring()); }, []); // the server knows neither
  const m = me.data?.member;
  const away = m?.away_until && new Date(m.away_until) > new Date() ? m.away_until : null;
  const setAway = (until: string | null) => run(async () => { await api("PUT", "/guard/me/away", { until }); await me.reload(); });
  return (
    <Page title="You">
      <Err error={me.error ?? error} />
      {shown && <p className="notice"><code>{shown}</code></p>}
      <Card title="Profile">
        {m && <Form key={m.display_name + m.timezone} submit="Save" busy={busy} onSave={(v) => run(async () => { await api("PATCH", "/v1/me", v); await me.reload(); })}
          fields={[{ name: "display_name", label: "Name", value: m.display_name }, { name: "timezone", label: "Time zone", value: m.timezone }]} />}
        {choosePassword && !tour && <p><a href={`${loginUrl}/password`}>Change your password</a> · <a href={`${loginUrl}/two-step`}>Two-step sign-in</a></p>}
      </Card>
      {m && <Memory on={m.memory_on} reload={me.reload} />}
      {m?.allowance && (
        <Card title="Your AI today">
          <p className="kpi">{usd(m.allowance.used)} <small className="muted">of {usd(m.allowance.most)}</small></p>
          <span className="bar" aria-hidden="true"><i style={{ width: `${Math.min(100, (100 * m.allowance.used) / (m.allowance.most || 1))}%` }} /></span>
          <p className="muted">Your share of the workspace&apos;s AI money. It starts again at midnight. An admin can change it.</p>
        </Card>
      )}
      {m && <Card title="Your team">
        <p>{m.team ? <>You are in <b>{m.team}</b>.</> : "You are in no team yet. An admin can put you in one."}</p>
        {away ? (
          <p className="row"><span>You are away until {when(away)}. Your stand-in answers what comes to you as a manager.</span><Btn disabled={busy} onClick={() => setAway(null)}>I am back</Btn></p>
        ) : (
          <form className="row" onSubmit={(e) => { e.preventDefault(); const day = new FormData(e.currentTarget).get("back"); if (day) void setAway(new Date(`${day}T00:00`).toISOString()); }}>
            <label className="row">Going away? Back on <input name="back" type="date" required min={new Date(Date.now() + 86_400_000).toLocaleDateString("en-CA")} /></label>
            <Btn type="submit" disabled={busy}>Set</Btn>
          </form>
        )}
      </Card>}
      <Card title="API keys">
        <p className="muted">For scripts, and for other AI tools that speak MCP (address: {here}/mcp). A key can do what you can do here, but it cannot approve anything.</p>
        <Table cols={["Name", "Starts with", "Last used", ""]} rows={keys.data?.map((k) => [k.name, <code key="p">ak_{k.prefix}</code>, when(k.last_used_at) || "never",
          <Btn key="d" tone="danger" disabled={busy} onClick={() => run(async () => { await api("DELETE", `/v1/api-keys/${k.id}`); await keys.reload(); })}>Revoke</Btn>])} />
        <Form submit="Create a key" busy={busy} fields={[{ name: "name", label: "Name" }]}
          onSave={(v) => run(async () => { setShown(`Copy this key now, it is not shown again: ${(await api("POST", "/v1/api-keys", v)).key}`); await keys.reload(); })} />
      </Card>
      <Card title="Slack">
        <p className="muted">Link your Slack account to talk to the agent there.</p>
        <Btn disabled={busy} onClick={() => run(async () => setShown(`Send this to the bot in Slack within 15 minutes: ${(await api("POST", "/v1/slack-code")).send_this_to_the_bot}`))}>Link Slack</Btn>
      </Card>
    </Page>
  );
}
