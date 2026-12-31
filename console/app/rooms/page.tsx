"use client";
import Link from "@/components/link";
import { useRouter } from "next/navigation";
import { Badge, Btn, Card, Empty, Err, Form, Loading, Page } from "@/components/ui";
import { api, useAction, useGet, when, type Row } from "@/lib/api";
import { useKept } from "@/lib/draft";

export default function Rooms() {
  const rooms = useGet<Row>("/v1/rooms", 15_000);
  const me = useGet<Row>("/v1/me");
  const [adding, setAdding] = useKept("adding", false);
  const { busy, error, run } = useAction();
  const router = useRouter();
  const role = me.data?.member.role;
  return (
    <Page title="Rooms" sub="Several people and agents in one conversation. Only the people in a room can read it, and not even an admin comes in unless somebody there lets them." actions={role && role !== "viewer" ? <Btn tone="primary" onClick={() => setAdding(!adding)}>New room</Btn> : undefined}>
      <Err error={rooms.error ?? error} />
      {adding && (
        <Card title="New room" right={<Btn onClick={() => setAdding(false)}>Close</Btn>}>
          <Form submit="Make the room" busy={busy}
            onSave={(v) => run(async () => { const r = await api("POST", "/v1/rooms", v); setAdding(false); router.push(`/rooms/${r.id}`); })}
            fields={[
              { name: "name", label: "Name", max: 80 },
              { name: "about", label: "What it is for", optional: true, max: 500, hint: "Agents in the room are told this too." },
              { name: "open", label: "Open to the company", type: "checkbox", hint: "Everybody finds it and may walk in, and then sees all that was said." },
            ]} />
        </Card>
      )}
      <Card title="You are in">
        {!rooms.data ? <Loading /> : !rooms.data.mine.length && <Empty>No room yet. Make one, bring in colleagues and agents, and call an agent with @ and its name.</Empty>}
        {rooms.data?.mine.map((r: Row) => (
          <Link key={r.id} className="line" href={`/rooms/${r.id}`}>
            <span><b>{r.name}</b> {r.unread > 0 && <span className="count">{r.unread > 99 ? "99+" : r.unread}</span>} {r.closed_at && <Badge>closed</Badge>}{r.about && <small className="muted" style={{ display: "block" }}>{r.about}</small>}</span>
            <small className="muted">{r.people === 1 ? "only you" : `${r.people} people`}{r.agents.length > 0 && `, ${r.agents.join(", ")}`} · {when(r.updated_at)}</small>
          </Link>
        ))}
      </Card>
      {(rooms.data?.open.length ?? 0) > 0 && (
        <Card title="Open rooms">
          {rooms.data!.open.map((r: Row) => (
            <div key={r.id} className="line">
              <span><b>{r.name}</b>{r.about && <small className="muted" style={{ display: "block" }}>{r.about}</small>}</span>
              <span className="row"><small className="muted">{r.people} {r.people === 1 ? "person" : "people"}</small>
                {role !== "viewer" && <Btn disabled={busy} aria-label={`Walk into ${r.name}`} onClick={() => run(async () => { await api("POST", `/v1/rooms/${r.id}/join`); router.push(`/rooms/${r.id}`); })}>Walk in</Btn>}</span>
            </div>
          ))}
        </Card>
      )}
    </Page>
  );
}
