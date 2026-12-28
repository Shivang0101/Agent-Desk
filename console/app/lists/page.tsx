"use client";
import { useState } from "react";
import { Btn, Card, Err, Page, Table } from "@/components/ui";
import { ask } from "@/lib/ask";
import { api, useAction, useGet, when, type Row } from "@/lib/api";

/** What agents collected for you, such as leads. Each row is kept once, however often it is found. */
export default function Lists() {
  const lists = useGet<Row[]>("/v1/lists");
  const [chosen, setChosen] = useState<string | null>(null);
  const name = chosen ?? lists.data?.[0]?.list ?? "";
  const rows = useGet<Row[]>(name ? `/v1/lists/${encodeURIComponent(name)}` : null);
  const { busy, error, run } = useAction();
  const data = rows.data ?? [];
  const cols = [...new Set(data.flatMap((r) => Object.keys(r.data)))];
  const remove = async () => (await ask({ title: `Delete the list "${name}"?`, text: `Its ${data.length} rows are gone for good.`, yes: "Delete", danger: true })) && run(async () => {
    await api("DELETE", `/v1/lists/${encodeURIComponent(name)}`);
    setChosen(null);
    await lists.reload();
  });
  return (
    <Page title="Lists" sub="What agents collected for you. Only you can see these.">
      <Err error={lists.error ?? rows.error ?? error} />
      <div className="tabs">
        {lists.data?.map((l) => <button key={l.list} className={`tab ${l.list === name ? "on" : ""}`} onClick={() => setChosen(l.list)}>{l.list} ({l.rows})</button>)}
      </div>
      <Card right={name && data.length > 0 && (
        <span className="row">
          <Btn onClick={() => download(name, cols, data)}>Download for Excel</Btn>
          <Btn tone="danger" disabled={busy} onClick={remove}>Delete list</Btn>
        </span>
      )}>
        <Table
          cols={["Found", "What", ...cols]}
          empty={'Ask an agent to collect something, for example: "find ten bakeries in Pune and save them to a list called leads".'}
          rows={data.map((r) => [when(r.created_at), link(r.key), ...cols.map((c) => cellOf(r.data[c] ?? ""))])}
        />
      </Card>
    </Page>
  );
}

/** Web addresses can be clicked; anything else, such as javascript:, stays text. */
const link = (v: string) => (/^https?:\/\/\S+$/.test(v) ? <a href={v} target="_blank" rel="noreferrer nofollow">{v.slice(0, 80)}</a> : v);

/** A long text, such as a message to send, keeps its lines and can be copied. */
const cellOf = (v: string) =>
  v.length < 120 && !v.includes("\n") ? link(v) : (
    <div style={{ minWidth: 260 }}>
      <div style={{ whiteSpace: "pre-wrap" }}>{v}</div>
      <Btn onClick={() => void navigator.clipboard.writeText(v)}>Copy</Btn>
    </div>
  );

/** Text from the web must not become a formula in the spreadsheet: those start with = + - or @. */
const cell = (v: string) => `"${(/^[=+\-@\t\r]/.test(v) ? `'${v}` : v).replaceAll('"', '""')}"`;

function download(name: string, cols: string[], rows: Row[]) {
  const lines = [["what", ...cols], ...rows.map((r) => [r.key, ...cols.map((c) => r.data[c] ?? "")])];
  const csv = "\ufeff" + lines.map((l) => l.map(cell).join(",")).join("\r\n"); // the mark makes Excel read other scripts right
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
  a.download = `${name}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
}
