"use client";
import Link from "@/components/link";
import { use, useEffect, useState } from "react";
import { Card, Err, Loading, Page } from "@/components/ui";
import { useGet, when, type Row } from "@/lib/api";

/** A document as agents read it: its text, page by page. */
export default function Document({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const doc = useGet<Row>(`/v1/documents/${id}`);
  const [wanted, setWanted] = useState(0);
  const d = doc.data;
  useEffect(() => setWanted(Number(new URLSearchParams(location.search).get("page"))), []);
  useEffect(() => { if (d && wanted) document.getElementById(`page-${wanted}`)?.scrollIntoView({ block: "start" }); }, [d, wanted]);
  if (!d) return <Page title="Document"><Err error={doc.error} />{!doc.error && <Loading />}</Page>;
  const pages = [...new Set<number>(d.pieces.map((p: Row) => p.page))];
  return (
    <Page title={d.title} sub={`${d.file_name}, version ${d.version}, ${when(d.updated_at)}. This is the text that agents read. The layout of the file is left out.`} actions={<Link className="btn" href="/documents">All documents</Link>}>
      {d.state === "reading" && <p className="notice" role="status">A new version is being read. Until then this one answers.</p>}
      {d.state === "failed" && <p className="warning">The last upload was not read: {d.problem}.</p>}
      {pages.map((n) => {
        const pieces: Row[] = d.pieces.filter((p: Row) => p.page === n);
        return (
          <section key={n} id={`page-${n}`} className={`card ${n === wanted ? "wanted" : ""}`}>
            <div className="card-head"><h2>Page {n}</h2>{n === wanted && <small className="muted">the page you came for</small>}</div>
            {pieces.map((p, i) => (
              <div key={i}>
                {p.heading && p.heading !== pieces[i - 1]?.heading && <h3>{p.heading}</h3>}
                <p style={{ whiteSpace: "pre-wrap" }}>{p.content}</p>
              </div>
            ))}
          </section>
        );
      })}
      {!pages.length && d.state !== "reading" && <Card><p className="empty">There is no text here.</p></Card>}
    </Page>
  );
}
