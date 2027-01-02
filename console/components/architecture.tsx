/** The parts and what passes between them. Drawn here, so it follows the light or dark look of the page. */

type Box = { x: number; y: number; w: number; title: string; lines: string[]; strong?: boolean };

const BOXES: Box[] = [
  { x: 8, y: 132, w: 106, title: "Browser", lines: ["people and", "customers"] },
  { x: 150, y: 132, w: 106, title: "Caddy", lines: ["HTTPS and", "routing"] },
  { x: 308, y: 22, w: 140, title: "Console", lines: ["the website,", "Next.js"] },
  { x: 308, y: 132, w: 140, title: "API", lines: ["FastAPI; holds no", "payment keys"] },
  { x: 308, y: 246, w: 140, title: "Guard", lines: ["rules, approvals,", "vault, payments"], strong: true },
  { x: 500, y: 132, w: 136, title: "Postgres", lines: ["row-level security,", "and the outbox"], strong: true },
  { x: 676, y: 22, w: 136, title: "Job queue", lines: ["filled from", "the outbox"] },
  { x: 676, y: 132, w: 136, title: "Workers", lines: ["run the agents,", "step by step"] },
  { x: 676, y: 246, w: 136, title: "AI models", lines: ["the next one takes", "over on failure"] },
  { x: 500, y: 300, w: 136, title: "Outside", lines: ["payments, apps,", "the web"] },
];

const LINES: string[] = [
  "M114 163H148", // browser to caddy
  "M256 150C284 150 280 53 306 53", // to the console
  "M256 163H306",
  "M256 176C284 176 280 277 306 277", // to the guard
  "M448 163H498",
  "M448 262C478 262 470 182 498 182",
  "M568 132C568 70 600 53 674 53", // outbox to queue
  "M744 84V130",
  "M674 152H638",
  "M744 194V244",
  "M448 290C470 290 470 331 498 331", // guard to outside
];

export function Architecture() {
  return (
    <div className="arch">
      <svg viewBox="0 0 820 372" role="img" aria-label="A browser reaches Caddy, which passes on to the website, the API and the guard. The API and the guard use Postgres. Jobs go from Postgres through a queue to workers, which run the agents, call AI models and ask the guard before they act.">
        <defs>
          <marker id="head" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">
            <path d="M0 0L8 4L0 8z" />
          </marker>
        </defs>
        {LINES.map((d) => <path key={d} className="wire" d={d} markerEnd="url(#head)" />)}
        <path className="wire ask" d="M720 196C690 228 560 228 450 258" markerEnd="url(#head)" />
        <text className="label" x="590" y="238">may I do this?</text>
        {BOXES.map((b) => (
          <g key={b.title} className={b.strong ? "box strong" : "box"}>
            <rect x={b.x} y={b.y} width={b.w} height="62" rx="9" />
            <text className="name" x={b.x + 12} y={b.y + 22}>{b.title}</text>
            {b.lines.map((l, i) => <text key={l} x={b.x + 12} y={b.y + 39 + i * 14}>{l}</text>)}
          </g>
        ))}
      </svg>
    </div>
  );
}
