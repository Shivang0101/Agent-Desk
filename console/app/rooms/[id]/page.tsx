"use client";
import Link from "@/components/link";
import { useRouter } from "next/navigation";
import { use, useEffect, useRef, useState } from "react";
import { BeingWritten, Composer, From, team } from "@/components/chat";
import { asked, Wrong } from "@/components/checks";
import { Text } from "@/components/text";
import { Badge, Btn, Card, Empty, Err, Loading } from "@/components/ui";
import { api, useAction, useGet, type Row } from "@/lib/api";
import { ask } from "@/lib/ask";
import { takeDraft } from "@/lib/draft";
import { useLive } from "@/lib/live";
import { touring } from "@/lib/tour";

export default function Room({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const look = useRef<() => Promise<unknown>>(async () => null);
  const live = useLive(`/v1/rooms/${id}/live`, () => look.current());
  const [working, setWorking] = useState(false);
  const view = useGet<Row>(`/v1/rooms/${id}`, live.on ? (working ? 8000 : 30_000) : working ? 2000 : 5000);
  look.current = view.reload;
  const me = useGet<Row>("/v1/me");
  const [older, setOlder] = useState<Row[]>([]);
  const [more, setMore] = useState(true);
  const [text, setText] = useState("");
  const [note, setNote] = useState("");
  const { busy, error, run } = useAction();
  const router = useRouter();
  const end = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const attempt = useRef(crypto.randomUUID());
  const mine = me.data?.member.id;
  const room = view.data?.room;
  const newest: Row[] = view.data?.messages ?? [];
  const messages = [...older.filter((o) => !newest.some((m) => m.id === o.id)), ...newest];
  const last = newest.at(-1);

  useEffect(() => { const kept = takeDraft("message").message; if (kept) setText(kept); }, []);
  useEffect(() => setWorking(Boolean(view.data?.work.length)), [view.data]);
  useEffect(() => {
    end.current?.scrollIntoView({ behavior: "smooth" });
    if (last && !touring() && document.visibilityState === "visible") void api("POST", `/v1/rooms/${id}/read`).catch(() => {});
  }, [last?.id]);
  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth" }); }, [live.writing.length]);

  const type = (t: string) => { setText(t); attempt.current = crypto.randomUUID(); };
  const call = (name: string) => {
    type(`${text}${text && !text.endsWith(" ") ? " " : ""}@${name} `);
    box.current?.querySelector("textarea")?.focus();
  };
  const send = () =>
    run(async () => {
      if (!text.trim()) return;
      const said = await api("POST", `/v1/rooms/${id}/messages`, { text }, `r-${attempt.current}`);
      attempt.current = crypto.randomUUID();
      setText((now) => (now === text ? "" : now));
      setNote(said.paused.length ? `${said.paused.join(" and ")} is paused and will not answer.` : "");
      await view.reload();
    });
  const loadOlder = () =>
    run(async () => {
      const got = (await api("GET", `/v1/rooms/${id}?before=${encodeURIComponent(messages[0].created_at)}`)).messages;
      setMore(got.length === 200);
      setOlder([...got, ...messages]);
    });

  if (!view.data) return <main className="page"><Err error={view.error} />{!view.error && <Loading />}</main>;
  const { people, agents, work, jobs } = view.data;
  const shut = Boolean(room.closed_at);
  return (
    <main className="page" style={{ maxWidth: "none" }}>
      <header className="page-head">
        <div>
          <h1>{room.name} {shut && <Badge>closed</Badge>} {room.open && !shut && <Badge tone="info">open to the company</Badge>}</h1>
          <p className="muted">{room.about ? `${room.about} · ` : ""}Read by the people in it and by nobody else. Agents here know nothing private of anybody: no memory, chats, lists or leave.</p>
        </div>
        <Link className="btn" href="/rooms">All rooms</Link>
      </header>
      <Err error={view.error ?? error} />
      <div className="chat">
        <div className="card" style={{ display: "flex", flexDirection: "column", margin: 0 }}>
          <div className="messages" style={{ flex: 1 }}>
            {!messages.length && <Empty>Nothing said yet. An agent answers when you call it with @ and its name.</Empty>}
            {newest.length >= 200 && more && <Btn disabled={busy} onClick={loadOlder}>Older messages</Btn>}
            {messages.map((m: Row) => (
              <div key={m.id} className={`msg ${m.author_kind === "member" && m.author_id === mine ? "me" : ""} ${m.author_kind === "agent" ? "agent" : ""}`}>
                <div className="who">{m.author ?? "Somebody who left"}{m.for_name && ` for ${m.for_name}`}{m.session_id && <> · <Link href={`/work/${m.session_id}`}>how it got there</Link></>}</div>
                {m.author_kind === "member" ? m.content : <Text>{m.content}</Text>}
                <From of={m.sources} />
                {m.author_kind === "agent" && m.author && !shut && <Wrong agent={{ id: m.author_id, name: m.author }} question={asked(messages, m)} answer={m.content} />}
              </div>
            ))}
            <BeingWritten of={live.writing} who={(w) => ` for ${w.for === mine ? "you" : people.find((p: Row) => p.id === w.for)?.name ?? "a colleague"}`} />
            {work.filter((w: Row) => !live.writing.some((x) => x.agent === w.agent && x.for === w.for_id)).map((w: Row, i: number) => (
              <p key={i} className="muted">
                {w.agent} {w.approvals > 0 ? <>waits for {w.mine ? <Link href="/inbox">your decision in the inbox</Link> : `a decision by ${w.for_name}`}</> : <>works for {w.mine ? "you" : w.for_name}{team(w)}...</>}{" "}
                {w.session_id && <Link href={`/work/${w.session_id}`}>Details</Link>}
              </p>
            ))}
            <div ref={end} />
          </div>
          {note && <p className="warning">{note}</p>}
          {shut ? <p className="muted">This room is closed. It can still be read.</p> : (
            <div ref={box}>
              <div className="row chips">{agents.map((a: Row) => <button key={a.id} className="chip" type="button" onClick={() => call(a.name)} title={a.about}>@{a.name}</button>)}</div>
              <Composer text={text} busy={busy} send={send} onText={type} placeholder="Write to everybody here. @Name calls an agent or a colleague" />
            </div>
          )}
        </div>
        <Side {...{ id, room, people, agents, jobs, mine, busy, run, shut }} reload={view.reload} leave={() => router.push("/rooms")} />
      </div>
    </main>
  );
}

/** Who is here, and what one can do about it. */
function Side({ id, room, people, agents, jobs, mine, busy, run, shut, reload, leave }: Row) {
  const all = useGet<Row[]>("/v1/members");
  const desk = useGet<Row[]>("/v1/agents");
  const act = (method: string, path: string, body?: unknown) => run(async () => { await api(method, `/v1/rooms/${id}${path}`, body); await reload(); });
  const others = (all.data ?? []).filter((m) => m.joined && !people.some((p: Row) => p.id === m.id));
  const more = (desk.data ?? []).filter((a) => a.visibility === "workspace" && !agents.some((x: Row) => x.id === a.id));
  const sure = async (title: string, yes: string, text: string, method: string, path: string) => (await ask({ title, text, yes, danger: true })) && act(method, path);
  return (
    <div className="side-cards">
      {jobs.length > 0 && <Card title="Jobs of this room">{jobs.map((j: Row) => <Link key={j.id} className="line" href={`/jobs/${j.id}`}><span>{j.title}</span><Badge>{j.state}</Badge></Link>)}</Card>}
      <Card title={`People (${people.length})`}>
        {people.map((p: Row) => (
          <div key={p.id} className="line">
            <span>{p.name}{p.id === mine && " (you)"}{p.id === room.keeper_id && <small className="muted"> keeps the room</small>}</span>
            {room.you_keep_it && p.id !== mine && <Btn disabled={busy} aria-label={`Take ${p.name} out`} onClick={() => sure(`Take ${p.name} out?`, "Take out", "They can no longer read this room, and what agents do here for them stops.", "DELETE", `/people/${p.id}`)}>Take out</Btn>}
          </div>
        ))}
        {!shut && others.length > 0 && (
          <label className="field" style={{ marginTop: 8 }}>
            <select aria-label="Bring in a colleague" value="" disabled={busy} onChange={(e) => e.target.value && act("POST", "/people", { people: [e.target.value] })}>
              <option value="">Bring in a colleague</option>{others.map((m) => <option key={m.id} value={m.id}>{m.display_name}</option>)}
            </select>
            <small className="muted">Whoever comes in sees all that was said here before.</small>
          </label>
        )}
      </Card>
      <Card title={`Agents (${agents.length})`}>
        {!agents.length && <p className="muted">None yet. An agent works here for whoever calls it, with that person's rights, and asks that person for a yes.</p>}
        {agents.map((a: Row) => (
          <div key={a.id} className="line">
            <span>{a.name} {a.status !== "active" && <Badge>{a.status}</Badge>}{a.about && <small className="muted" style={{ display: "block" }}>{a.about}</small>}</span>
            {!shut && <Btn disabled={busy} aria-label={`Take ${a.name} out`} onClick={() => act("DELETE", `/agents/${a.id}`)}>Take out</Btn>}
          </div>
        ))}
        {!shut && more.length > 0 && (
          <select aria-label="Bring in an agent" value="" disabled={busy} style={{ marginTop: 8 }} onChange={(e) => e.target.value && act("POST", "/people", { agents: [e.target.value] })}>
            <option value="">Bring in an agent</option>{more.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
        )}
      </Card>
      <div className="row">
        {room.you_keep_it && !shut && <Btn disabled={busy} onClick={() => act("PATCH", "", { open: !room.open })}>{room.open ? "Only for invited people" : "Open it to the company"}</Btn>}
        {room.you_keep_it && <Btn disabled={busy} onClick={() => act("PATCH", "", { closed: !shut })}>{shut ? "Open it again" : "Close the room"}</Btn>}
        <Btn disabled={busy} onClick={async () => (await ask({ title: "Leave this room?", text: "You can no longer read it. Somebody in it can bring you in again.", yes: "Leave", danger: true })) && run(async () => { await api("DELETE", `/v1/rooms/${id}/people/${mine}`); leave(); })}>Leave</Btn>
      </div>
    </div>
  );
}
