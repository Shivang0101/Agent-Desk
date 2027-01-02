"use client";
import Link from "@/components/link";
import { usePathname } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { useGet, workspace, type Row } from "@/lib/api";
import { signOut, token } from "@/lib/auth";
import { useConfig } from "@/lib/config";
import { leaveTour, touring } from "@/lib/tour";
import { useNotice } from "@/lib/notice";
import { Guide } from "./guide";
import { Welcome } from "./welcome";

const PUBLIC = ["/signin", "/join", "/pay/", "/rob", "/tour"];
const READING = ["/about", "/decisions"];

/** The side menu around every page, except sign-in, invitations and the customer's payment page. On a public site
 * someone who has not signed in sees at the first address what this is, and not a password box. */
export function Shell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const { welcome } = useConfig();
  const [visitor, setVisitor] = useState<boolean | null>(null); // null: not known yet; the server cannot tell
  const [tour, setTour] = useState<boolean | null>(null);
  useEffect(() => { setVisitor(!token("everyday")); setTour(touring()); }, []);
  if (PUBLIC.some((p) => path.startsWith(p))) return <>{children}</>;
  if (welcome && path === "/" && visitor !== false && !tour) return visitor ? <Welcome /> : null;
  if (READING.includes(path) && visitor !== false && !tour) return visitor ? <>{children}</> : null; // anyone may read these
  return (
    <div className="shell">
      <Menu path={path} tour={Boolean(tour)} />
      <div>
        {tour ? <Guide /> : <Notice path={path} />}
        {children}
      </div>
    </div>
  );
}

/** Said once after a sign-in, on the page it is about, until the next thing is done. */
function Notice({ path }: { path: string }) {
  const n = useNotice();
  return n?.path === path ? <div className="page" style={{ paddingBottom: 0 }}><p className="notice" role="status">{n.text}</p></div> : null;
}

function Menu({ path, tour }: { path: string; tour: boolean }) {
  const { appName } = useConfig();
  const me = useGet<Row>("/v1/me", 20_000);
  const games = useGet<Row>("/v1/practice");
  const spaces = useGet<Row[]>("/v1/workspaces");
  useEffect(() => {
    // The workspace this browser remembers may be gone, or not be ours any more.
    if (spaces.data?.length && !spaces.data.some((s) => s.id === workspace.get()) && workspace.get()) {
      workspace.set(spaces.data[0].id);
      location.assign("/");
    }
  }, [spaces.data]);
  const { reload } = me;
  useEffect(() => { // someone pressed something here: do not wait for the next round
    const again = () => void reload();
    addEventListener("changed", again);
    return () => removeEventListener("changed", again);
  }, [reload]);
  const admin = ["admin", "owner"].includes(me.data?.member.role);
  const item = (href: string, label: string, count = 0) => (
    <Link href={href} className="nav-link" aria-current={path === href ? "page" : undefined}>
      <span>{label}</span>
      {count > 0 && <span className="count">{count}</span>}
    </Link>
  );
  return (
    <nav className="side">
      <div className="brand">
        {appName}
        <small>{me.data?.workspace.name ?? ""}</small>
      </div>
      {(spaces.data?.length ?? 0) > 1 && (
        <select
          aria-label="Workspace"
          value={me.data?.workspace.id ?? ""}
          onChange={(e) => {
            workspace.set(e.target.value);
            location.assign("/");
          }}
        >
          {spaces.data?.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
      )}
      {item("/", "Agents")}
      {item("/inbox", "Inbox", me.data?.member.unread)}
      {item("/rooms", "Rooms", me.data?.member.rooms_unread)}
      {item("/jobs", "Jobs")}
      {item("/work", "Work")}
      <small className="nav-group">Company</small>
      {item("/documents", "Documents")}
      {item("/customers", "Customers")}
      {item("/tickets", "Tickets")}
      {item("/tasks", "Tasks", me.data?.member.my_steps)}
      {item("/leave", "Leave")}
      <small className="nav-group">Set up</small>
      {item("/lists", "Lists")}
      {item("/schedules", "Schedules")}
      {item("/skills", "Skills")}
      {item("/checks", "Checks")}
      {item("/connectors", "Connections")}
      {item("/limits", "Limits")}
      {item("/rules", "Permissions")}
      {item("/payments", "Payments")}
      {admin && item("/admin", "Admin")}
      {games.data?.robbery && item("/rob", "Rob my agent")}
      {admin && games.data?.crash && item("/crash", "Kill it live")}
      {item("/you", "You")}
      {item("/about", "About")}
      {item("/decisions", "Decisions")}
      <div className="spacer" />
      {me.data?.workspace.status === "stopped" && <p className="warning">All agents are stopped.</p>}
      {me.error && <p className="error">{me.error}</p>}
      {tour ? <button className="btn ghost" onClick={() => leaveTour()}>Leave the tour</button> : <button className="btn ghost" onClick={signOut}>Sign out</button>}
    </nav>
  );
}
