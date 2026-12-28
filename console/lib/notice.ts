"use client";
import { useEffect, useState } from "react";

type Notice = { path: string; card?: string; text: string };
let now: Notice | null | undefined; // undefined: not looked yet

/** What to say after a sign-in that some button needed, until the next thing is done. */
export function useNotice(): Notice | null {
  const [n, setN] = useState<Notice | null>(null);
  useEffect(() => {
    if (now === undefined) {
      now = JSON.parse(sessionStorage.getItem("notice") ?? "null");
      sessionStorage.removeItem("notice");
    }
    setN(now ?? null);
    const done = (e: Event) => {
      if ((e as CustomEvent<string>).detail === "/v1/notifications/read") return; // the inbox does this by itself
      now = null; setN(null);
    };
    addEventListener("changed", done);
    return () => removeEventListener("changed", done);
  }, []);
  return n;
}
