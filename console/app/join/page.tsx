"use client";
import { useEffect, useRef, useState } from "react";
import { Btn, Err } from "@/components/ui";
import { api, useAction, workspace } from "@/lib/api";
import { choosePassword, signIn, token } from "@/lib/auth";
import { useConfig } from "@/lib/config";

/** An invitation. The code is after the # in the link, which browsers never send to a server. */
export default function Join() {
  const { appName, choosePassword: own } = useConfig();
  const [who, setWho] = useState<{ name: string; workspace: string; resets?: string } | null>(null);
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
    else if (c)
      void fetch("/guard/invitations/look", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ code: c }) })
        .then(async (r) => r.ok && setWho(await r.json())).catch(() => {});
  });
  if (who?.resets && code) {
    // Not an invitation: somebody lost their password, and an admin made them this link.
    return (
      <main className="narrow">
        <h1>A new password for {who.name}</h1>
        <p className="muted">It works once. Afterwards sign in with your name and the new password.</p>
        <div className="row" style={{ marginTop: 14 }}>
          <Btn tone="primary" disabled={busy} onClick={() => run(() => { sessionStorage.removeItem("join"); return choosePassword(code, "/"); })}>Choose a new password</Btn>
        </div>
        <Err error={error} />
      </main>
    );
  }
  return (
    <main className="narrow">
      <h1>{who ? `Welcome, ${who.name}` : `Join ${appName}`}</h1>
      {who && <p>You are invited to <b>{who.workspace}</b>.</p>}
      <p className="muted">
        {!code ? "Open the invitation link you were sent." : own ? "Choose a password of your own, and you are in. The invitation works once." : "Sign in, and this invitation becomes yours. It works once."}
      </p>
      {code && (
        <div className="row" style={{ marginTop: 14 }}>
          {own && <Btn tone="primary" disabled={busy} onClick={() => run(() => choosePassword(code))}>Choose a password</Btn>}
          <Btn tone={own ? undefined : "primary"} disabled={busy} onClick={() => join(code)}>{own ? "I have a password here already" : "Accept the invitation"}</Btn>
        </div>
      )}
      <Err error={error} />
    </main>
  );
}
