"use client";
import { useEffect, useRef, useState } from "react";
import { Btn, Err } from "@/components/ui";
import { finishSignIn, signIn } from "@/lib/auth";

/** Where the sign-in provider sends people back to. */
export default function SignIn() {
  const [error, setError] = useState<string | null>(null);
  const once = useRef(false);
  useEffect(() => {
    if (once.current) return; // a one-time code works one time
    once.current = true;
    const q = new URLSearchParams(location.search);
    if (!q.has("state")) void signIn("everyday", "/");
    else finishSignIn(q).then((back) => location.replace(back)).catch((e) => setError(e.message));
  }, []);
  return (
    <main className="narrow">
      <h1>{error ? "That did not work" : "Signing in..."}</h1>
      <Err error={error} />
      {error && <Btn tone="primary" onClick={() => signIn("everyday", "/")}>Sign in</Btn>}
    </main>
  );
}
