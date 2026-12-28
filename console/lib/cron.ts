// Schedules are kept as cron lines ("30 9 * * 1-5"). People choose them in words; what words cannot say stays a cron line.

export const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
export type When = { every: "day" | "weekday" | "week" | "month" | "own"; time: string; day: number; date: number; own: string };

export const NEW: When = { every: "weekday", time: "09:00", day: 1, date: 1, own: "" };

export function toCron(w: When): string {
  if (w.every === "own") return w.own.trim();
  const [h, m] = w.time.split(":").map(Number);
  return `${m} ${h} ${{ day: "* * *", weekday: "* * 1-5", week: `* * ${w.day}`, month: `${w.date} * *` }[w.every]}`;
}

export function fromCron(cron: string): When {
  const w = { ...NEW, own: cron };
  const at = /^(\d{1,2}) (\d{1,2}) (\S+) \* (\S+)$/.exec(cron.trim().replace(/\s+/g, " "));
  if (!at) return { ...w, every: "own" };
  const [, m, h, date, day] = at;
  w.time = `${h.padStart(2, "0")}:${m.padStart(2, "0")}`;
  if (date === "*" && day === "*") return { ...w, every: "day" };
  if (date === "*" && day === "1-5") return { ...w, every: "weekday" };
  if (date === "*" && /^[0-7]$/.test(day)) return { ...w, every: "week", day: Number(day) % 7 };
  if (day === "*" && /^\d{1,2}$/.test(date)) return { ...w, every: "month", date: Number(date) };
  return { ...w, every: "own" };
}

export function inWords(cron: string): string {
  const w = fromCron(cron);
  const what = { day: "Every day", weekday: "Monday to Friday", week: `Every ${DAYS[w.day]}`, month: `On day ${w.date} of the month`, own: "" }[w.every];
  return what && `${what} at ${w.time}`;
}
