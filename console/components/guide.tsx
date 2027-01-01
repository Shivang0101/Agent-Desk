"use client";
import Link from "@/components/link";
import { usePathname } from "next/navigation";
import { leaveTour } from "@/lib/tour";
import { Btn } from "./ui";

const STOPS: [string, string, string][] = [
  ["/inbox", "Inbox", "A payment waits for a yes. See where each detail of it came from."],
  ["/limits", "Limits", "What every agent may do at most, and who keeps it there."],
  ["/work", "Work", "Open \"Monday news\": one AI did not answer, so the next one did."],
  ["/agents/gallery", "Ready agents", "Thirteen jobs, each with its own small set of permissions."],
  ["/rooms", "Rooms", "Two people and two agents plan a reading evening in one chat."],
  ["/jobs", "Jobs", "The same evening as a plan: one step is done by an agent, the next waits for a colleague."],
  ["/tickets", "Tickets", "A customer's question, and the answer that an agent wrote and a person approved."],
  ["/documents", "Documents", "What agents answer from. Open the chat with Knowledge to see an answer name its page."],
  ["/checks", "Checks", "A wrong answer became a question for every later version, and it stopped a bad change of Knowledge."],
  ["/payments", "Payments", "Limits, payees, and the fake request that was caught."],
  ["/admin", "Admin", "The stop button, the AI budget, and a history nobody can edit."],
];

/** Shown on every page of the tour: what this is, and the way out. On the first page also where to look. */
export function Guide() {
  const path = usePathname();
  return (
    <div className="page" style={{ paddingBottom: 0 }}>
      <div className="notice">
        <div className="row">
          <span style={{ flex: "1 1 320px" }}><b>You are looking around Banyan Books, a made-up shop.</b> Every step, rule and payment is the real program's own record. Only the AI's sentences were written beforehand. Buttons change nothing here.</span>
          <a className="btn" href="/rob">Try the live one: rob my agent</a>
          <Btn onClick={() => leaveTour()}>Leave the tour</Btn>
        </div>
        {path === "/" && <ol className="stops">{STOPS.map(([href, name, why]) => <li key={href}><Link href={href}>{name}</Link>. {why}</li>)}</ol>}
      </div>
    </div>
  );
}
