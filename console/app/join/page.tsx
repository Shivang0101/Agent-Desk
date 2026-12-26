"use client";
import { useEffect, useRef, useState } from "react";
import { Btn, Err } from "@/components/ui";
import { api, useAction, workspace } from "@/lib/api";
import { signIn, token } from "@/lib/auth";
import { useConfig } from "@/lib/config";

/** An invitation. The code is after the # in the link, which browsers never send to a server. */
export default function Join() {
  const { appName } = useConfig();
  const [code, setCode] = useState<string | null>(null);
  const { busy, error, run } = useAction();
  const once = useRef(false);
  const join = (c: string) =>
    run(async () => {
      if (!token("approvals")) return signIn("approvals", "/join");
      const m = await api("POST", "/guard/join", { code: c, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone });
      sessionStorage.removeItem("join");
      workspace.set(m.tenant_id);
      location.assign("/");
    });
  useEffect(() => {
    if (once.current) return;
    once.current = true;
    const fromLink = location.hash.slice(1);
    if (fromLink) {
      sessionStorage.setItem("join", fromLink);
      history.replaceState(null, "", "/join"); // out of the address bar and the history
    }
    const c = fromLink || sessionStorage.getItem("join");
    setCode(c);
    if (c && !fromLink) void join(c); // just back from signing in
  });
  return (
    <main className="narrow">
      <h1>Join {appName}</h1>
      <p className="muted">{code ? "Sign in, and this invitation becomes yours. It works once." : "Open the invitation link you were sent."}</p>
      {code && <Btn tone="primary" disabled={busy} onClick={() => join(code)}>Accept the invitation</Btn>}
      <Err error={error} />
    </main>
  );
}
