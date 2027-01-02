import { config } from "./config";
import { keepDraft } from "./draft";

// Two sign-ins, on purpose.
//   everyday   for chatting and looking around; its token goes to the api
//   approvals  for approving, people, rules, connections and money; its token goes only to the guard
// The api never receives an approvals token, so nothing that happens to the api can approve a payment.
// Someone who signed in recently passes through the second one without typing anything.

export type Kind = "everyday" | "approvals";
type Stored = { token: string; until: number; since: number };

const KEY = (kind: Kind) => `token.${kind}`;

export function token(kind: Kind): string | null {
  try {
    const s = JSON.parse(sessionStorage.getItem(KEY(kind)) ?? "null") as Stored | null;
    return s && s.until > Date.now() + 5000 ? s.token : null;
  } catch {
    return null;
  }
}

/** A token that was refused although it is seconds old will be refused again: signing in once more would go
 * round in circles, for example while a server's clock is wrong. */
export function justSignedIn(kind: Kind): boolean {
  const s = JSON.parse(sessionStorage.getItem(KEY(kind)) ?? "null") as Stored | null;
  return Boolean(s && Date.now() - s.since < 20_000);
}

const b64 = (b: Uint8Array) => btoa(String.fromCharCode(...b)).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
const random = () => b64(crypto.getRandomValues(new Uint8Array(32)));

type AgainNote = { card?: string; text: string };

/** What the sign-in page is told, and what this tab remembers until the person is back. */
async function prepare(kind: Kind, back: string, again?: AgainNote): Promise<URLSearchParams> {
  const c = config();
  const state = random();
  const verifier = random();
  sessionStorage.setItem(`signin.${state}`, JSON.stringify({ kind, verifier, back, again }));
  const challenge = b64(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier))));
  return new URLSearchParams({
    response_type: "code",
    client_id: kind === "everyday" ? c.clientId : c.approvalsClientId,
    redirect_uri: `${location.origin}/signin`,
    scope: "openid",
    state,
    code_challenge: challenge,
    code_challenge_method: "S256",
  });
}

/** Leave for the sign-in page. With `again` it asks for the password also when the person is still signed in, and says these
 * words when they are back. */
export async function signIn(kind: Kind, back = location.pathname + location.search, again?: AgainNote): Promise<never> {
  keepDraft();
  const q = await prepare(kind, back, again);
  if (again) q.set("prompt", "login");
  location.assign(`${config().loginUrl}/oauth2/authorize?${q}`);
  return new Promise<never>(() => {}); // the page is going away
}

/** Leave for the page where someone with an invitation chooses a password. A form, because the invitation must not be in an
 * address: those end up in histories and logs. */
export async function choosePassword(invitation: string, back = "/join"): Promise<never> {
  const form = document.createElement("form");
  form.method = "post";
  form.action = `${config().loginUrl}/choose`;
  for (const [name, value] of [...(await prepare("approvals", back)), ["invitation", invitation]]) {
    const field = Object.assign(document.createElement("input"), { type: "hidden", name, value });
    form.append(field);
  }
  document.body.append(form);
  form.submit();
  return new Promise<never>(() => {});
}

/** Back from the sign-in page: swap the one-time code for a token. Returns where the person was. */
export async function finishSignIn(params: URLSearchParams): Promise<string> {
  const state = params.get("state") ?? "";
  const saved = sessionStorage.getItem(`signin.${state}`);
  sessionStorage.removeItem(`signin.${state}`);
  if (!saved) throw new Error("This sign-in was not started here. Please try again.");
  const { kind, verifier, back, again } = JSON.parse(saved);
  const code = params.get("code");
  if (!code) throw new Error(params.get("error_description") ?? "The sign-in was cancelled.");
  const c = config();
  const res = await fetch(`${c.loginUrl}/oauth2/token`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "authorization_code",
      client_id: kind === "everyday" ? c.clientId : c.approvalsClientId,
      redirect_uri: `${location.origin}/signin`,
      code,
      code_verifier: verifier,
    }),
  });
  if (!res.ok) throw new Error("The sign-in could not be completed. Please try again.");
  const t = await res.json();
  sessionStorage.setItem(KEY(kind), JSON.stringify({ token: t.access_token, until: Date.now() + t.expires_in * 1000, since: Date.now() }));
  if (again) sessionStorage.setItem("notice", JSON.stringify({ path: back.split("?")[0], ...again }));
  return back.startsWith("/") && !back.startsWith("//") ? back : "/";
}

export function signOut(): void {
  const c = config();
  sessionStorage.clear();
  const q = new URLSearchParams({ client_id: c.clientId, logout_uri: `${location.origin}/` });
  location.assign(`${c.loginUrl}/logout?${q}`);
}
