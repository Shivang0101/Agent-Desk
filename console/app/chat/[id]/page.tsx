"use client";
import Link from "@/components/link";
import { use, useEffect, useRef, useState } from "react";
import { BeingWritten, Composer, From, team } from "@/components/chat";
import { asked, Wrong } from "@/components/checks";
import { Text } from "@/components/text";
import { Btn, Card, Empty, Err, Loading } from "@/components/ui";
import { takeDraft } from "@/lib/draft";
import { api, useAction, useGet, type Row } from "@/lib/api";
import { useLive } from "@/lib/live";

export default function Chat({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const agent = useGet<Row>(`/v1/agents/${id}`);
  const threads = useGet<Row[]>(`/v1/threads?agent_id=${id}`);
  const [chosen, setChosen] = useState<string | null | undefined>(undefined); // undefined: not chosen, null: a new one
  const thread = chosen === undefined ? threads.data?.[0]?.id ?? null : chosen;
  const [working, setWorking] = useState(false);
  const [line, setLine] = useState(false); // others are first: looking less often leaves the server more for them
  const look = useRef<() => Promise<unknown>>(async () => null);
  const live = useLive(thread ? `/v1/threads/${thread}/live` : null, () => look.current());
  // While the line is open the server says when there is something new, and looking by itself is only the second belt.
  const view = useGet<Row>(thread ? `/v1/threads/${thread}/messages` : null, live.on ? (working ? 5000 : 30_000) : line ? 4000 : working ? 1500 : 8000);
  look.current = view.reload;
  const shown = thread ? view.data : null;
  const [older, setOlder] = useState<Row[]>([]);
  const [more, setMore] = useState(true);
  const newest: Row[] = shown?.messages ?? [];
  const messages = [...older.filter((o) => !newest.some((m) => m.id === o.id)), ...newest];
  const [text, setText] = useState("");
  const { busy, error, run } = useAction();
  const end = useRef<HTMLDivElement>(null);
  const attempt = useRef(crypto.randomUUID());

  useEffect(() => {
    const t = new URLSearchParams(location.search).get("thread"); // so that a reload, or signing in again, comes back here
    if (t) setChosen(t === "new" ? null : t);
    const kept = takeDraft("message").message;
    if (kept) setText(kept); // and otherwise leave alone what a quick person has typed already
  }, []);
  useEffect(() => { setOlder([]); setMore(true); }, [thread]);
  useEffect(() => {
    setWorking(Boolean(shown?.work.length));
    setLine(Boolean(shown?.work.length) && shown!.work.every((w: Row) => w.before_you > 3));
  }, [shown]);
  useEffect(() => void threads.reload(), [working]); // the list says "working" too
  useEffect(() => {
    end.current?.scrollIntoView({ behavior: "smooth" });
  }, [shown?.messages.length, live.writing.length]);

  const open = (t: string | null) => {
    setChosen(t);
    history.replaceState(null, "", `?thread=${t ?? "new"}`);
  };

  const loadOlder = () =>
    run(async () => {
      const got = (await api("GET", `/v1/threads/${thread}/messages?before=${encodeURIComponent(messages[0].created_at)}`)).messages;
      setMore(got.length === 200);
      setOlder([...got, ...messages]);
    });

  const send = () =>
    run(async () => {
      if (!text.trim()) return;
      const key = attempt.current; // pressing Send again after an error cannot post twice
      const t = thread ?? (await api("POST", "/v1/threads", { agent_id: id }, `t-${key}`)).id;
      open(t);
      await api("POST", `/v1/threads/${t}/messages`, { text }, `m-${key}`);
      attempt.current = crypto.randomUUID();
      setText((now) => (now === text ? "" : now)); // not what was typed meanwhile
      setWorking(true);
      await Promise.all([view.reload(), threads.reload()]);
    });

  return (
    <main className="page" style={{ maxWidth: "none" }}>
      <header className="page-head">
        <div>
          <h1>{agent.data?.name ?? "..."}</h1>
          <p className="muted">Only you can see these conversations. Colleagues, managers and admins cannot open them here.</p>
        </div>
        <Link className="btn" href={`/agents/${id}`}>Settings</Link>
      </header>
      <Err error={agent.error ?? view.error ?? error} />
      <div className="chat">
        <div className="card" style={{ display: "flex", flexDirection: "column", margin: 0 }}>
          <div className="messages" style={{ flex: 1 }}>
            {thread && !shown && !view.error && <Loading />}
            {(!thread ? threads.data : shown) && !messages.length && <Empty>Ask for something you would ask a capable colleague.</Empty>}
            {newest.length >= 200 && more && <Btn disabled={busy} onClick={loadOlder}>Older messages</Btn>}
            {messages.map((m: Row) => (
              <div key={m.id} className={`msg ${m.author_kind === "member" ? "me" : ""}`}>
                <div className="who">{m.author}{m.author_kind === "agent" && m.session_id && <> · <Link href={`/work/${m.session_id}`}>how it got there</Link></>}</div>
                {m.author_kind === "member" ? m.content : <Text>{m.content}</Text>}
                <From of={m.sources} />
                {m.author_kind === "agent" && <Wrong agent={{ id: m.author_id, name: m.author }} question={asked(messages, m)} answer={m.content} />}
              </div>
            ))}
            <BeingWritten of={live.writing} />
            {shown?.work.filter((w: Row) => !live.writing.some((x) => x.s === w.id)).map((w: Row) => (
              <p key={w.id} className="muted">
                {w.stopped === "all" ? <>All agents are stopped, so this waits. An admin can <Link href="/admin">start them again</Link>.</>
                  : w.stopped === "agent" ? <>{agent.data?.name ?? "This agent"} is paused, so this waits. Resume it under <Link href={`/agents/${id}`}>Settings</Link>.</>
                  : w.helpers?.length && !w.waiting_approvals ? <>Working{team(w)}...</>
                  : w.waiting_approvals > 0 ? <><Link href="/inbox">Waiting for an approval. Open the inbox</Link>{team(w)}</> : w.doing ? <>{w.doing}{w.doing_s > 5 && `, ${w.doing_s} s`}...</> : w.before_you > 0 ? <>Many people are asking right now. {w.before_you === 1 ? "One is" : `${w.before_you} are`} before you, and your turn comes by itself.</> : <>Working{w.last_tool && ` (${w.last_tool})`}...</>}{" "}
                <Link href={`/work/${w.id}`}>Details</Link>
              </p>
            ))}
            <div ref={end} />
          </div>
          <Composer text={text} busy={busy} send={send} onText={(t) => {
            setText(t);
            attempt.current = crypto.randomUUID(); // another text is another message
          }} />
        </div>
        <Card title="Conversations" right={<Btn onClick={() => open(null)}>New</Btn>}>
          {threads.data?.map((t) => (
            <button key={t.id} className={`thread ${t.id === thread ? "on" : ""}`} onClick={() => open(t.id)}>
              {t.title ?? "New conversation"} {t.busy && <small className="muted">working</small>}
            </button>
          ))}
        </Card>
      </div>
    </main>
  );
}
