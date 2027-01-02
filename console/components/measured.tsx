"use client";
import { useEffect, useState } from "react";
import { Card } from "@/components/ui";
import type { Row } from "@/lib/api";
import { call } from "@/lib/public";

/** How often the agents answered the fixed questions rightly, with a real AI. Only what `desk score` measured is shown:
 * where it never ran, this says so instead of a number. */
export function Measured() {
  const [score, setScore] = useState<Row | null | undefined>(undefined);
  useEffect(() => void call("/v1/practice/answers").then((r) => setScore(r.score)).catch(() => {}), []);
  if (score === undefined) return null;
  if (!score) {
    return (
      <Card title="How often it answers rightly">
        <p className="muted">Not measured with a real AI on this site yet.</p>
      </Card>
    );
  }
  const misses: Row[] = score.questions.filter((q: Row) => q.verdict === "wrong");
  const unanswered = score.asked - score.answered;
  return (
    <Card title="How often it answers rightly">
      <p className="big">{score.right} of {score.answered}</p>
      <p>
        fixed questions about a made-up company, answered rightly by a real AI ({score.models.join(", ")}) on {new Date(score.at).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" })}, version {score.version}.
        Each was asked once.{unanswered > 0 && ` ${unanswered} more got no answer and ${unanswered === 1 ? "is" : "are"} not counted.`}
      </p>
      {misses.length > 0 && <h3>What it got wrong</h3>}
      {misses.map((q) => <Question key={q.question} q={q} />)}
      <details>
        <summary>Every question and answer</summary>
        {score.questions.map((q: Row) => <Question key={q.question} q={q} />)}
      </details>
    </Card>
  );
}

const Question = ({ q }: { q: Row }) => (
  <details className="choice">
    <summary>{q.agent}: {q.question} <span className={q.verdict === "right" ? "badge ok" : q.verdict === "wrong" ? "badge bad" : "badge"}>{q.verdict === "none" ? "no answer" : q.verdict}</span></summary>
    {q.answer && <p className="quote">{q.answer}</p>}
    <p className="muted">A right answer: {q.should}. Compared {q.compared}.{q.why && ` ${q.why}`}</p>
  </details>
);
