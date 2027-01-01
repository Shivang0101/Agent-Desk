"use client";
import Link from "@/components/link";
import { Score } from "@/components/score";
import { Btn } from "@/components/ui";
import { signIn } from "@/lib/auth";
import { useConfig } from "@/lib/config";

const WALLS: [string, string][] = [
  ["The AI reads and prepares.", "It has no keys and no account number. All it can do is ask."],
  ["The rules check every request.", "They run in a separate program that the AI cannot talk round: saved vendors only, a limit per payment and per day."],
  ["A person says yes.", "The question shows where each detail came from, and the yes needs a fresh sign-in."],
];

/** The first thing a visitor sees on a public site. */
export function Welcome() {
  const { appName, repoUrl } = useConfig();
  return (
    <main className="game welcome">
      <p className="muted">{appName}</p>
      <h1>AI agents that do a small company&apos;s office work, and cannot spend its money without a person.</h1>
      <p>They read bills, prepare payments and collect leads in the background. An AI can be fooled by a clever email, so no payment depends on the AI being clever. Try it: write the email.</p>
      <p className="row">
        <Link className="btn primary" href="/rob">Try to rob my agent</Link>
        <Link className="btn" href="/tour">Look around a sample company</Link>
        <span className="muted">No account needed for either.</span>
      </p>
      <section className="card">
        <h2>What stands between your email and the money</h2>
        <ol>{WALLS.map(([what, how]) => <li key={what}><b>{what}</b> {how}</li>)}</ol>
      </section>
      <Score />
      <section className="card">
        <h2>And when a server dies in the middle of a payment</h2>
        <p>Each step is written down before it is taken. Another worker reads the record and goes on. If the answer from the payment company was lost, it asks again under the same number, which cannot pay twice. In the tests a worker is killed at every step, and the vendor is still paid once.</p>
      </section>
      <p className="row">
        <Link className="btn" href="/about">How it was tested</Link>
        {repoUrl.startsWith("https://") && <a className="btn" href={repoUrl}>Read the code</a>}
        <Btn onClick={() => signIn("everyday", "/")}>Sign in</Btn>
        <span className="muted">For the people who work here.</span>
      </p>
    </main>
  );
}
