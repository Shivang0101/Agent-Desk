// The guest tour: a sample company that anyone may look around in, without an account.
//
// It is a recording (tour.json, made by backend/tests/tour.py from the real api and guard), played back in the
// visitor's own browser. So the tour needs no second, weaker way into the program: no request leaves the page, there
// is nothing to break into, and a thousand visitors cost the server nothing.

const KEY = "tour";
export const touring = () => typeof window !== "undefined" && sessionStorage.getItem(KEY) === "on";
export const startTour = () => sessionStorage.setItem(KEY, "on");
export function leaveTour(to = "/"): void {
  sessionStorage.removeItem(KEY);
  location.assign(to);
}

export const SHOWN_ONLY = "This is a tour of a sample company, so nothing is changed.";

let answers: Promise<Record<string, unknown>> | null = null;

/** The recording is some days or months old. It is moved forward by whole days, so that "yesterday" stays yesterday
 * and nine in the morning stays nine in the morning. */
async function load(): Promise<Record<string, unknown>> {
  const { default: tour } = await import("./tour.json");
  const day = 86_400_000;
  const by = Math.floor((Date.now() - Date.parse(tour.recorded_at)) / day) * day;
  const time = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)$/;
  const date = /^\d{4}-\d\d-\d\d$/; // the last day of a task or of a leave
  const later = (v: string) => new Date(Date.parse(v) + by).toISOString();
  return JSON.parse(JSON.stringify(tour.answers), (_, v) => (typeof v !== "string" ? v : time.test(v) ? later(v) : date.test(v) ? later(v).slice(0, 10) : v));
}

/** What the server answered to this, back then. `undefined`: it was not asked. */
export async function recorded(path: string): Promise<unknown> {
  const all = await (answers ??= load());
  return all[path] === undefined ? undefined : structuredClone(all[path]);
}
