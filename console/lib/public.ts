import type { Row } from "./api";

/** For pages that need no sign-in: the customer's payment page and the games. */
export async function call(path: string, method = "GET", body?: unknown): Promise<Row> {
  const res = await fetch(path, { method, headers: body ? { "content-type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(typeof data.detail === "string" ? data.detail : "Something went wrong. Please try again."), { status: res.status });
  return data;
}
