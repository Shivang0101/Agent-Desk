import { NextResponse, type NextRequest } from "next/server";

// Runs before every page.
//
// 1. A strict content policy: only scripts carrying this response's random nonce may run. The page keeps
//    sign-in tokens in the browser, so injected script is the thing to prevent. Razorpay's Checkout
//    script is allowed on the payment page only.
// 2. On a laptop, passes api and guard calls on to their own ports, so the browser sees one address.
//    On AWS the load balancer does that, and this server never sees a token.

const BACKENDS: [string, string | undefined][] = [
  ["/v1/", process.env.API_URL],
  ["/mcp", process.env.API_URL],
  ["/guard/", process.env.GUARD_URL],
];

export function proxy(request: NextRequest) {
  const { pathname, search } = request.nextUrl;
  for (const [prefix, target] of BACKENDS)
    if (target && pathname.startsWith(prefix)) return NextResponse.rewrite(new URL(pathname + search, target));

  const nonce = btoa(crypto.randomUUID());
  const dev = process.env.NODE_ENV === "development";
  const login = process.env.LOGIN_URL ? new URL(process.env.LOGIN_URL).origin : "";
  const paying = pathname.startsWith("/pay/");
  const policy = [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:" + (paying ? " https://*.razorpay.com" : ""),
    `connect-src 'self' ${paying ? "https://*.razorpay.com" : login}${dev ? " ws:" : ""}`,
    paying ? "frame-src https://*.razorpay.com" : "frame-src 'none'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
  const headers = new Headers(request.headers);
  headers.set("x-nonce", nonce);
  headers.set("content-security-policy", policy);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("content-security-policy", policy);
  response.headers.set("referrer-policy", "no-referrer");
  response.headers.set("x-content-type-options", "nosniff");
  if (paying) response.headers.set("cache-control", "no-store");
  return response;
}

export const config = { matcher: ["/((?!_next/static|_next/image|icon.svg|healthz).*)"] };
