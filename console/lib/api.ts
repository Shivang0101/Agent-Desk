"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { ask } from "./ask";
import { justSignedIn, signIn, token } from "./auth";
import { recorded, SHOWN_ONLY, touring } from "./tour";

export type Row = Record<string, any>;
/** What still has to be pressed after a sign-in, and in which card. */
export type Again = { card?: string; text: string };

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

/** Each tab keeps its own, so switching in one tab never changes where another one saves. New tabs start with the last. */
export const workspace = {
  get: () => {
    const id = sessionStorage.getItem("workspace") ?? localStorage.getItem("workspace") ?? "";
    sessionStorage.setItem("workspace", id);
    return id;
  },
  set: (id: string) => {
    sessionStorage.setItem("workspace", id);
    localStorage.setItem("workspace", id);
  },
};

/** Paths under /guard need the approvals sign-in; everything else the everyday one. `again` is said when the person comes
 * back from a sign-in that this needed: the sign-in by itself does nothing, they have to press once more. */
export async function api<T = any>(method: string, path: string, body?: unknown, idempotencyKey?: string, again?: Again): Promise<T> {
  if (touring()) {
    if (path === "/v1/notifications/read") return {} as T; // the inbox does this by itself
    if (method !== "GET") throw new ApiError(SHOWN_ONLY, 0);
    const answer = await recorded(path);
    if (answer === undefined) throw new ApiError("This is not part of the tour.", 404);
    return answer as T;
  }
  const kind = path.startsWith("/guard/") ? "approvals" : "everyday";
  const t = token(kind);
  if (!t) return signIn(kind);
  const headers: Record<string, string> = { authorization: `Bearer ${t}` };
  if (workspace.get()) headers["x-workspace"] = workspace.get();
  const file = body instanceof Blob; // a document goes as it is
  if (body !== undefined) headers["content-type"] = file ? "application/octet-stream" : "application/json";
  if (idempotencyKey) headers["idempotency-key"] = idempotencyKey;
  const res = await fetch(path, { method, headers, body: body === undefined ? undefined : file ? body : JSON.stringify(body) }).catch(() => {
    throw new ApiError("The server cannot be reached. Check your connection and try again.", 0);
  });
  if (res.status === 401 && !justSignedIn(kind)) return signIn(kind);
  const data = await res.json().catch(() => ({}));
  if (res.status === 403 && data.step_up) {
    const go = await ask({
      title: "Is it still you?",
      text: "Money, approvals and people's access need a sign-in that is less than 15 minutes old, so that nobody can use a computer you left open. What you typed here stays, except keys and passwords. After the sign-in you press the button once more.",
      yes: "Sign in again",
    });
    if (go) return signIn("approvals", undefined, again ?? { text: "Your password worked, but nothing is done yet. Press the button once more." });
    throw new ApiError("Nothing was changed, because this needs a fresh sign-in.", 403);
  }
  if (!res.ok) throw new ApiError(typeof data.detail === "string" ? data.detail : res.status >= 502 ? "The server is not answering. Try again in a minute." : "Something went wrong.", res.status);
  if (method !== "GET") dispatchEvent(new CustomEvent("changed", { detail: path })); // the menu shows some of it
  return data as T;
}

/** Load a path, and again every `everyMs` while the page is visible. */
export function useGet<T = any>(path: string | null, everyMs = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const latest = useRef(0);
  const missed = useRef(0);
  const reload = useCallback(async () => {
    if (!path) return;
    const mine = ++latest.current;
    try {
      const d = await api<T>("GET", path);
      if (mine === latest.current) {
        setData(d); // an older, slower answer never replaces a newer one
        setError(null);
        missed.current = 0;
      }
    } catch (e) {
      if (mine !== latest.current) return;
      // The server was busy for a moment, and the page looks again by itself: nothing to say yet.
      const passing = everyMs > 0 && e instanceof ApiError && (e.status === 0 || e.status >= 500) && ++missed.current < 3;
      if (!passing) setError((e as Error).message);
    }
  }, [path, everyMs]);
  useEffect(() => setData(null), [path]); // never show one conversation under another one's name
  useEffect(() => {
    void reload();
    if (!everyMs) return;
    const timer = setInterval(() => document.visibilityState === "visible" && void reload(), everyMs);
    return () => clearInterval(timer);
  }, [reload, everyMs]);
  return { data, error, reload };
}

/** Run something for a button: shows an error, and blocks a second press while the first is working. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = useCallback(async (work: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }, []);
  return { busy, error, run };
}

export function money(minor: number, currency = "INR"): string {
  return new Intl.NumberFormat("en-IN", { style: "currency", currency }).format(minor / 100);
}

export const when = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
export const clock = (iso?: string | null) => (iso ? new Date(iso).toLocaleTimeString() : "");
export const usd = (n: number) => `$${n.toFixed(n < 1 ? 3 : 2)}`;
