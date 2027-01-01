"use client";
import Link from "@/components/link";
import { useRef, useState, type FormEvent } from "react";
import { Badge, Btn, Card, Err, Page, Table } from "@/components/ui";
import { ask } from "@/lib/ask";
import { api, useAction, useGet, when, type Row } from "@/lib/api";

const KIND: Record<string, string> = { policy: "policy", prices: "price list", guide: "guide", other: "document" };
const ENDS = ".pdf,.docx,.xlsx,.csv,.tsv,.md,.txt";

/** What the company has written down. Agents answer from it and name the page. */
export default function Documents() {
  const [reading, setReading] = useState(false);
  const page = useGet<Row>("/v1/documents", reading ? 1500 : 20_000);
  const { busy, error, run } = useAction();
  const [words, setWords] = useState("");
  const [found, setFound] = useState<Row[] | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const [title, setTitle] = useState("");
  const rows: Row[] = page.data?.documents ?? [];
  const waits = rows.some((d) => d.state === "reading");
  if (waits !== reading) setReading(waits);
  const again = rows.find((d) => d.title.toLowerCase() === title.trim().toLowerCase());
  const upload = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget, f = file.current?.files?.[0];
    if (!f) return;
    void run(async () => {
      if (f.size > page.data!.largest) throw new Error(`This file has ${(f.size / 1e6).toFixed(1)} MB, and ${page.data!.largest / 1e6} MB is the most. Upload it in parts.`);
      const q = new URLSearchParams({ title: title.trim(), file_name: f.name, kind: String(new FormData(form).get("kind")) });
      await api("POST", `/v1/documents?${q}`, f);
      form.reset();
      setTitle("");
      await page.reload();
    });
  };
  const look = (e: FormEvent) => {
    e.preventDefault();
    void run(async () => setFound(await api<Row[]>("GET", `/v1/documents/search?q=${encodeURIComponent(words)}`)));
  };
  const remove = async (d: Row) => (await ask({ title: `Delete "${d.title}"?`, text: "Agents stop answering from it at once.", yes: "Delete", danger: true })) && run(async () => { await api("DELETE", `/v1/documents/${d.id}`); await page.reload(); });
  return (
    <Page title="Documents" sub="Policies, price lists and guides. Agents answer from them and name the page. Everyone in the company can read what is here.">
      <Err error={page.error ?? error} />
      {page.data?.you_can_change && (
        <Card title="Upload a document">
          <form onSubmit={upload}>
            <label className="field"><span>File</span>
              <input ref={file} type="file" name="file" accept={ENDS} required onChange={(e) => { const f = e.target.files?.[0]; if (f && !title) setTitle(f.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ").slice(0, 120)); }} />
              <small className="muted">PDF, Word, Excel, CSV, Markdown or plain text, up to {page.data.largest / 1e6} MB. A scan is a picture of text, so it cannot be read.</small></label>
            <div className="two">
              <label className="field"><span>Title</span><input name="title" value={title} maxLength={120} required onChange={(e) => setTitle(e.target.value)} />
                {again && <small className="warning">This replaces version {again.version} of &quot;{again.title}&quot;.</small>}</label>
              <label className="field"><span>Kind</span><select name="kind" defaultValue="policy">{Object.entries(KIND).map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
            </div>
            <Btn type="submit" tone="primary" disabled={busy}>Upload</Btn>
          </form>
        </Card>
      )}
      <Card title="Look something up">
        <form className="row" onSubmit={look}>
          <input name="q" aria-label="Words to look for" placeholder="carry over leave" value={words} minLength={2} maxLength={300} required style={{ flex: "1 1 240px" }} onChange={(e) => setWords(e.target.value)} />
          <Btn type="submit" disabled={busy}>Look</Btn>
        </form>
        {found?.length === 0 && <p className="empty">Nothing fits these words.</p>}
        {found?.map((r, i) => (
          <div key={i} className="ev">
            <Link href={`/documents/${r.document_id}?page=${r.page}`}>{r.title}, page {r.page}</Link>{r.heading && <b> {r.heading}</b>}
            <p>{r.text}</p>
          </div>
        ))}
      </Card>
      <Card title="All documents">
        <Table
          cols={["Title", "Kind", "Pages", "Changed", ""]}
          empty={page.data?.you_can_change ? "None yet. Upload your leave policy or a price list, then ask Knowledge about it." : "None yet. An admin can upload some."}
          rows={page.data ? rows.map((d) => [
            <Link key="t" href={`/documents/${d.id}`}>{d.title}</Link>,
            KIND[d.kind],
            d.state === "reading" ? <Badge key="p" tone="info">being read</Badge> : d.state === "failed" ? <span key="p" className="error">Not read: {d.problem}{d.pages > 0 && ". The version before still answers"}</span> : String(d.pages),
            `${when(d.updated_at)}${d.uploaded_by ? ` by ${d.uploaded_by}` : ""}, version ${d.version}`,
            page.data!.you_can_change ? <Btn key="x" tone="danger" disabled={busy} onClick={() => remove(d)}>Delete</Btn> : "",
          ]) : undefined}
        />
      </Card>
    </Page>
  );
}
